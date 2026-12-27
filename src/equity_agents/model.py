"""The transparent models (SPEC.md sections 2 and 4): L2-regularised softmax regression for the SUE class and ridge
regression for the 5-day excess return, on standardised signals. Plain numpy, no tuning, deterministic. Shallow decision
trees and a small random forest sit at the bottom of the file for the pre-registered model-class comparison.

The regularisation strength is fixed here (``L2 = 1.0``) and never chosen by looking at results. Every coefficient is
readable with ``coefficients()``, which is the point: a model that cannot be inspected cannot be defended.

Standardisation uses the training rows only. A model carries an id (a hash of its signals, settings and rounded
coefficients) so a forward-log entry can say exactly which model scored it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.tree import DecisionTreeClassifier, DecisionTreeRegressor, export_text

CLASSES = ("down", "flat", "up")  # fixed order: column 0, 1, 2 of every probability array
L2 = 1.0
ITERATIONS = 20_000
TOLERANCE = 1e-7


class ModelError(ValueError):
    pass


def _matrix(rows: Sequence[dict[str, float]], names: Sequence[str]) -> np.ndarray:
    try:
        return np.array([[float(r[n]) for n in names] for r in rows], dtype=float)
    except KeyError as exc:
        raise ModelError(f"a row is missing signal {exc}; the model never imputes") from None


@dataclass(frozen=True)
class Scaler:
    mean: np.ndarray
    scale: np.ndarray

    @classmethod
    def fit(cls, x: np.ndarray) -> Scaler:
        scale = x.std(axis=0)
        scale[scale < 1e-12] = 1.0  # a constant signal carries no information; leave it at zero after centring
        return cls(x.mean(axis=0), scale)

    def apply(self, x: np.ndarray) -> np.ndarray:
        return (x - self.mean) / self.scale


def _model_id(kind: str, names: Sequence[str], payload: np.ndarray) -> str:
    blob = json.dumps({"kind": kind, "names": list(names), "l2": L2, "w": np.round(payload, 6).tolist()})
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


@dataclass
class SoftmaxModel:
    names: tuple[str, ...]
    scaler: Scaler
    weights: np.ndarray  # (features, 3)
    intercept: np.ndarray  # (3,)
    n_train: int
    converged: bool
    id: str = field(default="")

    @classmethod
    def fit(cls, rows: Sequence[dict[str, float]], labels: Sequence[str], names: Sequence[str]) -> SoftmaxModel:
        if len(rows) != len(labels):
            raise ModelError("rows and labels differ in length")
        if len(rows) < 2:
            raise ModelError("need at least two training rows")
        bad = sorted(set(labels) - set(CLASSES))
        if bad:
            raise ModelError(f"unknown class label(s): {bad}")
        x = _matrix(rows, names)
        scaler = Scaler.fit(x)
        z = scaler.apply(x)
        n = len(z)
        y = np.zeros((n, 3))
        y[np.arange(n), [CLASSES.index(c) for c in labels]] = 1.0
        w, b = np.zeros((z.shape[1], 3)), np.zeros(3)
        # Gradient descent with a step set by the curvature bound: convex, so it reaches the one optimum.
        lipschitz = 0.5 * np.linalg.norm(z, 2) ** 2 / n + L2 / n
        step = 1.0 / lipschitz
        converged = False
        for _ in range(ITERATIONS):
            p = _softmax(z @ w + b)
            gw = z.T @ (p - y) / n + (L2 / n) * w  # the intercept is not penalised
            gb = (p - y).mean(axis=0)
            w, b = w - step * gw, b - step * gb
            if max(np.abs(gw).max(), np.abs(gb).max()) < TOLERANCE:
                converged = True
                break
        m = cls(tuple(names), scaler, w, b, n, converged)
        m.id = _model_id("softmax", names, np.concatenate([w.ravel(), b]))
        return m

    def predict_proba(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        return _softmax(self.scaler.apply(_matrix(rows, self.names)) @ self.weights + self.intercept)

    def score(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        """P(up) minus P(down): -1 to +1, the surprise-direction score the ranking uses."""
        p = self.predict_proba(rows)
        return p[:, 2] - p[:, 0]

    def predict_class(self, rows: Sequence[dict[str, float]]) -> list[str]:
        return [CLASSES[i] for i in self.predict_proba(rows).argmax(axis=1)]

    def coefficients(self) -> dict[str, dict[str, float]]:
        """Per class, the weight on each standardised signal (a one-standard-deviation move) and the intercept."""
        return {
            c: {
                **{n: float(self.weights[i, k]) for i, n in enumerate(self.names)},
                "intercept": float(self.intercept[k]),
            }
            for k, c in enumerate(CLASSES)
        }


def _softmax(a: np.ndarray) -> np.ndarray:
    a = a - a.max(axis=1, keepdims=True)
    e = np.exp(a)
    return e / e.sum(axis=1, keepdims=True)


@dataclass
class RidgeModel:
    names: tuple[str, ...]
    scaler: Scaler
    weights: np.ndarray
    intercept: float
    n_train: int
    id: str = field(default="")

    @classmethod
    def fit(cls, rows: Sequence[dict[str, float]], y: Sequence[float], names: Sequence[str]) -> RidgeModel:
        if len(rows) != len(y):
            raise ModelError("rows and targets differ in length")
        if len(rows) < 2:
            raise ModelError("need at least two training rows")
        x = _matrix(rows, names)
        scaler = Scaler.fit(x)
        z = scaler.apply(x)
        t = np.asarray(y, dtype=float)
        mu = t.mean()
        # Closed form on centred data; the intercept is the mean target and is not penalised.
        w = np.linalg.solve(z.T @ z + L2 * np.eye(z.shape[1]), z.T @ (t - mu))
        m = cls(tuple(names), scaler, w, float(mu), len(z))
        m.id = _model_id("ridge", names, np.concatenate([w, [mu]]))
        return m

    def predict(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        return self.scaler.apply(_matrix(rows, self.names)) @ self.weights + self.intercept

    def coefficients(self) -> dict[str, float]:
        return {**{n: float(self.weights[i]) for i, n in enumerate(self.names)}, "intercept": self.intercept}


@dataclass
class LogisticModel:
    """Binary L2-regularised logistic regression (same ``L2`` and optimiser style as the softmax model), for the street
    beat target (pre-registered in docs/eval_log.md, 2026-12-26). ``predict_proba`` returns P(label is True)."""

    names: tuple[str, ...]
    scaler: Scaler
    weights: np.ndarray
    intercept: float
    n_train: int
    converged: bool
    id: str = field(default="")

    @classmethod
    def fit(cls, rows: Sequence[dict[str, float]], labels: Sequence[bool], names: Sequence[str]) -> LogisticModel:
        if len(rows) != len(labels):
            raise ModelError("rows and labels differ in length")
        if len(rows) < 2:
            raise ModelError("need at least two training rows")
        x = _matrix(rows, names)
        scaler = Scaler.fit(x)
        z = scaler.apply(x)
        n = len(z)
        y = np.asarray([1.0 if v else 0.0 for v in labels])
        w, b = np.zeros(z.shape[1]), 0.0
        lipschitz = 0.25 * np.linalg.norm(np.c_[z, np.ones(n)], 2) ** 2 / n + L2 / n
        step = 1.0 / lipschitz
        converged = False
        for _ in range(ITERATIONS):
            p = 1.0 / (1.0 + np.exp(-(z @ w + b)))
            gw = z.T @ (p - y) / n + (L2 / n) * w  # the intercept is not penalised
            gb = float((p - y).mean())
            w, b = w - step * gw, b - step * gb
            if max(float(np.abs(gw).max(initial=0.0)), abs(gb)) < TOLERANCE:
                converged = True
                break
        m = cls(tuple(names), scaler, w, b, n, converged)
        m.id = _model_id("logistic", names, np.concatenate([w, [b]]))
        return m

    def predict_proba(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        a = self.scaler.apply(_matrix(rows, self.names)) @ self.weights + self.intercept
        return 1.0 / (1.0 + np.exp(-a))

    def predict(self, rows: Sequence[dict[str, float]]) -> list[bool]:
        return [bool(p >= 0.5) for p in self.predict_proba(rows)]

    def coefficients(self) -> dict[str, float]:
        return {**{n: float(self.weights[i]) for i, n in enumerate(self.names)}, "intercept": self.intercept}


# --- tree models (pre-registered in docs/eval_log.md, 2026-12-23) -------------------------------------------
# Same interface as the linear models above, so the backtest takes either. Hyper-parameters are fixed constants,
# conventional values for a few hundred rows; they are not tuned and a different choice could give a different answer.

TREE_PARAMS = {"max_depth": 3, "min_samples_leaf": 20, "random_state": 0}
FOREST_PARAMS = {
    "n_estimators": 300,
    "max_depth": 3,
    "min_samples_leaf": 10,
    "max_features": "sqrt",
    "random_state": 0,
    "n_jobs": 1,
}


def _tree_id(kind: str, names: Sequence[str], importances: np.ndarray) -> str:
    blob = json.dumps({"kind": kind, "names": list(names), "imp": np.round(importances, 6).tolist()})
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


class _TreeBase:
    """Shared plumbing. ``estimator`` is a fitted scikit-learn tree or forest."""

    kind = ""
    converged = True  # nothing to converge: kept so reports can read the attribute from any model

    def __init__(self, names: Sequence[str], estimator, n_train: int):
        self.names = tuple(names)
        self.estimator = estimator
        self.n_train = n_train
        self.id = _tree_id(self.kind, names, estimator.feature_importances_)

    def coefficients(self) -> dict[str, float]:
        """Feature importances (they sum to 1; not signed, not comparable to linear weights)."""
        return {n: float(v) for n, v in zip(self.names, self.estimator.feature_importances_, strict=True)}


class TreeClassifierModel(_TreeBase):
    kind = "tree_classifier"
    _factory = staticmethod(lambda: DecisionTreeClassifier(**TREE_PARAMS))

    @classmethod
    def fit(cls, rows: Sequence[dict[str, float]], labels: Sequence[str], names: Sequence[str]):
        if len(rows) != len(labels):
            raise ModelError("rows and labels differ in length")
        if len(rows) < 2:
            raise ModelError("need at least two training rows")
        bad = sorted(set(labels) - set(CLASSES))
        if bad:
            raise ModelError(f"unknown class label(s): {bad}")
        est = cls._factory().fit(_matrix(rows, names), list(labels))
        return cls(names, est, len(rows))

    def predict_proba(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        raw = self.estimator.predict_proba(_matrix(rows, self.names))
        out = np.zeros((len(rows), 3))
        for col, label in enumerate(self.estimator.classes_):
            out[:, CLASSES.index(label)] = raw[:, col]  # a class never seen in training stays at probability 0
        return out

    def score(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        p = self.predict_proba(rows)
        return p[:, 2] - p[:, 0]

    def predict_class(self, rows: Sequence[dict[str, float]]) -> list[str]:
        return [CLASSES[i] for i in self.predict_proba(rows).argmax(axis=1)]

    def describe(self) -> str:
        """The tree as readable rules (a forest has no single tree to print)."""
        return export_text(self.estimator, feature_names=list(self.names)) if self.kind == "tree_classifier" else ""


class ForestClassifierModel(TreeClassifierModel):
    kind = "forest_classifier"
    _factory = staticmethod(lambda: RandomForestClassifier(**FOREST_PARAMS))


class TreeRegressorModel(_TreeBase):
    kind = "tree_regressor"
    _factory = staticmethod(lambda: DecisionTreeRegressor(**TREE_PARAMS))

    @classmethod
    def fit(cls, rows: Sequence[dict[str, float]], y: Sequence[float], names: Sequence[str]):
        if len(rows) != len(y):
            raise ModelError("rows and targets differ in length")
        if len(rows) < 2:
            raise ModelError("need at least two training rows")
        est = cls._factory().fit(_matrix(rows, names), np.asarray(y, dtype=float))
        return cls(names, est, len(rows))

    def predict(self, rows: Sequence[dict[str, float]]) -> np.ndarray:
        return self.estimator.predict(_matrix(rows, self.names))

    def describe(self) -> str:
        return export_text(self.estimator, feature_names=list(self.names)) if self.kind == "tree_regressor" else ""


class ForestRegressorModel(TreeRegressorModel):
    kind = "forest_regressor"
    _factory = staticmethod(lambda: RandomForestRegressor(**FOREST_PARAMS))
