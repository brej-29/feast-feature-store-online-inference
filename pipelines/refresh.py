"""Nightly job: rebuild card profiles and reconcile the live activity log.

Reconciling matters because streams drop events. Whatever the consumer missed
during the day is repaired here, so an outage cannot last past midnight.

    python -m pipelines.refresh --as-of 2020-07-01
"""

import argparse
from typing import Dict

import numpy as np
import pandas as pd
from feast import FeatureStore

from feature_repo.definitions import FEATURE_DIR
from freshness.features import DAY, PROFILE_WINDOW
from services.activity import HEARTBEAT, ActivityWriter, trim


def snapshots(df: pd.DataFrame, as_of: int) -> Dict[str, pd.DataFrame]:
    """The three stored tables as they stood at ``as_of``. ``df`` is time-sorted."""
    stamp = pd.Timestamp(as_of, unit="s", tz="UTC")
    past = df[df["ts"] < as_of]
    month = past[past["ts"] >= as_of - PROFILE_WINDOW]

    profile = month.groupby("card")["amount"].agg(
        count_30d="size", mean_30d="mean", std_30d=lambda a: a.std(ddof=0) if len(a) > 1 else np.nan
    ).reset_index()
    profile["as_of"] = as_of
    beat = {"card": HEARTBEAT, "count_30d": 0, "mean_30d": 0.0, "std_30d": 0.0, "as_of": as_of}
    profile = pd.concat([profile, pd.DataFrame([beat])], ignore_index=True)

    by_category = (
        month.groupby(["card", "category"])["amount"]
        .agg(count_30d="size", mean_30d="mean")
        .reset_index()
    )
    by_category["as_of"] = as_of

    rows = []
    for card, events in past.groupby("card", sort=False):
        ts, amounts = trim(events["ts"].to_numpy(), events["amount"].to_numpy())
        rows.append({"card": card, "event_ts": ts, "event_amounts": amounts})
    rows.append({"card": HEARTBEAT, "event_ts": [as_of], "event_amounts": [0.0]})
    activity = pd.DataFrame(rows)

    # card_profile goes last: its heartbeat row announces that the job finished.
    tables = {
        "card_category_profile": by_category,
        "card_activity": activity,
        "card_profile": profile,
    }
    for table in tables.values():
        table["event_timestamp"] = stamp
    return tables


def write(store: FeatureStore, tables: Dict[str, pd.DataFrame]) -> None:
    """Store the tables. Activity is merged, so purchases made since midnight stay."""
    for view, table in tables.items():
        if view == "card_activity":
            ActivityWriter(store).absorb(
                {
                    r.card: list(zip(r.event_ts, r.event_amounts, strict=False))
                    for r in table.itertuples()
                }
            )
        elif len(table):
            store.write_to_online_store(view, table)


def main() -> None:
    from pathlib import Path

    from freshness.datasets import SPECS, load
    from services.store import open_store

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", default="sparkov", choices=sorted(SPECS))
    p.add_argument("--as-of", required=True, help="midnight to rebuild for, e.g. 2020-07-01")
    args = p.parse_args()

    as_of = int(pd.Timestamp(args.as_of, tz="UTC").timestamp()) // DAY * DAY
    df = load(SPECS[args.dataset], Path("data/raw") / args.dataset)
    tables = snapshots(df, as_of)
    FEATURE_DIR.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_parquet(FEATURE_DIR / f"{name}.parquet", index=False)
    write(open_store(), tables)
    print({name: len(table) for name, table in tables.items()})


if __name__ == "__main__":
    main()
