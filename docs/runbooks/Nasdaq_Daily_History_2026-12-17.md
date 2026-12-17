# Daily Nasdaq halt history

Use this command with the existing [historical RSS archive](Nasdaq_Historical_Backfill_2026-12-12.md).
It checks every calendar date from December 12, 2025 through yesterday in
New York. The original halt date determines where a row belongs. Keep
weekends, empty responses and all versions of repeated symbol/start keys.
Historical retrieval times describe when we obtained the data. They cannot
establish what a strategy knew at the time of the halt.

## Offline check in Windows CMD

Use `closeout-qa` in the checkout containing the daily command. Point it
at the **original** archive. The new worktree has no copy of these files.

```bat
set "MB_NASDAQ_HISTORY=%USERPROFILE%\mb_mainline_qa_20261210\output\nasdaq-history-backfill"
python -B -m unittest discover -b -s tests -p "test_nasdaq_history*.py"
python -B probes\probe_nasdaq_history_backfill.py --daily --archive-root "%MB_NASDAQ_HISTORY%"
```

The preview writes nothing, waits for no requests and makes no network
connections. It verifies the completion markers, receipts, file hashes,
episode counts and recovery evidence, then parses the original XML using
the saved receipt time and compares the resulting rows in order. An
invalid capture stops the run before acquisition. The directory must
contain at least one verified capture. No existing history ages out.

## Expected first result on December 17 ET

The [initial archive](https://github.com/DanArizona/mb_market_data/pull/20)
covered 365 calendar dates through December 11. The next five dates
contributed 0, 7, 80, 59 and 58 rows respectively. The December 11
reference date contributed 87 of the six-date check's 291 rows and was
already counted in the original 365.

| Expected through December 16, 2026 | Count |
|---|---:|
| Completed dates and XML responses reparsed | 370 |
| Nonempty / empty | 256 / 114 |
| Source rows | 15,247 |
| Distinct symbol and halt-start keys | 15,246 |
| Extra repeated-key rows / groups | 1 / 1 |
| Pending dates / network requests | 0 / 0 |

The previously reviewed March 4 pair accounts for the one extra row.
The field `completeness_verified` stays false. A successful query and
matching local records cannot establish that the provider reported
every halt. An empty response has the same limitation.

## Updating the archive

Run a preview first. Set the variable above again in each new CMD window.
Use the fetch command only when no other Nasdaq RSS client is querying,
including the production collector. Allow enough time before live polling
resumes. The archive lock protects this directory only.

```bat
python -B probes\probe_nasdaq_history_backfill.py --daily --archive-root "%MB_NASDAQ_HISTORY%" --fetch --confirm-exclusive
```

- The default budget is one new date, oldest eligible first. To catch up
  after a weekend, add `--max-requests 3` to both preview and fetch. Each
  request waits 61 seconds, including the first, in keeping with the
  [RSS usage guidance](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS).
  A repeat with no pending work exits without waiting or writing.
- The local lookback for new queries starts one calendar year before
  today ET, using February 28 for a February 29 anniversary. Actual
  provider availability can differ. Older missing dates appear in
  `older_gaps_for_review` and cause exit 1. The updater can still process
  newer eligible dates. Preserve the original files for investigation.
- `selected_dates` shows the initial selection. The totals and
  `next_dates` reflect the final check. If the budget leaves dates in
  `PARTIAL`, preview again before continuing. A failed request stops
  the run and retains its attempt. There are no automatic retries.
- This procedure leaves the fixed-date command's 367-date limit and its
  checkout-relative storage unchanged. It starts no scheduled job and
  makes no changes to live polling or membership.
