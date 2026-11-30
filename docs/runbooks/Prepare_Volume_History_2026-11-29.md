# MasterBot: prepare historical volume references

**Version-2 update (November 29):** The strict missing-candle rules and original verification evidence below describe version 1. The active sparse-volume policy is documented in [Sparse Volume Coverage Investigation](../contracts/Sparse_Volume_Coverage_Investigation_2026-11-29.md). Definition v2 sums reported volume in nonempty acquired Schwab sessions, excludes entirely empty sessions, and stops the current numerator at the supported completed request/receipt boundary. Reprepare old references locally; v1 records and raw sources are retained. The updated workspace suite expects 306 tests.

**Date:** November 29, 2026

**Purpose:** Populate the shared history store and supply indicator #5 with
median cumulative regular-session volume at each five-minute boundary over the
prior 30 completed trading sessions.

This work does not require an open market. Use `closeout-qa` for preparation:
it already has `exchange_calendars` and the secure Schwab client support.
Use `dashing` for the existing verifier and viewer.

## 1. Update and verify the experimental checkout

```bat
git -C "%USERPROFILE%\mb_overlay_unified_qa_20261124" pull --ff-only origin experiment/overlay-unified-release-20261124
conda activate dashing
cd /d "%USERPROFILE%\mb_overlay_unified_qa_20261124"
call verify_overlay_workspace.cmd
```

The current suite expects **300 tests**. Send the final result JSON if
verification is not PASS. The complete list of
individual test names is unnecessary. This verification uses synthetic data and
does not fetch history or create the shared MasterBot history database.

## 2. Prepare the reference for the existing saved MSFT example

The saved example is **November 27**, so its baseline must also target
November 27. Its contributing sessions are earlier than that date. A baseline
targeting November 30 cannot substitute for it.

First select the preparation environment:

```bat
conda activate closeout-qa
```

Run this command by itself because it may ask for the encrypted-config password:

```bat
python -u -B probes\prepare_volume_history.py --market-data-root "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data" --target-session 2026-11-27 --symbols MSFT --fetch-missing --max-requests 1 --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

It first checks retained history. If required, it makes **one application-level
price-history attempt** covering the needed prior sessions, retains the exact
response, and prepares the dated curve. SDK retries and token requests are not
included in that one-attempt allowance. Re-running after a complete result uses
saved data and does not prompt or acquire again.

The command creates, on MasterBot:

```
%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\history\reference_stats.sqlite3
%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\history\provider_data\
```

Send the final JSON report. Useful fields are `result`, history first/last
session, application attempt count, and the MSFT row's available/expected
boundaries and missing sessions. Provider retention is verified from the
returned coverage, not assumed in advance.

## 3. Read the saved-session indicator

Restart an older viewer process to load the new code. Then:

```bat
conda activate dashing
python -u -B probes\view_saved_volume_indicators.py --plan-file "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\output\daily_session\2026-11-27\plan.json" --symbol MSFT --port 8054
```

Open `http://127.0.0.1:8054` and select **Indicators**. The third card shows
relative regular-session volume. Check its time boundary, historical median and
30-session coverage. A later evaluation time does not advance the comparison
beyond the current candle dataset. A screenshot is sufficient for display review.

The viewer reads the database from the matching daily plan's `data_root`.
It does not call Schwab, prompt for credentials or write history. If preparation
finishes while a new-code viewer is running, the next indicator refresh can use
the result without re-downloading anything.

## Reuse and opening-Uni preparation

Local-only preparation makes no provider request. This command either reuses
or calculates from retained data and reports remaining gaps:

```bat
python -u -B probes\prepare_volume_history.py --market-data-root "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data" --target-session 2026-11-30 --symbols MSFT NVDA
```

The next dated baseline reuses the overlapping sessions. It still needs any
new completed session entering the rolling window. It never advances the window
from the previous median alone.

To prepare for all symbols in the saved November 30 opening Uni, use
`--opening-proposal` instead of `--symbols`. Start with a bounded batch:

```bat
python -u -B probes\prepare_volume_history.py --market-data-root "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data" --target-session 2026-11-30 --opening-proposal "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\output\daily_universe_production\2026-11-30-from-2026-11-27\opening_hierarchy_r0.json" --fetch-missing --max-requests 5 --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

Run password-capable commands individually. Use the actual saved proposal for
later sessions; its date must match the target. The five-call batch limit is
adjustable. Re-running skips captured history, including known coverage gaps,
and proceeds to uncaptured symbols. Repeated request failures remain retryable;
use `--symbols` to select a particular remaining group if needed. Initial Uni
backfills should run outside active collection. Run one preparation command at
a time.

## Understand the report

| Report | Meaning/action |
| --- | --- |
| `READY`, exit 0 | Every selected symbol has all 30 supporting sessions at every target boundary |
| `INCOMPLETE`, exit 2 | Some boundaries, symbols or requests remain incomplete; inspect the individual rows |
| `local_only` | Data is absent and fetching was not enabled |
| `request_limit` | The explicit application-call allowance was exhausted |
| `known_coverage_gaps` | A retained response omits required bars; default retries are avoided |
| `partial` | Some time boundaries have all 30 sessions; others do not |
| `unavailable` | No target boundary has all 30 sessions yet |
| `request_error` / `authentication_error` | Acquisition failed; existing data remains retained |
| `validation_error` or row `error` | Inspect the stated source/normalization/catalog problem |

Missing history is never displayed as zero. A sparse/halted session may leave
the reference incomplete if the provider omits bars. The command does not claim
that another request or provider can necessarily supply those absent intervals.

For an intentional correction/retry of known captured history, add
`--refresh-history --fetch-missing` to an explicit-symbol command. This requests
the full prior-session range again, retains a new source generation, and
rebuilds its dependent baseline. Do not add it to routine cache-hit commands.

## Operational boundary

This command is the common preparation entry point for batch work and later
automated/on-demand scheduling. Automatic next-Uni handoff scheduling and
background authentication on chart-symbol changes are not enabled by this
increment. Existing quote polling and the selected-symbol live OHLCV worker
continue independently. The accumulated database is local data; publishing the
implementation does not upload the database to GitHub.

For a simple consistent backup, stop preparation, then copy the entire
`history` directory together. Preserve the catalog and provider files as one
set. Automated backup/retention policy is not configured by this change.

See the [calculation and storage contract](../contracts/Historical_Volume_Reference_2026-11-29.md)
for exact identity, timing, short-session and source-revision rules.
