# Normalized 30-session historical reference preparation — 2026-12-10

Base a24476f. Preserve the existing indicator definitions, quote polling,
history lookup API and existing Schwab HistoryStore. This module is a pure
preparation path from one selected, immutable normalized candle snapshot per
prior session. The existing exchange-calendar resolver can supply the
HistoryRequest schedules; fixtures supply explicit synthetic schedules.

## Semantics

Use exactly 30 prior trading sessions and matching provider/volume basis.
Require full certified coverage of each actual regular session, not merely
presence of a last candle. Incomplete, absent or entirely empty regular
sessions are unknown (no median with fewer than 30 contributing sessions).
An explicit returned zero-volume bar is evidence; an omitted interval in a
certified nonempty session contributes zero reported volume, not proven zero
trading. Exclude preopen and post-close volume. Preserve the existing
shortened-prior-session policy: use cumulative volume through the lesser of
the target time of day and the actual prior-session close. A shortened target
has no full-day 16:00 median; existing #1 rules remain in effect.

Accumulate integer microshares (legacy whole-share bars scaled exactly).
Take the sum of the two middle values for the median in half-microshares.
Only project to the existing numeric int/float field when the decimal
quantity is recoverable; refuse preparation on a nonrepresentable median.
The existing ratio arithmetic consumes that median. No new formula or
SQLite schema change.

The output is the existing PreparedBaseline, ready for
IncrementalQuoteEngine.update_history_reference. The request key incorporates
the normalized preparation policy rather than the legacy Schwab-specific
request hash. The source fingerprint commits the selected source identities,
coverage, receipts and regular-session microshare quantities, including
missing/empty/incomplete days. Selection and retention of the raw source
and coverage manifests are the caller's responsibility; no provider evidence
is fabricated. Do not insert these references into the legacy Schwab-only
HistoryStore. A newer corrected source produces a new fingerprint.

## Qualification and next integration

Run call verify_overlay_workspace.cmd (644 expected, 636 previous plus eight
new tests). Tests exercise exact half-microshare medians, full-day and
same-time coverage, shortened days, zero vs unknown, identity and receipt
validation, correction fingerprint, synthetic complete Massive REST minute
responses, and #1/#5 through the existing engine using the prepared result.

No live provider calls, subscription, installed dependency changes or
production deployment. Actual 30-session acquisition, durable source and
reference retention and live REST/AM compatibility are still unverified.
Do not treat the candidate basis or synthetic coverage proof as live
qualification. Next development should connect the existing parser and
preparation to an explicitly authorized small real-data pilot rather than
expand Schwab OHLCV collection or change indicator definitions.
