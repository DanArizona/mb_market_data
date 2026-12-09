# Quote-volume basis investigation — November 30, 2026

**Status:** first retained-evidence diagnostic completed; quote-based indicator definitions not changed.

The operator ran `probes/inspect_quote_volume_basis.py` at checkpoint
`b6fbb2e8559af8319f2ec02fe3a86fa470d15de3` against the active November 30
journal and previously acquired OHLCV bundles. No provider calls or journal/history
writes were made.

## Findings

Q is Schwab quote.totalVolume; E is extended.totalVolume; P is the reported
same-date preopen five-minute candle sum; R is the reported regular-session
five-minute candle sum through a boundary.

| Symbol | Valid realtime Q observations | Q decreases | First quote receipt ET | First Q | P | E |
|---|---:|---:|---|---:|---:|---|
| MSFT | 1671 | 0 | 09:30:00.551 | 1256240 | 82129 | 0 |
| AEHL | 1548 | 0 | 09:30:00.551 | 2923603 | 1016765 | absent |
| AKTX | 26 | 0 | 10:13:00.414 | 3162 | 0 | absent |

The first MSFT and AEHL observations have pre-09:30 provider quote and trade
timestamps and previous-session regular-market trade timestamps. Their receipts
are after the open. These are plausible provisional opening references, not proof
of the volume field's exact as-of timestamp. AEHL's saved 09:25 selection
observation has Q=2834536; it is 89067 shares below the first 09:30 quote.
No eligible 09:25 selection quote was found for MSFT or AKTX.

| Symbol | Boundary ET | After-boundary Q | R | Q minus first Q | Q minus first Q minus R |
|---|---|---:|---:|---:|---:|
| MSFT | 09:35 | 2114108 | 789245 | 857868 | 68623 |
| MSFT | 09:40 | 2449981 | 1071719 | 1193741 | 122022 |
| MSFT | 09:45 | 2793579 | 1374789 | 1537339 | 162550 |
| MSFT | 09:55 | 3306965 | 1808780 | 2050725 | 241945 |
| AEHL | 09:35 | 3380971 | 277865 | 457368 | 179503 |
| AEHL | 09:40 | 3681023 | 480079 | 757420 | 277341 |
| AEHL | 10:00 | 4291693 | 837543 | 1368090 | 530547 |
| AEHL | 10:25 | 5503643 | 1588088 | 2580040 | 991952 |

At these boundaries the after-boundary quote receipts were within 0.654 seconds
of the boundary. Exact trade inclusion and delivery time remain uncertain.
The discrepancy increases substantially during the regular session, so a fixed
preopen offset cannot reconcile Q and the candle sum. Subtracting P or E is
not justified as an exact compatible regular-session quote-volume calculation.
The precise cause of the difference is not established.

AEHL Q stayed at 3380971 across the observed 09:35 halted boundary. AKTX,
manually admitted after the open, had Q=3162 versus R=2862 at 10:15. Its later
Q=3184 had the same last regular trade timestamp (09:57:43.828 ET) as its first
quote. Counter updates need not coincide with advances of that timestamp;
do not deduplicate counter observations solely by trade timestamp.

## Proposed next step (not yet accepted or implemented)

Keep the qualified five-minute indicators and historical curves available.
Investigate availability of plausible opening quote references across the
opening roster, using original receipt, provider quote/trade timestamps and
regular-market trade timestamp. No additional provider calls are needed for
this coverage check. A 09:25 quote is not an exact 09:30 reference.

An independently labeled quote-counter increase since a documented reference
can update at quote cadence. Preserve the reference's identity and timing,
reject incompatible/reset counters, and never silently substitute a candle
preopen volume for a quote reference. For late admissions without a valid
opening reference, retain the completed-candle regular-session volume and
expose a separately labeled quote-counter change since first observation if
useful. A candle-plus-quote-delta hybrid would be an estimate on mixed bases,
not exact regular-session volume.

Keep the existing #5 candle-based numerator and denominator matched at the
same completed boundary until an independently compatible high-frequency
historical basis or explicitly accepted estimation policy exists. This is not
a proposal to halt the current collection or discard the completed work.

## Opening-reference coverage and experimental implementation

Operator diagnostic (November 30): opening revision 2, Uni/Focus/Hot
511/43/3; 508 opening symbols have a valid 09:25 selection Q, 511 have
a valid first-30-second real-time Q. The first observations divide into:

| Classification | Uni | Focus | Hot |
|---|---:|---:|---:|
| Same-day preopen provider quote and trade; previous regular trade | 403 | 31 | 2 |
| Quote or trade timestamp at or after opening | 21 | 3 | 0 |
| Regular trade at or after opening | 55 | 9 | 1 |
| Same-day quote, prior-date trade | 32 | 0 | 0 |

MSFT and NVDA are provisional candidates; INTC already had a regular-session
trade at 09:30:00.034. The operator sent an inquiry to Schwab API support.
Massive is deferred and not a prerequisite for development.

The next experimental increment adds distinct quote-counter increase and
quote-counter turnover definitions, version 1, alongside the three unchanged
candle indicators. They consume existing selected-symbol quote observations
with actual response receipts and acquisition availability times. The reference
is the first valid real-time counter received during regular hours among
observations committed and visible by the evaluation cutoff. The provisional
opening classification requires receipt within five seconds of the regular
open, same-day provider quote and trade timestamps strictly before opening,
and a regular-market trade timestamp strictly before opening. The five-second
criterion is exploratory, not a guarantee of counter semantics. Other valid
references are labeled first recorded quote, not full-session volume; this
includes late admissions. A later committed earlier receipt may refine the
earliest recorded reference. No 09:25, preopen candle, or extended-volume field
is substituted. A decrease or conflicting counter at identical receipt time
withholds the result rather than guessing a reset; unchanged provider trade
time does not block a new counter. Unavailable latest outcomes retain the last
valid receipt with Partial status. The turnover uses the visible shares
outstanding reference, as in the candle pair. Actual receipt and acquisition
identities are displayed. Candle-based relative volume #5 does not consume the
quote-counter numerator.

The updated offline verifier expects 320 tests (14 new). MasterBot execution
and live viewer validation are pending. The application evaluates from quote
observations already committed; visible updates remain subject to the viewer
refresh cycle. No worker, scheduler, membership, journal or provider request
changes, no production merge. A separately timed preopen quote acquisition
for improved future coverage is a possible later experiment, not implemented.

## MasterBot verification and live MSFT demonstration — November 30, 2026

Implementation checkpoint: `19f76dbd8f6cc6e85fbf03e000c9736b4d40dae5`.
The operator reported 320/320 offline tests PASS in 9.113s, with zero
failures, errors, or skips; Dash 2.18.2, Plotly 6.5.2, no real provider calls
or production changes. The verifier does not establish desktop visual
qualification; separate operator screenshots supply that evidence.

The viewer alone was restarted, leaving polling running. At 11:18:05 ET,
MSFT's quote-counter increase was 5,536,353 from the provisional reference
1,256,240; the candle cache was still through 09:55 ET. By the next
screenshots it had caught up to 11:20 ET, with 22 of 22 regular-session
intervals returned, candle volume 4,659,218, candle turnover 0.0627%, and
candle relative volume 0.95x (30-session median 4,901,024.5).

| Evaluation ET | Latest quote receipt ET | Counter | Counter increase | Quote turnover | Valid observations |
|---|---|---:|---:|---:|---:|
| 11:22:08 | 11:22:06.297 | 6912893 | 5656653 | 0.0762% | 3361 |
| 11:22:28 | 11:22:26.240 | 6923346 | 5667106 | 0.0763% | 3371 |
| 11:22:48 | 11:22:46.329 | 6932328 | 5676088 | 0.0764% | 3381 |

All five cards Ready in these three screenshots; the candle-based values
remain unchanged at the 11:20 boundary. Reference receipt 09:30:00.551 ET
and counter 1,256,240 remain fixed; zero counter decreases. The quote-counter
increase advances by 19,435 shares between the screenshots, with 20 additional
valid quote observations. This demonstrates genuine sub-five-minute updating,
not measurement of every viewer refresh or a guarantee of exact quote latency.
The counter's scope remains provisional pending Schwab clarification; the
candle and quote bases have not been reconciled. Live first-observation
reference cases (e.g. INTC and later admission AKTX) remain to be demonstrated.
No new collector role, provider request, or production deployment is implied.

## First-observation reference cases — November 30, 2026

The operator supplied two further live screenshots from the 320-test
implementation. Both quote-counter cards correctly report Partial data and
"First recorded quote (not full-session volume)", while the original three
candle cards remain Ready.

| Symbol | Evaluation ET | Reference receipt ET | Reference Q | Latest Q | Increase | Turnover | Observations | Decreases |
|---|---|---|---:|---:|---:|---:|---:|---:|
| INTC | 11:26:43 | 09:30:00.551 | 3804501 | 34182331 | 30377830 | 0.5715% | 3499 | 0 |
| AKTX | 11:27:03 | 10:13:00.414 | 3162 | 4649 | 1487 | 0.0639% | 149 | 0 |

INTC's first quote already reflected a regular-session trade, as established
in the opening diagnostic. AKTX was admitted after the open; its first recorded
counter is not an opening reference. Both deltas and displayed turnover values
agree with their displayed inputs. INTC has 26,034,600 candle shares through
11:25 ET, 23/23 bars and a 0.79x historical comparison. AKTX has 2,862 candle
shares through 11:25 ET, 3 returned and 20 omitted bars in the acquired range;
its 30-session median is 6,803.5 and relative volume 0.42x. These are distinct
volume bases and time intervals, not directly interchangeable totals.

Together with MSFT's sub-five-minute updates, this completes the intended
initial live demonstration of the separate experimental quote-counter pair.
No exact regular-session quote volume, provider trade-inclusion semantics,
full-session polling audit, quote-based historical median, or strategy
qualification is established. A response from Schwab API support is pending;
Massive remains deferred. No additional live checks are required for this
initial increment. No changes to main or running collection are required.


## December 9 — Schwab Trader API Support clarification (reply dated December 2, 2026)

The operator supplied the technical response from Schwab Trader API Support
(traderapi@schwab.com). The following preserves the substantive answers
as provider-reported semantics, not an independently measured guarantee:

1. Quotes `totalVolume` is cumulative reported shares traded throughout
   the trading day, including premarket and postmarket activity and
   fractional shares. It resets to zero at approximately 03:30 ET.
   Subtracting a near-opening counter from a later counter need not
   reproduce cumulative regular-session PriceHistory candle volume.
2. `extended.totalVolume` is returned with extended fields but often
   reports zero despite extended-hours activity. Its exact calculation,
   reporting and reset behavior are undocumented through Trader API.
3. Intraday PriceHistory candles report qualifying interval volume.
   Schwab states that historical intraday OHLCV requires full-lot activity
   and excludes odd-lot activity from candle volume. Complete trade-condition
   filtering (off-exchange, dark-pool, late, corrected and other specially
   reported trades) is not documented.
4. Daily historical volume and summed intraday historical volume need
   not reconcile, including differences in auction activity and eligible
   trades.
5. Schwab does not identify a separate real-time field guaranteed to
   reproduce cumulative PriceHistory candle volume exactly; it recommends
   aggregating applicable candles when consistency with historical
   five-minute candles is required.

This supersedes the earlier unresolved question of whether the quote and
candle volume measures are intended to be identical. It does not explain
every observed numerical discrepancy or establish exact provider field
timing or open/high/low session scope. The approximate 03:30 reset cannot
establish midnight-to-open volume. Do not infer fractional-volume
representation from the existing integer journal fields; that is a
separate deferred input-contract diagnostic.

Retain the current eight indicator definitions: #2–#5 use completed
five-minute candle volume; #5 uses matching intraday-derived historical
references. #1 remains explicitly experimental, comparing the rolling
quote-counter increase with an intraday-candle-derived daily median.
#3a/#4a remain separately labeled experimental quote-counter calculations,
not substitutes for #3/#4. No automatic conversion, scaling correction,
or hybrid reconstruction of candle volume is authorized. #6–#8 remain
on their existing experimental quote-price basis.

Operator direction: continue the current plan. Step 7 will determine
practical OHLCV coverage from measured acquisition performance and
application needs. Revisit Massive real-time aggregate streaming if
Schwab's single-symbol PriceHistory access proves insufficient.
No subscription, provider switch, request-budget change, or production
deployment is approved by this decision.
