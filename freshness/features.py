"""Feature definitions shared by the audit, training and live scoring.

Every history feature is computed from transactions **strictly before** an
"as of" time. How far that time lags behind the purchase is the freshness being
studied: zero lag is streaming, last midnight is a nightly batch job.

Fraud labels are never used as inputs. In production they arrive weeks later.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

HOUR = 3600
DAY = 24 * HOUR

PROFILE_WINDOW = 30 * DAY
ACTIVITY_WINDOWS = {"1h": HOUR, "6h": 6 * HOUR, "24h": DAY, "7d": 7 * DAY}
ACTIVITY_HORIZON = max(ACTIVITY_WINDOWS.values())

REQUEST_FEATURES = ["amount", "category_code", "hour", "weekday"]
PROFILE_FEATURES = [
    "card_count_30d",
    "card_mean_30d",
    "card_std_30d",
    "amount_vs_card",
    "category_count_30d",
    "amount_vs_category",
]
ACTIVITY_FEATURES = [
    *[f"{stat}_{w}" for w in ACTIVITY_WINDOWS for stat in ("count", "spend")],
    "seconds_since_last",
]
HISTORY_FEATURES = PROFILE_FEATURES + ACTIVITY_FEATURES


class History:
    """Past transactions grouped by key, answering windowed sums in O(log n)."""

    def __init__(self, keys: np.ndarray, ts: np.ndarray, amount: np.ndarray):
        order = np.lexsort((ts, keys))
        self._keys, self._ts = keys[order], ts[order]
        # One sortable integer per (key, time), so a single binary search over
        # the whole table finds any card's window.
        self._span = int(ts.max()) + 2 * PROFILE_WINDOW if len(ts) else 1
        self._pos = self._keys.astype("int64") * self._span + self._ts
        self._sum = np.r_[0.0, np.cumsum(amount[order])]
        self._sq = np.r_[0.0, np.cumsum(amount[order] ** 2)]

    def _index(self, keys: np.ndarray, times: np.ndarray) -> np.ndarray:
        clipped = np.maximum(times, 0)
        return np.searchsorted(self._pos, keys.astype("int64") * self._span + clipped, "left")

    def window(
        self, keys: np.ndarray, as_of: np.ndarray, seconds: int
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(count, sum, sum of squares) over [as_of - seconds, as_of)."""
        hi, lo = self._index(keys, as_of), self._index(keys, as_of - seconds)
        return hi - lo, self._sum[hi] - self._sum[lo], self._sq[hi] - self._sq[lo]

    def last_before(self, keys: np.ndarray, as_of: np.ndarray) -> np.ndarray:
        """Time of the latest transaction before ``as_of``, NaN if none."""
        hi, start = self._index(keys, as_of), self._index(keys, np.zeros_like(as_of))
        return np.where(hi > start, self._ts[np.maximum(hi - 1, 0)], np.nan)


def _mean(total: np.ndarray, count: np.ndarray) -> np.ndarray:
    return np.where(count > 0, total / np.maximum(count, 1), np.nan)


def _std(total: np.ndarray, squares: np.ndarray, count: np.ndarray) -> np.ndarray:
    n = np.maximum(count, 1)
    variance = np.maximum(squares / n - (total / n) ** 2, 0.0)
    return np.where(count > 1, np.sqrt(variance), np.nan)


def request_features(amount: Any, category_code: Any, ts: Any) -> Dict[str, Any]:
    """What the purchase itself tells us."""
    ts = np.asarray(ts, dtype="int64")
    return {
        "amount": np.asarray(amount, dtype="float64"),
        "category_code": np.asarray(category_code, dtype="float64"),
        "hour": (ts // HOUR % 24).astype("float64"),
        "weekday": ((ts // DAY + 3) % 7).astype("float64"),  # Monday = 0
    }


def compare_to_profile(
    amount: Any, count: Any, mean: Any, std: Any, category_count: Any, category_mean: Any
) -> Dict[str, Any]:
    """Turn stored 30-day aggregates into "is this normal for this card?"."""
    amount, mean, std = (np.asarray(v, dtype="float64") for v in (amount, mean, std))
    category_mean = np.asarray(category_mean, dtype="float64")
    return {
        "card_count_30d": np.asarray(count, dtype="float64"),
        "card_mean_30d": mean,
        "card_std_30d": std,
        "amount_vs_card": (amount - mean) / (std + 1.0),
        "category_count_30d": np.asarray(category_count, dtype="float64"),
        "amount_vs_category": amount / (category_mean + 1.0),
    }


def activity_from_events(
    event_ts: Sequence[int],
    event_amounts: Sequence[float],
    now: int,
    as_of: Optional[int] = None,
) -> Dict[str, float]:
    """Live scoring's version of the activity features, from the stored event log.

    Windows are counted back from the moment of scoring. Storing a ready-made
    "purchases in the last hour" would keep reporting a burst long after the
    hour had passed. ``as_of`` ignores anything newer, for scoring from last
    midnight's view when the live feed is down.
    """
    as_of = now if as_of is None else as_of
    ts = np.asarray(event_ts, dtype="int64")
    amounts = np.asarray(event_amounts, dtype="float64")
    past = ts < as_of
    ts, amounts = ts[past], amounts[past]
    out: Dict[str, float] = {}
    for name, seconds in ACTIVITY_WINDOWS.items():
        inside = ts >= as_of - seconds
        out[f"count_{name}"] = float(inside.sum())
        out[f"spend_{name}"] = float(amounts[inside].sum())
    out["seconds_since_last"] = float(now - ts.max()) if len(ts) else float("nan")
    return out


class FeatureBuilder:
    """Bulk feature computation for training and the audit."""

    def __init__(self, df: pd.DataFrame, categories: Optional[List[str]] = None):
        self.categories = categories or sorted(df["category"].unique())
        self.ts = df["ts"].to_numpy()
        self.amount = df["amount"].to_numpy()
        self.card = pd.factorize(df["card"])[0].astype("int64")
        self.category = pd.Categorical(df["category"], self.categories).codes.astype("int64")
        self.card_category = self.card * (len(self.categories) + 1) + self.category
        self._by_card = History(self.card, self.ts, self.amount)
        self._by_category = History(self.card_category, self.ts, self.amount)

    def request(self) -> pd.DataFrame:
        return pd.DataFrame(request_features(self.amount, self.category, self.ts))

    def profile(self, as_of: np.ndarray) -> pd.DataFrame:
        """30-day spending profile as known at ``as_of``."""
        n, total, squares = self._by_card.window(self.card, as_of, PROFILE_WINDOW)
        cn, ctotal, _ = self._by_category.window(self.card_category, as_of, PROFILE_WINDOW)
        return pd.DataFrame(
            compare_to_profile(
                self.amount, n, _mean(total, n), _std(total, squares, n), cn, _mean(ctotal, cn)
            )
        )

    def activity(self, as_of: np.ndarray) -> pd.DataFrame:
        """Recent-burst features as known at ``as_of``."""
        out: Dict[str, np.ndarray] = {}
        for name, seconds in ACTIVITY_WINDOWS.items():
            n, total, _ = self._by_card.window(self.card, as_of, seconds)
            out[f"count_{name}"] = n.astype("float64")
            out[f"spend_{name}"] = total
        # Staleness hides recent purchases, but the clock at the till is right.
        out["seconds_since_last"] = self.ts - self._by_card.last_before(self.card, as_of)
        return pd.DataFrame(out)


def last_refresh(ts: np.ndarray, period: Optional[int]) -> np.ndarray:
    """When features were last updated, for a job that runs every ``period`` s.

    ``None`` means streaming: always up to date. The job is assumed to finish
    instantly, which flatters batch pipelines.
    """
    return ts if period is None else ts // period * period
