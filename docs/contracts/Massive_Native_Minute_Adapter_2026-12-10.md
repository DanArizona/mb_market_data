# Massive native minute normalization — first offline adapter (2026-12-10)

Base main 4479896. Existing Schwab quote polling and candle calculations remain unchanged.
No Massive SDK installation, API key, network connection or subscription.

## Provider contract review

- AM stream: https://massive.com/docs/websocket/stocks/aggregates-per-minute
- REST bars: https://massive.com/docs/rest/stocks/aggregates/custom-bars
- Revisions: https://massive.com/knowledge-base/article/why-am-i-receiving-a-late-aggregate-bar-through-massives-websockets
- Fractional volume: https://massive.com/knowledge-base/article/why-does-volume-return-as-a-decimal-value-from-the-aggregates-endpoint
- Precision change: https://massive.com/blog/massive-now-returns-fractional-share-precision

Retain native minute OHLC and exact shares (integer microshares, 1e-6).
Parse raw JSON with Decimal. Use AM dv and REST v; do not use av/dav,
truncate to integer, or silently substitute the legacy integer v when dv
is missing. REST must request unadjusted minute data explicitly. The
candidate basis is not yet proven live-equivalent between transports.

## Offline scope

Parse actual-shaped AM arrays and complete per-day REST responses.
Retain raw frames, actual receipt, ordered revisions and identity.
A repeat replaces the prior interval; a complete REST range replaces
all prior bars in the range, including omitted formerly returned bars.
Do not infer stream coverage from elapsed time, a bar's arrival or silence.
Consume externally certified coverage; aggregate first open, max high,
min low, last close, sum exact microshares. No synthetic empty bar.
Receipt-order replay can reconstruct earlier evidence. This in-memory
ledger is not the durable collection service and does not itself validate
the external coverage proof. Only an external collector can do that.

REST parser requires complete single-page aligned same-day minute requests
with enough limit, no pagination remainder and matching identity. Collector
must check HTTP/request identity. No REST pagination driver or reconnect
logic is implemented. Day-level requests fit within the documented limit.
Live minute updates can be provisional and revised after completion.
Retain all source receipts; future collector must recover coverage on
disconnect and avoid presenting unverified tails as complete.

A lossless whole-share bridge exists for synthetic integral five-minute
totals. It explicitly rejects fractional totals. Fractional volumes are
routine in the current provider data, so the next required change is
fractional-capable indicator inputs, calculation/persistence and historical
references. Do not deploy the bridge as a general Massive indicator feed.
No current indicator definition or Schwab provider behavior is altered.

## Verification

Existing consolidated dashing checkout: call verify_overlay_workspace.cmd
Expected 630 (621 accepted plus nine new synthetic adapter tests).
No live provider access or actual Windows test execution claimed yet.
