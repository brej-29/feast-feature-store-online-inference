import pytest

from services.activity import HEARTBEAT, ActivityWriter
from services.streaming import consumer


class Writer(ActivityWriter):
    def __init__(self, failures=0):
        self.failures, self.events, self.beats = failures, [], []

    def apply(self, events):
        if self.failures:
            self.failures -= 1
            raise ConnectionError
        self.events += events

    def heartbeat(self, ts, key=HEARTBEAT):
        self.beats.append(ts)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(consumer.time, "sleep", lambda _: None)


GOOD = b'{"card": "a", "ts": 100, "amount": 5}'


def test_small_batches_are_written_immediately():
    writer = Writer()
    assert consumer.handle(writer, [GOOD], now=999) == 1
    assert writer.beats == [100]  # the feed has reached the event, not the wall clock


def test_malformed_messages_do_not_block_the_rest():
    writer = Writer()
    bad = [b"not json", b"{}", b'{"card": "a", "ts": 1, "amount": -5}', b'{"card":"a","ts":1,"amount":NaN}']
    assert consumer.handle(writer, [*bad, GOOD], now=999) == 1


def test_brief_store_outage_is_retried():
    writer = Writer(failures=2)
    consumer.handle(writer, [GOOD], now=999)
    assert len(writer.events) == 1


def test_long_outage_raises_so_offsets_are_not_committed():
    with pytest.raises(ConnectionError):
        consumer.handle(Writer(failures=99), [GOOD], now=999)


def test_idle_feed_reports_it_is_caught_up():
    writer = Writer()
    consumer.handle(writer, [], now=999)
    assert writer.beats == [999]
