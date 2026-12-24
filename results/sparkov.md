# Freshness audit: sparkov

**Refresh at least this often: hourly.** Anything slower was measurably worse, and refreshing everything faster showed no measurable gain.

- 1,852,394 transactions on 999 cards; 100.0% of cards appear more than once
- 976 stolen cards, 9.9 fraudulent charges each on average
- Tested on 523,388 later transactions (2,008 frauds) the models never saw

| Card history refreshed | Honest purchases declined per 1,000, to catch 90% of fraud | PR-AUC |
|---|---|---|
| No card history | 7.88 (6.28 to 9.27) | 0.788 (0.757 to 0.816) |
| Nightly batch | 3.62 (2.21 to 5.65) | 0.876 (0.851 to 0.898) |
| Every 6 hours | 0.80 (0.58 to 1.30) | 0.934 (0.917 to 0.947) |
| Hourly | 0.53 (0.31 to 0.77) | 0.952 (0.939 to 0.963) |
| Every 15 minutes | 0.49 (0.28 to 0.78) | 0.951 (0.937 to 0.963) |
| Streaming | 0.47 (0.27 to 0.75) | 0.953 (0.939 to 0.963) |
| Nightly profile + live activity | 0.35 (0.22 to 0.59) | 0.956 (0.941 to 0.966) |

Brackets are 95% intervals from 300 bootstrap resamples of whole cards. Lower is better in the first column.

## Without cards that only appear in fraud

| Card history refreshed | Honest purchases declined per 1,000 | PR-AUC |
|---|---|---|
| No card history | 8.00 | 0.776 |
| Nightly batch | 4.12 | 0.860 |
| Every 6 hours | 0.92 | 0.925 |
| Hourly | 0.58 | 0.946 |
| Every 15 minutes | 0.59 | 0.945 |
| Streaming | 0.51 | 0.947 |
| Nightly profile + live activity | 0.44 | 0.950 |

## If the live feed silently stops

Same model and threshold, with recent activity frozen at midnight: fraud caught goes from 86% to 73%, and honest purchases declined from 0.18 to 0.61 per 1,000.
