# Isolated historical halt-price experiment

Base: accepted Overlay checkpoint 5292f59. This is a diagnostic, not a viewer change.

- Read-only inspection is the default; it inventories recorded daily Nasdaq receipts,
  existing shared-history and live OHLCV cache references, and the selected symbol's
  valid real-time quote observations.
- Explicitly acquire a dated Nasdaq historical RSS snapshot with --fetch-nasdaq.
  Retain the raw XML and normalized records independently of daily receipt history.
- Explicitly acquire the requested day's one-minute Schwab history with --fetch-minute.
  Request midnight through the identity-matched regular close, extended hours enabled,
  so an opening halt may have a preceding premarket price. One application call;
  no application retry. Retain raw response, times, request parameters and SHA-256.
- Repeat the default inspection to reuse both experiment bundles offline.
  Output is outside the data root. Existing bundles are not overwritten.
- The response is reported as returned: no filling of absent minutes and no synthetic
  quotes. A positive-volume minute wholly within a halt is a finding, not an
  assumption of market behavior. The start-minute close is a retrospective estimate
  only; a candle containing the reported resumption cannot anchor that halt.
- A preceding positive-volume close can be stale; report its age. Do not promote it
  to a definitive halt price. A retrospective Nasdaq record does not establish
  a real-time first-received timestamp; only saved daily receipt evidence can.
- Frequency is the requested frequency, not a guarantee that the provider honored it.
  Inspect timestamp spacing and gaps; do not use this diagnostic as a production
  chart data source or substitute for a journal audit.
