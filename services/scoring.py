"""Score a purchase, choosing the model that matches how fresh the data is."""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from feast import FeatureStore

from freshness.features import (
    DAY,
    HOUR,
    activity_from_events,
    compare_to_profile,
    request_features,
)
from services.activity import HEARTBEAT

logger = logging.getLogger("fraud.scoring")

# The audit found no measurable loss up to an hour behind, and a clear one at six.
MAX_FEED_LAG = HOUR
MAX_PROFILE_AGE = 2 * DAY

VIEWS = {
    "card_profile": ["count_30d", "mean_30d", "std_30d", "as_of"],
    "card_category_profile": ["count_30d", "mean_30d", "as_of"],
    "card_activity": ["event_ts", "event_amounts"],
}
FEATURE_REFS = [f"{view}:{name}" for view, names in VIEWS.items() for name in names]


@dataclass
class Stored:
    """What the online store returned for one card."""

    row: Dict[str, Any] = field(default_factory=dict)
    feed_ts: Optional[int] = None
    profile_ts: Optional[int] = None
    error: Optional[str] = None


def _number(value: Any) -> float:
    return float("nan") if value is None else float(value)


class Scorer:
    def __init__(self, store: Optional[FeatureStore], bundle: Dict[str, Any]):
        self._store = store
        self.bundle = bundle
        self._codes = {name: i for i, name in enumerate(bundle["categories"])}

    def fetch(self, card: str, category: str, heartbeat: str = HEARTBEAT) -> Stored:
        """One round trip for the card and the feed's heartbeat."""
        if self._store is None:
            return Stored(error="feature store not connected")
        try:
            got = self._store.get_online_features(
                features=FEATURE_REFS,
                entity_rows=[
                    {"card": card, "category": category},
                    {"card": heartbeat, "category": category},
                ],
                full_feature_names=True,
            ).to_dict()
        except Exception as exc:  # noqa: BLE001 - a dead store must not stop scoring
            logger.exception("feature_fetch_failed")
            return Stored(error=type(exc).__name__)
        feed = got["card_activity__event_ts"][1]
        profile_ts = got["card_profile__as_of"][1]
        row = {name: values[0] for name, values in got.items()}
        for view in ("card_profile", "card_category_profile"):
            as_of = row[f"{view}__as_of"]
            if as_of is None or profile_ts is None or as_of < profile_ts:
                # Left over from an earlier night: nothing in the last 30 days.
                row.update({f"{view}__{name}": None for name in VIEWS[view]})
        return Stored(
            row=row, feed_ts=int(feed[-1]) if feed else None, profile_ts=profile_ts
        )

    @staticmethod
    def choose_mode(stored: Stored, ts: int) -> str:
        if stored.error or stored.profile_ts is None or ts - stored.profile_ts > MAX_PROFILE_AGE:
            return "basic"
        if stored.feed_ts is None or ts - stored.feed_ts > MAX_FEED_LAG:
            return "nightly"
        return "live"

    def features(
        self, stored: Stored, category: str, amount: float, ts: int, mode: str
    ) -> Dict[str, float]:
        out = dict(request_features(amount, self._codes.get(category, np.nan), ts))
        if mode != "basic":
            row = stored.row
            out.update(
                compare_to_profile(
                    amount,
                    row.get("card_profile__count_30d") or 0,
                    _number(row.get("card_profile__mean_30d")),
                    _number(row.get("card_profile__std_30d")),
                    row.get("card_category_profile__count_30d") or 0,
                    _number(row.get("card_category_profile__mean_30d")),
                )
            )
            out.update(
                activity_from_events(
                    row.get("card_activity__event_ts") or [],
                    row.get("card_activity__event_amounts") or [],
                    now=ts,
                    as_of=ts // DAY * DAY if mode == "nightly" else ts,
                )
            )
        return {k: float(v) for k, v in out.items()}

    def score(
        self,
        card: str,
        category: str,
        amount: float,
        ts: int,
        heartbeat: str = HEARTBEAT,
        stored: Optional[Stored] = None,
        mode: Optional[str] = None,
        explain: bool = True,
    ) -> Dict[str, Any]:
        began = time.perf_counter()
        stored = stored or self.fetch(card, category, heartbeat)
        fetched = time.perf_counter()
        mode = mode or self.choose_mode(stored, ts)
        spec = self.bundle["models"][mode]
        values = self.features(stored, category, amount, ts, mode)

        # Row 0 is the purchase. Each further row resets one group of features
        # to a typical honest purchase; the drop is what that group contributed.
        rows, groups = [values], []
        if explain:
            for name, members in _GROUPS.items():
                present = [m for m in members if m in values]
                if present:
                    rows.append({**values, **{m: spec["typical"][m] for m in present}})
                    groups.append(name)
        frame = pd.DataFrame(rows, columns=spec["features"])
        probabilities = spec["model"].predict_proba(frame)[:, 1]
        p = float(probabilities[0])
        decision = (
            "decline" if p >= spec["decline"] else "review" if p >= spec["review"] else "approve"
        )
        done = time.perf_counter()
        impacts = {g: p - float(q) for g, q in zip(groups, probabilities[1:], strict=False)}
        return {
            "decision": decision,
            "fraud_probability": p,
            "decline_above": spec["decline"],
            "review_above": spec["review"],
            "reasons": _reasons(impacts, values, category, ts) if decision != "approve" else [],
            "mode": mode,
            "features": {k: None if np.isnan(v) else v for k, v in values.items()},
            "freshness": {
                "feed_lag_seconds": max(ts - stored.feed_ts, 0) if stored.feed_ts else None,
                "profile_age_hours": (
                    round((ts - stored.profile_ts) / HOUR, 1) if stored.profile_ts else None
                ),
                "store_error": stored.error,
            },
            "timing_ms": {
                "features": (fetched - began) * 1000,
                "model": (done - fetched) * 1000,
            },
        }


_GROUPS = {
    "amount": ["amount", "amount_vs_card", "amount_vs_category"],
    "burst": [f"{s}_{w}" for w in ("1h", "6h", "24h") for s in ("count", "spend")]
    + ["seconds_since_last"],
    "category": ["category_code", "category_count_30d"],
    "time": ["hour", "weekday"],
}


def category_name(category: str) -> str:
    """``grocery_pos`` -> ``grocery, in store``."""
    name = category.replace("misc", "miscellaneous")
    return name.replace("_pos", ", in store").replace("_net", ", online").replace("_", " and ")


def _reasons(
    impacts: Dict[str, float], values: Dict[str, float], category: str, ts: int
) -> List[Dict[str, Any]]:
    mean = values.get("card_mean_30d", float("nan"))
    amount = values["amount"]
    if np.isnan(mean):
        amount_text = f"${amount:,.0f}, with no spending history to compare to"
    else:
        amount_text = f"${amount:,.0f}, when this card averages ${mean:,.0f}"
    text = {
        "amount": amount_text,
        "burst": (
            f"{values.get('count_24h', 0):.0f} other purchases totalling "
            f"${values.get('spend_24h', 0):,.0f} in the 24 hours before"
        ),
        "category": f"Type of purchase: {category_name(category)}",
        "time": f"Made at {ts // HOUR % 24:02d}:{ts // 60 % 60:02d}",
    }
    ranked = sorted(impacts.items(), key=lambda kv: -kv[1])
    return [
        {"group": g, "text": text[g], "impact": round(v, 4)} for g, v in ranked if v >= 0.01
    ]
