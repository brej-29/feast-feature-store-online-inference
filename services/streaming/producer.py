"""Send purchases to Kafka: a slice of the dataset, in time order.

    python -m services.streaming.producer --start 2020-07-01 --hours 24
"""

import argparse
import json
import os
from pathlib import Path

import pandas as pd
from kafka import KafkaProducer

from freshness.datasets import SPECS, load


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", default="2020-07-01")
    p.add_argument("--hours", type=float, default=24)
    args = p.parse_args()

    start = int(pd.Timestamp(args.start, tz="UTC").timestamp())
    df = load(SPECS["sparkov"], Path("data/raw/sparkov"))
    part = df[(df["ts"] >= start) & (df["ts"] < start + args.hours * 3600)]
    producer = KafkaProducer(
        bootstrap_servers=os.getenv("KAFKA_BROKERS", "localhost:9092").split(","),
        key_serializer=str.encode,
        value_serializer=lambda v: json.dumps(v).encode(),
        acks="all",
    )
    topic = os.getenv("KAFKA_TOPIC", "purchases")
    for row in part.itertuples():
        event = {"card": row.card, "ts": int(row.ts), "amount": float(row.amount)}
        producer.send(topic, key=row.card, value=event)
    producer.flush()
    print(f"sent {len(part)} purchases to {topic}")


if __name__ == "__main__":
    main()
