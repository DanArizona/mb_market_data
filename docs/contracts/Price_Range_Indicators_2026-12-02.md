# Indicators #6, #7, #8 — quote-based price range prototype

Status: experimental source candidate. MasterBot offline and genuine saved-session/real-time demonstration pending. No production or polling change.

## Accepted mathematics

For the selected symbol and session, O is the regular-session open, H the maximum price since the open, and L the minimum since the open. Prices must be finite and positive and satisfy L <= O <= H.

- #7 pRange = 100 * (H - O) / O
- #8 nRange = 100 * (O - L) / O (positive magnitude)
- #6 Range = pRange + nRange = 100 * (H - L) / O

All values are percentage units, not fractions, and values above 100% are permitted. An equal valid O/H/L yields zero. No artificial zero for a missing or inconsistent reference. The registered Range definition depends on the registered pRange and nRange definitions; their one coherent input triple is validated once, both computed once, and quality/time is shared. Raw input requirements are the three quote price fields, realtime/status, session bounds, regular-market trade timestamp, original receipt/availability, and optionally recorded per-run cadence. This is a small explicit dependency example, not a general dependency planner.

## Initial input policy

Use the existing retained `quote_open_price`, `quote_high_price`, `quote_low_price` (Schwab quote.openPrice/highPrice/lowPrice) from one eligible real-time quote. These fields are already normalized and journaled; do not collect a new feed, accumulate sampled last-price extremes, or mix prices from different observations. The provider may include earlier trades even when a symbol has only just been admitted. The quote fields' exact regular-session scope is NOT yet independently established. Label the basis experimental and compare against existing regular-session completed OHLCV evidence before treating it as a qualified regular-session measurement.

Only current-session scheduled/received quotes before the actual regular close, with acquisition completion and receipt visible at the evaluation cutoff, are eligible. Require a provider regular-market trade timestamp in the same regular session to avoid prior-day/preopen references; this is an eligibility check, not a proof of the price fields' scope, freshness, or exact as-of time. Provider clocks are not substituted for the receipt/availability clock. At/before open, wait until a valid quote is available; a valid first quote is enough because the provider reports the range. No required 30-session history, OHLCV cache, or additional provider calls. Postclose receipts are not substituted; retain the last supported regular-session quote and evaluate age at min(cutoff, actual close).

Choose the latest eligible coherent triplet by original receipt time with acquisition completion and ID as deterministic tie breaks. A newer failed or invalid outcome leaves the last coherent reference visibly partial, never splices individual fields. A late commit with an earlier receipt cannot replace a later receipt. No high-water clamping, provider timestamp reordering, or inferred correction policy. Changes in a coherent provider-reported triple, including narrower ranges, are retained. Report source channel/acquisition, receipt and provider timestamps, price inputs, age, and quality. Freshness allowance = maximum cyclic recorded polling-slot gap plus five seconds; if run cadence is absent use interleaved-v1 fallback Uni 35s, Focus 25s, Hot 9s. The allowance marks older results partial, not new trading activity. Ready certifies only this experimental local eligibility policy. Late-response/correction interpretation remains an open cross-indicator issue.

## Integration and validation

Append three cards in a row to the Indicators tab, with collapsible source/timing details. Use the existing selected-symbol snapshot and callback for both Historical and Real Time. Preserve prior indicator mathematics, cards, and collection/ownership boundaries. The general all-symbol incremental runtime, automatic dependency resolution (make-like execution plan with shared prerequisites), persistent indicator journal, active selection and Find/Alerts GUI enhancements remain future work. No new provider requests, authentication, database writes or production deployment.

The candidate adds 18 tests (pure math, provenance and eligibility, freshness, seek/replay, symbol selection and live cutoff) to the 366-test workspace baseline; expected total 384. The previous 366-test and Indicator #1 saved-session demonstration evidence remains intact. Candidate publication is not test execution. A genuine saved-session check should inspect O/H/L, recompute the three percentages, and compare quote values with the completed regular-session OHLCV at an aligned time (allowing for the last quote before the candle boundary). No assumption of identical quote/candle price scope or corrections.

## December 2 — MasterBot offline verification PASS

The operator reported 384/384 tests PASS in 9.821 seconds, zero failures/errors/skips, following the experimental implementation checkpoint `eedd70be3745743e7d3eca53cb8909ca79c97405`. Dash 2.18.2, Plotly 6.5.2, dashing environment in the independent `mb_indicator1_qa_20261201` workspace. Real provider calls and production changes false. The original integration source inventory is not reasserted; desktop visual verification remains false. The new range calculation, quote adapter, quality and causal-boundary tests and dashboard tests passed with the prior suite. Genuine saved-session display and comparison with regular-session candle extrema remain pending. No provider field-scope qualification, live desktop result or production authorization is inferred from this verification.

## December 2 — Saved-session desktop demonstration

The operator supplied screenshots for the November 30 MSFT Historical workspace at Seek 09:35:00 ET (paused evaluation 09:35:00.999 ET). All three price-range cards were Ready and labeled experimental, with quote receipt displayed at 09:35:00 ET.

The first completed regular-session candle (09:30–09:35 ET) had open 494.00, high 495.10, low 492.40, close 492.6118 and volume 789,245. Independent calculation from the candle open/high/low produces:

| Indicator | Calculated from candle (%) | Displayed quote-based indicator (%) |
| --- | ---: | ---: |
| Range | 0.5465587045 | 0.5466 |
| pRange | 0.2226720648 | 0.2227 |
| nRange | 0.3238866397 | 0.3239 |

All three agree to four displayed decimal places. This establishes the genuine saved-session visual demonstration and an encouraging aligned comparison of the normalized price ranges. The price range source/timing details were collapsed in the screenshot; the exact raw quote O/H/L triple and acquisition provenance were not independently inspected. Thus the comparison does not establish exact equality of the three underlying prices or prove that the provider fields always exclude extended-hours activity. Broader source-scope checks and live/late-admission demonstrations remain pending. Do not require another historical visual exercise before the next indicator.

The same screenshot also shows Indicator #1 Ready at 0.9887% with 120,150 shares over a 62.210-second observed window and 12,152,586 historical daily candle median (30/30 sessions). Existing mathematical and data-quality policies remain unchanged.

No executable code changes. No additional provider requests or production deployment. The next original indicator is #2, Overnight share turnover; its precise overnight interval and volume-source policy still require agreement.
