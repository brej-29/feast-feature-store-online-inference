# Freshness audit: paysim

**Card history does not help on this data.** Do not build a feature store for it.

- 1,590,668 transactions on 1,588,326 cards; 0.1% of cards appear more than once
- 2,021 stolen cards, 1.0 fraudulent charges each on average
- Tested on 48,292 later transactions (475 frauds) the models never saw

| Card history refreshed | Honest purchases declined per 1,000, to catch 90% of fraud | PR-AUC |
|---|---|---|
| No card history | 3.12 (2.06 to 4.18) | 0.911 (0.894 to 0.928) |
| Nightly batch | 3.14 (2.24 to 4.38) | 0.911 (0.894 to 0.928) |
| Every 6 hours | 3.18 (2.26 to 4.47) | 0.911 (0.894 to 0.928) |
| Hourly | 3.18 (2.26 to 4.47) | 0.911 (0.894 to 0.928) |
| Every 15 minutes | 3.18 (2.26 to 4.47) | 0.911 (0.894 to 0.928) |
| Streaming | 3.18 (2.26 to 4.47) | 0.911 (0.894 to 0.928) |
| Nightly profile + live activity | 3.18 (2.26 to 4.47) | 0.911 (0.894 to 0.928) |

Brackets are 95% intervals from 300 bootstrap resamples of whole cards. Lower is better in the first column.

For comparison, one hand-written rule (transfer or cash-out of exactly the whole balance) scores PR-AUC 0.971, catching 97% of fraud with 0.00 false declines per 1,000.

## If the live feed silently stops

Same model and threshold, with recent activity frozen at midnight: fraud caught goes from 92% to 92%, and honest purchases declined from 4.43 to 4.43 per 1,000.
