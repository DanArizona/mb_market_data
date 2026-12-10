# Incremental quote indicator engine — first offline increment

## Scope

December 4, 2026. Continue the accepted all-symbol engine objective without changing running collection, Overlay, authentication, historical acquisition, or production. The initial common explicit active target set consists of the unnormalized rolling quote-counter volume and Range, pRange and nRange. Reuse the existing calculation definitions, input eligibility, freshness allowances and range finalization. The existing selected-symbol full-prefix path remains the comparison reference. Normalized #1 still needs the dated historical daily candle median; this increment does not claim to implement its all-symbol baseline integration. #2–5, whole-session quote-counter variants, persistence and continuous publication remain separate.

## State and update semantics

- Consume complete schema-v2 membership/acquisition events in the existing causal replay order. Reject duplicate/out-of-order events and incomplete membership revision sequences. Validate acquisition/row identities before modifying affected symbols. This is not a replacement for the journal audit or a live-tail adapter.
- Track each admitted symbol separately. Membership identifies the currently active roster; retain compact prior state through demotion and re-admission, including delayed outcomes from earlier revisions. Do not replay all symbols for each acquisition.
- Counter receipts are sorted by receipt time, then acquisition availability and identity. Ordinary updates append; overlapping requests can insert earlier receipts. Retain the maximum supported rolling horizon (300 seconds) relative to the latest valid receipt plus the immediately preceding entire equal-receipt group. The retained predecessor is needed to reproduce the exact gap and equal-receipt-conflict policy. This bounds retained history by the sample density in that horizon (not a hard count under arbitrary identical-time inputs). A later old receipt may refine that window. Never clamp counters or infer unobserved volume. Full-day counter decreases remain the separate selected-symbol investigation.
- Price state retains the latest coherent OH(L) reference and latest eligible outcome key/reason. Allow provider revisions that narrow a range. Do not substitute chart-sampled extrema.
- Evaluation uses an explicit time at/after the last applied availability; time-only evaluation can age existing results without new observations. Backward seek rebuilds from the replay prefix. No scheduled stale-result publishing yet.
- Configuration allows an explicit common subset of supported targets. Share the same normalized evidence; range composition uses existing dependencies. Do not add a general graph resolver, tier-specific policies or per-tier scheduling yet.

## Verification

12 synthetic test methods added to the existing 430-test workspace verifier (442 expected). Compare entire rolling-window and range result records against existing selected-symbol full-prefix evaluation at successive cutoffs, including all supported rolling durations, overlaps, conflicts, gaps, provisional opening, staleness, revised price references, late admissions, demotion, target selection and a 600-symbol fixture. Bounded-state check exercises 1000 successive observations. No provider calls, live writes or new history requests are required. The source refactor extracts shared input normalization and range finalization rather than changing the accepted arithmetic/quality policies. New tests are authored, not executed on MasterBot yet.

## Next

Run the workspace suite. Then integrate normalized #1 with explicitly supplied/updated validated dated references and measure one-pass saved-journal processing, including agreement against full-prefix selected-symbol results at selected checkpoints. Follow with derived-series retention and a read-only continuous worker only after performance/correctness evidence. The separate automatic history pilots remain independent. Tier-based activation remains an accepted future option.

## December 4 — initial state verification and normalized engine increment

MasterBot reported 442/442 workspace tests PASS (13.050 s, zero failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, no provider calls or production changes) at `179fe3432e0ef81e5a034a8853cccc13fc393421`. This validates the initial state, rolling numerator and price-range implementation on the synthetic suite, not actual journal throughput.

The next increment adds normalized #1 to the common active targets. Shared pure history-reference validation checks symbol, session, 30-session lookback, provider/basis, version and schedule. Compile only the full-day median point and its quality/provenance into each symbol's compact state; no provider lookup or per-quote disk access in the engine. Missing/mismatched/incomplete/zero references preserve their existing statuses; shortened target still lacks a full-day point. The normalized target enables its rolling prerequisite even if the raw target is not independently displayed. Explicit history-reference updates (including invalidations) advance the causal watermark; rebuild rather than evaluate before an installed replacement. Live-mode normalization additionally checks recorded preparation time. Historical mode uses the retrospective prior-session reference model, not an assertion of actual original live availability. Future live integration must deliver reference updates in causal order and implement a bounded catalog-change observer; neither automatic live reference reload nor continuous derived-result publication is implemented here. The selected-symbol normalization shares the same pure adapter to preserve accepted semantics.

Six additional synthetic tests (448 expected) exercise replacement, invalidation, future preparation time, identity/coverage/zero and shortened-session checks, dependency activation, and one-pass probe comparison. Tests authored, not yet executed. `probes/inspect_incremental_quote_engine.py` requires the exact inactive finished daily plan; uses read-only SQLite connections for replay and existing local history lookup. Processes every committed replay event and affected quote row, reads each symbol's currently retained dated history once on first admission (no acquisition), and compares complete rolling/range/normalization results, median point and tier against the existing selected-symbol full-prefix path at sampled event boundaries and final prefix. Reports counts, coverage, mismatches, peak retained counter-sample count, quote apply/evaluate timing, separate membership/history/replay/oracle timings and end-to-end wall time. Counter-sample count is a retained-state measure, not process RAM. A PASS with no numeric normalized comparisons does not qualify numerical normalization; that coverage is explicitly reported. No output artifact is written, no history/journal modification is intended, and no live collection effect or persistence qualification is inferred. Use a saved December 3 session only if its final receipts establish completion; otherwise use a previously finished session. No changes to today's controller or automatic history pilots.

## December 4 — MasterBot synthetic and actual saved-session qualification PASS

Operator ran 448/448 workspace tests PASS (26.516 s, no failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, dashing, no real provider calls or production changes) at `c05553f3c6da3d10d2f35f937e22bc2fd6caaec6`. The read-only incremental-engine probe against the finished December 3 daily journal also reported PASS. It consumed 11,835 events (148 membership revisions and 11,687 quote acquisitions), 871,261 observations and 871,904 affected-symbol evaluations, tracking 596 distinct symbols, all active at final prefix. At 13 checkpoints for each of MSFT, INTC, NVDA, RETO and BNAI, all rolling, range, tier, daily-reference-point and normalized result records matched the selected-symbol reference; zero mismatches and zero uncovered comparison symbols. All 65 checkpoints had numeric raw rolling and range comparisons; normalized numeric comparison was demonstrated for MSFT, INTC and NVDA (39 checkpoints). The other 593 of 596 symbol lookups had waiting reference quality; only those three had ready reference quality. This is retrospective history, not reconstruction of original live availability. Normalized evaluation statuses: waiting 590,515; unavailable 246,364; partial 90; ready 34,935. These are evaluation counts (including membership changes), not unique symbols or a provider-failure count; unavailable reasons were not grouped by the probe. Do not equate unavailable with missing history or API errors.

Timing: journal iteration 37.198074 s; history load 0.410990 s; quote engine apply + evaluate 28.608915 s; membership engine 0.023523 s; oracle update 0.352141 s; comparisons 5.864620 s; total wall 72.528356 s. Maximum observed per-acquisition calculation 0.022937 s; 30,454.18 observations per engine second. Regular-session average recorded input rate about 37.23 observations/s; ratio about 818 times average rate in this offline measurement. This is not a concurrency benchmark or a guaranteed live latency bound. Peak retained counter samples 13,180, final 12,621; peak count ~1.51% of total observations, not process-memory measurement. Exactly 596 history lookups, one per tracked symbol; sparse ready-history coverage means full-Uni reference-loading cost has not been qualified. No provider calls, journal writes or history writes reported. Live impact, actual RAM and persistence remain untested. The saved-session indicator probe is not an independent journal audit or verification of Schwab measurement accuracy.

Next: retain versioned derived indicator time series in a separate local store, initially against saved evidence; measure persistence throughput and storage cost, enforce deterministic restart/replay identity and preserve raw evidence. Then qualify a read-only live incremental consumer with bounded reference reload and freshness updates. Current-session candle acquisition for all symbols and tier-specific target activation remain separate. No change to daily polling or automatic-history pilot schedule.

## December 4 — derived indicator-series persistence candidate

The operator approved a separate database for persistent indicator time series. This increment is deliberately a finished-session offline materialization, not a live worker. A new SQLite generation is created in the development checkout's `output/indicator-series-qa` directory, never in the original quote journal or historical-reference database. Each generation binds one session, exact source journal/plan file hashes (including a retained nonempty WAL when present), the implementation-file hashes, the active indicator definitions/versions/units/dependencies, rolling-window parameter and retrospective saved-reference policy. Source identity includes the journal path; the logical generation checksum excludes the output filename and elapsed/physical SQLite layout. The original source file hashes are checked again before sealing. History references are fixed individually on first symbol admission in this replay; their compact median/coverage/provenance payloads are retained. This is not an atomic historical-catalog snapshot or a reconstruction of original live reference availability. A changed reference or configuration needs a distinct generation.

The series store retains each configured result for every affected-symbol evaluation, including Waiting, Partial and Unavailable and their NULL values, reasons and separate data-through timestamps. Five targets initially: rolling raw numerator, normalized #1, Range, pRange, nRange. Store event identity, causal evaluation time, highest membership tier, exact definition and quality. Integer shares and floating-point outputs remain distinct SQLite types (signed zero is normalized). One event table shares the timestamp/provenance across multiple results; series keys support ordered symbol/indicator and inclusive evaluation-time range reads. Repeated reasons are dictionary-encoded; bounded transactions use a separate SQLite writer. No implicit filling, deduplication of unchanged values or resampling. At the December 3 observed 871,904 evaluations, five targets imply 4,359,520 result rows, subject to matching replay counts. Future indicator selection and retention policies are separate decisions; no extrapolated disk-size or live throughput guarantee yet.

A generation starts BUILDING, seals counts and per-series/event/reference digests, then reopens read-only to verify every stored result against the digests computed during writing. Only after successful verification is it marked COMPLETE. Public readers reject incomplete generations. Existing output files are never overwritten. A failed build remains incomplete, with restart by independent rebuild rather than in-place continuation. Optional comparison of two complete generations verifies the prior file and compares logical checksums; matching input and configuration should yield matching checksums. This is content-consistency evidence, not security authentication. A bounded read interface reconstructs stored IndicatorResult records without recalculating quotes. No timer-only freshness points, live history replacement, automatic persistence, or UI integration yet.

Verification candidate adds 11 synthetic tests (459 expected workspace tests), including complete readback of exact numeric/NULL values and metadata, time ranges, independent rebuild/parameter identity, incomplete/duplicate/missing-event rejection, changed reference and rolling-window rejection, non-overwrite and corruption detection. New code has not been executed on MasterBot. The CLI `probes/persist_indicator_series.py` requires the exact inactive finished-session plan; it uses the existing read-only replay and history lookup paths, creates only a new isolated derived database and reports count/checksum, storage bytes, stream/engine/write/commit/reopened-verification/read times and selected-series sample readback. A genuine saved-session run and repeat-generation comparison remain pending. Do not change today's controller or polling to run this qualification.

## December 4 — actual indicator-series materialization PASS

MasterBot verified 459/459 workspace tests PASS (13.054 s, no failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, no provider calls or production changes) at `10c5c26e08399552ea7885beb3020586f26606f9`. The first finished-session persistence trial against December 3 also reported PASS: 11,687 acquisitions, 148 membership events, 871,261 observations, 871,904 symbol evaluations, 596 symbols and 2,980 series. Expected and actual points 4,359,520. All history coverage/status counts match the preceding incremental probe. Output in the QA checkout: `output/indicator-series-qa/2026-12-03-N60-20261204T100403-f657b868.sqlite3`. Database size 190,504,960 bytes (190.5 MB decimal, ~43.7 bytes/result including database metadata and indexes). At 252 comparable sessions this would be approximately 48 GB/year for these five targets, not a forecast for future indicators. All rows digest verified, source unchanged, no journal/history writes and no provider calls reported. Generation SHA-256 `4c8964183d9c02e4c90fbe69fa7bdbf1ddaea6530695712ac3982205076a625d`; events SHA-256 `f5c05ebe0e9b77070345603a207a38824bf4789ab33a35f5aabd75e1f2fa11f2`; references SHA-256 `6dde340cb51a226244776fd031ffeab93d05212d89210c35b4eb207304abc88a`; series SHA-256 `251f0909df17fd39d28de3b3df020799fe1f917989afa6552d667c70522da25a`.

Direct readback: MSFT 11,688 points per target; RETO 11,614. Last evaluated acquisition 15:59:58.281940 ET, r147 Hot, matching data-through time. MSFT rolling raw 315,022 shares, normalized fraction 0.0256772492473831 (2.5677249%), Range 1.0206034317790418%, pRange 0%, nRange 1.0206034317790418%, all ready. RETO rolling 49,164 shares ready; normalized NULL waiting (no reference); Range 259.27382753403936%, pRange 185.42612203731719%, nRange 73.84770549672214%, all three ready. Retain quality gaps rather than invent numerical values. This is a fixed retrospective generation, not original live persistence.

Timing: journal iteration 35.269074 s; engine 36.780739 s; history 0.248872 s; persistence 108.381477 s (includes 205 transaction commits counted by writer, commit time 12.878347 s reported separately); stream 180.724762 s; source checks 0.634741 s; seal/full readback 15.340939 s; selected series read 0.501001 s; total wall 197.249649 s. About 40,224 points per persistence second vs ~186 per regular-session second; offline headroom only, not a live concurrent latency or disk/RAM guarantee. Complete generation rerun comparison is still pending (logical_generation_matches_comparison null); synthetic deterministic-rebuild test passed. Next perform an independent full-session rebuild with --compare-db against the first completed database, using the same code/input/reference identity. Do not overwrite/delete the original. If references or physical source hashes changed, inspect identity difference rather than silently declare nondeterminism. Then design incremental live persistence with restart and reader visibility semantics, including causal history-reference updates and stale-result transitions; the offline sealed-generation writer is not a live writer. No production changes.

## December 4 — independent full-generation reproducibility PASS

MasterBot independently rebuilt the finished December 3 N60 indicator generation using the previously accepted persistence implementation. New output: `output/indicator-series-qa/2026-12-03-N60-20261204T101000-c286f5fd.sqlite3`; compared to the original `2026-12-03-N60-20261204T100403-f657b868.sqlite3` using --compare-db. Result PASS, logical_generation_matches_comparison true, all_rows_digest_verified true, source_unchanged true. Both completed databases contain 11,835 events, 871,904 evaluations, 4,359,520 points, 2,980 series and 596 symbols and occupy exactly 190,504,960 bytes each. All four logical digests match the first trial recorded above, including overall generation SHA-256 `4c8964183d9c02e4c90fbe69fa7bdbf1ddaea6530695712ac3982205076a625d`. The previous generation was read and verified, not overwritten. Readback MSFT values, status counts and causal boundaries match. This establishes logical reproducibility, not a claim of byte-identical physical database files.

Second run timings: journal iteration 32.521461 s; engine 31.692782 s; history 0.242489 s; persistence 100.036432 s; stream 164.533074 s; 205 commits, 12.092022 s commit time; source checks 0.614892 s; seal and full readback 14.204883 s; selected-series read 0.247389 s; total 193.744980 s (includes prior-generation verification). No provider calls, journal writes or history writes reported. The planned offline fixed-reference persistence qualification is complete. Live collection impact, concurrent reader/writer behavior, incremental restart/catch-up and reference changes during a session are unqualified.

Next proposed development: isolated continuous incremental consumer and transactional live indicator-series storage. First inspect the existing live journal reader/tail semantics and establish an explicit durable processing watermark and deterministic interruption/replay policy. Account for delayed availability, recorded membership effective times, reference changes and timer-only quality changes without exposing future observations or silently substituting a retrospective historical baseline. Readers should see committed results while collection continues; the live writer must never write the raw journal or make provider calls. Do not repurpose the immutable completed-generation file as a live append target. Qualify restart and catch-up offline before a controlled live demonstration. No changes to current controller or historical preparation pilot by this documentation update.

## December 4 — isolated live indicator pilot candidate

Operator approved proceeding toward a live trial today, independent of daily collection and both automatic history pilots. The dedicated controller worktree `mb_daily_history_qa_20261204` is detached at `79c80c8616df6787d4150af3b6607ace0ecf24ca`. Plan-only preflight PASS: December 4 09:30–16:00 ET, December 7 next session, opening proposal from December 3, opening hash 50c628c8cd17397a6f8cd2587c36457c9ce4e371a688f0cd3c20bd9cc9651a48; interleaved cadence, MSFT/INTC/NVDA Hot seeds, shared membership and Nasdaq admissions, selected OHLCV budget 5/minute, admission history 10 and post-close history 50 application requests with 45-minute post-close window. No credential prompt or start. Do not pull changing code into that fixed controller checkout. No full December 3 journal-audit result was supplied in this preflight.

Experimental candidate uses `probes/run_live_indicator_series.py` with the exact saved plan and a separate local database `output/indicator-live-qa/YYYY-MM-DD/N60.sqlite3` in the development checkout. The operator starts it only after offline verification and healthy polling, in its own foreground dashing CMD. Ctrl+C stops only this process. No provider client, collector, control command, additional API acquisition or raw journal/history writes. OS operation lock scoped to the derived file, new-file-only start, explicit --resume of same source/implementation/configuration. WAL and FULL synchronous, complete batch transactions (up to 16 source events in pilot), committed event ledger and result rows with exact definition identity, data-through time, tier, quality/reason, and actual processing observation time. Separate application ID and schema from the accepted immutable offline databases. Read-only inspection can retrieve committed series while the writer runs; independently queried series need not share a single inspection cutoff.

Source reads a coherent SQLite mode=ro/query_only transaction, lightweight header identities, validates schema/session/r0 hash and the processed prefix, obtains only the next bounded complete batches and cadence metadata. The source lacks an exact durable commit-sequence field, so the pilot delays the completion/effective-time frontier by 10 seconds, checks the entire processed header prefix each scan, and fails closed if a newly committed event sorts before it, disappears or changes. The delay reduces but cannot eliminate that risk; no silent skip or automatic destructive repair. No full raw-journal audit. Source BUSY/locked retries in the optional reader only. At catch-up the process yields between batches, and at the delayed edge polls roughly every two seconds. Normal completion after close+120 seconds when delayed prefix drained; explicit close+10-minute failure cutoff, not proof all source workers finished. Source plan digest is checked each refresh. Failure status and retained durable database support inspection; stop only the experiment if collection health degrades.

Reference policy deliberately differs from retrospective offline qualification. At the caught-up edge, rotate bounded local reference lookups (up to eight per refresh, cooperative 0.5-second budget after at least one lookup; one lookup may take longer). New members and opening test seeds prioritized, with Hot/Focus ahead of Uni among newly discovered symbols. Install only at an affected-symbol event whose evaluation time is at or after the actual reference read and preparation time. Persist the exact accepted lookup payload/error and its read timestamp in that transaction. Initial catch-up before observing references is conservatively missing normalized denominators, even if pre-open historical data may now exist; do not backfill prior live points. On restart replay committed events and stored reference update schedule, not newly looked-up baselines, and compare exact logical results including every stored point before appending. Refresh resumes once caught up; changes while the consumer is stopped may only become visible upon a new successful lookup. Bounded refresh is not instantaneous invalidation, and an individual history read may be slower than its cooperative budget. Do not interpret event-time quality as present-time freshness: timer-only quality transitions and atomic multi-series live inspection, production integration, hard resource ceilings and continuous live plotting are deferred. Event processing age and backlog, reference lookup counts/errors, durable and verified counts are reported in the independent status file and terminal.

14 synthetic tests added (473 expected workspace tests): real temporary schema-v2 source tail, effective revision gate, late-commit and clock-reversal rejection, source identity, reader visibility across WAL write transactions, rollback/recovery without duplicates, stored result tampering, reference replacement and actual observed/prepared-time causality, configuration identity, immutable cadence updates, and worker-loop recovery/drain with transient read lock. Authored, not run on MasterBot yet. Require full offline PASS before considering today's live attachment; actual concurrent performance, catch-up duration, live refresh and restart qualification pending. No daily controller modifications or changes to its pilot schedule.

## December 4 — independent live pilot offline qualification PASS

MasterBot reported 473/473 workspace tests PASS at `f21a4e82feb87575d03d603a6bdbcc7300d5a352` (13.499 s, zero failures/errors/skips, Dash 2.18.2, Plotly 6.5.2, dashing, real provider calls false, production changes false). This accepts the candidate for a controlled initial live demonstration, not production release or verified live recovery/throughput. The dedicated daily controller checkout remains pinned at 79c80c8 and its plan-only preflight has passed. Controller launch remains an operator action before 09:25 ET selection; no credential prompt or start is implied by this record. Preserve existing polling priority. After collection is confirmed healthy, launch the independent pilot in its own dashing CMD from mb_indicator1_qa_20261201, with --plan-file naming the actual December 4 daily plan. Inspect backlog, event age, verified/durable event counts, reference errors and independently observed polling health. Use a separate read-only inspection command; once a stable prefix is established, a controlled Ctrl+C and explicit --resume may qualify live catch-up and continuity. Stop only the independent pilot on a finding or collection degradation; do not restart the daily controller for indicator changes. The previously recorded limitations (delayed prefix, fail-closed late commit, conservative actual-read-time history availability, event-time freshness, no timer-only quality publishing) still apply. Both automatic history trials remain independent. The December 3 full controller audit/replay remains outstanding in the supplied operational evidence.

## December 4 — live partial-session pilot and interruption recovery PASS

Normal opening missed; operator authorized explicitly labeled late partial-session collection. Controller checkout `mb_daily_history_qa_20261204` uses separate experimental branch checkpoint `d6cf90e5065468400924c09c49cfe90e5c4919d9` (see branch `experiment/daily-late-start-20261204`, runbook Late_Start_Partial_Session_2026-12-04.md). Controller PID 65264, first reported Uni acquisition 11:06:30 ET with 580 quotes; late ranking at 11:07:48, r1 READY/PUBLISHED and r2 confirmed 11:07:50.126030, effective 11:12:48 ET, 583/43/3. At 11:18:40 all three channels RUNNING and API AVAILABLE; missing slots 193/392/2350 include missed opening and startup gaps and cannot pass full-session coverage. Admission worker PID 39932 reported three ready of three reserved at this point. Independent monitor produced premature startup alarms while optional services deliberately awaited the late effective membership; record as a deferred late-start monitor correction, not a reason to restart collection. The late-controller 95-test regression summary was requested but not supplied in the conversation; live startup success does not substitute for it.

The independent indicator process launched from the original indicator development checkout; it did not depend on the late-start code. Initial catch-up 16/225 events then FOLLOWING 229/229, 90,410 points and 10.324 s event age. Later 488/488, 155,115 points, zero backlog and 10.166 s age. At 11:27:45 ET polling missing counts remained 193/392/2350, unchanged from 11:18:40. A transient membership-service alert at 11:27:24 appeared in earlier alerts; subsequent status RUNNING, causality unknown. This establishes limited observed concurrent health, not absence of all live impact.

Concurrent reader PASS: 619 committed events, 185,190 points; MSFT 602 points/target at 11:32:52.222457 ET, through 11:32:52.221459: rolling numerator 33,680 shares, normalized fraction 0.002745236061773028, Range 1.8255268042362733%, pRange 0.2642209848236787%, nRange 1.5613058194125946%, all ready. At 11:33:13 process PID 43920 FOLLOWING, 624/624 eligible events, 188,215 points, 585 active symbols, 11.134 s event age, latest batch 8.2 ms, zero reference errors and pending changes, 3,144 local lookups. Source committed count 629 (five not yet eligible). Membership revision 4, AGXI last Nasdaq promotion, service RUNNING. Admission history status 11:33:14: 5 confirmed application calls/reservations out of 10, 4 ready, 1 incomplete, 0 pending; SDK transport attempts unmeasured. MSFT normalized output establishes live reference consumption, not by itself the provenance of its latest reference. Inspect the admission ledger later for per-symbol outcomes and attribution.

Interruption/recovery PASS: last displayed before interruption FOLLOWING 820/820, 237,335 points, age 10.730 s. Operator restarted with --resume; exact termination method and last durable event number not independently supplied. RECOVERING 16/845 (40,815 points), then 656/848 (195,625), then FOLLOWING 851/851 (245,020), zero backlog and 10.821 s age, progressing to 925/925 (264,245), zero backlog and 10.155 s age. No reported recovery mismatches. Verified replay and resumption against the retained committed database demonstrated in actual live operation. Do not repeat interruption test today. User reminded us that Anaconda CMD windows do not reliably respond to Ctrl+C. Supersede earlier Ctrl+C operational instruction: develop explicit identity-bound stop request for independent indicator pilot; for a necessary forced-stop trial use only the exact validated process identity, never stop polling or an unrelated Python process. Do not pull or edit running checkout sources. Continue both active processes. Remaining evidence: partial-session end-of-day drain, recent-slot health through close, admission ledger details, post-close next r0 and automatic historical preparation for Monday. No full-day completeness claim, no main/production changes.

## December 4 — controller final report; automatic history pilots

Operator supplied the final controller receipt at 16:02:32.607931 ET, PID 65264, FINISHED_WITH_FINDINGS, explicit late/partial session under d6cf90e. Selection READY, r1 published, original r2 effective 11:12:48 ET. Final highest hierarchy counts 597 Uni / 59 Focus / 20 Hot. Uni 587 acquisitions, 193 missing, final slot 15:59:30; Focus 1149 acquisitions, 392 missing, final 15:59:50; Hot 6880 acquisitions, 2361 missing, final 15:59:58. All three worker exit codes 0, schedule_complete, final quote counts equal final tier memberships. Relative to 11:18:40 ET, missing counts changed by 0/0/11. Expected opening/startup gaps remain; not a full-session audit PASS. Full audit and deterministic journal replay still required; empty-roster skip totals must come from audit rather than treating acquisitions as all fulfilled slots. Membership, Nasdaq, admission-history and OHLCV children exited 0; OHLCV NO_SELECTION so today's report is not an OHLCV live-acquisition qualification. The independent indicator process's final drain receipt is not yet supplied; earlier catch-up, readback and restart demonstrations remain valid, not proof of end-of-day completeness.

Admission history STOPPED at CLOSE_CUTOFF, 10/10 reservations, 6 ready symbols, 0 pending. Final confirmed application-call count, per-symbol incomplete outcomes and local-only results require status/ledger inspection. Earlier 11:33:14 receipt confirmed five actual application calls, four ready and one incomplete. Do not equate reservations with actual SDK transport attempts.

Post-close next r0 READY and published for Monday December 7: 7,421 candidate symbols, 569 Uni, 19 quote requests, existing client reused, zero additional password prompts, worker PID 30176. Opening hash 27100e99ad862909991e3ebd1565539eed623cf1ac1c663870ec5e525befa1ee. Proposal under output/daily_universe_production/2026-12-07-from-2026-12-04/opening_hierarchy_r0.json. Next-history status INCOMPLETE at 16:02:30.688435 ET: 569 requested/processed, 50 application price_history attempts of 50 maximum, 45 ready, stop_reason null; same owner/worker. Detailed next-history-report.json retained in December 4 state directory. Successful execution of both bounded automatic paths and publication of next roster demonstrated. Full reference coverage not achieved; inspect detailed acquisition/reference status counts before attributing individual failures. No cap increase decided, no additional provider requests needed for closeout review.

Windows interrupt investigation: both Navigator launch tiles (CMD.exe Prompt 0.1.1 and adjacent anaconda_prompt 1.1.1) failed the isolated Python -I -S sleep Ctrl+C test despite default SIGINT handler. Same Python worked in ordinary cmd /d, including after manual dashing activation. In problematic window ENABLE_PROCESSED_INPUT was true and SetConsoleCtrlHandler(NULL,FALSE) restored KeyboardInterrupt. Installed Navigator utils/launch.py line 466 contains CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, consistent with inherited ignore-Ctrl+C; exact call chain not independently traced. Operator verified replacement desktop shortcut targeting C:\Windows\System32\cmd.exe /d /k call "%USERPROFILE%\anaconda3\Scripts\activate.bat" sea-green. Prefer ordinary CMD/manual activation or the verified shortcut for interactive Python; no Navigator/environment modifications. Explicit independent stop control remains desirable. Never assume existing Navigator-launched windows were corrected.

## December 4 — final journal audit, replay and independent indicator drain

Operator supplied completed journal audit, immediate replay and final live indicator status. Quote journal schema v2, nested-uni-focus-hot-v1, SQLite integrity ok. Audit FAIL solely for missing_poll_slots: Uni 587 acquisitions + 0 skips + 193 missing = 780 expected; Focus 1,149 + 19 + 392 = 1,560; Hot 6,880 + 119 + 2,361 = 9,360. Totals 8,616 acquisitions + 138 empty-roster skips + 2,946 missing = 11,700 expected. No acquisition observation row-count mismatches. Observations 347,322 Uni + 60,247 Focus + 91,572 Hot = 499,141, exactly all requested rows, all classified quote. No other audit findings; known late-start and additional gaps remain, not a full-session coverage PASS. Table rows poll_run 3, membership revisions 68, channel revisions 204, channel members 44,631. SQLite 267.3 MiB, evidence 1.1 GiB. All polling runs identified MasterBot build d6cf90e50654. Relative to 11:18:40, missing slots increased 0/0/11. Do not infer cause for eleven additional Hot gaps from temporal overlap with the indicator process.

Replay completed successfully: 8,684 events (68 revisions, 8,616 acquisitions), 499,141 observations, 21.634 seconds; sequence SHA-256 4dfe6e2321dc540c37129018ab4f9b1d288be9f7c00e553cc047d780d93a1edd. Event window 09:30:00 ET r0 through 15:59:58.242969 ET final acquisition; the opening event is prepublished r0, not evidence of morning collection. Final r67 597 Uni / 59 Focus / 20 Hot with all current members having latest quote results. 138 slot skips are not replay events.

Independent indicator process final receipt: ENDED_AT_CUTOFF at 16:02:01.200072 ET, PID 63784, database output/indicator-live-qa/2026-12-04/N60.sqlite3; source committed/eligible, durable and verified event counts all 8,684; backlog zero; 597 active symbols; last event exactly matches replay timestamp 2026-12-04T20:59:58.242969Z. Reported 2,498,905 indicator points, five calculation targets (499,781 symbol evaluations; 640 more than quote observation rows, consistent with membership-related evaluations). Reference lookups 61,141, errors 0, pending changes 0. Final batch 0.0263 s. Final event age 122.957 s reflects close-drain receipt timing rather than intraday backlog. No provider calls/raw journal writes reported. Live process drained through the complete collected partial-session source event stream after successful earlier interruption recovery. This is receipt-level completeness, not an independent full readback/numerical parity audit of the live output. No evidence of additional Uni/Focus gaps after 11:18; Hot gaps require separate attribution if investigated. Full-day live qualification with normal opening and detailed history ledger/outcome review remain open. No extra provider calls needed. Preserve raw and derived databases.

## December 8 — incremental shares-outstanding reference candidate

Base: accepted experimental GUI `7f6a7d9`, isolated indicator-input-state
branch. The operator agreed that shares outstanding ordinarily remains constant
during a session. Retain one immutable latest stated reference per tracked
symbol (value, availability time, acquisition ID and validity reason). Use
the existing selected-symbol quote-reference policy: absent/normalized-null
fields carry the last statement, explicit invalid counts invalidate it,
and valid later statements restore it. Non-quote outcomes do not replace it.
Compare availability time and acquisition identity, including simultaneous
cross-channel completions; receipt/trade timestamps and rolling-counter
eligibility do not change this separate reference rule. Repeated equal
statements refresh provenance, not the numeric dependency. No full-prefix
scan, provider request, I/O, or new persisted target. State survives membership
changes and resets with a fresh session engine. No changes to turnover formulas
or current live acquisition; future turnover calculation should be driven by
value/quality changes and volume updates, not every identical share statement.

Three synthetic tests add parity against the selected-symbol full-prefix
reference, missing/invalid/recovery, equal-time order, retained membership
state and fresh-engine isolation. The saved-session incremental comparison
probe also compares value and observation provenance and reports numeric share
reference coverage. Expected offline count: 543. New tests and saved-session
parity remain pending MasterBot execution. Implementation identity changes;
do not resume an older live derived generation under this new code. No main,
collector, production journal, credentials or provider changes.

## December 8 — shares reference qualification and cumulative candle input candidate

MasterBot reported 543/543 workspace tests PASS in 16.175 s at `5f950d8`.
The completed December 7 independent comparison passed: 11,876 events,
191 revisions, 11,685 acquisitions, 853,824 observations, 854,473 affected
symbol evaluations and 600 tracked/active symbols. Zero mismatches; all 65
shares-reference and range comparisons numeric, 55 numeric rolling comparisons,
39 numeric normalized comparisons. Five comparison symbols: MSFT, INTC,
NVDA, SUPA, FDVS. Engine calculation 29.182898 s, ~29,258 observations/engine
second; total 98.847664 s, history loading 16.736606 s (52 ready, 84 unavailable,
464 waiting for December 7 specifically). This is completed-session
retrospective evidence, not a live contention/persistence qualification.
No provider, source journal or history writes reported.

Next small isolated increment: compile a validated same-symbol/day five-minute
OHLCV cache once into integer cumulative-volume and returned-bar-count tables
from midnight through the saved regular close (193 boundaries for a normal
day; 157 for a 13:00 close). Constant-time boundary evaluation of the existing
overnight and regular volume primitives; no quote-loop candle scans. Preserve
missing-versus-zero, sparse omissions, unfinished and unsupported tails,
live receipt gating and historical modeled interval completion. Retain source
identity and receipt; source replacement builds new tables, never adds two
overlapping acquisitions. The pure component does not select sources, verify
an external projection, read/write storage, schedule input changes, alter
the live quote engine or publish results. Six synthetic tests compare against
the independent existing selected-symbol adapter, including all short-day
boundaries, normal-day receipt and stale-tail behavior, missing/zero data,
request coverage, corrections and identity/bounds rejection. Expected suite
549; execution pending. Later connect these inputs and the cached share
reference to the turnover definitions and the dated time-of-day median curve.
Continuous all-symbol OHLCV acquisition and persistence remain separate.

## December 8 — compiled cumulative history reference candidate

MasterBot reported 549/549 offline workspace tests PASS in 15.296 s at
`c93b0eb`, with no failures, errors, skips, provider calls or production
changes. The cumulative candle input component is accepted against synthetic
full-prefix comparisons; actual multi-symbol acquisition and persistence
remain unqualified.

Compile a matched dated PreparedBaseline into a direct index of the regular
session's completed five-minute boundaries (42 or 78 for the demonstrated
short and normal sessions), retaining the immutable baseline's identity,
coverage and preparation provenance. Keep the existing full-day median
adapter unchanged. Use the numerator's supported boundary for #5, including
a stale acquisition tail; no interpolation, no replacement of missing or
zero medians, and no assumption of a nonzero denominator at the open.
Preserve existing per-boundary 30-session qualification and result statuses.
Live evaluations additionally gate on the prepared timestamp; the caller
still owns observed reference arrival order. Historical evaluations use
the existing retrospective policy. Reject future numerator boundaries.
Source replacement compiles a new immutable index. Six synthetic tests compare
with the independent selected-symbol full-prefix adapter, including all
normal/short-session boundaries, partial/zero/absent/incompatible history,
preparation gates, stale numerators and replacement identity. Expected
555 offline tests, execution pending. No live engine, acquisition, or
persistence changes in this increment.

## December 8 — opt-in composition of continuous candle-based indicators

MasterBot reported 555/555 tests PASS in 15.209 s at `ab75762`, with
no failures, errors, skips, provider calls or production changes.

Extend the existing incremental quote engine with four explicitly opt-in
calculation targets: overnight turnover (#2), regular-session reported
candle volume (#3), regular-session turnover (#4) and matched cumulative
relative volume (#5). Preserve INITIAL_TARGETS and the current persistent
configuration allowlist. The existing five-target worker and store do
not acquire or persist the new targets. New candle source installation,
replacement and invalidation are explicit causal inputs; live installation
cannot precede the recorded receipt. Historical installation may model
completion using a retained dataset. Both candle and reference updates
advance the input watermark, never backdate later evidence, and retain
per-symbol state through demotion/readmission. No source discovery or
scheduling is added. Compute the two volume primitives once per aligned
boundary for a fixed source and receipt visibility. Reuse the latest
turnover result when volume result, numeric share count and validity
reason are unchanged; same-valued quote updates retain new reference
provenance without recomputing turnover. Relative evaluation similarly
reuses the latest result for the same volume and reference visibility;
replacement or invalidation clears the corresponding cache. Preserve
source and reference identities, quality and through times. This is a
small explicit dependency cache, not a general graph scheduler or a
change-only persistence policy.

Six additional synthetic tests cover full-prefix parity, corrections,
dependency reuse, target selection, history replacement, live receipt and
preparation gates, causal order, symbol/membership isolation and the
unchanged persistence boundary. Expected offline count 561, not yet run.
Next qualify against retained candle and journal evidence before designing
durable multi-input event ordering and persistent-series integration.
No production, provider, collection or existing storage changes.

## December 8 — integrated calculation qualification and saved candle probe

MasterBot reported 561/561 workspace tests PASS at `eef3b35` in 15.087 s,
zero failures/errors/skips, no provider calls or production changes.
Integrated #2–5 calculations and dependency reuse are synthetic-qualified.
No live scheduling or new persistent targets have been enabled.

The next candidate adds a read-only finished-session comparison probe:
`probes/inspect_incremental_candle_indicators.py`. Reuse the exact inactive
daily plan validation, read-only journal replay, and the existing historical
Overlay source selection (retained one-minute aggregation, saved live five-minute
cache, or shared native regular-session evidence; no splicing). Install retained
candle and history references once for selected tracked symbols. Compare exact
#2–5 results, volume primitives, share provenance, candle identity, median point
and tier against the independent selected-symbol full-prefix adapter at inclusive
five-minute boundaries, including the regular close. Missing numerical coverage
for any target overall gives INCOMPLETE; mismatches give FAIL. Report per-symbol
numeric and status counts and actual candle source/bounds/receipt. Native
regular-only evidence cannot establish overnight volume. Retrospective evidence
is not proof of actual live availability or equivalence of provider volume
measurement bases. The December 4 partial journal is suitable for this
calculation comparison but is not a full-session polling PASS. No journal or
history writes, no provider requests, and no persistent-series qualification.
Two synthetic probe tests added (563 expected); execution pending.

## December 8 — saved candle numerical qualification and isolated change-series candidate

MasterBot reported 563/563 offline tests PASS in 15.261 s at `e54479c`.
The December 4 finished partial-session comparison passed: 8,684 events,
68 membership revisions, 8,616 acquisitions, 499,141 observations. MSFT,
INTC and NVDA each had 58 compared five-minute boundaries after admission;
696 numeric #2–5 results, all ready, zero mismatches, no uncovered symbols
or missing target numerical coverage. The three retained extended-hours
historical one-minute acquisitions (aggregated to five minutes) each had
108 bars, request midnight-to-16:00 ET, downloaded after the session.
This qualifies agreement with the independent full-prefix calculation,
not equality of native five-minute and aggregated minute measurement
bases, full-day polling, or original live availability. No provider calls,
journal writes, history writes or persistence tested.

The operator accepted change-driven persistence for #2–5, preserving the
existing quote-event stores. First isolated offline storage candidate:
`indicator_candle_series.py`, separate MBCS application ID, schema v1,
new-file-only generation, bounded transactions, BUILDING/SEALED/COMPLETE,
read-only verification and logical digest of ordered event/point rows.
The driver must provide canonical input batches, source/configuration identity
and explicit evaluation time; equal-time events retain supplied order.
Record every supplied evaluation batch (including zero-change batches) in
the event ledger; only changed target records enter the point table. First
evaluation of a symbol stores all four targets even if unavailable. Publish
when the exact result (including status/reason/through time), tier, relevant
candle identity/receipt, volume dependency, share value/validity, or matching
historical-reference identity/point changes. Capture share acquisition ID
and observation time at publication, but do not treat repeated same-value
and same-validity confirmations as changes. Unchanged values are not
invented at intermediate times. As-of reader supplies the predecessor for
a chart window; it does not assert current freshness. Offline rebuild
rather than in-place recovery; full saved replay driver, evidence manifest
and live source ordering/recovery remain separate next increments.
Five synthetic tests added (568 expected), including exact point counts,
as-of reads, source/quality/tier changes, independent rebuild, changed
point detection and incomplete/existing-file safeguards. Not yet run.
No existing database format or production/collection/provider changes.

### December 8 — correct storage guard regression fixture

MasterBot reported 567 passing and one failing test out of 568 at
`cee0b2e` (15.680 s, no errors/skips/provider calls/production changes).
The failure at test line 716 was the expectation that writer.finish()
would reject completion after an earlier failed evaluation. The test
helper evaluated 09:29 before invoking writer.append; the engine rejected
that pre-watermark time, so the writer was never called or marked failed.
Correct the fixture by capturing a valid opening snapshot, advancing
the engine and writer to 09:35, then submitting the earlier snapshot
directly to writer.append. Require the specific ordering rejection,
failed writer state, refused seal, incomplete reader rejection and
existing-file protection. No storage implementation changes; same 568
tests expected, rerun pending. The previous checkpoint remains unqualified.

## December 8 — finished-session candle-series replay driver candidate

MasterBot reported 568/568 tests PASS in 15.113 s at `0cb3132`, with
zero failures/errors/skips, provider calls or production changes.
The corrected writer regression fixture and isolated storage module are
synthetic-qualified.

Add `probes/persist_candle_indicator_series.py`, an isolated completed-session
driver. Pin each selected symbol's exact normalized candle payload and
prepared historical baseline (or explicit missing/error outcome) in memory
and in generation configuration; input selection is once per symbol,
not a simultaneous catalog-wide snapshot. Preserve journal/plan and
retained WAL physical hashes and implementation identity; recheck the
inactive plan and source hashes before sealing. Apply complete source
events in causal order, install pinned inputs on first admission, evaluate
selected affected symbols, and add every completed five-minute boundary
through regular close. At a same-time tie, apply all source events before
the boundary evaluation. Persist the complete source/boundary event ledger
even when no selected evaluation occurs; retain state through demotion and
re-admission. Boundary evaluation includes tracked selected symbols, not
unadmitted symbols. Source publication hashes and explicit schedule policy
distinguish raw events from modeled clock boundaries.

Compare carried-forward stored results and tier at every boundary (including
absence before admission), with an independent closing as-of query; report
counts, numeric coverage, per-series publication counts and close readback.
Verify every logical stored row before COMPLETE. Optional --compare-db
verifies another completed generation and compares logical hashes; changed
inputs/configuration need a new generation rather than a forced match.
The replay does not claim original live reference or candle availability,
raw provider equivalence, or full polling coverage. No current-session
acquisition, history preparation, quote storage changes, live persistence
or production modifications. Four synthetic driver tests added (572 expected);
execution pending. Actual saved-evidence build and independent rebuild next.

## December 8 — completed offline reproducibility and Step 6A stored-series attachment

MasterBot reported 572/572 tests PASS at `a4c0727` in 15.692 s.
December 4 independent builds both PASS: 8,684 raw events plus 78
boundaries, 25,986 symbol evaluations, 103,944 candidate points, 540
stored, 103,404 suppressed (99.4805%), 3,346,432 bytes each. All 696
numeric boundary comparisons match; logical event, point and generation
digests match, generation SHA-256
`56d66cb492e7d24d4e358f15c7c4827f01130dde7e02a66730d8f5aa5ba4be45`.
First database `2026-12-04-20261208T170109-c4db8579.sqlite3`, second
`2026-12-04-20261208T171520-46f64f9d.sqlite3`, under
`output/indicator-candle-series-qa` in the indicator input QA checkout.
Each symbol has 2 overnight points (one numeric), 59 regular-volume
points, 60 regular-turnover points, 59 relative-volume points.
Source journal/plan unchanged, no provider calls or source writes.
Step 5D complete; logical reproducibility, not byte identity or live
qualification. Operator agreed to advance Step 6 before Steps 5E–5F.

Step 6A candidate: explicit optional completed offline candle and/or quote
generation attachment on the Historical Overlay (repeat
--stored-indicator-series once per file). Verify each generation's stored
rows and exact dated schedule, physical source journal/plan hashes and
path at attachment; reject duplicates, incomplete/live DBs, mismatched
sources, and rolling-window mismatches. Read selected immutable series
into a bounded LRU (12 series by default), retain evaluation time and
data-through time, binary-search inclusive cutoffs, and return a strict
predecessor for a window. Detect ordinary attached file replacement or
modification; no automatic file discovery or cross-date substitution.
Other calendar dates show no attached generation until explicitly
launched with their matching evidence. Add opt-in separate stored-as-of
diagnostic below existing calculated indicator snapshot on the Indicators
tab, using actual displayed symbol/cursor; no changes to charts or
default viewer behavior. Read-only Historical loopback only; historical
acquisition attachment and live modes are excluded for this increment.
No chart plotting/controls yet (Step 6B). Six new synthetic tests expected
(578 total), execution and desktop verification pending. Completed offline
quote generation for the same day is optional and not yet generated/
confirmed for December 4; the existing live-pilot file is deliberately
not a completed offline source. No collection, provider, production,
or existing database modifications.

## December 8 — Step 6A acceptance and Step 6B first stored indicator plot

MasterBot reported 578/578 tests PASS at `84698a1` in 16.565 s, no
failures/errors/skips, provider calls or production changes. Desktop
Historical Overlay attached the first completed December 4 candle
generation and displayed matching calculated/stored #2–5 closing values
for MSFT, INTC and NVDA. NVDA seek to 13:00 ET matched #2 0.0668750445%,
#3 135,300,281 shares, #4 0.56031922%, #5 1.1181942x. December 3 showed
no attached stored generation; returning to December 4 restored the
correct stored results. Step 6A complete.

Step 6B candidate: a separate optional plot panel on the Indicators tab,
single indicator selector populated only from explicitly attached targets
(default #3 if available). Do not alter Charts tab or existing calculated
summary. Plot stored publications only through the actual historical
cursor; regular-session ET date axis, cursor marker, one unit per plot,
#1 fraction converted to percent to agree with the calculated display.
Candle series use step lines, with clearly marked display-only held
endpoints and no new persisted points. Null publications break the curve;
quote-series indicators use actual sample markers without cursor extension.
Hover retains quality, actual publication timestamp, data-through timestamp,
tier and reason. Missing symbol/date/window gives an explicit no-data
message, no substitution or recalculation. Use existing theme preference
and separate callback, with no selector reset on seek. Existing default
viewer unchanged without an attachment. Four tests added (582 expected),
not executed yet: stored prefix/held endpoint, missing/date/window
isolation, quote percent units and real callback selection/seek. Desktop
visual/playback verification is Step 6C. The same-day completed quote
generation still needs creation for a full eight-indicator desktop trial.
No provider calls, production or collector changes.

## December 8 — Step 6B qualification and Step 6C desktop refinements

MasterBot reported 582/582 tests PASS at `e80704b` in 16.181 s, no
failures/errors/skips, provider calls or production changes. Operator
marked the initial six candle-plot desktop checks complete and supplied
annotated dark/light screenshots. The plot follows the saved series;
three requested appearance/navigation refinements: the light theme
header and seek input still use the dark operator-demo styles; add a
tier-filtered scrollable Find list; move indicator values/status/time
closer to their names with the selected plot alongside, rather than below.

Candidate uses scoped theme overrides for the global header/input
rules, the existing three exclusive membership browser tiers (Uni only,
Focus only, Hot), a read-only ticker-only AG Grid refreshed from projected
tier row data, and the existing shared symbol-selection callback. No new
membership action, acquisition path, or provider client. Tier filtering
alone never selects a different ticker. Reuse selection highlighting and
avoid replacing the ticker list on unchanged roster; initial tier follows
the displayed symbol when possible. Place existing indicator snapshot
and rolling-window control in a compact left column, existing stored
plot on the right, wrapping below on narrower available workspace.
The temporary stored-series diagnostic starts collapsed for matched
sessions and remains accessible; missing-date message stays visible.
No plot mathematics, storage or price chart changes. Three additional
tests (585 expected); offline and subsequent desktop confirmation pending.
Step 6C remains open for these refinements and the matching completed
quote-series attachment needed for the other four indicator plots.

## December 8 — Step 6C table-driven indicator selection and definition panel

MasterBot confirmed 585/585 regressions PASS in 17.728 s at `439e8c6`.
Desktop accepted the compact side-by-side layout, tier-filtered Find,
shared symbol selection, and dark/light themes. The December 4 N60 quote
generation `2026-12-04-N60-20261209T020440-ae3d784d.sqlite3` completed
with 597 symbols, 2,985 series, 2,498,905 points, 113,549,312 bytes,
110.139 s, all row digests verified, source unchanged. Generation SHA-256
`1bfd67c70d3f448fcd4f34a09cff7867ffe620b67d99f25a543994b0f9f2c3ed`.
Both explicit databases attached on desktop; the operator demonstrated
a quote-based Range plot for EVRL and requested removal of the crowded
radio selector, row-based selection, a concise indicator definition and
settings beneath the graph, and Charts-style hover formatting.

Candidate keeps the compact summary's five columns and auxiliary rows.
Clickable rows and keyboard-activatable inline buttons update one
client Store; a delegated asset listener follows replaced rows and
highlights the selection from the definition panel. Preserve the selection
through symbol/replay/date changes. Keep all table rows selectable,
including auxiliary #3a/#4a which have no persisted series; show the
definition and explicit no-generation message rather than substituting
calculated data. Move the existing rolling-window control below the plot,
show only for #1 or #1 raw, and leave it mounted when hidden. Fixed
parameters and formula text are presentation metadata; no computation
or storage definition changes. A mismatched window updates the
calculated snapshot but cannot change the stored series. Both graphs
share the exact translucent hover-label styling; wrap long reason
text in the indicator hover. Default viewer without a saved-series
attachment retains its existing layout and controls. Three new regressions
(588 expected); execution and actual browser selection/hover verification
pending. No source database, production or acquisition changes.

### December 8 — Step 6C shared SVG hover correction

Operator visually accepted the table-driven indicator layout, row highlight,
definition/settings panel, and moved rolling window in `a50ac7c`. Desktop
screenshots show the stored Range hover remains pale gray in Dark mode
despite identical Plotly hoverlabel settings. The Charts graph also has
a scoped SVG fill/stroke override in quote_dashboard.css that the stored
plot lacked. Extend the same selector group to the stored graph's hover
path and rect; retain both themes' existing variables, text styling,
indicator hover content, and all layouts and calculations. One additional
static regression verifies both graph scopes share the same SVG rule
(589 expected). This tests stylesheet wiring, not actual browser rendering.
The prior 588-test result was not yet reported; new offline and desktop
hover verification pending. No production, provider, acquisition or
persistence changes.

## December 9 — Step 5E live candle change-only materializer candidate

Accepted visualization baseline `920198a`: MasterBot 589/589 regression
tests PASS (18.172 s), table/definition layout and both chart hover styles
accepted by operator. Step 6 closed. No promotion to production. Dec 8
normal collection finished with 16 missing Hot slots only; audit integrity
ok, replay 11,747 events / 832,628 observations, Nasdaq 60 publications /
32 symbols, no missing Hot targets, duplicate episodes or failed receipts.
Dec 9 r0 ready 572 symbols; after-close preparation 535 ready and 37
unavailable with entirely empty historical sessions, zero unacquired
sessions. Dec 9 at 09:36 ET collector PID 35912 active on d6cf90e; 4 missing
Hot slots, Uni/Focus zero, Nasdaq recovered automatically on same PID.

Step 5E begins with the separate MBCL live change-only transactional
materializer in indicator_live_candle_series.py. Keep sealed MBCS offline
and existing MBIL quote-pilot formats unchanged. Fixed explicit symbol
selection for initial qualification; engine still applies all complete
journal events, evaluates selected affected symbols and every completed
five-minute boundary. No acquisition or symbol-selection sink. Retain a
ledger of journal identities, actual local candle/history lookup observations
including normalized payloads/errors, and clock boundaries. Process journal
events before input observations before completed boundaries at equal time;
fail closed on late evidence behind the combined frontier or missed clock
boundary. Input publication is at actual read-completion observation time,
not provider receipt/preparation time, including catch-up. Reject future
receipt, provisional bars, incompatible source/reference and wrong date.
Reuse versioned engine calculations and existing change-key policy; retain
quality/provenance changes, suppress repeated equal share statements.
Explicit candle invalidation records the read error in the ledger and clears
old input; result reports missing matching candle evidence. New-file-only
owner, WAL/FULL, 1..64 events per transaction, committed-only as-of reader.
Failure rolls back disk and poisons owner; do not reuse partial RAM state.
Eight new offline regressions, 597 expected; authored, not yet run.

Next Step 5E work: connect validated local LiveOHLCVReader/dated history
lookup and CommittedIndicatorSource in a bounded foreground runner. Merge
all eligible journal events with local observations and completed boundaries;
retain the exact journal prefix and stop on late commits behind the combined
frontier. No retrospectively installed inputs; coalesce unchanged lookup
payloads, bounded refresh and independent health/status. Test and measure
synthetic loop before attaching to active collection; OHLCV NO_SELECTION
means no candle data yet, not zero volume. Initial live pilot will consume
only evidence already captured by the existing collector; no extra provider
requests, no change to acquisition cadence or selection. Explicit recovery
and verification of the saved input/event/point ledger remain Step 5F.
The new candidate is a storage/causality foundation, not a running service,
not recovery-qualified, and not an active-session deployment.

### December 9 — Step 5E.1 PASS and continuous-worker candidate

MasterBot verified 597/597 workspace tests PASS (18.659 s, no errors,
failures or skips) at `8eeadfb`; no provider or production changes.
Step 5E.1 storage/transaction foundation accepted. Step 5E.2 candidate
adds independent foreground `probes/run_live_candle_indicator_series.py`.
Require exact matched daily plan and its configured live OHLCV evidence
root, explicit 1–3 symbols, distinct run ID and --live; plan-only default,
read-only --inspect-db. Outputs restricted to isolated checkout outside
daily data, exclusive new database/status, OS lock. Ctrl+C stops this
experiment only. No restart/resume of a retained database yet.

Use the existing bounded CommittedIndicatorSource, delayed 10 seconds,
16 source events/read. Release source transaction before derived writes.
Merge actual local lookup observations and clock boundaries into this
prefix. When a source batch is truncated, withhold local events at its
last timestamp until a later journal batch establishes completeness
through that instant; drained batches permit inclusive cutoff. Equal-time
journal events precede observed inputs, then completed boundary. Preserve
original source order, reject late commits behind source/combined frontier.
Append bounded batches with actual processing timestamps; fail closed on
integrity/persistence errors, retry source BUSY/locked only. Report durable
derived counts rather than possibly advanced RAM after rollback.

Read local saved OHLCV for explicitly selected active symbols every two
seconds after prior read completion, rotate one history lookup every
15 seconds (three symbols means at least 45 seconds between readings
of a particular symbol). Only refresh when caught up, never backfill
previous availability. Record each distinct observed payload/error with
read-completion timestamp, including missing/invalid evidence; suppress
identical reads but retain changes followed by reversals. Bound pending
changes at 128. Reuse LiveOHLCVReader's immutable-bundle validation and
memoization (same path assumed immutable), no provider client or
selection sink. History must match schedule and have been prepared by
observation. Finish local refresh after close+60s; drain at close+120s
with explicit close+10min failure deadline. No claim of raw journal
completeness, atomic multi-series inspect snapshot, hard resource limit,
or complete OHLCV coverage. Fixed small scope is qualification only.

Eight new synthetic tests (605 expected) cover split same-time journal
batches, inconsistent/late source events, observed-time and deduplicated
inputs, rotating history and future preparation, clock-only stale
transition, busy retry/close drain, nonmutating plan/inspect. Tests authored,
not yet executed. Next verify full suite and inspect actual plan-only
binding before any live attachment. Production collector and accepted
GUI unchanged. Step 5F explicit verified recovery remains pending.


### December 9 — Step 5E.3 PASS, live pilot attached, provider volume clarification

MasterBot verified 605/605 tests PASS (19.042 s, no failures/errors/skips)
at `8edad85`. Plan-only attachment verified December 9's exact journal,
configured overlay_ohlcv_live evidence root, INTC/MSFT/NVDA selection and
new isolated output/indicator-live-candle-qa/2026-12-09/pilot1.sqlite3.
Operator launched pilot1 explicitly with --live. Catch-up began at
16/796 eligible journal events, then FOLLOWING at 799/799 with zero
backlog. Later receipt: FOLLOWING 943/943, 21 persisted points, zero
backlog/pending input changes, 429 candle lookups and 18 history lookups.
These lookup counts are local reads, not API requests. No numerical
candle-based result or complete-day operation established by these
receipts. The earlier OHLCV owner reported NO_SELECTION. Do not infer
current owner/pilot liveness or numeric availability from old status.
Step 5E.4 remains open for concurrent readback, observed numeric changes
and current polling health. Existing selected-symbol acquisition is
sufficient for a small attended trial; broader scheduling is Step 7.
Step 5F recovery remains pending.

Operator supplied Schwab Trader API Support reply dated December 2:
quote totalVolume includes reported extended-hours and fractional-share
activity, resets approximately 03:30 ET; historical intraday PriceHistory
volume has a distinct full-lot/qualifying-trade basis. No guaranteed
real-time field reproduces the candle sums. Full technical summary in
Quote_Volume_Basis_Investigation_2026-11-30.md. Preserve separate bases
and existing eight definitions; operator wishes to continue current
plan and revisit Massive if performance warrants. Documentation only;
no code, live-process, data, authentication, or request-budget changes.
