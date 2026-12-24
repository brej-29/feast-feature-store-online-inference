import numpy as np
import pandas as pd
import pytest

from freshness.features import DAY, HOUR

START = int(pd.Timestamp("2024-01-01", tz="UTC").timestamp())


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("POSTGRES_URL", "API_KEY"):
        monkeypatch.delenv(name, raising=False)


def make_transactions(cards=40, days=60, bursts=True, seed=0):
    """Ordinary spending, plus fraud that only a card's recent history reveals.

    Fraudulent amounts come from the same distribution as honest ones, so a
    single purchase carries no signal. With ``bursts`` a stolen card is used
    many times within a few hours; without, fraud is scattered at random.
    """
    rng = np.random.default_rng(seed)
    rows = []
    for card in range(cards):
        n = rng.poisson(2 * days)
        times = START + np.sort(rng.integers(0, days * DAY, n))
        for t in times:
            rows.append((int(t), f"card-{card}", rng.choice(["food", "fuel", "web"]), 0))
        for _ in range(3):
            begins = START + int(rng.integers(5 * DAY, (days - 1) * DAY))
            for _ in range(12):
                gap = rng.integers(0, 3 * HOUR) if bursts else rng.integers(-5 * DAY, DAY)
                rows.append((begins + int(gap), f"card-{card}", "web", 1))
    df = pd.DataFrame(rows, columns=["ts", "card", "category", "label"])
    if not bursts:
        df["category"] = rng.choice(["food", "fuel", "web"], len(df))
    df["amount"] = rng.lognormal(3, 0.5, len(df)).round(2)
    return df.sort_values("ts", kind="stable").reset_index(drop=True)


@pytest.fixture(scope="session")
def transactions():
    return make_transactions()
