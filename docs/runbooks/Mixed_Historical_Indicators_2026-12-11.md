# Mixed historical indicator replay — 2026-12-11

Base 0ce94ca. Combine one explicitly selected symbol and finished schema-v2
Schwab journal with actual matching Massive single-day and prior 30-session
pilot evidence. Reconstruct from retained original raw response and receipt
hashes, actual request identities, regenerated coverage manifests, and
recomputed baseline; reject differences from qualified retained results.
No acquisition, credential access, legacy history insertion or source writes.
Read the exact saved finished plan and require inactive owner and exited
workers. Replay every source event, materialize only selected-symbol quote
samples (existing MBIS format, optional explicit symbols config) and candle
change series with inclusive five-minute clock boundaries (existing MBCS).
Same engine, Massive candidate candle basis; exact original quote evidence
and actual retrospective receipt timestamps. Pin the same Massive identity
in both generations, disallow incompatible pair attachment. Read back the
quote records and candle boundary results; require numerical coverage of all
configured targets before PASS. The existing Historical Charts catalog opens
the two completed generations; no live proof or price-panel source change.
Quote #1 intentionally mixes Schwab rolling quote counter with Massive median.
Do not replace other-symbol evidence or infer original live availability.
This is a selected-symbol development replay, not a durable fleet history
lookup or automatic application data source. Original Schwab-only generation
defaults unchanged. Offline expected suite: 664 tests.

Then use closeout-qa and the actual retained evidence folders:
python -B probes\persist_mixed_indicator_series.py --plan-file "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\output\daily_session\2026-12-10\plan.json" --rest-evidence "output\massive-rest-pilot\2026-12-10-MSFT-7kyhcv8h" --history-evidence "output\massive-history-pilot\2026-12-10-MSFT-wt1qidp5" --symbol MSFT

Run only against inactive December 10 data; stop if finished-plan check fails.
Retain generated databases and result in output/mixed-indicator-series-qa.
Attach both databases using existing explicit Historical viewer flags after
PASS. Check provider labeling and actual visual behavior separately.
