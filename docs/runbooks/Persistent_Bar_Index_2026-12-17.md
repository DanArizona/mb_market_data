# Persistent historical bar index

This offline experiment builds an additional SQLite database for research.
The source of record is the [retained Massive minute archive](Massive_Minute_Backfill_2026-12-16.md).
It is read-only throughout. No passwords, provider calls, scheduled tasks,
live polling, membership changes, or writes to the quote journal are involved.

## Ten-session Windows pilot

Run in Windows CMD with `closeout-qa` active in the experiment checkout.
The default range is December 2–15, 2026 inclusive, the ten XNYS sessions
from the [access benchmark](Minute_Access_Benchmark_2026-12-17.md).
The source defaults to `%USERPROFILE%\mb_history`. The separate destination
defaults to `%USERPROFILE%\mb_indexes\massive-bars-v1.sqlite3`.
Keep both paths consistent across commands when overriding `--archive-root`
or `--index`. Use a local disk and one writer.

```bat
python -B -m unittest discover -b -s tests -p "test_minute*.py"
python -B probes\probe_bar_index.py
```

Expect 105 tests. The preview checks original receipts and compressed
SHA-256 values. It checks only metadata for existing index entries.
`Present 0 | Missing 10` on a new index is expected. No files are created.
An absent or damaged original stops the run before any build.

Run the following outside live collection. Allow several minutes and leave
space for both the database and SQLite's temporary rollback journal. Stop
on an error. Each command opens a new process and closes the database on exit.

```bat
python -B probes\probe_bar_index.py --build
python -B probes\probe_bar_index.py --verify
python -B probes\probe_bar_index.py --build
python -B probes\probe_bar_index.py --benchmark
```

| Step | Expected result on the previously tested MasterBot inputs |
|---|---|
| Build | Add ten sessions on a fresh index. Retain 120,676 symbol/date blocks covering 16,976,039 regular bars. |
| Verify | Reopen read-only, regroup all ten originals, compare every decompressed block and check counts and digests. |
| Repeat build | Zero additions, ten reused. Recheck original hashes and stored checksums without recompressing. |
| Benchmark | Reopen read-only and confirm all returned values match direct gzip reads. Expect 1,933,033 bars per 500-symbol pass. |

The counts are reference measurements, never hard-coded eligibility rules.
The database size includes every stored date and resolution. The earlier
disposable compressed index used 408.80 MiB without persistent validation
metadata. Expect some overhead. The build now parses every indexed numeric
field and checks every written block before commit.

The benchmark reuses the original five workloads, defaulting to 500 dense
symbols, three passes, at most ten dates. The Hot basket is only a test.
The dense basket is chosen using the last date for reproducibility. Neither
defines strategy membership. Times include decoding and sorting. They
exclude result comparisons, user interface rendering and strategy work.
Elapsed progress times include comparisons. Keep both the timing table and
the final PASS line.

## Incremental updates and recovery

Use both date flags together. They accept an inclusive calendar range
ending before today in New York. Non-session dates are skipped. For one
archived session supply that date for both flags. For example, after the
December 16 original has separately been archived and verified, run

```bat
python -B probes\probe_bar_index.py --start 2026-12-16 --through 2026-12-16
python -B probes\probe_bar_index.py --start 2026-12-16 --through 2026-12-16 --build
```

After accepting the pilot, the original 501-session range is
`--start 2024-12-16 --through 2026-12-15`. Preview it before adding
`--build`. Reuse the range with `--verify` for a separate deep comparison.
The ten pilot sessions can stay in the same database.

Each date is one SQLite transaction. A cancellation leaves completed dates
in place. Repeat the same command to resume. After a forced shutdown, leave
SQLite sidecars alone. A writable build can recover a hot rollback journal
even if a read-only operation cannot open the file yet.

An ordinary build refuses a changed source or a damaged block. Check the
original and its provenance first. After review, replace a single existing
minute day with `--rebuild YYYY-MM-DD`, then verify that date. A failed
replacement rolls back. A minute rebuild leaves second bars intact.
For an unrecognized schema or physical SQLite damage, preserve the file
and build into a new path. Retain any second originals separately.

## Reading the two resolutions

From Python with the checkout's `src` on the import path, open one read-only
handle per thread and reuse it for repeated requests.

```python
from pathlib import Path
from mb_market_data.bar_index import BarIndex, CoverageError

path = Path.home() / "mb_indexes" / "massive-bars-v1.sqlite3"
with BarIndex(path) as idx:
    minute = idx.get_bars("NVDA", "2026-12-15", resolution="1m")
    basket = idx.get_many(("INTC", "MSFT", "NVDA"), "2026-12-15", resolution="1m")
    try:
        seconds = idx.get_bars("NVDA", "2026-12-15", resolution="1s")
    except CoverageError:
        seconds = None  # Request this symbol/date for a future patch.
```

The key is resolution, session date and exact case-sensitive ticker.
Each compressed block contains one sparse series. A bar carries UTC start
nanoseconds, decimal open/high/low/close, volume in integer microshares and
an optional transaction count. Open is inclusive and close exclusive,
including early closes. Original extended-hours data stays in the archive.
No minutes or seconds are filled in. A future facsimile must respect interval
completion and its own availability policy. A start timestamp alone cannot
establish when the bar could first have been observed.

| Requested coverage | Result |
|---|---|
| Missing minute date or missing second symbol/date | `CoverageError` |
| Indexed minute date, no regular bars for ticker | Empty list |
| Explicitly confirmed empty second symbol/date | Empty list |
| Stored series | Chronological list of exact bars |
| Damaged requested block | Error, never silent substitution |

The CLI populates minutes only. The Python method
`put_seconds(symbol, day, bars, source_sha256=...)` on a writable handle
accepts a separately verified complete regular-session series of
`minute_access.Bar` objects. The caller must validate the retained raw
source, unadjusted prices, full session request, identity, response status
and lack of truncation before using this interface. Never submit an empty
list for an incomplete request. The index validates the typed series and
records the supplied digest. It cannot authenticate unseen source bytes.
Identical replays are safe, and conflicting second patches are rejected.
The storage path is tested with synthetic seconds. No live second importer,
provider-coverage certification or generation of simulated polls is included.
