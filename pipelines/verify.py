"""Check that live scoring gives the same answer as the audit.

Replays real test-period purchases, in order, through the online store: nightly
job at each midnight, then score and push each purchase. Every feature and
score is compared with the bulk computation the results were produced from.

    python -m pipelines.verify --days 3
"""

import argparse
import json
import os
import platform
import tempfile
import time
from pathlib import Path
from typing import Dict, List

import joblib
import numpy as np

from freshness.audit import SCHEDULES, features_for, split_times
from freshness.datasets import SPECS, load
from freshness.features import DAY, FeatureBuilder
from pipelines.refresh import snapshots, write
from pipelines.train import MODELS
from services.activity import ActivityWriter
from services.scoring import Scorer
from services.store import open_store


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=3)
    p.add_argument("--max-per-day", type=int, default=1500)
    args = p.parse_args()

    df = load(SPECS["sparkov"], Path("data/raw/sparkov"))
    bundle = joblib.load("models/fraud.joblib")
    builder = FeatureBuilder(df, bundle["categories"])
    first = split_times(builder.ts)["test_start"] // DAY * DAY + DAY
    rows = [
        np.flatnonzero((builder.ts >= first + d * DAY) & (builder.ts < first + (d + 1) * DAY))[
            : args.max_per_day
        ]
        for d in range(args.days)
    ]
    chosen = np.concatenate(rows)
    bulk, expected = {}, {}
    for mode, schedule in MODELS.items():
        X = features_for(builder, SCHEDULES[schedule]).iloc[chosen]
        bulk[mode] = X
        expected[mode] = bundle["models"][mode]["model"].predict_proba(X)[:, 1]

    timing: Dict[str, List[float]] = {"features": [], "model": [], "total": []}
    worst_feature = worst_score = 0.0
    frauds = position = 0
    with tempfile.TemporaryDirectory() as state:
        store = open_store(state_dir=Path(state))
        writer, scorer = ActivityWriter(store), Scorer(store, bundle)
        for day, picks in enumerate(rows):
            write(store, snapshots(df, first + day * DAY))
            for i in picks:
                row = df.iloc[i]
                card, category, ts = row["card"], row["category"], int(row["ts"])
                writer.heartbeat(ts)
                began = time.perf_counter()
                live = scorer.score(card, category, row["amount"], ts)
                timing["total"].append((time.perf_counter() - began) * 1000)
                assert live["mode"] == "live", live["freshness"]
                for stage, ms in live["timing_ms"].items():
                    timing[stage].append(ms)
                stored = scorer.fetch(card, category)
                night = scorer.score(
                    card, category, row["amount"], ts, stored=stored, mode="nightly", explain=False
                )
                for mode, got in (("live", live), ("nightly", night)):
                    want = bulk[mode].iloc[position]
                    for name, value in got["features"].items():
                        a = np.nan if value is None else value
                        b = float(want[name])
                        if np.isnan(a) or np.isnan(b):
                            assert np.isnan(a) and np.isnan(b), (mode, name, a, b)
                        else:
                            gap = abs(a - b) / max(1.0, abs(b))
                            worst_feature = max(worst_feature, gap)
                            assert gap < 1e-6, (mode, name, a, b)
                    drift = abs(got["fraud_probability"] - expected[mode][position])
                    worst_score = max(worst_score, float(drift))
                writer.apply([{"card": card, "ts": ts, "amount": row["amount"]}])
                frauds += int(row["label"])
                position += 1

    backend = "postgres" if os.getenv("POSTGRES_URL") else "sqlite"
    result = {
        "store": backend,
        "purchases": int(len(chosen)),
        "frauds": frauds,
        "largest_relative_feature_difference": worst_feature,
        "largest_score_difference": worst_score,
        "latency_ms": {
            stage: {q: round(float(np.percentile(v, int(q[1:]))), 2) for q in ("p50", "p95", "p99")}
            for stage, v in timing.items()
        },
        "machine": f"{os.cpu_count()} CPUs, {platform.system()}, store on the same machine",
    }
    out = Path("results/verification")
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{backend}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
