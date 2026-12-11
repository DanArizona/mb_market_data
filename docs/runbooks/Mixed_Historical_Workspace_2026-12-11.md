# Mixed Historical workspace attachment — 2026-12-11

Base 937e3ad, PR #18. Reuse the already qualified MSFT December 10 stored
quote and candle generations and raw single-day Massive REST evidence.
Explicit --massive-rest-evidence attaches a read-only normalized chart
projection, never a legacy Schwab cache. Rebuild and check the original
receipt/raw digest and manifest; match both completed series' pinned
symbol/date/provider/basis/source id/receipt. Require the exact inactive
finished session plan. No source writes, network, credential access,
subscription purchase, acquisition, or calendar integration. Actual
retrospective receipt remains retained; bars visible only at completion.
Replay end includes the scheduled close (including the final candle).

For the exact stored mixed symbol/date, primary table rows and #1 raw
use the same as-of publications as their plots; do not fall back to
Schwab OHLCV or a different reference. #3a/#4a remain separate calculated
Schwab quote auxiliaries. Copy and details identify the retained provider
basis. Unsupported rolling window is explicitly unavailable in both
table and plot. Other symbols have no Massive chart evidence, and no
matching stored mixed series. Existing ordinary Historical and Real Time
paths remain unchanged.

Offline suite: 665 tests. Then dashing:
python -u -B probes\dashboard_quote_observation_journal.py "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\output\quote_observation_journal_v2_api_opening_2026-12-10\2026-12-10.sqlite3" --overlay-symbol MSFT --massive-rest-evidence "output\massive-rest-pilot\2026-12-10-MSFT-7kyhcv8h" --stored-indicator-series "output\mixed-indicator-series-qa\2026-12-10-MSFT-5ab17daa\quote.sqlite3" --stored-indicator-series "output\mixed-indicator-series-qa\2026-12-10-MSFT-5ab17daa\candle.sqlite3" --port 8055

Verify Charts price candles and volume bars; Indicators #2–5 values at
close, #3/#5 plot agreement, earlier replay cursor (no future candle),
and unsupported rolling window if inspected. This is a bounded
Historical pilot, not fleet lookup or streaming qualification.
