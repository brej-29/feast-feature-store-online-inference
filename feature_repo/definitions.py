"""What the online store holds, split by how fresh each part needs to be.

The audit (results/sparkov.md) decides the split: 30-day spending profiles do
just as well refreshed nightly, while recent activity has to be live.
"""

from datetime import timedelta
from pathlib import Path

from feast import (
    Entity,
    FeatureService,
    FeatureView,
    Field,
    FileSource,
    PushSource,
    ValueType,
)
from feast.types import Array, Float64, Int64, String

FEATURE_DIR = Path(__file__).resolve().parent.parent / "data" / "features"

# Scoring checks ages itself, so Feast should not drop rows on its own.
NO_EXPIRY = timedelta(0)

card = Entity(name="card", join_keys=["card"], value_type=ValueType.STRING)
category = Entity(name="category", join_keys=["category"], value_type=ValueType.STRING)


def _file(name: str) -> FileSource:
    return FileSource(
        name=f"{name}_file",
        path=str(FEATURE_DIR / f"{name}.parquet"),
        timestamp_field="event_timestamp",
    )


# Refreshed by the nightly job (pipelines/refresh.py). A card that stops buying
# drops out of the job's output, but its old row stays in the store. ``as_of``
# is how scoring tells such a leftover from a current row.
card_profile = FeatureView(
    name="card_profile",
    entities=[card],
    ttl=NO_EXPIRY,
    schema=[
        Field(name="card", dtype=String),
        Field(name="count_30d", dtype=Int64),
        Field(name="mean_30d", dtype=Float64),
        Field(name="std_30d", dtype=Float64),
        Field(name="as_of", dtype=Int64),
    ],
    source=_file("card_profile"),
)

card_category_profile = FeatureView(
    name="card_category_profile",
    entities=[card, category],
    ttl=NO_EXPIRY,
    schema=[
        Field(name="card", dtype=String),
        Field(name="category", dtype=String),
        Field(name="count_30d", dtype=Int64),
        Field(name="mean_30d", dtype=Float64),
        Field(name="as_of", dtype=Int64),
    ],
    source=_file("card_category_profile"),
)

# Pushed by the stream consumer after every purchase. Holds the raw recent
# events, not ready-made counts: "purchases in the last hour" has to be counted
# back from the moment of scoring, which nobody knows in advance.
card_activity_push = PushSource(name="card_activity_push", batch_source=_file("card_activity"))

card_activity = FeatureView(
    name="card_activity",
    entities=[card],
    ttl=NO_EXPIRY,
    schema=[
        Field(name="card", dtype=String),
        Field(name="event_ts", dtype=Array(Int64)),
        Field(name="event_amounts", dtype=Array(Float64)),
    ],
    source=card_activity_push,
)

fraud_scoring = FeatureService(
    name="fraud_scoring",
    features=[card_profile, card_category_profile, card_activity],
)

ALL = [card, category, card_profile, card_category_profile, card_activity, fraud_scoring]
