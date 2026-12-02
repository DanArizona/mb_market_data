# Indicator #1 — initial rolling quote-counter increment

Status: experimental source candidate; MasterBot offline verification and desktop qualification not yet performed.

Indicator #1 is intended to express the observed volume increase over N seconds as a percentage of historical median daily volume. This increment implements only the unnormalized, separately labeled quote-counter numerator. The unresolved Schwab quote/candle measurement-basis difference documented November 30 prevents silently using prepared candle medians as denominators. No compatible historical quote-counter daily median is asserted. Keep all five prior cards unchanged; retain the 30-session historical requirement.

## Initial timing policy

- Choices 15, 30, 60 (default), 120 and 300 seconds; selection changes the indicator only, not polling cadence.
- Use valid real-time regular-session quote.totalVolume samples, original receipt timestamps and acquisition availability at the evaluation cutoff. Anchor the window at the latest eligible receipt, not wall time or provider trade time.
- Select the last receipt at or before the requested start; require it to be no more than five seconds earlier. Do not interpolate or rescale. Report the requested and actual bounds and actual span. Insufficient history waits; excessive start lag withholds the value.
- Check all recorded counters from the reference receipt including equal-receipt ties. Decreases or conflicts in that sampled window withhold the result; an earlier decrease does not permanently invalidate the rolling calculation. An unchanged valid counter is a valid zero increase.
- Mark an otherwise usable result partial when the latest receipt is more than five seconds old relative to the earlier of evaluation cutoff and actual session close, or the latest acquisition outcome is invalid. This exploratory five-second tolerance intentionally distinguishes a high-frequency observation from stale windows; slower channels may frequently be partial or unavailable. The result measures the recorded counter difference, not independently verified trade inclusion.
- No opening-volume reference, historical candle subtraction, new provider requests, worker, scheduler, journal writes or production changes. Replay remains causal with respect to quote acquisition availability.

The future historical-reference step must establish availability and boundary quality of compatible daily counter differences from retained journals, including 30 actual prior sessions, not merely 30 captured dates. A zero or unavailable median cannot yield a percentage. This document does not authorize a relaxed historical minimum or a mixed-basis proxy.

The verifier expects 332 tests (320 prior plus 12 new); source publication alone is not a verification result. No live process restart is needed to review or test this candidate offline in a separate checkout.

## Prior-session coverage probe

`probes/inspect_quote_daily_coverage.py` uses the same 30 actual prior XNYS sessions as history preparation and validates saved plans against that calendar and journal identity. It opens only prior finished journals from the supplied root in read-only mode; absent, unmatched or unfinished evidence remains rejected. For up to five selected symbols it counts valid real-time counter sessions, provisional opening classifications, counter decreases/conflicts, and clean endpoints within five or 35 seconds of the actual session bounds. The latter wider band is diagnostic only, not an approved normalization rule. A completed controller status is not an audit PASS. No median is computed or persisted, and no provider request is made. Five new offline diagnostic tests bring the workspace verifier's expected count to 337; actual execution remains pending.


## MasterBot verification and retained-history result — December 2

The operator verified checkpoint `75076bb2a6150f6ed2b16c5d5d7a4dc1d8e4ee31` in the independent `mb_indicator1_qa_20261201` checkout: 337/337 tests PASS in 9.469 s; zero failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, no provider calls or production changes. Desktop visual qualification of rolling volume remains pending.

The read-only diagnostic for December 2 covered the 30 XNYS sessions October 20–December 1. Seventeen finished journals were accepted; thirteen dates (October 20–November 5) lacked daily controller plans under this root. MSFT/INTC/NVDA/AKTX respectively had 14/14/14/12 sessions with valid counters, 7/7/4/1 sessions with clean five-second endpoints, 2/1/1/0 sessions with both a provisional opening and clean five-second endpoints, and 7/7/10/0 sessions with a decrease or conflict. These observations do not establish provider resets, exact trade inclusion, or data absence outside the inspected root. A 30-session compatible quote-counter reference is not currently supported for the controls. The diagnostic made no provider requests and wrote no journal or history data.

## Experimental mixed-basis normalization increment

Following the project's December 1–2 discussion about useful anomaly indicators and explicitly identified approximations, the candidate defines `rolling_quote_volume_relative_daily_candles` v1 as the already validated rolling quote-counter increase divided by the median of full regular-session five-minute candle totals across 30 prior trading sessions. The internal result is a fraction; the viewer displays 100 times that fraction as a percentage, with mixed-basis labels. This is not asserted to be a compatible quote-counter ratio, true traded-volume fraction, or calibrated signal. No Schwab clarification has been received in the recorded discussion. Raw rolling volume and the original five indicator cards remain separate.

Reuse the existing validated v2 prepared reference's 16:00 point on normal-length target sessions. This point includes historical shortened sessions through their actual close, so it is a median of the prior sessions' full reported regular-session totals, not the separate daily-history endpoint. Require all 30 contributing sessions, matching symbol/date/schedule/basis, positive finite median and valid rolling input. Do not substitute a shortened target's last same-time point: on such days normalized output is unavailable until a separate full-day reference is supported. Live reference availability and raw rolling data quality propagate. No history-store migration, additional data requests, automatic preparation, continuous calculation engine or production deployment. The existing 30-session minimum remains in effect. Ten additional tests are authored (347 expected in the offline verifier); this candidate has not yet been executed on MasterBot.
