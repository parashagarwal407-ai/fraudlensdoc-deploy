"""A learned second opinion on the same evidence the rules use.

Input: the strongest severity from each check, nothing about the bank or the person. Model:
CatBoost, constrained so that more evidence can never lower the score. Each prediction is
explained with SHAP values. It advises; the rule score still decides the suggested action,
because every point of a rule score can be traced and the training data is fictional.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from doctrace.finding import Finding
from doctrace.score.combiner import WEIGHTS

log = logging.getLogger(__name__)
MODEL = Path(__file__).parents[1] / "data" / "second_opinion.cbm"
# Scans are judged by their own rules; bank data settles a case without a model.
SKIP = ("bank.", "integrity.scan", "integrity.payslip", "integrity.not_read")
FEATURES = [k for k in WEIGHTS if not k.startswith(SKIP)]


def vector(findings: list[Finding]) -> list[float]:
    best = dict.fromkeys(FEATURES, 0.0)
    for f in findings:
        if f.check_id in best:
            best[f.check_id] = max(best[f.check_id], f.severity)
    return list(best.values())


def train(x: list[list[float]], y: list[int], seed: int = 7):
    from catboost import CatBoostClassifier

    model = CatBoostClassifier(iterations=150, depth=3, learning_rate=0.1, random_seed=seed,
                               monotone_constraints=[1] * len(FEATURES), l2_leaf_reg=6,
                               auto_class_weights="Balanced", verbose=False,
                               allow_writing_files=False, thread_count=4)
    return model.fit(x, y)


@lru_cache(maxsize=1)
def load():
    if not MODEL.exists():
        return None
    try:
        from catboost import CatBoostClassifier
    except ImportError:
        log.info("CatBoost not installed: no second opinion")
        return None
    return CatBoostClassifier().load_model(str(MODEL))


def opinion(findings: list[Finding]) -> tuple[float, list[tuple[str, float]]] | None:
    """(probability of forgery, [(check, SHAP push)] for checks that fired)."""
    model = load()
    if model is None:
        return None
    from catboost import Pool

    v = vector(findings)
    p = float(model.predict_proba([v])[0][1])
    shap = model.get_feature_importance(Pool([v]), type="ShapValues")[0][:-1]
    why = [(FEATURES[i], float(s)) for i, s in enumerate(shap) if v[i] > 0]
    return round(p, 3), sorted(why, key=lambda t: -abs(t[1]))
