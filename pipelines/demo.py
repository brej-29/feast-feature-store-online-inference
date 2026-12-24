"""Pick real cards from the test period for the website's replay.

The models never trained on this period. Selection rules, applied in order:

- theft: cards whose theft falls in the test period, live and nightly models
  both available. We take the clearest live win, one typical case (median
  fraudulent charges), and one where nightly does just as well.
- honest: a never-stolen stretch where nightly wrongly declines a purchase that
  live approves, and one where both models are fine.

These are illustrations, not evidence. The evidence is results/sparkov.md.
"""

import json
from pathlib import Path
from typing import Any, Dict, List

import joblib
import numpy as np
import pandas as pd

from freshness.audit import SCHEDULES, features_for, split_times
from freshness.datasets import SPECS, load
from freshness.features import DAY, FeatureBuilder
from pipelines.refresh import snapshots
from pipelines.train import MODELS
from services.activity import HEARTBEAT, KEEP


def case(df: pd.DataFrame, card: str, start: int, end: int, **about: Any) -> Dict[str, Any]:
    mine = df[(df["card"] == card) & (df["ts"] < end)]
    prior = mine[(mine["ts"] < start) & (mine["ts"] >= start - KEEP - DAY)]
    shown = mine[mine["ts"] >= start]
    profiles: Dict[str, Any] = {}
    for midnight in sorted(set((shown["ts"] // DAY * DAY).tolist())):
        tables = snapshots(mine, midnight)
        profile = tables["card_profile"]
        row = profile[profile["card"] != HEARTBEAT]
        profiles[str(midnight)] = {
            "card": (
                row[["count_30d", "mean_30d", "std_30d"]].astype(object)
                .where(row.notna(), None).iloc[0].to_dict() if len(row) else None
            ),
            "categories": {
                r.category: {"count_30d": int(r.count_30d), "mean_30d": float(r.mean_30d)}
                for r in tables["card_category_profile"].itertuples()
            },
        }
    return {
        **about,
        "prior_ts": prior["ts"].tolist(),
        "prior_amounts": prior["amount"].tolist(),
        "purchases": [
            {"ts": int(r.ts), "category": r.category, "amount": float(r.amount),
             "stolen": bool(r.label)}
            for r in shown.itertuples()
        ],
        "profiles": profiles,
    }


def choose(df: pd.DataFrame, bundle: Dict[str, Any]) -> List[Dict[str, Any]]:
    builder = FeatureBuilder(df, bundle["categories"])
    test = builder.ts >= split_times(builder.ts)["test_start"]
    out = df.loc[test, ["ts", "card", "amount", "label"]].copy()
    for name in ("live", "nightly"):
        spec = bundle["models"][name]
        X = features_for(builder, SCHEDULES[MODELS[name]])[test]
        out[name] = spec["model"].predict_proba(X)[:, 1] >= spec["decline"]

    lived = df[df["label"] == 0].groupby("card").size()
    thefts = []
    for card, g in out[out["label"] == 1].groupby("card"):
        if lived.get(card, 0) < 100:  # skip cards with no honest life to compare to
            continue
        slip = {m: int((~g[m].cummax()).sum()) for m in ("live", "nightly")}
        thefts.append({"card": card, "n": len(g), "start": g["ts"].min(), "end": g["ts"].max(),
                       "gain": slip["nightly"] - slip["live"], "slip": slip})
    t = pd.DataFrame(thefts)
    t = t[t["slip"].map(lambda s: s["live"]) < t["n"]]
    typical_n = t["n"].median()
    win = t.sort_values(["gain", "n"], ascending=False).iloc[0]
    rest = t[t["card"] != win["card"]]
    typical = rest.iloc[(rest["n"] - typical_n).abs().argsort().iloc[len(rest) // 8]]
    same = rest[(rest["gain"] == 0) & (rest["card"] != typical["card"])].sort_values("n").iloc[-1]

    cases = []
    for cid, title, summary, row in (
        ("theft-late", "Stolen card, overnight data reacts late",
         "The test case where live data helped most.", win),
        ("theft-typical", "Stolen card, a typical one",
         "Close to the median number of fraudulent charges.", typical),
        ("theft-same", "Stolen card, no difference",
         "The first charges are so unusual that both models react.", same),
    ):
        cases.append(case(df, row["card"], int(row["start"]) - DAY, int(row["end"]) + 1,
                          id=cid, title=title, summary=summary, kind="theft"))

    honest = out[~out["card"].isin(out.loc[out["label"] == 1, "card"])].copy()
    honest["day"] = honest["ts"] // DAY
    days = honest.groupby(["card", "day"]).agg(
        n=("ts", "size"), nightly=("nightly", "sum"), live=("live", "sum"), start=("ts", "min"))
    wrong = days[(days["nightly"] > 0) & (days["live"] == 0) & days["n"].between(4, 14)]
    fine = days[(days["nightly"] == 0) & (days["live"] == 0) & (days["n"] == 10)]
    for cid, title, summary, pool in (
        ("honest-blocked", "Honest customer, blocked on overnight data",
         "A normal day where stale data declines a real purchase.",
         wrong.sort_values("n", ascending=False)),
        ("honest-fine", "Honest customer, a busy day", "Ten purchases. Nobody is stopped.", fine),
    ):
        card, day = pool.index[0]
        cases.append(case(df, card, int(day * DAY), int((day + 1) * DAY),
                          id=cid, title=title, summary=summary, kind="honest"))
    cases.sort(key=lambda c: c["id"] != "honest-blocked")  # the main finding goes first
    return cases


def main() -> None:
    df = load(SPECS["sparkov"], Path("data/raw/sparkov"))
    cases = choose(df, joblib.load("models/fraud.joblib"))
    path = Path("demo/cards.json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(cases, default=lambda o: o.item() if isinstance(o, np.generic) else o))
    for c in cases:
        print(c["id"], len(c["purchases"]), "purchases")
    print(f"saved {path} ({path.stat().st_size / 1e3:.0f} kB)")


if __name__ == "__main__":
    main()
