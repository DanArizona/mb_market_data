# Massive 30-session historical reference pilot — 2026-12-10

Base bdb935c (PR #16), including successful authenticated one-day pilot.
One symbol, actual 30 prior XNYS sessions for a target date; MSFT target
2026-12-10 first. Split into two 15-session contiguous ranges from first
regular open to last regular close; validate elapsed minute capacity <=
50,000 (including extended hours and nontrading days) before credentials.
Massive documents a limit of 50,000 base aggregates:
https://massive.com/docs/rest/stocks/aggregates/custom-bars
Unadjusted native minute requests, fixed host, Bearer header, 16 MiB cap
per response, no pagination/retry. Two application GETs only on success.
No other Massive requests concurrently; retain free plan.

One unlock of existing shared .ecfg; only MASSIVE_API_KEY extracted.
Plan-only default; explicit --fetch. No credential changes, Schwab
authentication, installed changes, production data root, legacy HistoryStore,
or current-session acquisition. Persist raw response and actual receipt for
each range once; each session manifest references the full range and receipt
hash and explicitly selects only that day's actual regular hours. No
invented day-level HTTP response. Reject partial pagination, count mismatch,
wrong identity, future/incomplete range or invalid rows. Entire missing
regular session remains unknown. Preserve exact microshares and the
established normalized history policy (short sessions freeze at close).
Independently compare every baseline point with the median computed directly
from native minute totals, not the derived five-minute candles. Output
prepared-baseline.json for inspection, not yet integrated with legacy reader.
Evidence availability is actual receipt/preparation time, not target open.

Verification in dashing: call verify_overlay_workspace.cmd (660 expected).
Then in closeout-qa:
python -B probes\probe_massive_history_pilot.py --symbol MSFT --target-session 2026-12-10 --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg" --fetch

Check PASS, two requests, 30 sessions with data, all target time boundaries
independently matched. Retain all evidence under output/massive-history-pilot.
Actual completeness, stream equivalence, history reuse/lookup, GUI integration
and bulk fleet acquisition remain pending. Cross-provider quote verification
and alternative Hot streaming sampling are deferred exploratory objectives;
do not change existing Schwab polling or begin this work now.
