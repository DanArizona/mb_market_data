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
