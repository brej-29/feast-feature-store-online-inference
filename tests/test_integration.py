"""Real Postgres and a real Kafka-compatible broker, in throwaway containers."""

import json
import os
import signal
import subprocess
import sys
import time

import joblib
import numpy as np
import pytest

from freshness.features import DAY, FeatureBuilder, last_refresh
from pipelines.refresh import snapshots, write
from services.activity import HEARTBEAT, ActivityWriter
from services.api.app.main import MODEL_PATH
from services.scoring import Scorer
from services.store import open_store

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def postgres_url():
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver=None) as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="module")
def broker():
    from testcontainers.kafka import RedpandaContainer

    with RedpandaContainer("redpandadata/redpanda:v24.2.7") as rp:
        yield rp.get_bootstrap_server()


def read_log(store, card):
    got = store.get_online_features(
        features=["card_activity:event_ts"], entity_rows=[{"card": card}]
    ).to_dict()
    return got["event_ts"][0] or []


def test_postgres_features_equal_training_features(postgres_url, transactions, tmp_path):
    df = transactions
    midnight = int(df["ts"].iloc[len(df) // 2]) // DAY * DAY
    store = open_store(postgres_url, tmp_path)
    write(store, snapshots(df, midnight))
    categories = sorted(df["category"].unique())
    scorer = Scorer(store, {**joblib.load(MODEL_PATH), "categories": categories})
    writer, builder = ActivityWriter(store), FeatureBuilder(df)
    bulk = {
        **builder.request(),
        **builder.profile(last_refresh(builder.ts, DAY)),
        **builder.activity(builder.ts),
    }
    for i in np.flatnonzero((builder.ts >= midnight) & (builder.ts < midnight + DAY)):
        row = df.iloc[i]
        stored = scorer.fetch(row["card"], row["category"])
        live = scorer.features(stored, row["category"], row["amount"], int(row["ts"]), "live")
        for name, value in live.items():
            assert value == pytest.approx(bulk[name][i], rel=1e-9, abs=1e-6, nan_ok=True), name
        writer.apply([{"card": row["card"], "ts": int(row["ts"]), "amount": row["amount"]}])


def test_killing_the_consumer_loses_nothing(postgres_url, broker, tmp_path):
    from kafka import KafkaProducer

    producer = KafkaProducer(
        bootstrap_servers=broker, key_serializer=str.encode,
        value_serializer=lambda v: json.dumps(v).encode(), acks="all",
    )
    now = int(time.time())
    sent = {f"k{c}": [now - 5000 + 7 * n for n in range(100)] for c in range(5)}

    def send(start, stop):
        for n in range(start, stop):
            for card, times in sent.items():
                producer.send("purchases", key=card, value={"card": card, "ts": times[n], "amount": n})
        producer.flush()

    env = {
        **os.environ, "POSTGRES_URL": postgres_url, "KAFKA_BROKERS": broker,
        "STATE_DIR": str(tmp_path), "CONSUMER_BATCH_SIZE": "20", "CONSUMER_METRICS_PORT": "0",
    }
    store = open_store(postgres_url, tmp_path)

    def start():
        return subprocess.Popen([sys.executable, "-m", "services.streaming.consumer"], env=env)

    def wait_for(condition, seconds=60):
        deadline = time.time() + seconds
        while not condition():
            assert time.time() < deadline, {c: len(read_log(store, c)) for c in sent}
            time.sleep(0.1)

    send(0, 60)
    first = start()
    try:
        wait_for(lambda: any(len(read_log(store, c)) >= 5 for c in sent))
    finally:
        first.send_signal(signal.SIGKILL)
        first.wait()
    send(50, 100)  # ten of these are duplicates

    second = start()
    try:
        wait_for(lambda: all(read_log(store, c) == times for c, times in sent.items()))
        # Caught up and idle: the feed reports itself current.
        wait_for(lambda: read_log(store, HEARTBEAT)[-1] >= now)
    finally:
        second.terminate()
        second.wait(timeout=30)
