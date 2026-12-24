"""Maintain each card's recent-event log in the online store."""

from typing import Any, Dict, Iterable, List, Sequence, Tuple

import numpy as np
import pandas as pd
from feast import FeatureStore

from freshness.features import ACTIVITY_HORIZON, DAY

# A row that is not a card. It records how far the feed has got, so scoring can
# tell "this card has been quiet" from "the feed is down".
HEARTBEAT = "__heartbeat__"
KEEP = ACTIVITY_HORIZON + DAY  # one spare day, so "as of midnight" still works
CHUNK = 100

Log = Tuple[List[int], List[float]]


def trim(ts: Sequence[int], amounts: Sequence[float]) -> Log:
    """Keep recent events plus one older one, to know when the card was last used."""
    times = np.asarray(ts, dtype="int64")
    if not len(times):
        return [], []
    start = max(int(np.searchsorted(times, times[-1] - KEEP, "left")) - 1, 0)
    return times[start:].tolist(), np.asarray(amounts, dtype="float64")[start:].tolist()


def merge(log: Log, events: Iterable[Tuple[int, float]]) -> Log:
    """Add events in time order, ignoring ones already present.

    Kafka can deliver a message twice, and counting it twice would look like a
    burst. The same card, second and amount is treated as the same purchase.
    """
    combined = sorted(set(zip(*log, strict=False)) | {(int(t), float(a)) for t, a in events})
    return trim([t for t, _ in combined], [a for _, a in combined])


class ActivityWriter:
    """Applies purchases to the store. Use one writer per card (Kafka key = card).

    Every write reads the stored log first. Caching logs here would be faster,
    but the next write would then undo repairs made by the nightly job.
    """

    def __init__(self, store: FeatureStore):
        self._store = store

    def _load(self, cards: List[str]) -> Dict[str, Log]:
        found = self._store.get_online_features(
            features=["card_activity:event_ts", "card_activity:event_amounts"],
            entity_rows=[{"card": c} for c in cards],
        ).to_dict()
        return {
            card: (list(ts or []), list(amounts or []))
            for card, ts, amounts in zip(cards, found["event_ts"], found["event_amounts"], strict=False)
        }

    def apply(self, events: List[Dict[str, Any]]) -> None:
        """Record purchases: dicts with ``card``, ``ts`` and ``amount``."""
        by_card: Dict[str, List[Tuple[int, float]]] = {}
        for e in events:
            by_card.setdefault(str(e["card"]), []).append((int(e["ts"]), float(e["amount"])))
        self.absorb(by_card)

    def absorb(self, by_card: Dict[str, List[Tuple[int, float]]]) -> None:
        """Merge events into the stored logs, a few cards at a time.

        Small chunks keep the gap between reading and writing short, because
        the consumer may be updating the same cards while the nightly job runs.
        """
        cards = list(by_card)
        for start in range(0, len(cards), CHUNK):
            logs = self._load(cards[start : start + CHUNK])
            self._push({card: merge(log, by_card[card]) for card, log in logs.items()})

    def heartbeat(self, ts: int, key: str = HEARTBEAT) -> None:
        self._push({key: ([int(ts)], [0.0])})

    def replace(self, card: str, log: Log) -> None:
        """Overwrite a card's log (used to reset demo cards)."""
        self._push({card: log})

    def _push(self, logs: Dict[str, Log]) -> None:
        frame = pd.DataFrame(
            {
                "card": list(logs),
                "event_ts": [ts for ts, _ in logs.values()],
                "event_amounts": [amounts for _, amounts in logs.values()],
                "event_timestamp": [
                    pd.Timestamp(ts[-1] if ts else 0, unit="s", tz="UTC") for ts, _ in logs.values()
                ],
            }
        )
        self._store.push("card_activity_push", frame)
