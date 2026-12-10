# Indicator #2 — Overnight share turnover

Status: experimental candidate. Operator accepted the definition and sparse-candle treatment on December 2. Offline/desktop verification pending.

## Definition and scope

Use reported completed Schwab five-minute candle volume from the current ET date's midnight (inclusive) to its regular-session opening (exclusive), normally 09:30 ET. This is not previous-day after-hours volume or an unverified quote counter. The new versioned definition uses the midnight convention aligned with the later September API OV work, not the older 01:00-start helper; neither legacy OV decision nor opening-selection code is changed.

`overnight_share_turnover_percent` v1 = 100 * `overnight_reported_candle_volume` v1 / shares outstanding. Same price cancels from the original turnover expression. Shares outstanding uses the existing same-session reference policy; missing or invalid denominator withholds the percentage, not the raw volume. Values may exceed 100%. No 30-session historical denominator.

## Coverage policy accepted December 2

- Sum only returned completed preopen candles within the supported acquired range. One candle alone is sufficient for a full-window reported value if the request covers midnight through opening. Omitted intervals in this nonempty evidence contribute no reported volume, not independently proven zero trades.
- If no preopen candle is returned, permit zero reported overnight volume only when full midnight-to-opening request coverage is supported and a same-source completed regular-session candle is visible. An entirely empty dataset, or a replay cutoff before the first visible nonempty evidence, is unknown. Do not borrow a future candle to justify zero at an earlier evaluation time.
- A request starting after midnight cannot establish a midnight-based cumulative value. An acquired prefix ending before the opening can yield a partial sum when at least one eligible preopen candle is returned; the unacquired remainder is unknown. Do not claim the full premarket total.
- Use a matched symbol/session immutable cache, its validated candle set, and the regular-session schedule. The completed-boundary limit is the earliest of evaluation, actual close, recorded acquisition receipt and request end, capped at opening for overnight accumulation. Live additionally requires the cache receipt to be available. Historical uses the existing modeled completed-bar availability, not original live receipt reconstruction. Ignore post-open volume in the numerator.
- A full overnight numerator does not change as regular-session time or volume advances, unless the source's preopen evidence is revised. Reuse the existing shares reference independently. Currently this is a pure selected-symbol snapshot recomputation, not a persistent/incremental engine.

Show the #2 card, raw reported volume, returned/supported/expected interval counts and collapsible provenance. It is independent of readiness of #3–#5, including the first regular candle. The normal live quote workers start at the regular opening; actual premarket display also requires available OHLCV and a visible shares reference. There is no new provider request, selection change, or premarket worker. All-symbol acquisition/preparation for #2, continuous indicator persistence, and GUI refinements remain future work. No quote-counter approximation substituted.

16 tests added to the 384-test baseline (400 expected). Tests cover sparse single candle, midnight and opening boundaries, supported zero versus unknown, partial acquisition, replay/live timing, shares and symbol identity, and dashboard presentation. Publication alone does not establish test execution.

## December 2 — MasterBot offline verification PASS

Operator reported **400/400 tests PASS** in 9.640 seconds, zero failures/errors/skips, following experimental implementation checkpoint `6aca79bfd69e734c7ea5121acb09ef48794ce600`. Dash 2.18.2, Plotly 6.5.2, independent `mb_indicator1_qa_20261201` workspace, dashing environment. Real provider calls and production changes false. Original integration source inventory not reasserted; automated desktop visual verification false. All sixteen new overnight-indicator tests passed with the prior 384-test suite. Initial source implementation of the eight original indicator objectives is now complete; genuine saved-session demonstration of #2 remains pending. No continuous all-symbol calculation, automated premarket coverage, live qualification or production deployment is inferred. Suggested next visual check: saved November 30 AEHL and/or AKTX if their validated current-day candle bundles remain available, with displayed reported volume, coverage and shares denominator. Reuse retained data only; do not fetch new data merely to perform this check.

## December 2 — Genuine historical desktop demonstration PASS

The operator supplied three screenshots of AEHL, November 30, 2026, in Historical mode in the independent experimental Overlay workspace. The requested seek text was `09:40`; the UI requires HH:MM:SS ET and displayed a validation message. The actual evaluation was at the last replay event, 15:59:58.346 ET (11,779/11,779 events), not 09:40 ET. This is valid for demonstrating the fixed midnight-to-opening overnight result.

- #2 status Ready, 72.9994% of shares outstanding; reported overnight volume 1,016,765 shares; shares outstanding 1,392,840; volume through 09:30 ET.
- 30 returned / 114 supported / 114 expected five-minute intervals; 84 omitted. The accepted sparse-candle policy treats the omitted intervals as no reported volume, not proof of zero trades. Independent arithmetic: 100 * 1,016,765 / 1,392,840 = 72.9994112748%.
- #3–5 were correctly Partial at the earlier supported 11:15 ET boundary (2,198,235 shares, 157.8239%, 159.70x; 21 returned of 77 expected, 56 unacquired trailing intervals). They do not prevent #2 from being Ready.
- #1 Ready at 8.4738%, with 4,291 shares over 60.031 seconds and a full-day historical candle median of 50,638.5 (30/30 sessions). Quote-counter variants #3a/#4a were Not ready, with one recorded decrease among 11,558 valid counter observations; the current whole-session guard is intentional pending the correction/stale-response policy. #6–8 Ready at 72.2312%, 38.1415%, and 34.0897%, respectively.

The screenshots demonstrate the displayed arithmetic, sparse-candle handling and independence of overnight from regular-session coverage. Source-details expander was collapsed; no independent raw-data audit or live desktop qualification is inferred. No further historical desktop check is required to complete the initial eight-indicator milestone. A genuine no-premarket-candle/one-candle case remains desirable if conveniently available; these cases are already covered by the automated suite. Operational live qualification, automatic data preparation, continuous all-symbol calculation and persistence remain separate work.

All eight original selected-symbol indicator implementations have now passed offline verification and have genuine desktop demonstration evidence. This is not an all-symbol operational engine or a production deployment.
