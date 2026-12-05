# Shared history store and same-time relative volume

**Version-2 update (November 29):** The strict missing-candle rules and original verification evidence below describe version 1. The active sparse-volume policy is documented in [Sparse Volume Coverage Investigation](Sparse_Volume_Coverage_Investigation_2026-11-29.md). Definition v2 sums reported volume in nonempty acquired Schwab sessions, excludes entirely empty sessions, and stops the current numerator at the supported completed request/receipt boundary. Reprepare old references locally; v1 records and raw sources are retained. The updated workspace suite expects 306 tests.

**Decision and implementation date:** November 29, 2026

**Branch:** `experiment/overlay-unified-release-20261124`

This implements the first historical reference store and indicator #5, following
the accepted [regular-session volume and share-turnover pair](Volume_Indicators_2026-11-29.md).
It also supplies a preparation command for one symbol or the entire opening Uni.
The command and viewer share the configured market-data root across code checkouts.

## Definition

For target session D and completed regular-session boundary T:

```
relative_regular_session_volume(D, T)
  = regular_session_volume(D, T)
    / median(cumulative_regular_session_volume(d, T) for d in prior_30_sessions(D))
```

The result is a multiple, such as **1.50× the historical median**. Accumulate
volume within each historical session first, then take the median across the
30 sessions. This is not a median of individual bars, a mean of cumulative
volumes, or a comparison against full-day volumes before the close.

The existing completed-five-minute-bar volume result supplies the numerator.
Shares outstanding, current price and market capitalization are not inputs to
this indicator. The registered version-1 calculation explicitly depends on the
regular-session volume result and accepts a matched historical median.

### Which historical sessions and boundaries

Preparation resolves the **30 immediately preceding trading sessions** using
XNYS from the installed `exchange_calendars` package. The target session is
excluded. Requests for an uncompleted historical session are rejected. The
exact dates, actual opening/closing times and calendar version are saved.

The first implementation supports a 09:30 ET regular open and actual aligned
closes through 16:00 ET. A shortened session contributes cumulative volume
through `min(T, its actual close)`. After that scheduled close its cumulative
total is unchanged. It remains one of the same 30 sessions; it is not silently
replaced by an older full day. The selected policy is part of the request identity.

Time-of-day matching uses Eastern time across daylight-saving transitions.
Each historical session uses its own calendar date and UTC offset. The viewer
uses the target session bounds from its exact saved controller plan and rejects
a prepared baseline with different target bounds.

### Missing data and current coverage

All 30 historical sessions must have complete returned five-minute coverage from
their regular open through the comparison boundary, or their earlier scheduled
close. A missing bar is not zero, including during a halt. An actual returned
zero-volume bar is valid. If only 29 of 30 sessions support a boundary, the
viewer reports that coverage and withholds the ratio. It does not substitute
older days or calculate an unlabeled 29-session median.

A historical curve can be complete at an early boundary and incomplete later.
An earlier valid point remains usable even if the overall curve is Partial.
A zero historical median makes the ratio undefined; it is not displayed as zero
or infinity. An actual zero current numerator over a positive median is zero.

The numerator and denominator always share the **current volume's supported
boundary**, which may precede the viewer's evaluation time. A missing trailing
portion of today's candles permits an explicitly Partial comparison at that
earlier boundary. A missing opening or internal interval prevents a cumulative
ratio, while the existing volume/turnover partial sums remain available.

For example, the operator's saved MSFT display had volume through 10:25 and an
evaluation time near 13:00. Its relative-volume denominator must be the median
through 10:25, not the median near 13:00.

## Storage and ownership

The shared directory is derived from the configured market-data root:

| Location | Contents |
| --- | --- |
| `history/reference_stats.sqlite3` | Source catalog, dated preparation identities, coverage and prepared cumulative-median curves |
| `history/provider_data/` | Immutable exact provider responses, normalized histories and request/provenance manifests |
| Existing `output/` journal directories | Existing MasterBot quote observations and daily session evidence |

For the current MasterBot configuration, the first database will reside at:

```
C:\Users\danla\dailyflow_qa\daily_flow_candidate_20261106\market_data\history\reference_stats.sqlite3
```

This is one database across symbols and prepared reference dates. It is not
inside the experimental code checkout, and changing a code branch does not
select a separate data cache. No service or separate database server is required.
The implementation uses Python's standard SQLite support and ordinary rollback
journaling. Run one preparation command at a time; catalog writes are short
transactions, and the viewer opens the database read-only.

The `HistoryStore` constructor and lookup do not create files. Preparation or
ingestion creates the directory and database on the machine executing that
command. Publishing this code does not itself create a MasterBot database or
download any historical data. Code, schema and documentation belong in GitHub;
accumulated history remains under the local data root. Removing a symbol from
Uni does not delete its retained history.

## Identity, reuse and corrections

A preparation identity includes exact symbol, target session and bounds,
lookback, exact prior-session schedules, provider, volume basis, calendar
version, calculation version, five-minute frequency and short-session policy.
A prepared generation also pins its contributing source versions. A reader
never substitutes a baseline for another date or symbol.

The initial basis is `schwab_price_history_5m_as_returned_v1`. The provider's
historical adjustment policy is recorded as **provider supplied / not
independently established**. This does not promise a split-adjusted or otherwise
corporate-action-normalized history. Another provider or adjustment basis must
have a separate identity and an explicit adapter; data is not mixed silently.

Raw bytes and normalized content have SHA-256 checks, and normalized candles
must reproduce from the retained response. Prepared payloads also have a
content check. Cached source validation uses catalog identity and file metadata
to avoid re-reading unchanged payloads at every refresh. Each source's actual
receipt and request parameters are preserved.

Local preparation reuses a result when its request and source versions are
unchanged. On the next target session, the common historical days are reused;
only newly needed sessions require acquisition. An explicitly refreshed source
supersedes the affected days and invalidates dependent prepared generations
until preparation runs again. Older source and derived versions remain retained.
Corrupt latest evidence is not replaced silently by an older good version.

An already captured session with missing bars is distinct from a session never
acquired. Default fetching fills uncaptured sessions. Known gaps remain visible
and require explicit `--refresh-history` to try another provider response. This
prevents a bounded Uni batch from repeatedly spending its allowance on the
first few sparse symbols. Provider/request failures remain separately visible.

Historical mode may use history retrieved after the displayed session. This is
a retrospective calculation from retained provider history, not reconstruction
of the exact data revision or delivery time available to the original live
process. Live mode rejects preparation timestamps later than evaluation time.
Preparation also rejects source receipt times later than its own clock.
Preserving original point-in-time availability for general backtests remains a
separate requirement; these histories must not be mislabeled as that evidence.

## Preparation and provider access

`probes/prepare_volume_history.py` accepts explicit symbols or a validated
opening proposal for the target session. Without `--fetch-missing`, it performs
only local calculation/persistence and reports missing coverage. It never
initializes a provider client or prompts for a password on that path.

With explicit fetching, the command initializes one client lazily when needed.
It makes at most one application `price_history` attempt per selected symbol's
needed range, using minute frequency 5, explicit aware start/end dates and
regular-session data. It adds no application retry loop. Request allowance
defaults to five calls and spacing to one second; both are explicit command
parameters. A cache hit, known captured gap or exhausted allowance causes no
new client initialization by itself.

The application attempt count **does not include** SDK retries or token traffic.
Transport-level collection metrics remain the previously deferred task. The
five-call default here is a batch-preparation allowance, not a change to the
existing live OHLCV worker's rolling-minute policy or a guarantee about total
HTTP traffic. Initial backfills should run outside active collection.

The CLI records per-symbol outcomes and continues after individual failures.
READY exits 0. INCOMPLETE or ERROR exits 2. A partially supported curve is useful
at its complete boundaries even when the entire preparation is INCOMPLETE.

Thirty-session Schwab coverage is **not assumed or established by synthetic
tests**. Actual returned candles determine readiness. Historical acquisition
requires authentication but not an open market. See the
[MasterBot preparation runbook](../runbooks/Prepare_Volume_History_2026-11-29.md)
for the initial MSFT command and opening-Uni batch form.

## Delivered scope and next integration

This increment supplies the reusable preparation function, persistent store,
single-symbol and opening-Uni commands, and read-only consumption on the
Indicators tab in both Real Time and Historical mode. A baseline becoming
available is picked up by the normal indicator refresh.

It does not yet schedule preparation automatically after the next-Uni handoff
or authenticate a background fetch on a chart-symbol change. Those entry points
can call the same preparation function after real historical coverage has been
checked. Missing history currently displays readiness information while the
existing quote collection, Hot admission and volume indicators continue.
The chart's current-session candles still come from its existing OHLCV worker;
historical reference preparation does not broaden that live collection scope.

No strategy/order actions, optimizer, alternate-membership simulator or provider
switching interface are introduced. Bounded studies of our own observations
retain the roadmap's D-031 constraints.

## Validation

Offline checks cover cumulative-before-median arithmetic, exact session/time
identity, missing versus zero bars, early closes, DST, retained source equality,
reuse and invalidation, clock ordering, explicit request limits, local-only
behavior, known-gap retry avoidance, serialized Dash callbacks and isolation of
history failures from the first indicator pair. Fixtures are synthetic and no
provider call or password entry is permitted by the workspace verifier.

The combined verification result is recorded in the experimental release plan.
Actual Schwab historical coverage and the third card's MasterBot desktop display
remain to be observed with the runbook commands; they are not claimed from
these automated tests.

### Implementation references

- `src/mb_market_data/history_stats.py`: catalog, source retention and preparation.
- `src/mb_market_data/history_preparation.py`: calendar, optional bounded fetching and batch reporting.
- `src/mb_market_data/indicator_core.py`: pure same-boundary ratio.
- `src/mb_market_data/overlay_indicators.py`: current-data and baseline compatibility.
- `src/mb_market_data/indicator_view.py`: third card and source/coverage details.
- [Schwabdev API reference](https://github.com/tylerebowers/Schwabdev/blob/main/docs/pages-raw/api.md): price-history request parameters.
- [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars): actual session schedules.

## December 3 — optional automatic next-session rollover

The operator accepted moving to automatic daily history preparation after the successful live eight-indicator and compact-display demonstrations. The existing history preparation code already detects uncaptured sessions, reuses immutable raw evidence, acquires missing ranges with one application-level request per symbol where supported, and builds the existing v2 reference for #1 and #5.

This candidate introduces the explicit daily launch option `--next-history-max-requests N` (1..1000; omitted means unchanged daily behavior). When the post-close child successfully publishes the next trading day's r0, it first writes its normal roster receipt, then uses that same authenticated client to prepare the actual next Uni. Only test seeds already in that Uni are prioritized, then published roster order; no extra symbols are fetched. The shared preparation uses an OS-owned per-data-root lock against concurrent manual preparation, one-second inter-request spacing, no new application retries, no extra password prompt, and an absolute close+45-minute history deadline. The original roster deadline remains close+15 minutes; the controller may extend the post-close child's lifetime only after a READY receipt belonging to the current owner and child. The existing credential-preflight policy is unchanged; authorization/backoff or owner cancellation stops optional history work rather than affecting polling or invalidating the published roster. The existing observed required-through horizon is later than the optional deadline; this is not a guarantee against provider authentication errors. No new provider calls while regular-session collection is active. Current-run `next-history-status.json` progress and separate `next-history-report.json` full results live under the originating day's state root. Incomplete history is reported separately from next r0 READY; an interrupted/limited run retains saved source generations and references, and a manual same-target continuation can reuse them. A daily request budget is per opted-in run, not a provider HTTP retry-inclusive cap. A small pilot budget (e.g. 50) is recommended initially; it may leave most of Uni unprepared, and is not a sustainable full-Uni rollover budget. Scale only after observing elapsed time, provider behavior, and coverage. No automatic repeated retries or intraday new-admission acquisition in this increment. The already-running December 3 controller cannot pick up this code without restart; do not restart it to add history. First automatic pilot is on an explicitly launched future session after offline qualification. Production and main remain unchanged.

The candidate adds 14 tests to the 403-test baseline (417 expected), covering bounded/borrowed preparation, shared lock, cancellation, exact published roster, cache reuse, independent receipts and optional history deadline. The existing controller and authorization regression tests should also be run in closeout-qa before a live opt-in. No claim of executed verification.

The controller-loop regression suite additionally exercises successful completion beyond the original roster deadline and history timeout with the published r0 preserved (two new runtime tests, verified separately in closeout-qa). The final candidate records and rechecks the published r0 content hash, and retains a verified current-invocation receipt across a transient read conflict.

### December 3 — MasterBot offline integration verification PASS

Operator reported 417/417 Overlay workspace tests PASS (10.189 s, zero failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, dashing environment, no real provider calls or production changes), followed by 46/46 tests PASS (5.887 s) for test_daily_runtime and test_daily_flow in closeout-qa. Implementation checkpoint `bc98ef1b575ac5bc0e3a777c1daecd89c311b66b`. Both requested suites passed, 463 test executions in total. Pandas emitted a timezone-aware Series.values future-compatibility deprecation warning; no test failure. Separate dedicated authorization-reporting tests were not reported as run in this verification. The existing roster deadline and independent history timeout controller scenarios are covered by the passing daily-runtime suite. No genuine automatic history requests or post-close rollover are established yet. Today's controller remains the previously launched implementation, unchanged. First future opt-in trial should use the proposed 50 application-level request budget, subject to operator launch, with separate history and r0 receipts. Intraday history preparation for genuinely newly admitted symbols remains the next development increment and must not be a prerequisite for the first post-close trial. No production/main changes.

## December 3 — optional intraday admission preparation

Independent of post-close next-Uni rollover. Explicit daily launch option `--admission-history-max-requests N` (1..40, requires shared membership controls; omitted means unchanged daily behavior). Proposed initial pilot N=10, at least 60 seconds between durable provider reservations. The separate owned child starts after opening/selection, reads only effective committed complete membership revisions in a read-only journal snapshot and compares with immutable opening r0. Only currently admitted symbols outside opening Uni qualify (including test-seed extras); tier-only promotions of opening symbols do not. Current Hot first, then Focus, then other eligible Uni. Recheck eligibility before a request; departed symbols are deferred. No repeated automatic requests after a result or durable reservation. Existing saved history is reused, and no provider client is constructed for cache hits. One lazy child-owned authenticated client using established private password handoff/auth lock; no additional password prompt. At most one missing-range acquisition per symbol. After the cap, local-only preparation remains possible. Fresh current-owner polling status must report all enabled collectors running with matching PIDs and no latest request errors/API pause; earlier isolated missing slots do not by themselves disable this work. This gate is not proof of unused provider capacity; intraday live qualification is necessary. Authentication failures, rate-limit responses and provider-call exceptions stop the optional service for the session; no automatic retries or restart. Per-session ledger reserves before calls and persists across owner/process restart; conservative reserved count can exceed confirmed application calls after interruption or cancellation, and SDK transport retries are unmeasured. The existing per-root history lock prevents overlapping manual and automatic history preparation. Stop/exit/owner loss and close-minus-60-second cutoff block new calls; the controller can retire a lingering optional child before post-close handoff without delaying r0. Same-controller collection resume does not restart this optional child after exit. No work inside the membership writer, no changes to quote or membership journals, no current-session OHLCV expansion, no routine intraday refresh of opening Uni. Separate status/ledger under the current day's `admission-history` state directory, and existing shared historical-reference catalog consumed by the viewer. Independent of the post-close flag; neither is required for the other. Candidate adds 13 workspace tests (430 expected) plus two controller-loop tests (48 expected for daily runtime + flow). Tests authored, not yet run. No changes to the running December 3 controller or main.

### December 3 — MasterBot admission-history verification PASS

Operator reported 430/430 workspace tests PASS in 11.066 s (zero failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, dashing, real provider calls false and production changes false), followed by 48/48 daily runtime and daily flow tests PASS in 6.945 s in closeout-qa. Implementation checkpoint `b02ae1b5dc5bf9d024ff145b8d3ad4cfc2c50659`. The test output ADMISSION HISTORY LAUNCH UNAVAILABLE: OSError is the deliberate injected optional-child launch failure, not an operational failure; that regression suite passed. Pandas4Warning remains a future compatibility finding. Both automatic history mechanisms have now passed their requested offline suites; neither has completed an actual automatic live trial. Operator clarified that the proposed 10-request admission limit would leave some new symbols without references if more symbols need requests, and confirmed understanding of the one-per-minute stagger and shared provider capacity. Proposed December 4 pilot: independent flags --admission-history-max-requests 10 and --next-history-max-requests 50 (target Monday December 7); retain collection health as the primary gate. These are temporary qualification caps, not full coverage. No new live trial authorized by this documentation note; operator launch remains required. Next development objective is the incremental all-symbol indicator engine, without waiting for the live history trial. Existing December 3 session and Overlay remain unchanged.

## December 4 — live automatic history pilot final receipt

Controlled partial-day late start (separate controller branch d6cf90e) did not prevent either optional automatic history path from running. Final controller receipt 16:02:32.607931 ET: admission-history STOPPED / CLOSE_CUTOFF / exit 0, reservations 10/10, ready 6, pending 0; prior 11:33:14 receipt confirmed 5 application calls and 4 ready/1 incomplete. Final actual application call count and reasons require ledger/status; reservations are not necessarily calls. Next published December 7 opening Uni READY, 569 symbols from 7,421 candidates, 19 quote requests, existing client reused, additional password prompts 0. Next-history worker PID 30176 returned INCOMPLETE at 16:02:30.688435 ET with 50/50 application attempts, 569 requested and processed, 45 ready, stop_reason null. The bounded automatic workflows executed, but full coverage was not the pilot objective and is not established. Read detailed next-history-report.json and admission ledger before judging individual incompleteness or changing caps. Today's full-session coverage audit cannot pass given known morning gaps; post-close roster publication is independent. No extra provider requests or production changes authorized by this receipt.
