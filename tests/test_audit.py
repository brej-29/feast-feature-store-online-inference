"""The audit has to be able to say no, not just yes."""

import json

import numpy as np
import pytest
from sklearn.metrics import average_precision_score

from freshness import audit
from freshness.datasets import DatasetSpec, load, validate
from freshness.metrics import Ranking, operating_point
from tests.conftest import make_transactions


def test_pr_auc_matches_sklearn_including_ties():
    rng = np.random.default_rng(0)
    label = (rng.random(4000) < 0.1).astype(int)
    score = np.round(rng.random(4000) + label * 0.4, 1)
    assert Ranking(label, score).pr_auc() == pytest.approx(average_precision_score(label, score))


def test_false_declines_counts_honest_purchases_above_the_threshold():
    label = np.array([1, 0, 1, 0, 0, 0])
    score = np.array([0.9, 0.8, 0.7, 0.6, 0.2, 0.1])
    ranking = Ranking(label, score)
    assert ranking.false_declines(0.5) == 0
    assert ranking.false_declines(1.0) == pytest.approx(1000 / 4)
    # A tie cannot be split: the honest purchase scoring the same is declined too.
    assert Ranking(np.array([1, 0]), np.array([0.5, 0.5])).false_declines(1.0) == 1000


def test_operating_point_follows_one_theft():
    label = np.array([1, 1, 1, 0])
    declined = np.array([False, True, False, False])
    got = operating_point(label, declined, np.array([10.0, 30.0, 60.0, 5.0]), np.zeros(4, int))
    assert got["charges_before_caught"] == 1
    assert got["money_lost_before_caught"] == pytest.approx(0.1)
    assert got["false_declines_per_1000"] == 0


def test_says_yes_when_fraud_comes_in_bursts(transactions):
    result = audit.run(transactions, "bursts", [], bootstraps=40, trees=30)
    assert result["recommendation"] not in ("none", "nightly")
    nightly, live = (
        result["schedules"][k]["false_declines_per_1000"]["0.90"]["value"]
        for k in ("nightly", "streaming")
    )
    assert nightly > live
    assert "Honest purchases declined" in audit.markdown(result)
    json.dumps(result)


def test_says_no_when_history_carries_no_signal():
    scattered = make_transactions(bursts=False, seed=1)
    # Fraud is obvious from the purchase itself, so history has nothing to add.
    scattered.loc[scattered["label"] == 1, "category"] = "wire"
    result = audit.run(scattered, "scattered", [], bootstraps=40, trees=30)
    assert result["recommendation"] == "none"
    assert "does not help" in audit.markdown(result)


def test_split_is_chronological(transactions):
    cut = audit.split_times(transactions["ts"].to_numpy())
    assert cut["train_start"] < cut["validation_start"] < cut["test_start"] < cut["end"]


def test_own_csv(tmp_path, transactions):
    path = tmp_path / "mine.csv"
    transactions.rename(columns={"ts": "when", "label": "bad"}).assign(
        when=lambda d: d["when"].map(lambda s: np.datetime64(int(s), "s"))
    ).to_csv(path, index=False)
    spec = DatasetSpec("mine", ["mine.csv"], "when", "card", "category", "amount", "bad")
    loaded = load(spec, tmp_path)
    assert loaded["ts"].tolist() == transactions["ts"].tolist()
    kept = load(spec, tmp_path, sample_cards=0.5)
    assert kept["card"].nunique() == 20
    whole = transactions[transactions["card"].isin(kept["card"].unique())]
    assert len(kept) == len(whole)  # cards are dropped whole, never thinned


def test_bad_data_is_refused(transactions):
    with pytest.raises(ValueError, match="negative"):
        validate(transactions.assign(amount=-1.0))
    with pytest.raises(ValueError, match="one class"):
        validate(transactions.assign(label=0))
