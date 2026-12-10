# Fractional candle-volume calculation boundary (2026-12-10)

Base 9f24d1b. Preserve existing eight indicator definitions, quote polling,
whole-share Schwab cache behavior and indicator database schemas.

## Numeric contract

Native Massive AM/REST minute volumes and five-minute rollups retain integer
microshares (one unit = 0.000001 shares). The common input accepts validated
CandleInputBar records with exact microshare quantities in addition to legacy
OverlayCandle whole-share records. Prefix sums and regular-session subtraction
are integer arithmetic, including mixed normalized records. No rounding to
whole shares or subtraction of large binary floating-point totals.

Publication still uses the existing JSON/SQLite numeric int/float contract.
Publish integral share counts as integers. A fractional share count is a
finite float only if its shortest decimal representation exactly recovers
the six-decimal input. For a quantity beyond that precision, mark the
result unavailable explicitly, not rounded. The binary float is not an
exact decimal representation; turnover percentages and ratios remain
floating-point calculations, as before. The native evidence is the exact
record. No SQLite schema change or existing journal migration.

Legacy whole-share counter validation (including #1 raw, #3a, #4a) and
shares-outstanding validation remain unchanged. Fractional candle results
are eligible for #2/#4 turnover and #5 with a matched reference. The
PreparedBaseline median already accepts finite numeric values, including a
half-microshare median of 30 sessions; #1 and #5 tests verify fractional
denominators. Future historical preparation must sum exact microshares and
compute the median before a checked numeric projection. This change does not
implement that ingestion or change legacy Schwab history policy.

Massive FiveMinuteEvidence.to_indicator_input now supplies normalized exact
microshares. The previous whole-share bridge remains for compatibility,
not as the intended feed. The candidate provider/volume basis is not live
qualified. Manifest/receipt retention, gap coverage proof, durable native
acquisition, prepared historical references and live indicator/GUI
integration remain subsequent work. The sealed candle-series writer/reader
accepts fractional numeric results and retains provenance without a schema
migration; the existing Schwab-only live runner is not a Massive transport.

## Acceptance

Run call verify_overlay_workspace.cmd in the existing consolidated dashing
checkout. Expected 636 tests (630 + 6). New tests cover precise fractional
prefix/subtraction, whole-share compatibility, ratios and fractional
reference medians, source correction and sealed SQLite readback, native
adapter bridge, receipt gates, unrepresentable-result refusal. Existing
regression tests remain. Actual test execution pending. No provider calls,
credentials, dependencies, subscription, or production changes.
