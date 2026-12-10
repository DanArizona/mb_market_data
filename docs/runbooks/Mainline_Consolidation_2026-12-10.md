# December 10 mainline consolidation candidate

## Goal and release boundary

Operator directs consolidation of feasible work on main, with an interchangeable
indicator-input interface and Massive as the first planned new OHLCV source.
Schwab remains the Uni/Focus/Hot quote polling and existing selection/reference
source. Do not replace today's collector, change its budgets or credentials,
or start another Schwab acquisition service to validate this candidate.
A Git mainline merge is not a deployment of the running collector.

## Integrated source decisions

- main `eaafe444`: preserve the isolated viewer lifecycle fixes. The latest
  indicator branch already contains the viewer-only stop callback, same stop
  confirmation asset, Q/automatic final-return behavior, and regression tests.
  Retain the current richer dashboard and the original lifecycle runbook.
- `87591a1`: use latest accepted Overlay/indicator development tree, including
  Historical workspace, offline storage, and optional live persistence pilots.
  605 workspace tests passed at `8edad85`; later documentation only.
- `57ed9b9`: incorporate exact changed files since common base `f8573a2`,
  including `d6cf90e` used by today's collector. Preserve explicitly gated
  late-start Nasdaq catch-up and its synthetic tests; actual late-start
  catch-up still lacks live qualification. Normal-start policy retained.
- `8f85892`: retain historical halt-anchor probes, batch diagnostic and tests
  from the isolated diagnostic branch. Not enabled as production acquisition.
- `0df0f51`: retain quote-response diagnostics, independently 308/308 core
  offline tests passed at `e571117`, subsequent docs only. No claim of
  live qualification; do not deploy today.
- Older competing experiments, especially live-candle-receipts, remain archived
  in their existing refs. No branch deletion or restoration of superseded
  pollers, schedulers, viewers or alternative candle-supervision code.

The candidate has main as first parent and the selected development heads
as additional parents, preserving ancestry. Source changes are limited to
bringing over existing branch files and adding/updating the qualification
runner and this integration record. Original integration source fingerprint
is preserved as historical evidence; it is not an inventory of this candidate.

## Acceptance (isolated checkout only)

1. Review exact candidate commit and tree. Run
   `python -B verify_consolidation_core.py` in closeout-qa (333 expected from
   reviewed test declarations; actual execution required).
2. Run `verify_overlay_workspace.cmd` in dashing (616 expected, 605 prior plus
   11 retained historical halt diagnostics tests).
3. In dashing with candidate src and tests on PYTHONPATH, run
   `python -B -m unittest -v test_local_dashboard_server` (3 tests).
   The final suite uses synthetic same-origin loopback only and verifies
   viewer Stop releases its local port. No provider credentials or production data.
4. Record actual results before promoting the exact integrated candidate.
   Full integrated execution and any new desktop checks remain pending.
   Do not infer new production acceptance from prior isolated tests.

## Next development direction

Keep the eight indicator definitions, numerical engine, provenance, storage
and accepted GUI. Make Historical and Real Time use the same table/plot/definition
layout, with explicit unavailable state even without an attached series.
Design a narrow provider-independent input boundary for quote snapshots, shares
references, current-session candle revisions and historical candle references.
Schwab quote polling stays; Massive current and historical OHLCV is the planned
first new implementation. Source/provider, symbol/session, interval boundaries,
availability/receipt, volume basis, coverage and correction identity must survive
normalization and replay. Do not mix Massive and Schwab volumes as equivalent.
Existing Schwab-specific OHLCV paths are preserved but not the next critical
path; no broad Schwab scheduler, rate-limit experiment, or recovery project
is required to prepare Massive. Massive subscription, credentials, licensing
and actual data integration remain separate and unapproved. No provider requests
or new live-process actions are part of consolidation.
