# Historical minute access benchmark

How quickly can we load the bars behind a chart or strategy input? Compare
three readers against the [local archive](Massive_Minute_Backfill_2026-12-16.md).
The originals stay in place. Both indexes are temporary. The experiment
does no live polling, provider access, credential loading or order handling.

## Run on MasterBot

Use Windows CMD with `closeout-qa` active in the experiment checkout.
The preview checks receipts and compressed SHA-256 for the five selected
files. It creates no index. The default archive root is `%USERPROFILE%\mb_history`.
Use the same `--archive-root` on both commands if needed.

```bat
python -B -m unittest discover -b -s tests -p "test_minute*.py"
python -B probes\probe_minute_access.py
```

Expect 85 focused tests. The preview should show 210 regular minutes
on November 28, 2025, and 390 each on July 15, December 4, December 9
and December 15, 2026. These dates cover an early close, daylight saving
time, both pinned pilot files and the change in evening file boundaries.

Run the comparison outside active polling for more stable measurements.
Allow several minutes. There are 57 timed gzip scans plus five initial
reads to build both indexes. A progress line appears after each date
starts building and after each workload pass.

```bat
python -B probes\probe_minute_access.py --run
```

Keep the entire console summary, including the date/size list, build costs,
two timing tables and final status. The program checks free space in the
system temporary directory using a conservative allowance of 384 bytes per
source row plus 128 MiB. Both databases are removed on normal completion,
validation failure or Ctrl+C. A hard kill can leave an `mb-minute-access-*`
folder in TEMP. No cleanup operates on the archive.

For a shorter trial, select two dates and one pass. For a larger trial,
select 2–10 ascending trading dates, 1–500 symbols for the dense batch
and 1–7 passes. A different selection changes the workload.

```bat
python -B probes\probe_minute_access.py --dates 2026-12-04 2026-12-15 --passes 1 --run
```

## What the numbers mean

| Reader | Work per request |
|---|---|
| Gzip | Stream one original CSV for the date, filtering to all requested tickers in one pass. No retained in-memory day cache. |
| Plain | Query SQLite by date and ticker for plain CSV blocks, one block per symbol and session. |
| Zlib | Use the same SQLite key and decode only the requested blocks, each compressed independently at level 3. |

The two indexes cover every symbol with a regular-session bar. Their
reported sizes are **additional** storage. Original gzip sizes include
extended trading. The two indexes share a single scan and grouping step.
Each standalone build estimate adds that shared cost to its own insertion
and commit time. Verification falls outside the read and build timers.

| Workload | Requests per default pass |
|---|---|
| Step symbols | INTC, MSFT and NVDA separately on the last selected date, three requests |
| Same 3 together | The same three symbols and date in a single request |
| Step MSFT dates | One MSFT request per date, five requests |
| Hot proxy | One basket per date with the three seeds plus GOVX, GSIW, AGXI, NTHI, JAGX and NCI from the earlier cohort |
| Batch | One basket per date, using 100 tickers with the most regular minute bars on the final date, ties broken by SHA-256 of ticker |

The proxy is a repeatable access pattern. It makes no claim about actual
Hot membership. The dense batch intentionally exercises large reads and
uses hindsight to select symbols. Do not reuse it as a historical universe.

The first table gives the median total read time for one pass through
each workload. The second gives the median time for an individual request.
Times include reading, decoding, sorting and materializing exact bars.
Batch results are consumed one date at a time. UI rendering, building a
strategy matrix, model execution, initial database opening and result
checks fall outside the timers. Reader order rotates. Ordinary OS caching
and open SQLite connections apply. These are repeated-use measurements.

## Integrity

Use XNYS open inclusive and close exclusive, including actual early closes.
Keep timestamp nanoseconds, decimal OHLC, integer microshares and optional
transaction counts. Leave sparse minutes absent. Reject duplicate regular
symbol/minute keys. An empty symbol/date remains an empty list.

The program checks each stored block against the source grouping and
compares fingerprints of all returned keys and ordered bars across all
readers and passes. It checks each selected original against its receipt
again after closing the temporary databases. Only use timing tables from
a run ending in PASS.

## Offline development check

A synthetic exercise used 2,967,864 source rows across five dates, one
large session and four smaller ones. Each index verified 60,000 blocks
covering 2,879,564 regular bars. All three methods agreed. A separate
test deliberately changed a returned volume by one microshare and the
comparison failed as expected. MasterBot timings require the real files.
