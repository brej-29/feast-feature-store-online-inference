"""Store, nightly job, mode switching and HTTP, on a throwaway SQLite store."""

import os
import subprocess
import sys

import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from feast import FeatureStore

from freshness.features import DAY, HOUR, FeatureBuilder, last_refresh
from pipelines.refresh import snapshots, write
from services import scoring
from services.activity import HEARTBEAT, ActivityWriter, merge, trim
from services.api.app import main as api
from services.scoring import Scorer, Stored
from services.store import open_store, postgres_config

MIDNIGHT = 20_000 * DAY
BUNDLE = joblib.load(api.MODEL_PATH)


@pytest.fixture()
def store(tmp_path):
    return open_store("", tmp_path)


def read(store, card):
    got = store.get_online_features(
        features=["card_activity:event_ts", "card_activity:event_amounts"],
        entity_rows=[{"card": card}],
    ).to_dict()
    return got["event_ts"][0], got["event_amounts"][0]


# --- activity log ---------------------------------------------------------


def test_redelivered_and_late_events(store):
    writer = ActivityWriter(store)
    writer.apply([{"card": "a", "ts": 200, "amount": 2.0}, {"card": "a", "ts": 100, "amount": 1.0}])
    writer.apply([{"card": "a", "ts": 200, "amount": 2.0}])  # Kafka redelivery
    assert read(store, "a") == ([100, 200], [1.0, 2.0])


def test_a_restarted_writer_continues_from_the_store(store):
    ActivityWriter(store).apply([{"card": "a", "ts": 100, "amount": 1.0}])
    ActivityWriter(store).apply([{"card": "a", "ts": 200, "amount": 2.0}])
    assert read(store, "a")[0] == [100, 200]


def test_trim_keeps_one_event_older_than_the_window():
    ts = [0, DAY, 30 * DAY, 31 * DAY]
    assert trim(ts, [1, 2, 3, 4])[0] == [DAY, 30 * DAY, 31 * DAY]
    assert merge(([], []), []) == ([], [])


# --- nightly job ----------------------------------------------------------


@pytest.mark.parametrize("mode", ["live", "nightly"])
def test_stored_features_equal_training_features(store, transactions, mode):
    """The whole path: nightly job, live pushes, store read, live computation."""
    df = transactions
    midnight = int(df["ts"].iloc[len(df) // 2]) // DAY * DAY
    write(store, snapshots(df, midnight))
    writer = ActivityWriter(store)
    scorer = Scorer(store, {**BUNDLE, "categories": sorted(df["category"].unique())})
    builder = FeatureBuilder(df)
    activity_as_of = last_refresh(builder.ts, DAY if mode == "nightly" else None)
    bulk = {
        **builder.request(),
        **builder.profile(last_refresh(builder.ts, DAY)),
        **builder.activity(activity_as_of),
    }
    today = np.flatnonzero((builder.ts >= midnight) & (builder.ts < midnight + DAY))
    assert len(today) > 50
    for i in today:
        row = df.iloc[i]
        card, category, ts = row["card"], row["category"], int(row["ts"])
        stored = scorer.fetch(card, category)
        live = scorer.features(stored, category, row["amount"], ts, mode)
        for name, value in live.items():
            assert value == pytest.approx(bulk[name][i], rel=1e-9, abs=1e-6, nan_ok=True), name
        writer.apply([{"card": card, "ts": ts, "amount": row["amount"]}])


def test_a_category_the_card_stopped_using_is_forgotten(store):
    """Yesterday's row is still in the store; it must not pass for today's."""
    df = pd.DataFrame(
        {
            "ts": [MIDNIGHT - 30 * DAY + HOUR, MIDNIGHT - HOUR],
            "card": "a", "category": ["misc_net", "home"], "amount": [500.0, 20.0],
        }
    )
    scorer = Scorer(store, BUNDLE)
    write(store, snapshots(df, MIDNIGHT))
    assert scorer.fetch("a", "misc_net").row["card_category_profile__count_30d"] == 1
    write(store, snapshots(df, MIDNIGHT + DAY))
    assert scorer.fetch("a", "misc_net").row["card_category_profile__count_30d"] is None


def test_nightly_job_repairs_dropped_events_and_keeps_new_ones(store):
    events = [(MIDNIGHT - 2 * HOUR, 10.0), (MIDNIGHT - HOUR, 20.0), (MIDNIGHT + 60, 30.0)]
    df = pd.DataFrame(events, columns=["ts", "amount"]).assign(card="a", category="home")
    writer = ActivityWriter(store)
    writer.apply([{"card": "a", "ts": t, "amount": x} for t, x in (events[0], events[2])])
    writer.heartbeat(MIDNIGHT + 60)
    write(store, snapshots(df, MIDNIGHT))  # finishes after the 00:01 purchase
    assert read(store, "a")[0] == [t for t, _ in events]
    writer.apply([{"card": "a", "ts": MIDNIGHT + 90, "amount": 1.0}])
    assert len(read(store, "a")[0]) == 4  # the repair survives the next live write
    assert read(store, HEARTBEAT)[0][-1] == MIDNIGHT + 60  # the feed did not go backwards


# --- choosing a model -----------------------------------------------------


@pytest.mark.parametrize(
    "stored, expected",
    [
        (Stored(feed_ts=MIDNIGHT + 10 * HOUR, profile_ts=MIDNIGHT), "live"),
        (Stored(feed_ts=MIDNIGHT + 8 * HOUR, profile_ts=MIDNIGHT), "nightly"),
        (Stored(feed_ts=None, profile_ts=MIDNIGHT), "nightly"),
        (Stored(feed_ts=MIDNIGHT + 10 * HOUR, profile_ts=MIDNIGHT - 3 * DAY), "basic"),
        (Stored(error="OperationalError"), "basic"),
        (Stored(), "basic"),
    ],
)
def test_model_follows_data_freshness(stored, expected):
    assert Scorer.choose_mode(stored, MIDNIGHT + 10 * HOUR + 60) == expected


def test_scoring_survives_a_dead_store():
    class Dead(FeatureStore):
        def __init__(self):
            pass

        def get_online_features(self, *_, **__):
            raise ConnectionError("gone")

    result = Scorer(Dead(), BUNDLE).score("a", "misc_net", 900.0, MIDNIGHT)
    assert result["mode"] == "basic"
    assert result["freshness"]["store_error"] == "ConnectionError"
    assert 0 <= result["fraud_probability"] <= 1


def test_burst_raises_the_score_of_the_same_purchase(store):
    now = MIDNIGHT + 22 * HOUR
    writer = ActivityWriter(store)
    usual = [{"card": "a", "ts": now - d * DAY, "amount": 40.0} for d in range(1, 7)]
    writer.apply(usual)
    scorer = Scorer(store, BUNDLE)

    def score():
        stored = scorer.fetch("a", "shopping_net")
        return scorer.score("a", "shopping_net", 300.0, now, stored=stored, mode="live")

    before = score()["fraud_probability"]
    writer.apply([{"card": "a", "ts": now - m * 60, "amount": 850.0} for m in (5, 20, 50)])
    assert score()["fraud_probability"] > before


# --- HTTP -----------------------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "open_store", lambda: open_store("", tmp_path))
    with TestClient(api.app) as c:
        yield c


def test_score_endpoint(client):
    body = {"card": "new", "category": "grocery_pos", "amount": 25, "timestamp": "2020-07-01T12:00:00"}
    got = client.post("/api/score", json=body).json()
    assert got["decision"] == "approve" and got["mode"] == "basic"
    assert client.post("/api/score", json={**body, "amount": -1}).status_code == 422
    assert client.post("/api/score", json={**body, "category": "never seen"}).status_code == 200
    assert b"decisions_total" in client.get("/metrics").content


def test_api_key(client, monkeypatch):
    body = {"card": "a", "category": "misc_net", "amount": 5}
    monkeypatch.setenv("API_KEY", "right")
    assert client.post("/api/score", json=body).status_code == 401
    assert client.post("/api/score", json=body, headers={"X-API-Key": "no"}).status_code == 401
    assert client.post("/api/score", json=body, headers={"X-API-Key": "right"}).status_code == 200


def test_replays(client):
    cards = client.get("/api/demo/cards").json()
    assert {c["kind"] for c in cards} == {"theft", "honest"}
    for card in cards:
        steps = client.post(f"/api/demo/replay/{card['id']}").json()["steps"]
        assert len(steps) == card["purchases"]
    assert client.post("/api/demo/replay/nope").status_code == 404


def test_repeating_a_replay_gives_the_same_answer(client, monkeypatch):
    monkeypatch.setattr(api.random, "randrange", lambda _: 0)
    first = client.post("/api/demo/replay/theft-late").json()
    assert client.post("/api/demo/replay/theft-late").json() == first


def test_the_service_scores_on_one_thread():
    """Checked in a fresh process: the setting only works before scikit-learn loads."""
    env = {k: v for k, v in os.environ.items() if k != "OMP_NUM_THREADS"}
    code = (
        "import services.api.app.main, sklearn.ensemble, threadpoolctl as t;"
        "print(max(p['num_threads'] for p in t.threadpool_info() if p['user_api'] == 'openmp'))"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "1", out.stderr


def test_results_are_served(client):
    assert "sparkov" in client.get("/api/results").json()


# --- configuration --------------------------------------------------------


def test_postgres_url():
    got = postgres_config("postgresql://u:p%40ss@ep-x-pooler.eu.neon.tech/db?sslmode=require")
    assert (got["host"], got["password"], got["sslmode"]) == ("ep-x.eu.neon.tech", "p@ss", "require")
    assert postgres_config("postgres://u:p@localhost:5433/db")["sslmode"] == "disable"
    with pytest.raises(ValueError):
        postgres_config("mysql://u:p@h/db")


def test_lag_limit_is_the_one_the_audit_supports():
    assert scoring.MAX_FEED_LAG == HOUR
