# December 3 — Live eight-indicator demonstration (interim)

## Scope

Operator reports and screenshots through approximately 10:35 ET. Implementation checkpoint `6aca79bfd69e734c7ea5121acb09ef48794ce600`, verified 400/400 offline tests on December 2. Controller remains in established `mb_overlay_unified_qa_20261124` checkout, viewer in separate `mb_indicator1_qa_20261201` dashing checkout. Data root remains `%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data`. Viewer explicitly attaches to today's journal and existing OHLCV worker with selected-symbol intent enabled; manual membership actions not enabled. No collector restart or new authentication required for viewer attachment.

## Polling

Controller PID 67988 WAITING_FOR_OPEN at 09:09:06 ET, authorization VERIFIED. Opening r1 selection DEGRADED but published, revision 2 seed MSFT/INTC/NVDA confirmed 09:25:04 ET, effective 09:30, 568/43/3. At 09:35:25 ET all three channels running, counts Uni 11/575, Focus 22/50, Hot 130/11 acquisitions/members, zero missing slots. At 10:24:55 ET COLLECTING_DEGRADED, all API states AVAILABLE, Uni 110 acquisitions/586 members/0 missing, Focus 220/63/0, Hot 1316/27/2. Missing Hot slots 09:36:58 and 09:50:08 ET; no ongoing collection interruption established. Membership/Nasdaq/OHLCV active. Full-day audit not implied.

## Historical reference rollover

Local-only preparation for target December 3 (October 21–December 2, 30 trading sessions) found 28 sessions for each of MSFT, INTC, NVDA; no source for December 1 and 2. After reviewing current polling health, explicit bounded history preparation used three application-level price_history calls, one per symbol covering both missing dates. Each saved 156 regular bars, all 78 target boundaries Ready, 30/30 sessions, 2304 retained regular bars including the shortened November 27 session. No missing/sparse/empty source sessions reported. SDK transport attempts not measured. The viewer consumed the references automatically on refresh, no restart. Automatic initiation of daily and newly admitted symbol historical preparation is not implemented; operator raised this gap, and prioritizing that integration before the continuous engine was proposed. This is not authorization for a new uncontrolled request loop.

## MSFT

At 10:18:20, #3 2,790,027 shares, #4 0.0376%, supported 10:15 ET (9/9). Shares outstanding 7,426,194,552. #1 and #5 Waiting for dated prepared history, as expected before preparation. Rolling quote-counter numerator Ready: 55,091 at 10:18:54 (60.210s), 52,549 at 10:19:04 (62.069s). #2 Ready 0.0027%, 197,575 reported preopen shares, 30 returned /114 supported/114 expected, 84 omitted, through 09:30. #6–8 Ready 1.0206%, 0%, 1.0206%. At 10:21:35 #3 2,944,116, #4 0.0396%, through 10:20 (10/10), increase 154,089.

After history preparation, screenshots at 10:33:20–40 ET show all eight original indicators Ready across the successive refreshes: #3 3,318,698, #4 0.0447%, #5 1.05x (same-time median 3,151,050, 30/30; through 10:30, 12/12 bars); #1 0.3169% at 10:33:28 (38,874 shares / 12,268,526 daily candle median, 60.035s) and subsequent raw numerator 44,390 at 10:33:40 (60.092s); #2 unchanged 197,575 / 7,426,194,552 = 0.0027%, through 09:30; ranges unchanged. #3a/#4a explicitly Partial (first observed quote reference, not qualifying opening reference). These auxiliary variants are not the eight original indicators.

## NVDA switch

Operator changed selected symbol to NVDA without restarting. At 10:35:00 ET #3 49,887,308, #4 0.2066%, #5 0.99x (median 50,327,187.5), each Partial through 10:30 because 12 of 13 expected regular intervals were supported; cache received 10:34:54, before new 10:35 boundary. Shares outstanding 24,147,000,000. #1 Ready 0.3682% at 10:35:20, numerator 556,017 over 61.989s, daily candle median 151,000,167.5, 30/30; then numerator 596,619 at 10:35:28, span 61.987s. #2 Ready 0.0337%, 8,137,082 preopen shares, through 09:30, 30 returned/114 supported/114 expected. #6–8 Ready at 10:35:28: 2.7433%, 2.6954%, 0.0479%. Independent arithmetic matches displayed rounded values. Different symbol data and references correctly follow selection. Transient Partial is expected, not a failed test; a subsequent NVDA Ready candle refresh has not been observed in the submitted screenshots.

## Remaining scope

Positive genuine live desktop evidence for all eight initial calculations (MSFT) and successful symbol change (NVDA). No requirement to repeat already established candle advancement or arithmetic on every symbol. Live response to newly reported price extrema on the same symbol, and live late-admission initialization for the current combined implementation, are still pending. The opening expanding-window behavior was demonstrated in historical replay, not today's live opening. Source-detail expanders not inspected here; quote-counter volume basis and quote OH(L) exact regular-session scope remain provisional. All-symbol computation/persistence and automatic history/overnight acquisition remain future work. No production release or full-day health qualification inferred.
