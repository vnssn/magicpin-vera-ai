# Vera retake review | Vansh Singh

## What the comparison measures

The recruitment email gives 50 without a denominator. The supplied challenge brief uses 50 raw points. No official per-message breakdown was available, so this comparison cannot diagnose the exact hiring score.

Local test using the supplied judge_simulator.py scoring prompt and parser with Groq openai/gpt-oss-20b. The API transport used httpx with JSON output because the default client returned HTTP 403. All 30 original drafts and 30 revised drafts were scored. The final run replaces scores for all 11 further edited messages, including regressions. No fallback scores were included. Each score is a single model judgment and may vary. The prompt omits conversation history, relationship details and some performance fields. The normalized figure simply doubles the local raw score.

| Measure | Original | Revised |
|---|---:|---:|
| Specificity | 7.23 | 7.67 |
| Category fit | 8.20 | 8.23 |
| Merchant fit | 8.00 | 8.80 |
| Decision quality | 7.97 | 8.17 |
| Engagement | 7.97 | 8.00 |
| Mean out of 50 | 39.37 | 40.87 |
| Normalized out of 100 | 78.7 | 81.7 |

## Findings

- T02 repeated an earlier proposal and referenced a member count hidden from the simulator. The new draft gives the owner a parent invitation with a single scheduling question.
- T07 and T28 mixed reminders with unrelated offers. The new reminders limit the ask to availability or appointment choice. The supplied slot labels are preserved even where their weekday conflicts with the ISO date.
- T21 asserted a Saturday and a predicted decline without confirming the weekday. The new draft uses the match time and venue.
- T25 reported a dip despite positive weekly movements. The new draft acknowledges that a dip cannot be verified.
- Placeholder cases lack specific event details. Live delivery skips them. The 30-row artifact includes drafts as required.
- The original code could suppress all of a merchant’s customers after one STOP. Opt-outs now distinguish customers from merchants. Numbered selections, delayed consent and refreshed digest content have regression tests.

## Validation

49 tests passed. The simulator passed warmup, auto-reply, intent and hostile scenarios over local HTTP. The expanded dataset replay used 26 April 2026 simulated time because the historical triggers expire. The public endpoint and official judging window were not tested.

## Message scores

| Pair | Original /50 | Revised /50 | Change |
|---|---:|---:|---:|
| T01 | 40 | 43 | +3 |
| T02 | 26 | 40 | +14 |
| T03 | 35 | 40 | +5 |
| T04 | 35 | 34 | -1 |
| T05 | 40 | 43 | +3 |
| T06 | 43 | 42 | -1 |
| T07 | 41 | 41 | +0 |
| T08 | 41 | 40 | -1 |
| T09 | 44 | 43 | -1 |
| T10 | 40 | 41 | +1 |
| T11 | 32 | 42 | +10 |
| T12 | 41 | 41 | +0 |
| T13 | 41 | 40 | -1 |
| T14 | 32 | 39 | +7 |
| T15 | 38 | 36 | -2 |
| T16 | 41 | 40 | -1 |
| T17 | 42 | 42 | +0 |
| T18 | 45 | 42 | -3 |
| T19 | 41 | 41 | +0 |
| T20 | 39 | 42 | +3 |
| T21 | 38 | 43 | +5 |
| T22 | 41 | 43 | +2 |
| T23 | 39 | 41 | +2 |
| T24 | 43 | 44 | +1 |
| T25 | 42 | 42 | +0 |
| T26 | 39 | 40 | +1 |
| T27 | 40 | 42 | +2 |
| T28 | 44 | 40 | -4 |
| T29 | 35 | 36 | +1 |
| T30 | 43 | 43 | +0 |
