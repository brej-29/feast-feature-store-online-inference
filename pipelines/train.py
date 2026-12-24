"""Train the three models the service switches between.

- ``live``: nightly profile plus live activity. Used when everything is healthy.
- ``nightly``: the same features as of last midnight. Used when the feed is down.
- ``basic``: the purchase alone. Used when the store cannot be reached.

Each fallback is trained on the data it will actually see. Feeding stale values
to a model that expects fresh ones is measurably worse (see "stream outage" in
results/sparkov.md).
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np

from freshness.audit import SCHEDULES, features_for, new_model, split_times
from freshness.datasets import SPECS, load
from freshness.features import FeatureBuilder
from freshness.metrics import Ranking, operating_point

MODELS = {"live": "hybrid", "nightly": "nightly", "basic": "none"}
# Share of validation fraud each action should catch.
DECLINE_RECALL, REVIEW_RECALL = 0.90, 0.95


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("models/fraud.joblib"))
    args = p.parse_args()

    df = load(SPECS["sparkov"], Path("data/raw/sparkov"))
    builder, label = FeatureBuilder(df), df["label"].to_numpy()
    cut = split_times(builder.ts)
    train = (builder.ts >= cut["train_start"]) & (builder.ts < cut["validation_start"])
    val = (builder.ts >= cut["validation_start"]) & (builder.ts < cut["test_start"])
    test = builder.ts >= cut["test_start"]

    models = {}
    for name, schedule in MODELS.items():
        X = features_for(builder, SCHEDULES[schedule])
        model = new_model().fit(X[train], label[train])
        fraud_scores = model.predict_proba(X[val & (label == 1)])[:, 1]
        score = model.predict_proba(X[test])[:, 1]
        decline = float(np.quantile(fraud_scores, 1 - DECLINE_RECALL))
        ranking = Ranking(label[test], score)
        models[name] = {
            "model": model,
            "features": list(X.columns),
            "decline": decline,
            "review": float(np.quantile(fraud_scores, 1 - REVIEW_RECALL)),
            # A typical honest purchase, for explaining scores against.
            "typical": X[train & (label == 0)].median().to_dict(),
            "test": {
                "pr_auc": ranking.pr_auc(),
                "false_declines_per_1000_at_90": ranking.false_declines(0.90),
                "at_threshold": operating_point(
                    label[test], score >= decline, builder.amount[test], builder.card[test]
                ),
            },
        }
        print(name, {k: round(v, 4) for k, v in models[name]["test"]["at_threshold"].items()})

    trained = datetime.now(timezone.utc)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "version": f"sparkov-{trained:%Y%m%d}",
            "trained_at": trained.isoformat(timespec="seconds"),
            "categories": builder.categories,
            "models": models,
        },
        args.out,
        compress=3,
    )
    print(f"saved {args.out} ({args.out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
