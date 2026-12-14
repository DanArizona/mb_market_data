# Indicator sensitivity — seven-symbol completion-clock research pilot

Stacked on facsimile candidate b2490aa (PR #22), which is stacked on
comparison candidate 57f3b3a (PR #21). No deployment, API requests,
credential reads, new dependencies, or source journal writes.

## Verify

In mb_mainline_qa_20261210, closeout-qa:

    python -B -m unittest discover -s tests -p test_indicator_sensitivity.py -v
    python -B -m unittest discover -s tests -p test_historical_polling_facsimile.py -v
    python -B -m unittest discover -s tests -p "test_massive_second*.py" -v
    python -B probes\probe_indicator_sensitivity.py --market-data-root "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data"

Expected 10 new and 30 existing focused tests. Plan-only re-verifies raw
Massive bundles, finished journal identity, source plans, and the exact
selected-observation fingerprint against seven-symbol-cji0spwo/result.json.
Read additional original quote receipt, regular trade timestamp, and OH(L)
fields by acquisition ID; fingerprint these separately. Report usable
counter and OH(L) inputs. No output writes in plan-only.

After review, add --run to the same command. One offline run covers all 28
symbol/delay combinations: MSFT Dec 9; GOVX, GSIW, AGXI, NTHI, JAGX, NCI
Dec 4; second delays 0/1000/2000/5000 ms; minute delay fixed at 2000 ms.
Unique output/indicator-sensitivity-pilot folder contains plan, per-scenario
JSONL, per-file digest and full metrics. Console prints 28 compact Normal-
status summary rows. No actual live availability claims.

## Calculation contract

This is a controlled input-sensitivity experiment at common recorded
acquisition completion times, not a reproduction of the production engine's
receipt-order calculations. Use the original scheduled and receipt timestamps
to establish eligibility, but evaluate the same completion-clock sampling
windows for actual and modeled inputs. Include all three observed channels
in one symbol-local stream, as opposed to three separate independent clocks.
The actual Schwab observations are reference evidence, not market truth.
December 4 remains partial-session; no invented observations.

Rolling volume: reuse the accepted _rolling_window integer difference,
reference selection, start tolerance, counter conflict/decrease, and
freshness checks. All values are scaled to exact integer microshares, so
the helper's temporary share-labeled result is not published as a normal
indicator. Export explicitly labeled microshare values and report comparisons
in shares. Suppress fabricated opening timestamps; expanding windows are
not treated as full 60-second windows. Actual valid counter samples define
the common observation selection for all streams. Model second-only and
minute-reconciled counters retain their separate bases and modeled
availability. Compare only ready rolling-mode windows with identical
reference/latest identities. Signed reconciliation may make a rolling
window unavailable; do not reset, redistribute, or attribute reconciliation
to new trades. Report exclusions. Report differences including zero-reference
cases; relative error is computed only for positive actual reference values.
Overlapping rolling windows are not independent market volume totals.

Range/pRange/nRange: reuse calculate_price_ranges on the actual coherent
quote open/high/low triple with valid receipt and same-session regular trade
timestamp. Compare to the first returned regular-session second bar's open
and running high/low extrema of all modeled-visible completed second bars.
Do not estimate session extrema from sampled last prices or use future
minute bars to fill the range. A missing early aggregate may leave the true
session open unknown. Schwab quote OHL scope is not independently established.
Do not carry an invalid actual range forward in this controlled comparison.
Differences expressed in percentage points. Actual status labels are
retrospective comparison strata only.

Report all, Normal, and Halted metrics. Large counts during unchanged prices
or halts are not independent market events. Relative error can be amplified
by a small positive reference. The zero-delay scenario is an optimistic
completed-bar timing assumption, not a measurement of actual live delay.

## Scope

This is the unnormalized numerator of indicator #1 plus the three existing
range formulas. Normalized #1 needs a compatible prior-session daily-volume
reference. #2 needs preopen evidence; #3 through #5 need their own qualified
completed-bar, shares-outstanding and history inputs. Do not use fake
history, shares outstanding, premarket volume, tick-level data or bid/ask.
Native minute volume remains distinct from second-derived activity.

No strategy thresholds, trading or fill assumptions, simulated membership
changes, actual halt prediction, production parity or final data contract
qualification. Live latency/trade-level research and faster halt-release
polling deferred. Full combined suite and MasterBot evidence pending.
