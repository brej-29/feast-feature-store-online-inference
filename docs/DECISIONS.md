# Decisions

Why the project looks the way it does. The register for the original version of
this project (D001 to D012) is in the git history of `context/07_DECISIONS.md`.

## 1. Change the dataset from PaySim to Sparkov

The first version stored card history for PaySim transactions. That could never
have worked: 99.7% of PaySim senders appear exactly once, so there is no history
to store. Its model took all its skill from the transaction itself, and
streaming events did not move any score. A one-line rule (did this transfer
empty the account exactly?) beat the trained model.

Sparkov has 999 cards that keep coming back over two years, so history can
matter. It is still simulated. PaySim stays as a control: a tool that measures
the value of history should report none there, and it does.

IEEE-CIS is real data and would be better. It was not used because it needs a
Kaggle login and acceptance of competition rules, which breaks one-command
reproduction, and it has no card identifier, only fields people combine to
guess one.

## 2. Measure honest customers blocked, at equal fraud caught

PR-AUC ranks models but nobody feels it. A blocked purchase is something a
person experiences. Fixing recall at 90% makes schedules comparable: each one
does the same job, and the cost of doing it is what differs.

That recall is read off the test period's own curve, so it compares schedules
fairly but is not a forecast. The results also report what happens at a
threshold fixed in advance on validation data.

## 3. Store events, not counts

The online store holds each card's recent purchases, and windows are counted at
scoring time. A stored "3 purchases in the last hour" goes on saying 3 all day
if the card is not used again. It also lets one function serve both live and
overnight scoring.

The cost is a larger row: up to eight days of purchases for each card.

## 4. A nightly profile, plus live activity

The audit found no measurable loss from refreshing 30-day averages nightly while
keeping recent activity live. That keeps the streaming part small: one
list of recent purchases per card. The nightly job also rebuilds that list, so
anything the stream dropped is repaired within a day.

## 5. One fallback model per level of staleness

When the feed dies, the live model keeps running and quietly gets worse. The
service checks how far the feed has got and switches to a model trained on
overnight data, or to one that needs no history if the store is unreachable.
The one-hour limit is the slowest schedule the audit found no loss at.

## 6. No fraud labels in the features

"This card had fraud last week" is a strong feature and a common leak: at the
time of purchase nobody knew yet. Labels are used to train and nothing else.

## 7. SQLite by default, Postgres when configured

The demo needs no accounts, containers or data. Postgres is the same code path
with a different config, and the integration tests run against it.

## 8. What was removed

The PaySim pipeline, its Spark port, MLflow tracking, the shadow model, Nginx
and the drift workflow. None of them served the question the project now asks.
They remain in history and on the `phase-3-deploy` branch.
