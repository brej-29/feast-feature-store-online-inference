# Freshness audit: sparkov

**Refresh at least this often: hourly.** Anything slower was measurably worse, and refreshing everything faster showed no measurable gain.

- 1,852,394 transactions on 999 cards; 100.0% of cards appear more than once
- 976 stolen cards, 9.9 fraudulent charges each on average
- Tested on 523,388 later transactions (2,008 frauds) the models never saw

| Card history refreshed | Honest purchases declined per 1,000, to catch 90% of fraud | PR-AUC |
|---|---|---|
| No card history | 8.47 (6.98 to 9.85) | 0.787 (0.763 to 0.809) |
| Nightly batch | 3.34 (2.52 to 4.67) | 0.878 (0.856 to 0.897) |
| Every 6 hours | 0.84 (0.61 to 1.19) | 0.936 (0.921 to 0.948) |
| Hourly | 0.54 (0.32 to 0.78) | 0.953 (0.941 to 0.964) |
| Every 15 minutes | 0.46 (0.28 to 0.67) | 0.953 (0.942 to 0.964) |
| Streaming | 0.42 (0.27 to 0.64) | 0.955 (0.942 to 0.965) |
| Nightly profile + live activity | 0.41 (0.24 to 0.57) | 0.954 (0.942 to 0.964) |

Brackets are 95% intervals from 300 bootstrap resamples of whole cards. Lower is better in the first column.

## Without cards that only appear in fraud

| Card history refreshed | Honest purchases declined per 1,000 | PR-AUC |
|---|---|---|
| No card history | 8.72 | 0.775 |
| Nightly batch | 3.75 | 0.863 |
| Every 6 hours | 0.99 | 0.928 |
| Hourly | 0.58 | 0.947 |
| Every 15 minutes | 0.54 | 0.947 |
| Streaming | 0.50 | 0.949 |
| Nightly profile + live activity | 0.48 | 0.948 |

## If the live feed silently stops

Same model and threshold, with recent activity frozen at midnight: fraud caught goes from 86% to 71%, and honest purchases declined from 0.16 to 0.67 per 1,000.
