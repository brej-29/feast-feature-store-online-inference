"""How fresh do your fraud features need to be?

Trains the same model on the same transactions several times. The only thing
that changes is how stale the card-history features were allowed to be. The gap
between those models is what freshness is worth on your data.

    python -m freshness.audit sparkov
    python -m freshness.audit --csv mine.csv --ts time --card card_id \\
        --category mcc --amount amount --label is_fraud
"""

import argparse
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from freshness.datasets import SPECS, DatasetSpec, load
from freshness.features import DAY, HOUR, PROFILE_WINDOW, FeatureBuilder, last_refresh
from freshness.metrics import Ranking, card_weights, interval, operating_point

# name -> (profile refresh period, recent-activity refresh period); None = live.
SCHEDULES: Dict[str, Any] = {
    "none": None,
    "nightly": (DAY, DAY),
    "6h": (6 * HOUR, 6 * HOUR),
    "hourly": (HOUR, HOUR),
    "15min": (HOUR // 4, HOUR // 4),
    "streaming": (None, None),
    "hybrid": (DAY, None),
}
LABELS = {
    "none": "No card history",
    "nightly": "Nightly batch",
    "6h": "Every 6 hours",
    "hourly": "Hourly",
    "15min": "Every 15 minutes",
    "streaming": "Streaming",
    "hybrid": "Nightly profile + live activity",
}
# Slowest first; the verdict picks the first one that is good enough.
CADENCES = ["none", "nightly", "6h", "hourly", "15min", "streaming"]
TARGET_RECALL = 0.90
# Below this many extra false declines per 1,000, nobody would notice.
MATERIAL = 0.10


def split_times(ts: np.ndarray) -> Dict[str, int]:
    """Chronological split: warm-up, 62.5% train, 12.5% validation, 25% test."""
    start, end = int(ts.min()), int(ts.max()) + 1
    span = end - start
    return {
        "train_start": start + min(PROFILE_WINDOW, span // 20),
        "validation_start": start + int(span * 0.625),
        "test_start": start + int(span * 0.75),
        "end": end,
    }


def new_model(seed: int = 0, trees: int = 300) -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(
        max_iter=trees,
        learning_rate=0.08,
        min_samples_leaf=50,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=seed,
    )


def features_for(
    builder: FeatureBuilder, schedule: Any, extras: Optional[pd.DataFrame] = None
) -> pd.DataFrame:
    parts = [builder.request()]
    if extras is not None and len(extras.columns):
        parts.append(extras.reset_index(drop=True))
    if schedule is not None:
        profile_period, activity_period = schedule
        parts.append(builder.profile(last_refresh(builder.ts, profile_period)))
        parts.append(builder.activity(last_refresh(builder.ts, activity_period)))
    return pd.concat(parts, axis=1)


def recommend(schedules: Dict[str, Dict[str, Any]]) -> str:
    """Slowest cadence not measurably worse than streaming."""
    for name in CADENCES[:-1]:
        extra = schedules[name]["extra_false_declines_vs_streaming"]
        worse = extra["ci"][0] > 0 and extra["value"] >= MATERIAL
        if not worse:
            return name
    return "streaming"


def describe(df: pd.DataFrame) -> Dict[str, Any]:
    fraud = df[df["label"] == 1]
    per_card = df.groupby("card").size()
    theft = fraud.groupby("card").agg(
        n=("amount", "size"), money=("amount", "sum"), first=("ts", "min"), last=("ts", "max")
    )
    return {
        "transactions": int(len(df)),
        "cards": int(len(per_card)),
        "cards_seen_more_than_once": float((per_card > 1).mean()),
        "fraud_rate": float(df["label"].mean()),
        "stolen_cards": int(len(theft)),
        "charges_per_stolen_card": float(theft["n"].mean()),
        "money_per_stolen_card": float(theft["money"].mean()),
        "median_hours_first_to_last_charge": float(
            ((theft["last"] - theft["first"]) / HOUR).median()
        ),
    }


def run(
    df: pd.DataFrame,
    name: str,
    extras: List[str],
    bootstraps: int = 300,
    seed: int = 0,
    trees: int = 300,
    rule: Optional[Tuple[str, Callable[[pd.DataFrame], pd.Series]]] = None,
) -> Dict[str, Any]:
    builder = FeatureBuilder(df)
    label, ts = df["label"].to_numpy(), builder.ts
    cut = split_times(ts)
    train = (ts >= cut["train_start"]) & (ts < cut["validation_start"])
    val = (ts >= cut["validation_start"]) & (ts < cut["test_start"])
    test = ts >= cut["test_start"]
    for part, mask in {"train": train, "validation": val, "test": test}.items():
        if label[mask].sum() < 20:
            raise ValueError(f"Only {label[mask].sum()} frauds in {part}; need at least 20.")

    y_test, card_test = label[test], pd.factorize(builder.card[test])[0]
    rankings: Dict[str, Ranking] = {}
    schedules: Dict[str, Dict[str, Any]] = {}
    outage: Dict[str, Any] = {}

    for schedule_name, schedule in SCHEDULES.items():
        began = time.perf_counter()
        X = features_for(builder, schedule, df[extras])
        model = new_model(seed, trees).fit(X[train], label[train])
        val_score = model.predict_proba(X[val])[:, 1]
        score = model.predict_proba(X[test])[:, 1]
        # Threshold comes from validation only; the test period stays unseen.
        threshold = float(np.quantile(val_score[label[val] == 1], 1 - TARGET_RECALL))
        ranking = rankings[schedule_name] = Ranking(y_test, score)
        schedules[schedule_name] = {
            "label": LABELS[schedule_name],
            "pr_auc": {"value": ranking.pr_auc()},
            "false_declines_per_1000": {
                f"{r:.2f}": {"value": ranking.false_declines(r)} for r in (0.80, 0.90, 0.95)
            },
            "threshold": threshold,
            "at_threshold": operating_point(
                y_test, score >= threshold, builder.amount[test], card_test
            ),
        }
        if schedule_name == "hybrid":
            # The stream dies at midnight and nobody notices: same model, same
            # threshold, but recent activity is frozen.
            frozen = features_for(builder, (DAY, DAY), df[extras])
            outage = {
                "healthy": schedules[schedule_name]["at_threshold"],
                "stream_down": operating_point(
                    y_test,
                    model.predict_proba(frozen[test])[:, 1] >= threshold,
                    builder.amount[test],
                    card_test,
                ),
            }
        print(
            f"  {LABELS[schedule_name]:32s} PR-AUC {ranking.pr_auc():.3f}   "
            f"false declines/1,000 at 90% caught: {ranking.false_declines(0.9):6.2f}   "
            f"({time.perf_counter() - began:.0f}s)",
            flush=True,
        )

    rng = np.random.default_rng(seed)
    draws: Dict[str, List[Any]] = {k: [] for k in SCHEDULES}
    for _ in range(bootstraps):
        weight = card_weights(card_test, rng)  # same draw for every schedule: paired
        for k, ranking in rankings.items():
            draws[k].append(
                [ranking.pr_auc(weight)]
                + [ranking.false_declines(r, weight) for r in (0.80, 0.90, 0.95)]
            )
    samples = {k: np.array(v) for k, v in draws.items()}
    for k, result in schedules.items():
        result["pr_auc"]["ci"] = interval(samples[k][:, 0])
        for i, r in enumerate(("0.80", "0.90", "0.95"), start=1):
            result["false_declines_per_1000"][r]["ci"] = interval(samples[k][:, i])
        at_90 = result["false_declines_per_1000"]["0.90"]["value"]
        live_90 = schedules["streaming"]["false_declines_per_1000"]["0.90"]["value"]
        result["extra_false_declines_vs_streaming"] = {
            "value": at_90 - live_90,
            "ci": interval(samples[k][:, 2] - samples["streaming"][:, 2]),
        }
        hourly_90 = schedules["hourly"]["false_declines_per_1000"]["0.90"]["value"]
        result["false_declines_relative_to_hourly"] = {
            "value": at_90 / max(hourly_90, 1e-9),
            "ci": interval(samples[k][:, 2] / np.maximum(samples["hourly"][:, 2], 1e-9)),
        }

    # Cards that only ever appear in fraud have no honest history to compare
    # with, which could make history look more useful than it is.
    has_honest = np.zeros(card_test.max() + 1, dtype=bool)
    honest_cards = np.isin(builder.card[test], np.unique(builder.card[label == 0]))
    has_honest[card_test[honest_cards]] = True
    keep = has_honest[card_test].astype("float64")
    if y_test[keep > 0].sum() >= 20:
        for k, ranking in rankings.items():
            schedules[k]["without_fraud_only_cards"] = {
                "pr_auc": ranking.pr_auc(keep),
                "false_declines_per_1000": ranking.false_declines(TARGET_RECALL, keep),
            }

    simple = None
    if rule:
        fired = rule[1](df).to_numpy()[test]
        simple = {
            "rule": rule[0],
            "pr_auc": Ranking(y_test, fired).pr_auc(),
            "fraud_caught": float(fired[y_test == 1].mean()),
            "false_declines_per_1000": float(1000 * fired[y_test == 0].mean()),
        }

    choice = recommend(schedules)
    return {
        "dataset": name,
        "data": describe(df),
        "split": {k: pd.Timestamp(v, unit="s").isoformat() for k, v in cut.items()},
        "test": {
            "transactions": int(test.sum()),
            "frauds": int(y_test.sum()),
            "stolen_cards": int(len(np.unique(card_test[y_test == 1]))),
        },
        "target_recall": TARGET_RECALL,
        "bootstraps": bootstraps,
        "schedules": schedules,
        "stream_outage": outage,
        "simple_rule": simple,
        "recommendation": choice,
    }


def markdown(result: Dict[str, Any]) -> str:
    data, schedules = result["data"], result["schedules"]
    choice = result["recommendation"]

    def cell(metric: Dict[str, Any], digits: int) -> str:
        low, high = metric["ci"]
        return f"{metric['value']:.{digits}f} ({low:.{digits}f} to {high:.{digits}f})"

    advice = {
        "none": "**Card history does not help on this data.** Do not build a feature store for it.",
        "nightly": "**A nightly batch job is enough.** Fresher features showed no measurable gain.",
        "streaming": "**You need streaming.** Every slower schedule was measurably worse.",
    }.get(
        choice,
        f"**Refresh at least this often: {LABELS[choice].lower()}.** Anything slower was "
        "measurably worse, and refreshing everything faster showed no measurable gain.",
    )
    lines = [
        f"# Freshness audit: {result['dataset']}",
        "",
        advice,
        "",
        f"- {data['transactions']:,} transactions on {data['cards']:,} cards; "
        f"{data['cards_seen_more_than_once']:.1%} of cards appear more than once",
        f"- {data['stolen_cards']:,} stolen cards, {data['charges_per_stolen_card']:.1f} "
        f"fraudulent charges each on average",
        f"- Tested on {result['test']['transactions']:,} later transactions "
        f"({result['test']['frauds']:,} frauds) the models never saw",
        "",
        "| Card history refreshed | Honest purchases declined per 1,000, to catch 90% of fraud "
        "| PR-AUC |",
        "|---|---|---|",
    ]
    for schedule in schedules.values():
        lines.append(
            f"| {schedule['label']} | {cell(schedule['false_declines_per_1000']['0.90'], 2)} "
            f"| {cell(schedule['pr_auc'], 3)} |"
        )
    lines += [
        "",
        f"Brackets are 95% intervals from {result['bootstraps']} bootstrap resamples of whole "
        "cards. Lower is better in the first column.",
    ]
    if result["simple_rule"]:
        rule = result["simple_rule"]
        lines += [
            "",
            f"For comparison, one hand-written rule ({rule['rule']}) scores PR-AUC "
            f"{rule['pr_auc']:.3f}, catching {rule['fraud_caught']:.0%} of fraud with "
            f"{rule['false_declines_per_1000']:.2f} false declines per 1,000.",
        ]
    if "without_fraud_only_cards" in schedules["hourly"]:
        lines += [
            "",
            "## Without cards that only appear in fraud",
            "",
            "| Card history refreshed | Honest purchases declined per 1,000 | PR-AUC |",
            "|---|---|---|",
        ]
        for schedule in schedules.values():
            part = schedule["without_fraud_only_cards"]
            lines.append(
                f"| {schedule['label']} | {part['false_declines_per_1000']:.2f} "
                f"| {part['pr_auc']:.3f} |"
            )
    healthy, down = (result["stream_outage"][k] for k in ("healthy", "stream_down"))
    lines += [
        "",
        "## If the live feed silently stops",
        "",
        f"Same model and threshold, with recent activity frozen at midnight: fraud caught goes "
        f"from {healthy['fraud_caught']:.0%} to {down['fraud_caught']:.0%}, and honest purchases "
        f"declined from {healthy['false_declines_per_1000']:.2f} to "
        f"{down['false_declines_per_1000']:.2f} per 1,000.",
        "",
    ]
    return "\n".join(lines)


def spec_from_args(args: argparse.Namespace) -> DatasetSpec:
    if args.dataset:
        return SPECS[args.dataset]
    missing = [c for c in ("csv", "ts", "card", "category", "amount", "label")
               if not getattr(args, c)]
    if missing:
        raise SystemExit(
            "Name a built-in dataset or describe your CSV. Missing: "
            + ", ".join(f"--{m}" for m in missing)
        )
    path = Path(args.csv)
    return DatasetSpec(
        name=path.stem, files=[path.name], ts=args.ts, card=args.card,
        category=args.category, amount=args.amount, label=args.label, extras=args.extra,
    )


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("dataset", nargs="?", choices=sorted(SPECS))
    p.add_argument("--csv", help="your own transactions file")
    p.add_argument("--ts", help="purchase time column")
    p.add_argument("--card", help="card or customer id column")
    p.add_argument("--category", help="merchant category or transaction type column")
    p.add_argument("--amount", help="amount column")
    p.add_argument("--label", help="1 = fraud, 0 = honest")
    p.add_argument("--extra", nargs="*", default=[], help="other numeric columns known at purchase")
    p.add_argument("--sample-cards", type=float, default=1.0, help="fraction of cards to keep")
    p.add_argument("--bootstraps", type=int, default=300)
    p.add_argument("--seed", type=int, default=0, help="model training and bootstrap seed")
    p.add_argument("--out", type=Path, default=Path("results"))
    args = p.parse_args(argv)

    spec = spec_from_args(args)
    raw = Path(args.csv).parent if args.csv else Path("data/raw") / spec.name
    df = load(spec, raw, sample_cards=args.sample_cards)
    print(f"{spec.name}: {len(df):,} transactions, {df['card'].nunique():,} cards")
    result = run(df, spec.name, spec.extras, args.bootstraps, args.seed, rule=spec.rule)
    result["sample_cards"] = args.sample_cards

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{spec.name}.json").write_text(json.dumps(result, indent=2) + "\n")
    report = args.out / f"{spec.name}.md"
    report.write_text(markdown(result))
    print(f"\n{markdown(result)}\nWritten to {report}")


if __name__ == "__main__":
    main()
