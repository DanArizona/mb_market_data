# Market-wide minute archive pilot

This offline candidate inventories expected Massive stock minute files and can
copy reviewed originals into a separate research directory. Python 3.12 and
the existing closeout-qa XNYS calendar are sufficient. No network, vault,
broker, journal, strategy or polling code runs. There is no scheduled job.

## First check on MasterBot

Use CMD in the candidate checkout with closeout-qa active. The pilot directory
is in the original development checkout. A new worktree has no copy of it.

```bat
set "MB_PILOTS=%USERPROFILE%\mb_mainline_qa_20261210\output\massive-flat-file-pilot"
python -B -m unittest discover -s tests -p test_minute_archive.py
python -B probes\probe_minute_archive.py --through 2026-12-15 --pilot-root "%MB_PILOTS%"
```

Expect 17 offline tests, PLAN_ONLY, 501 XNYS sessions (five early closes),
and 2/2 pilot hashes verified. The November 1 through December 13, 2024
lookback of 30 previous sessions is outside the initial scope. Early
indicator results may need that history separately.

On a fresh archive, the December 16 plan before 11 ET has 500 due, one
pending and 498 due files still needed after counting both retained inputs.
From 11 ET it has 501 due and 499 still needed. The check writes nothing.
An existing file in the pilot folder counts as a local input only.
A missing, damaged or unexpected input yields REVIEW and exit 2.
Keep both original folders intact.

## Optional import after reviewing the plan

The proposed default root is %USERPROFILE%\mb_history. Use --archive-root
consistently for another dedicated location outside worktrees and live output.
The following command writes to that root only when --import-pilots is given.

```bat
python -B probes\probe_minute_archive.py --through 2026-12-15 --pilot-root "%MB_PILOTS%" --import-pilots
python -B probes\probe_minute_archive.py --through 2026-12-15
```

Both originals must match the retained compressed SHA-256 values for the
December 4 cohort and December 9 MSFT rollup pilots before either is copied.
Each date gets its own staged original and receipt under
`massive/us_stocks_sip/minute_aggs_v1/YYYY/MM/YYYY-MM-DD/`.
The receipt records the expected object key, trade date, input origin,
compressed digest and size, row and ticker counts, and local import time.
Original download times are unknown. Never use local import time as the
historical time at which a strategy would have seen a bar.

Publication is atomic per date on a local filesystem. Run one writer at a
time. If interrupted between dates, rerun to verify and reuse the first one.
A complete repeat imports zero files. A damaged or conflicting date stops the
run and remains available for review. An abrupt termination can leave a hidden
staging directory, which is excluded from coverage.

## Additional dates

Omit --through for yesterday in New York. The default start stays at
2024-12-16 as coverage grows. Use --start and --through for another period.
The command checks all archived files in its selected range. For one new day,
set both limits to that date. An example using an independently obtained
original follows.

```bat
python -B probes\probe_minute_archive.py --start 2024-12-16 --through 2024-12-16 --local-file "%USERPROFILE%\Downloads\2024-12-16.csv.gz"
```

For a local file, review the source, trade date, counts and SHA-256 before
appending --import-sha256 followed by the full reviewed digest. The digest
protects against changes between review and import. It cannot independently
establish provenance. A conflicting revision requires separate review.
No files are removed when the date range changes.

Use --json for expected object keys. missing_keys lists dates past the
estimated publication time that lack verified archive copies. needed_keys
also excludes checked local inputs. Neither list queries the provider.

## Scope of verification

The scan reads the entire gzip stream, checks the eight-column CSV header,
row shape, ticker, nonempty OHLCV fields, and minute-aligned nanosecond
timestamps in the trade-date partition. Original fractional volumes and
unadjusted prices remain byte-identical. Overnight date assignment starts
with trade date 2026-12-07 at 21:00 ET the previous evening. The partition
boundary is intentionally broader than regular hours. The scan establishes
file integrity and structure only. Numeric normalization, duplicate detection,
symbol coverage, provider revisions and point-in-time eligibility require
separate checks. A sparse interval remains unknown.

The [one-file S3 comparison](Massive_Minute_S3_2026-12-16.md) matched the
retained December 9 pilot. The [three-date trial](Massive_Minute_Batch_2026-12-16.md)
adds a separate opt-in acquisition command. This offline verifier can read
both the original local receipts and new S3 receipts. The [resumable backfill](Massive_Minute_Backfill_2026-12-16.md)
checks existing compressed digests once per invocation and scans the rows
of each new date before publication.

Provider references

- [File browser and CSV schema](https://massive.com/docs/flat-files/quickstart)
- [Stock trade dates and publication](https://massive.com/docs/flat-files/stocks/overview)
- [Minute object prefix](https://massive.com/docs/flat-files/stocks/minute-aggregates)
