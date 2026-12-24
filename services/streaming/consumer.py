"""Keep the online store up to date from a Kafka topic of purchases.

Message: ``{"card": "...", "ts": 1593561600, "amount": 12.5}``, keyed by card so
each card's purchases reach the same consumer in order.

Delivery is at-least-once. Offsets are committed only after the store accepted
the batch, and replayed messages are de-duplicated on write.
"""

import json
import logging
import os
import time
from typing import Any, Dict, List

from kafka import KafkaConsumer
from prometheus_client import Counter, Gauge, start_http_server

from services.activity import ActivityWriter
from services.store import open_store

logger = logging.getLogger("fraud.consumer")

EVENTS = Counter("feed_events_total", "Purchases written to the online store.")
REJECTED = Counter("feed_rejected_total", "Messages skipped because they were malformed.")
FAILURES = Counter("feed_write_failures_total", "Failed writes to the online store.")
FEED_TIME = Gauge("feed_heartbeat_unixtime", "How far the feed has got.")

BATCH = int(os.getenv("CONSUMER_BATCH_SIZE", "200"))
POLL_MS = int(os.getenv("CONSUMER_POLL_MS", "500"))
RETRIES = 5


def parse(raw: bytes) -> Dict[str, Any]:
    event = json.loads(raw)
    card, ts, amount = str(event["card"]), int(event["ts"]), float(event["amount"])
    if not card or ts <= 0 or not 0 <= amount < float("inf"):
        raise ValueError("card, ts and amount must be present and not negative")
    return {"card": card, "ts": ts, "amount": amount}


def handle(writer: ActivityWriter, messages: List[bytes], now: int) -> int:
    """Write one poll's worth of messages. Raises if the store stays unavailable."""
    events = []
    for raw in messages:
        try:
            events.append(parse(raw))
        except (ValueError, KeyError, TypeError):
            REJECTED.inc()
            logger.warning("skipped malformed message: %.200r", raw)
    # An empty poll means we are caught up, so the feed is current as of now.
    reached = max(e["ts"] for e in events) if events else now
    for attempt in range(RETRIES):
        try:
            writer.apply(events)
            writer.heartbeat(reached)
            break
        except Exception:  # noqa: BLE001
            FAILURES.inc()
            logger.exception("store write failed (attempt %d of %d)", attempt + 1, RETRIES)
            if attempt == RETRIES - 1:
                # Crash without committing: the restart re-reads this batch.
                raise
            time.sleep(2**attempt)
    EVENTS.inc(len(events))
    FEED_TIME.set(reached)
    return len(events)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    start_http_server(int(os.getenv("CONSUMER_METRICS_PORT", "9100")))
    topic = os.getenv("KAFKA_TOPIC", "purchases")
    consumer = KafkaConsumer(
        topic,
        bootstrap_servers=os.getenv("KAFKA_BROKERS", "localhost:9092").split(","),
        group_id=os.getenv("KAFKA_GROUP_ID", "fraud-features"),
        auto_offset_reset="earliest",
        enable_auto_commit=False,
        max_poll_records=BATCH,
    )
    writer = ActivityWriter(open_store())
    logger.info("consuming %s", topic)
    last_beat = 0.0
    try:
        while True:
            polled = consumer.poll(timeout_ms=POLL_MS)
            messages = [m.value for batch in polled.values() for m in batch]
            if messages:
                handle(writer, messages, int(time.time()))
                consumer.commit()
            elif consumer.assignment() and time.monotonic() - last_beat > 10:
                handle(writer, [], int(time.time()))
                last_beat = time.monotonic()
    except KeyboardInterrupt:
        logger.info("stopping")
    finally:
        consumer.close()


if __name__ == "__main__":
    main()
