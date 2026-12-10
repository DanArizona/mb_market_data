# Sparse volume coverage investigation

**Operator date:** November 29, 2026 (Central Time). **Status:** evidence recorded; version-2 offline verification and Hot local repreparation PASS; live and desktop visual qualification pending.

## Retained Hot pilot

The final November 27 Hot revision was 55, containing 27 symbols. All 27 historical requests for target session November 30 were saved. The existing strict 30-session/complete-five-minute-coverage rule yielded 3 ready (INTC, MSFT, NVDA), 2 partial (AEHL, RETO), and 22 unavailable. Across 810 symbol-session combinations, 97 had every expected bar, 585 had some but not all bars, 128 had no returned regular-session bars, and none lacked a retained source. A retained response is not itself proof of complete market coverage.

The read-only history diagnostic established that 15 symbols have at least one returned bar on every one of the 30 preceding sessions: AEHL, AKTX, CCG, CCTG, DCX, DOGZ, INTC, LNKS, MSFT, NVDA, PDC, RETO, RILYP, TVGN, XTLB. Under a nonempty-session sparse-bar policy these are candidates for 30-session baselines at all target boundaries; zero median denominators would still prevent a ratio. The other 12 have at least one entirely empty session. No assumption is made that they were listed or tradable on those dates.

## Diagnostic observations

Daily-versus-intraday report:
`history/diagnostics/daily_volume_reconciliation/20261130T044938126885Z/report.json`

Five application-level daily-history attempts: MSFT, AKTX, FFTT, ZYN, WHLRP. On all 98 symbol-days with data at both resolutions, daily volume exceeded the five-minute sum. On 52 symbol-days both were empty. In the MSFT control on October 16, 78 returned five-minute bars summed to 13,263,506 versus daily volume 24,882,137. The daily endpoint is therefore not a compatible completeness oracle without further field-semantics work.

One-minute-versus-five-minute report:
`history/diagnostics/intraday_volume_resolution/20261130T045308800838Z/report.json`

Three application-level one-minute-history attempts, November 27 regular session (42 expected five-minute intervals):

| Symbol | 5m bars | 1m bars | 5m sum | 1m sum | Equal present intervals | Different present intervals | Both absent |
|---|---:|---:|---:|---:|---:|---:|---:|
| MSFT | 42 | 210 | 6120950 | 6120946 | 38 | 4 | 0 |
| AKTX | 7 | 9 | 2268 | 2268 | 7 | 0 | 35 |
| ZYN | 33 | 97 | 1652004 | 1652004 | 33 | 0 | 9 |

No five-minute-absent interval contained positive one-minute volume. The ZYN 12:05–12:10 interval lay wholly within the Nasdaq-reported 12:04:43.823–12:14:44 halt and was absent at both resolutions. These results support a working sparse-bar interpretation, not proof of completeness for all securities, days, or providers.

## Version-2 calculation policy

- For a successfully acquired and validated completed historical session with at least one regular-session bar, compute cumulative **reported** volume by summing returned bars through the boundary. Omitted intervals contribute no reported volume. This is a documented provider-specific working assumption, not an assertion of independently proven zero trades. Preserve observed/omitted interval counts.
- An entirely empty session remains unknown, not automatically a zero-volume day. A shorter effective history, minimum acceptable sample size, and whether to include confirmed zero-trade full sessions are separate decisions.
- Current-session calculations use the successfully acquired, validated request's supported completed-interval cutoff, not the viewer's evaluation time or a future candle. Never fill unrequested/stale trailing periods or treat failed retrieval as successful. Before there is a regular-session bar visible at the evaluation cutoff, retain the waiting state unless a separately justified rule is adopted. A later bar must not establish earlier replay readiness.
- Apply consistent volume semantics to #3, #4 and #5; keep the old strict definition and prepared records distinguishable from the new policy. Reprepare from retained provider responses locally, not by downloading the same history again. Keep raw data unchanged.
- Initially retain the 30-prior-session requirement and same-time/actual-short-close alignment. Consider a separately configured minimum number of usable sessions rather than silently calling a smaller sample a 30-session median.
- Do not block Hot admission, quote collection, or chart operation on unavailable historical statistics.

Version 2 is implemented on the experimental branch. Request identity includes the missing-interval policy; v1 records remain distinct and can still be decoded or explicitly looked up. Source volume basis and raw history are unchanged. Historical points record returned and omitted interval counts over contributing sessions. Preparation reports sparse, empty and no-source dates independently. The viewer explicitly labels omitted intervals as no reported volume and retains the partial status for stale tails. The 30-session requirement and zero-median guard remain. The strict live cache replacement rule is unchanged; no changes to polling, membership or production deployment. MasterBot offline verification and genuine local repreparation are recorded below. No further provider diagnostic is required. SDK transport attempts were not measured.

## MasterBot validation — November 29, 2026

Implementation checkpoint: `93a9b2185656294f6149f5cab65eced4851fae9f`.

The operator reported the following results on the MasterBot experimental checkout:

- Workspace verification: **306/306 PASS**, 8.804 seconds; no failures, errors or skips. Dash 2.18.2, Plotly 6.5.2, `dashing` environment. No real provider calls or production changes. Original integration source inventory is intentionally not reasserted. Desktop visual verification remains false.
- Local-only history preparation in `closeout-qa` for the exact 27-symbol final November 27 Hot roster, target November 30: **15 ready, 12 unavailable, zero partial**, all version 2, zero application-level provider attempts. Each ready reference has 78 of 78 target boundaries; each unavailable reference has zero ready boundaries because one or more prior sessions contain no regular-session candles. Every row has zero no-source sessions. Overall `INCOMPLETE` is expected, not a test failure.
- Ready: AEHL, AKTX, CCG, CCTG, DCX, DOGZ, INTC, LNKS, MSFT, NVDA, PDC, RETO, RILYP, TVGN, XTLB.

| Remaining symbol | Nonempty sessions of 30 | Empty sessions |
|---|---:|---:|
| AIOS | 29 | 1 |
| BRZX | 10 | 20 |
| CCHP | 6 | 24 |
| CHWM | 28 | 2 |
| CRAM | 28 | 2 |
| FFTT | 22 | 8 |
| HDLB | 25 | 5 |
| OFSSO | 17 | 13 |
| RIBBU | 28 | 2 |
| TLIH | 23 | 7 |
| WHLRP | 6 | 24 |
| ZYN | 10 | 20 |

The 30-session requirement is unchanged; no minimum below 30 has been approved. A future configurable minimum of 20 would make 22 of 27 eligible for a same-time reference, 15 would make 23 eligible, and 10 would make 25 eligible, using the retained nonempty sessions only. These are projections, not validation of a smaller-sample definition, a positive median at every boundary, or correctness of unavailable sessions. Excluding empty dates can bias comparisons if they represent actual no-trade days. A smaller sample must be explicitly labeled and must not conflate absent source coverage with established inactivity.

This completes the reported synthetic verification and genuine historical local preparation for v2. The revised live/current-session display has not yet been qualified. No further provider semantic diagnostics are required before moving to the next incremental indicator-development decision. Automatic next-Uni and on-demand preparation remain pending. No main or production deployment is authorized by this evidence.

## First real-time operator display — November 30, 2026

Operator screenshot at 09:40:47 ET: MSFT, Real Time, all three volume indicators Ready. The current numerator is 1,071,719 shares through 09:40:00 ET (2 of 2 completed five-minute intervals); OHLCV received at 09:40:06 ET. Shares outstanding 7,426,194,552; turnover 0.0144%. The version-2 historical reference supports 30 of 30 prior sessions at 09:40 ET (60 returned, 0 omitted intervals); median 1,064,692 shares, displayed relative volume 1.01x. Displayed arithmetic is consistent with the inputs. This is the first positive genuine real-time display of all three indicators, not full-session qualification or evidence of live sparse/halt behavior. The latter remains to be checked with a suitable symbol. No production change or live process restart is required by this documentation update.

## Live sparse-history comparison — November 30, 2026

The operator confirmed the MSFT display subsequently advanced at a five-minute boundary. The next screenshot, at 09:58:53 ET for Hot member AEHL, shows all three indicators Ready: 766,663 regular-session shares through 09:55:00 ET (5 of 5 returned current-session bars), 1,392,840 shares outstanding, turnover 55.0431%, and same-time median 4,120.5 shares, ratio 186.06x. The historical reference supports all 30 prior sessions with 123 returned and 27 omitted intervals at this boundary. The display reports two saved Nasdaq halt episodes. This validates live use of a genuinely sparse historical reference and successful selected-symbol change; no omitted current-session candle is demonstrated in this screenshot. The remaining live-halt-gap case is distinct. Arithmetic is consistent with the displayed inputs. The operator also identified the five-minute update cadence limitation; quote-counter semantics and the preopen reference are the next volume-development investigation, without changing live collection.

## Live current-session sparse candles and outside-Uni admission — November 30, 2026

After the operator manually admitted AKTX using controlled Membership, the screenshot at 10:13:38 ET reports “AKTX is now effective in Uni only; selected automatically.” All three indicators show Ready: 2,862 shares through 10:10:00 ET, 2,326,148 shares outstanding, share turnover 0.123%, same-time median 2,683 shares and relative volume 1.07x. The OHLCV receipt is 10:12:49 ET; shares observation is 10:13:30 ET. Current coverage is 3 of 8 returned completed five-minute intervals, with 5 omitted inside the acquired range. Historical coverage is all 30 prior sessions, 107 returned and 133 omitted intervals through 10:10 ET. The displayed arithmetic and boundary are consistent. This supplies the outstanding genuine live sparse-current-session demonstration, plus outside-Uni admission and automatic chart selection evidence. The screenshot reports zero saved Nasdaq episodes for AKTX, so this is not itself an independently established halt-specific test or proof that every omission represents zero actual trades. The operational sparse-bar assumption remains provider-specific. No production deployment or live process restart is implied. Quote-cadence volume and preopen reference semantics remain the next development objective.
