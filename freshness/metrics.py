"""Fraud metrics in units people care about, with card-level uncertainty."""

from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


class Ranking:
    """Scores sorted once, so weighted metrics are cheap to recompute.

    Tied scores are handled as one block: a threshold cannot split them.
    """

    def __init__(self, label: np.ndarray, score: np.ndarray):
        self._order = np.argsort(-score, kind="stable")
        ranked = score[self._order]
        self._fraud = label[self._order] == 1
        self._block_end = np.flatnonzero(np.r_[ranked[1:] != ranked[:-1], True])

    def _curve(self, weight: Optional[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
        w = np.ones(len(self._order)) if weight is None else weight[self._order]
        caught = np.cumsum(w * self._fraud)[self._block_end]
        declined = np.cumsum(w * ~self._fraud)[self._block_end]
        return caught, declined

    def pr_auc(self, weight: Optional[np.ndarray] = None) -> float:
        caught, declined = self._curve(weight)
        precision = caught / np.maximum(caught + declined, 1e-12)
        return float(np.sum(np.diff(np.r_[0.0, caught]) * precision) / caught[-1])

    def false_declines(self, recall: float, weight: Optional[np.ndarray] = None) -> float:
        """Honest purchases declined per 1,000, when catching ``recall`` of fraud."""
        caught, declined = self._curve(weight)
        at = np.searchsorted(caught, recall * caught[-1] - 1e-9)
        return float(1000.0 * declined[at] / declined[-1])


def card_weights(card: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """One bootstrap draw that resamples whole cards.

    A card's transactions are correlated, so resampling rows would give
    confidence intervals that are far too narrow.
    """
    return rng.poisson(1.0, int(card.max()) + 1)[card].astype("float64")


def interval(samples: np.ndarray) -> Tuple[float, float]:
    low, high = np.percentile(samples, [2.5, 97.5])
    return float(low), float(high)


def operating_point(
    label: np.ndarray, declined: np.ndarray, amount: np.ndarray, card: np.ndarray
) -> Dict[str, float]:
    """What happens at one fixed threshold.

    ``ts`` order within a card is assumed. "Before caught" counts fraudulent
    charges that got through before the first decline, i.e. assuming the card
    is frozen at that point.
    """
    fraud = label == 1
    theft = pd.DataFrame(
        {"card": card[fraud], "declined": declined[fraud], "amount": amount[fraud]}
    )
    missed = ~theft.groupby("card")["declined"].cummax()
    return {
        "fraud_caught": float(declined[fraud].mean()),
        "false_declines_per_1000": float(1000.0 * declined[~fraud].mean()),
        "precision": float(label[declined].mean()) if declined.any() else 0.0,
        "charges_before_caught": float(missed.groupby(theft["card"]).sum().mean()),
        "money_lost_before_caught": float(
            theft["amount"][missed].sum() / max(theft["amount"].sum(), 1e-9)
        ),
        "thefts_never_caught": float((~theft.groupby("card")["declined"].any()).mean()),
    }
