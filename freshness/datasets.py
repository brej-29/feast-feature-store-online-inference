"""Load a transactions CSV into the one canonical shape everything else uses.

Canonical columns: ``ts`` (int, unix seconds), ``card``, ``category``,
``amount``, ``label`` (0/1), plus any numeric ``extra`` columns that are known
at the moment of purchase.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class DatasetSpec:
    """Which CSV columns mean what."""

    name: str
    files: List[str]
    ts: str
    card: str
    category: str
    amount: str
    label: str
    extras: List[str] = field(default_factory=list)
    # Set when the time column is a step counter: seconds per step.
    ts_step_seconds: Optional[int] = None
    kaggle: Optional[str] = None
    # A hand-written rule to beat: (description, function returning 0/1 per row).
    rule: Optional[Tuple[str, Callable[[pd.DataFrame], pd.Series]]] = None


def _empties_the_account(df: pd.DataFrame) -> pd.Series:
    moves_money = df["category"].isin(["TRANSFER", "CASH_OUT"])
    return (moves_money & (df["amount"] > 0) & (df["amount"] == df["oldbalanceOrg"])).astype(int)


SPECS: Dict[str, DatasetSpec] = {
    "sparkov": DatasetSpec(
        name="sparkov",
        files=["fraudTrain.csv", "fraudTest.csv"],
        ts="trans_date_trans_time",
        card="cc_num",
        category="category",
        amount="amt",
        label="is_fraud",
        kaggle="kartik2112/fraud-detection",
    ),
    "paysim": DatasetSpec(
        name="paysim",
        files=["PS_20174392719_1491204439457_log.csv"],
        ts="step",
        card="nameOrig",
        category="type",
        amount="amount",
        label="isFraud",
        extras=["oldbalanceOrg", "oldbalanceDest"],
        ts_step_seconds=3600,
        kaggle="rupakroy/online-payments-fraud-detection-dataset",
        rule=("transfer or cash-out of exactly the whole balance", _empties_the_account),
    ),
}


def load(
    spec: DatasetSpec, raw_dir: Path, sample_cards: float = 1.0, seed: int = 0
) -> pd.DataFrame:
    """Read, validate and sort the dataset by time.

    ``sample_cards`` keeps a random fraction of *cards*, never of rows: dropping
    rows would punch holes in card histories and corrupt every history feature.
    """
    columns = [spec.ts, spec.card, spec.category, spec.amount, spec.label, *spec.extras]
    frames = []
    for name in spec.files:
        path = Path(raw_dir) / name
        if not path.exists():
            raise FileNotFoundError(
                f"{path} not found. Run: python -m pipelines.download {spec.name}"
            )
        frames.append(pd.read_csv(path, usecols=columns, dtype={spec.card: str}))
    raw = pd.concat(frames, ignore_index=True)

    if spec.ts_step_seconds:
        ts = pd.to_numeric(raw[spec.ts]).astype("int64") * spec.ts_step_seconds
    else:
        parsed = pd.to_datetime(raw[spec.ts], utc=True, format="mixed")
        ts = (parsed - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)

    out = pd.DataFrame(
        {
            "ts": ts.astype("int64"),
            "card": raw[spec.card].astype(str),
            "category": raw[spec.category].astype(str).str.strip(),
            "amount": pd.to_numeric(raw[spec.amount]).astype("float64"),
            "label": pd.to_numeric(raw[spec.label]).astype("int64"),
        }
    )
    for extra in spec.extras:
        out[extra] = pd.to_numeric(raw[extra]).astype("float64")

    validate(out)
    if sample_cards < 1.0:
        cards = out["card"].unique()
        rng = np.random.default_rng(seed)
        out = out[out["card"].isin(rng.choice(cards, int(len(cards) * sample_cards), False))]
    return out.sort_values("ts", kind="stable").reset_index(drop=True)


def validate(df: pd.DataFrame) -> None:
    """Fail loudly on data that would silently corrupt the features."""
    problems = []
    if df.empty:
        problems.append("no rows")
    if df.isna().any().any():
        problems.append(f"missing values in {df.columns[df.isna().any()].tolist()}")
    if (df["amount"] < 0).any():
        problems.append(f"{int((df['amount'] < 0).sum())} negative amounts")
    if not df["label"].isin([0, 1]).all():
        problems.append("label must be 0 or 1")
    elif df["label"].nunique() < 2:
        problems.append("label has only one class")
    if problems:
        raise ValueError("Unusable transactions: " + "; ".join(problems))
