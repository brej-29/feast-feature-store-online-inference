# How fresh does fraud data need to be?

A stolen card is used about ten times in two days. A bank that updates what it knows about each card once a night is judging today's purchases on yesterday's data. Streaming fixes that, but it is more work to build and run.

This project measures what the delay costs, on 1.85 million simulated card purchases, and includes a working scorer built on the answer.

![Honest purchases declined per 1,000 at each refresh schedule](docs/img/freshness.png)

**Overnight data blocks 6 to 7 times as many honest purchases as hourly data** (95% interval 4.8 to 9.9 times) while catching the same 90% of fraud. Refreshing everything faster than hourly made no measurable difference.

## Try it

```bash
make demo
```

Then open http://localhost:8000. It needs Python 3.11 or newer, and no data, accounts or Docker. You can replay a stolen card through the real feature store and see each purchase scored from overnight data and from live data.

![A stolen card replayed on overnight and live data](docs/img/replay.png)

## Run it on your own data

```bash
python -m freshness.audit --csv mine.csv --ts time --card card_id \
    --category mcc --amount amount --label is_fraud
```

It trains the same model once per refresh schedule, and writes a report that recommends streaming, a slower schedule, or no card history at all. Your file stays on your machine.

It can say no. On PaySim, another public fraud dataset, almost no account appears twice, and the audit reports that [history adds nothing](results/paysim.md).

## Results

Tested on the last six months, which no model saw. Full report: [results/sparkov.md](results/sparkov.md).

| Card history refreshed | Honest purchases declined per 1,000 | PR-AUC |
|---|---|---|
| No card history | 7.88 (6.28 to 9.27) | 0.788 |
| Nightly | 3.62 (2.21 to 5.65) | 0.876 |
| Every 6 hours | 0.80 (0.58 to 1.30) | 0.934 |
| Hourly | 0.53 (0.31 to 0.77) | 0.952 |
| Every 15 minutes | 0.49 (0.28 to 0.78) | 0.951 |
| Streaming | 0.47 (0.27 to 0.75) | 0.953 |
| Nightly 30-day profile, live recent activity | 0.35 (0.22 to 0.59) | 0.956 |

Brackets are 95% intervals from resampling whole cards.

- **Fresher data did not stop thieves sooner.** With thresholds fixed in advance, 0.2 stolen charges get through before the first decline on overnight data, and 0.5 on hourly. Overnight models keep up by blocking more honest people.
- **Only recent activity needs to be fresh.** Keeping the 30-day profile nightly cost nothing measurable.
- **A dead feed is worse than a slow one.** If live data silently stops and nothing reacts, fraud caught falls from 86% to 73%. The scorer watches for this and switches to a model trained on overnight data.
- **The findings hold when the models are retrained** with another random seed: overnight data blocked 6.9 times as many honest purchases as hourly the first time and 6.2 the second ([second run](results/seed-1/sparkov.md)). The lead of the last row over hourly did not hold up, so read those two as equal.

## How it works

```mermaid
flowchart LR
    P[Purchases] --> K[Kafka] --> C[Consumer] -->|recent purchases per card| S[(Online store<br>Feast on SQLite or Postgres)]
    H[Purchase history] --> N[Nightly job] -->|30-day profile, repairs gaps| S
    S --> A[Scoring API]
    A -->|feed current| L[Live model]
    A -->|feed over 1 hour behind| O[Overnight model]
    A -->|store unreachable| B[No-history model]
```

The API answers approve, review or decline, with the reasons and how old its data was.

| Checked | Result |
|---|---|
| Live scoring gives the same answer as the study | 4,500 real test purchases replayed on each of SQLite and Postgres; largest score difference 0.000008 |
| Nothing is lost if the consumer is killed | Killed mid-stream and restarted with duplicate messages; every purchase stored once |
| Time to score one purchase | 5.5 ms median, 9.0 ms at the 99th percentile, with Postgres on the same 4-core machine |

The replay earned its keep. It found that a card's old category averages were still being served after the nightly job had dropped them, which the unit tests had missed.

Why things are built this way: [docs/DECISIONS.md](docs/DECISIONS.md).

## What this does not show

- **The purchases are simulated** ([Sparkov](https://www.kaggle.com/datasets/kartik2112/fraud-detection), public domain). Its thieves follow regular patterns, so the gaps on real data will differ. That is the reason to run the audit on your own.
- "90% of fraud" is read off the test period, to compare schedules fairly. With thresholds fixed in advance the models caught 85% to 88%.
- Fraud labels are treated as known at training time. Banks wait weeks for them.
- Batch jobs are assumed to finish instantly, which flatters them.
- There are 999 cards and 202 thefts in the test period. This has not been tested at a bank's scale, and nobody uses it in production.

## Next

Run the audit on real transactions, add the delay before fraud labels arrive, and price a blocked customer against a missed fraud so the threshold follows from costs.

## Commands

| | |
|---|---|
| `make audit` | Download the data (no Kaggle account needed) and reproduce the results, about 10 minutes |
| `make train` | Retrain the served models |
| `make verify` | Compare live scoring with the study |
| `make test`, `make test-integration`, `make lint` | Tests; the integration ones need Docker |
| `make stack` | The full pipeline in Docker: Kafka, Postgres, consumer, API, Prometheus |
