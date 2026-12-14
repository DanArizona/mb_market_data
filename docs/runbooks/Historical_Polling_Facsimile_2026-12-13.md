# Historical polling facsimile — first seven-symbol comparison

This candidate is stacked on the qualified comparative acquisition candidate
57f3b3a (draft PR 21), not a production release. Uses the retained December 9
MSFT and December 4 GOVX/GSIW/AGXI/NTHI/JAGX/NCI evidence; no API requests,
credentials, new dependencies, simulated order execution, or journal writes.

## Verify

In mb_mainline_qa_20261210, closeout-qa:

    python -B -m unittest discover -s tests -p test_historical_polling_facsimile.py -v
    python -B -m unittest discover -s tests -p "test_massive_second*.py" -v
    python -B probes\probe_historical_polling_facsimile.py --market-data-root "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data"

Expected 10 new and 20 existing focused tests. Plan-only verifies each
pinned raw-response digest, prior request/receipt and comparison result,
retained reference and derived rows, and re-reads native minute sources.
Inspect matched, inactive, finished schema-v2 journals for both dates and
verify regular-session bounds. Inventory every recorded per-symbol outcome
whose acquisition completion falls in regular session, including failures
and invalid prices. An absent symbol or empty observation inventory is not
comparison evidence. Actual selected observation sequence is fingerprinted.
December 4 is partial-session; do not invent missing morning polls.

After review, add --run to the same command. Unique research output under
output/historical-polling-facsimile-pilot retains plan, exact decimal values
in per-symbol JSONL rows and result metrics. No original source writes.

## Timing and comparison definitions

Both aggregate resolutions become available at interval end plus a modeled
delay (default 2000 milliseconds each). Override independently with
--second-delay-ms and --minute-delay-ms, 0..60000. These are sensitivity
parameters, not measured live delays. Retrospective source revisions may
differ from what actually arrived live. Actual recorded acquisition
completion times supply evaluation times only. No synthetic membership
decisions, nominal cadence, order-book data or market-status inference.

Price: most recent available second close, absent before the first such bar.
Age means time since the source interval ended, not exact trade age.
Actual Schwab last price and total volume are selected only for real-time
successful quote outcomes. Recorded security status is a comparison label,
not a synthetic predictor. Actual trade age is reported when a positive
nonfuture trade timestamp is available. Compare exact prices, absolute
price errors, basis point errors, median/p95/max age by symbol and channel;
also compare prices grouped by recorded security status.

Volumes are integer microshares and regular-session reported activity only.
Second-only total accumulates returned seconds. Reconciled total accumulates
seconds until the corresponding native minute arrives, then substitutes
that minute's native total for the second subtotal already incorporated.
Late seconds still contribute to the second-only total but cannot double
count reconciled minute volume. A missing native minute is not replaced
with zero. Record signed reconciliation separately from new activity.
If the minute arrives before all its second bars, reconciliation includes
both the omitted activity and modeled delivery-order differences. It is
not a new trade or a proven measure of missing trades. Never distribute
reconciliation into preceding observations.

For volume comparison, use consecutive valid total-volume observations
within each actual channel. Invalid observations break the sequence;
skip equal-time pairs and actual counter decreases, reporting counts.
Compare deltas rather than absolute totals across providers (premarket
not reconstructed and source bases differ). Pair spans may vary and
overlap across channels, so do not sum across channels as a market total.
A reported cumulative zero does not certify absence of trading.

First phase assesses only price and reported-volume trajectories, not
indicator accuracy, historical Nasdaq timing, strategy viability, fill
prices, dynamic membership, or actual live latency. Price resemblance
does not establish executable liquidity. Later phases may join actual
Nasdaq receipts and evaluate indicators, with their own causal inputs
and coverage policy. The historical minute flat-file basis for the six
halt symbols is not independently REST-qualified.

No actual MasterBot test or journal read claimed at commit time.
