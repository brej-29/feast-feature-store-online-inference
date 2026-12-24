"""The two promises every result rests on: no peeking, and live equals bulk."""

import numpy as np
import pandas as pd
import pytest

from freshness.features import (
    ACTIVITY_FEATURES,
    DAY,
    HOUR,
    PROFILE_WINDOW,
    FeatureBuilder,
    activity_from_events,
    last_refresh,
    request_features,
)


def test_bulk_windows_match_brute_force(transactions):
    df = transactions.head(1500)
    builder = FeatureBuilder(df)
    got = builder.activity(builder.ts)
    for i in range(0, len(df), 37):
        row = df.iloc[i]
        past = df[(df["card"] == row["card"]) & (df["ts"] < row["ts"])]
        day = past[past["ts"] >= row["ts"] - DAY]
        assert got["count_24h"][i] == len(day)
        assert got["spend_24h"][i] == pytest.approx(day["amount"].sum(), abs=1e-6)


def test_profile_matches_brute_force(transactions):
    builder = FeatureBuilder(transactions)
    got = builder.profile(builder.ts)
    for i in range(len(transactions) - 1, 0, -701):
        row = transactions.iloc[i]
        past = transactions[
            (transactions["card"] == row["card"])
            & (transactions["ts"] < row["ts"])
            & (transactions["ts"] >= row["ts"] - PROFILE_WINDOW)
        ]["amount"]
        assert got["card_count_30d"][i] == len(past)
        assert got["card_mean_30d"][i] == pytest.approx(past.mean())
        assert got["card_std_30d"][i] == pytest.approx(past.std(ddof=0), abs=1e-6)


@pytest.mark.parametrize("period", [None, HOUR, DAY])
def test_features_ignore_the_present_and_future(transactions, period):
    """Corrupting everything from a moment on must not change features before it."""
    moment = int(transactions["ts"].iloc[len(transactions) // 2])
    changed = transactions.copy()
    changed.loc[changed["ts"] >= moment, "amount"] *= 1000
    keep = (transactions["ts"] <= moment).to_numpy()

    def activity(df):
        builder = FeatureBuilder(df)
        return builder.activity(last_refresh(builder.ts, period))[keep]

    # approx: running totals differ in the last bits once later amounts change
    pd.testing.assert_frame_equal(activity(transactions), activity(changed), atol=1e-6)


def test_staleness_hides_purchases_since_the_last_refresh():
    midnight = 20_000 * DAY
    df = pd.DataFrame(
        {
            "ts": [midnight - HOUR, midnight + HOUR, midnight + 2 * HOUR],
            "card": "a", "category": "web", "amount": [10.0, 20.0, 30.0], "label": 0,
        }
    )
    builder = FeatureBuilder(df)
    live = builder.activity(last_refresh(builder.ts, None))
    nightly = builder.activity(last_refresh(builder.ts, DAY))
    assert live["count_24h"].tolist() == [0, 1, 2]
    assert nightly["count_24h"].tolist() == [0, 1, 1]
    assert nightly["seconds_since_last"].iloc[2] == 3 * HOUR


@pytest.mark.parametrize("nightly", [False, True])
def test_live_scoring_matches_bulk(transactions, nightly):
    builder = FeatureBuilder(transactions)
    bulk = builder.activity(last_refresh(builder.ts, DAY if nightly else None))
    for i in range(3, len(transactions), 211):
        row = transactions.iloc[i]
        log = transactions[transactions["card"] == row["card"]]
        now = int(row["ts"])
        live = activity_from_events(
            log["ts"], log["amount"], now, as_of=now // DAY * DAY if nightly else None
        )
        for name in ACTIVITY_FEATURES:
            assert live[name] == pytest.approx(bulk[name][i], abs=1e-6, nan_ok=True), name


def test_a_burst_fades_even_if_no_new_purchase_arrives():
    events, amounts = [1000, 1010, 1020], [5.0, 5.0, 5.0]
    assert activity_from_events(events, amounts, now=1030)["count_1h"] == 3
    assert activity_from_events(events, amounts, now=1030 + 2 * HOUR)["count_1h"] == 0


def test_clock_features():
    ts = int(pd.Timestamp("2024-01-06 22:30", tz="UTC").timestamp())  # a Saturday
    got = request_features(1.0, 0, ts)
    assert (got["hour"], got["weekday"]) == (22, 5)


def test_new_card_has_no_history():
    got = activity_from_events([], [], now=1000)
    assert got["count_7d"] == 0 and np.isnan(got["seconds_since_last"])
