# Common indicator workspace (2026-12-10)

Base: consolidated main 79644f9, exact tree qualified by 952 test executions.

Real Time and Historical now mount the same selected-symbol Indicators workspace
whether or not a completed stored series is attached. Keep the same eight main
rows, auxiliary rows, plot, definition panel, hover theme, and contextual rolling
window setting. A plot with no attached series states that explicitly; it does
not invent a time series from the calculated table. Historical stored plots still
read the causal stored prefix and preserve rolling-window identity. Real Time
uses the existing live refresh event for layout updates. Completed historical
catalogs remain prohibited in Real Time. No provider acquisition, credentials,
indicator arithmetic, stored schema, polling, or deployment changes.

Verification in the existing consolidated checkout, dashing environment:
`call verify_overlay_workspace.cmd` (618 expected: previous 616 plus two
cross-mode synthetic callback/layout tests; updated old default-viewer assertion).
Then inspect the Indicators tab in both viewer modes; #1 shows the rolling
setting, #5 hides it. No attachment must give an empty annotated plot, not a
fabricated series. Use local saved/synthetic evidence; no live OHLCV opt-in
needed. Prior stored Historical plots should still work. Actual test execution
and Windows desktop inspection pending. The historical inventory is preserved.

Next: provider-neutral indicator input contract, Massive adapter, and a live
series reader compatible with that contract. This change does not claim that
live stored-series plots are implemented. Existing Schwab candle pilots remain
optional and no new Schwab OHLCV development is required.
