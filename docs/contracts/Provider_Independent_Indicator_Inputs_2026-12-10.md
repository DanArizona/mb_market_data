# Provider-independent indicator input boundary — 2026-12-10

Base main 5d9ad1a; first narrow computation-interface candidate.

## Direction

Schwab continues existing Uni/Focus/Hot quote polling, selection, and quote
shares references. Keep its committed journal and quote arithmetic unchanged.
The intended first new OHLCV adapter is Massive; retain the old Schwab
cache/history/worker paths without expanding them. No subscription,
credentials, provider requests or changes to the running collector.

## Contract

- Quote evidence still enters via committed journal events and carries receipt,
  acquisition identity and effective membership. No alternative quote feed
  is needed now.
- CandleBasis selects an exact provider + versioned volume basis for an
  engine session. The basis identifies aggregation, trade eligibility,
  adjustment and fractional-share policy; do not silently mix sources.
- CandleInputSnapshot provides canonical symbol and ET date, actual receipt,
  continuous certified five-minute coverage, ordered unique completed OHLCV
  bars, and a retained-evidence SHA-256. Reuse the validated neutral candle
  record (OverlayCandle); no transport or GUI needed to compute.
- Existing CumulativeCandleVolume arithmetic compiles both the old cache
  and new input. The engine installs a whole replacement, not an appended
  delta. Reject live receipts ahead of observation; invalidation is explicit.
  A fresh engine is required for a different candle basis. Unverified
  outages must not be certified as sparse intervals. Empty sessions remain
  unknown under the existing policy. Only whole-share volumes are accepted
  at this boundary for now; do not round fractional volumes silently.
- PreparedBaseline already contains provider, basis, target schedule, 30
  sessions, preparation time and evidence identities. Match it against
  the configured candle basis for #1 and #5. #1 remains explicitly mixed
  quote/candle basis. All indicator definitions and calculation versions
  are unchanged. Existing callers default to the old Schwab basis.

This is a computational seam, not a new production service. Existing
Schwab-only raw caches, history preparation, stored-series runners and
selected-symbol table path remain unchanged. No new-provider persisted
series, chart reader or history ingestion is claimed; subsequent work
must connect them and preserve receipt/version provenance. Do not use
legacy persistence paths for a new basis before their contract is extended.

## Massive adapter preparation

Official specifications reviewed:
- https://massive.com/docs/websocket/stocks/aggregates-per-minute
- https://massive.com/docs/rest/stocks/aggregates/custom-bars
- https://massive.com/knowledge-base/article/why-am-i-receiving-a-late-aggregate-bar-through-massives-websockets
- https://massive.com/knowledge-base/article/is-massives-stock-data-adjusted-for-splits-or-dividends

Proposed acquisition: minute aggregates streamed for selected symbols,
locally roll completed five-minute bars; REST backfill and history with
pagination and explicit adjustment. Stream repeats for an interval are
replacement revisions, not additive events; actual receipt remains distinct
from interval completion. Reconcile missing coverage after disconnect;
silence alone is not coverage. REST/stream may differ due to later corrections
and volume/adjustment semantics. Validate a common basis before comparing
current vs historical volumes; raw unadjusted is an initial candidate,
not a demonstrated compatible contract. Massive minute stream exposes
integer v and decimal dv; REST v is numeric. Determine matching volume
representation before the adapter declares a basis.

## Verification

Existing consolidated dashing checkout:
call verify_overlay_workspace.cmd
Expected 621 (618 prior + three synthetic alternate-provider tests).
Tests exercise existing calculations, same-basis reference matching,
receipt gates, replacement/invalidation, restricted coverage and #1
normalization with unchanged quote inputs. All prior regression tests
remain. No execution on MasterBot yet; no provider, production or desktop
changes. This step does not complete Massive integration.
