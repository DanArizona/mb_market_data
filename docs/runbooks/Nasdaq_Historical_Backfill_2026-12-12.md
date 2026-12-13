# Nasdaq historical RSS backfill pilot

Base 994e95c. No changes to live collectors, membership, journals, credentials or trading. Historical halt-date captures only; resumption-date refresh and cross-day reconciliation remain separate future work. Retain all reason codes, calendar dates and symbols. Historical retrieval timestamps are not contemporaneous availability timestamps.

## Evidence so far

Operator reported December 9, 2026: 67 historical episodes, 62 matching recorded episodes, five historical-only (four after close, DSY after final capture), three recorded-only from prior ET evening. Apparent UTC date-filter issue deferred for production review. December 15, 2025: 54 episodes, no duplicate keys. December 11, 2026 resumption query: 96 records, nine cross-day episodes including LVWR. Full-year RSS completeness not established.

## Offline and plan-only gates

From checkout root in closeout-qa:

    python -B -m unittest discover -s tests -p test_nasdaq_history_backfill.py -v
    python -B probes\probe_nasdaq_history_backfill.py --start 2025-12-12 --end 2026-12-11

Expect 17 focused tests, no network; plan only must not create archive or send requests.

## Bounded real acquisition

Review Nasdaq RSS terms before archival use: https://www.nasdaqtrader.com/content/administrationsupport/agreementstrading/THRSSFeedTermsCond.pdf
Usage guidance: https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS

Only run if permitted and no other Nasdaq RSS client is active, including the production controller. Operator confirmation is not an automatic global process lock.

    python -B probes\probe_nasdaq_history_backfill.py --start 2025-12-12 --end 2026-12-11 --max-requests 3 --fetch --confirm-exclusive

Oldest first; 61 seconds before each request including first after restart. One HTTPS request per attempt, no retry or redirect. Output is output/nasdaq-history-backfill, separate from earlier pilots. Original response and normalized rows are hashed; atomic completion marker permits resume. Stop on HTTP, parser or integrity failure. Empty RSS is a successful query, not proof of no halts; near-boundary empty dates require independent review. A hard kill can leave backfill.lock; inspect owner and confirm no active process before manually removing it. Never remove evidence to force a retry. Rerun plan to verify completed dates. Do not start bulk acquisition until bounded trial reviewed. Do not run into market hours alongside production Nasdaq monitoring.

This pilot does not import previous captures, implement resumption-date queries, establish permanent archive rights, or establish completeness. No actual acquisition or MasterBot acceptance claimed by this commit. Do not commit downloaded market data.

## Repeated episode identity finding (2026-03-04)

Operator-reported full-range acquisition stopped at 2026-03-04 after 82 verified completed dates. Retained HTTP 200 raw response contains 41 source rows and 40 symbol/halt-start identities. CANF at 09:38:41 ET appears twice, reason codes M and T3, both with reported 11:00:00 trade and quote resumption. Neither row is discarded or treated as a separate confirmed halt. The response does not establish when the reason codes became known or their sequence.

The revised parser retains all source rows in order, including exact repetitions, and reports distinct episode identities, extra repeated-key rows and repeated-key groups. No canonical reason selection. Existing completed markers remain compatible and are verified without rewriting them. Other integrity and parsing failures still stop acquisition.

After offline verification, recover the retained failed attempt with no network:

    python -B probes\probe_nasdaq_history_backfill.py --start 2026-03-04 --end 2026-03-04 --recover-attempt 303f5e1b76df41bbada5361ec4de478b

Expected RECOVERED_LOCAL, 41 records, 40 distinct_episodes, one duplicate_episode_rows, one duplicate_episode_groups, zero network_requests. This is an explicit single-date operation; the original failure receipt and raw XML are untouched. The new capture references the original receipt digest and retains the original acquisition timestamps. Reprocessing time is separate.

Re-run the full-range plan; expect 83 completed, 282 pending, next 2026-03-05. Resume only after reviewing this gate. User elected to proceed with private research on their interpretation of the RSS terms; explicit archival permission was not independently established. Do not run alongside the live Nasdaq collector.
