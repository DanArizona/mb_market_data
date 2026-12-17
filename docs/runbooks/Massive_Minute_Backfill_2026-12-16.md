# Resume the Massive market-wide minute archive

## Daily updates after the initial backfill

On December 16, 2026, MasterBot finished the initial archive at `3a4966c`.
The morning structural audit verified 500 dates. The evening download
added December 15 with 29,433,114 compressed bytes, 1,961,455 rows,
12,259 tickers and 26,621 previous-evening rows. A separate full scan of
that date passed. At 19:06 ET a receipt and SHA-256 check covered all
501 XNYS sessions from December 16, 2024 through December 15, 2026,
including five early closes. The originals totaled 12,268,312,262 bytes.
There were zero missing or pending dates in that range.

For routine maintenance, run the following preview in Windows CMD with
`closeout-qa` active. The archive defaults to `%USERPROFILE%\mb_history`.
Use the same `--archive-root` in each command if the archive is elsewhere.

```bat
cd /d "%USERPROFILE%\mb_minute_qa_20261216"
python -B probes\probe_minute_backfill.py --daily
```

The preview is offline. It checks every XNYS session from December 16, 2024
through yesterday in New York. It excludes today even after the market
closes. Existing dates stay in place indefinitely. Each missing session
becomes eligible at the estimated publication time of 11:00 ET on the next
calendar day. Actual provider availability may differ.

| Run time in New York | Expected inventory if nothing else changes | Selected |
|---|---|---|
| December 16, evening | 501/501 | None |
| December 17, before 11:00 | 501/502 with December 16 pending | None |
| December 17, from 11:00 | 501/502 with one due | December 16 |
| December 17, after successful import | 502/502 | None |

After polling finishes, use this same command each day. It starts no
scheduled job. With no due dates, even `--fetch` exits without accessing
the encrypted configuration, contacting Massive or writing files.

```bat
python -B probes\probe_minute_backfill.py --daily --fetch --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

The default daily limit is **one** new file, oldest due date first.
The program finds missing dates anywhere in the range. If more are due,
repeat the command or add the same `--max-files 5` to preview and fetch
for up to five at once. Check the remaining due and pending totals after
each run. A successful batch can leave a backlog. Use one writer at a time.
To lock a run to specific dates, use the fixed range commands below.

### What each check covers

- `--daily` checks every existing receipt, file path and compressed size.
  It hashes the files present among the last five scheduled sessions plus
  both retained pilots, counting overlaps once. Older files with same-size
  changes can pass the daily inventory. Missing pilots, incomplete date
  folders and failed checks stop planning before any password prompt.
- Every new download gets the same full validation and read-back as a
  fixed range import. If a request fails, inspect a new offline preview
  before retrying. Completed dates remain in place.
- For a SHA-256 sweep of **all** originals through a fixed date, run the
  first command below without `--fetch`. The second also parses all CSV
  rows and recomputes counts. Both are offline. Adjust the date as needed.

```bat
python -B probes\probe_minute_backfill.py --through 2026-12-15 --max-files 1
python -B probes\probe_minute_archive.py --through 2026-12-15
```

## Initial backfill record on MasterBot

At `c2a7cda`, 45 offline tests passed. The [three-date trial](Massive_Minute_Batch_2026-12-16.md)
added the following original compressed files with three authenticated GETs
and one password prompt. Both existing pilot files were reused.

| Trade date | HTTP | Compressed bytes | Rows | Tickers | Previous evening | GET seconds |
|---|---:|---:|---:|---:|---:|---:|
| 2024-12-16 | 200 | 20,707,615 | 1,653,187 | 10,480 | 0 | 7.86 |
| 2025-11-28 | 200 | 12,555,202 | 980,451 | 10,949 | 0 | 2.55 |
| 2026-12-07 | 200 | 29,175,613 | 1,937,401 | 12,057 | 29,611 | 5.44 |

A separate full local check at 04:33 ET on December 16 verified five of
501 XNYS sessions through December 15, 2026. There were 495 unarchived
sessions past their estimated publication times and one pending.
The last date becomes eligible at 11 ET on December 16. Only a successful
download and validation can confirm availability.

### Finish December 2024 first

Use Windows CMD with closeout-qa. The default archive is
`%USERPROFILE%\mb_history`. Keep the same `--archive-root` on all commands
if using a different location. Run one writer at a time.

```bat
cd /d "%USERPROFILE%\mb_minute_qa_20261216"
python -B -m unittest discover -s tests -p "test_minute*.py"
python -B probes\probe_minute_backfill.py --through 2024-12-31 --max-files 10
```

At this revision expect 67 passing tests. Of the five archived dates,
only December 16 falls in this short range. Expect `Archived 1/11 | Due to download 10 | Pending 0` and
ten dates from December 17 through December 31. December 24 is an early
close. December 25 and weekends are excluded.

After reviewing the plan, run the explicit download. The following example
stops starting new requests at 08:45 ET on the day of execution to leave
time for morning polling. Omit the optional cutoff when running after hours.

```bat
python -B probes\probe_minute_backfill.py --through 2024-12-31 --max-files 10 --stop-at-et 08:45 --fetch --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

Enter the password only at the local hidden prompt. Expect `Added 10` and
`Archived 11/11` if the run finishes in one pass. Repeat the offline check
and run the independent full scan for this range.

```bat
python -B probes\probe_minute_backfill.py --through 2024-12-31 --max-files 10
python -B probes\probe_minute_archive.py --through 2024-12-31
```

Expect `Selected 0` and 11 verified with zero additional imports. The
combined two-year inventory should now have 15 dates, including the four
previously archived dates outside December 2024.

### Longer runs with a fixed end date

`--through` is inclusive and must be earlier than today in New York.
`--start` defaults to December 16, 2024. No existing files age out. The
required `--max-files` limit is 1 to 500 new downloads per invocation.
Only missing, eligible dates count against it. Restarting with the same
limit can advance to more dates up to the specified end. Use a fixed end
date to constrain the entire job across restarts.

Preview the full initial range after the December check.

```bat
python -B probes\probe_minute_backfill.py --through 2026-12-15 --max-files 500
```

With 15 archived sessions, expect 485 due and one pending before the
11 ET estimate on December 16, then 486 due. The plan freezes eligibility
at startup. Rerun the preview to include newly eligible dates. For a long
early-morning run, the corresponding opt-in command is

```bat
python -B probes\probe_minute_backfill.py --through 2026-12-15 --max-files 500 --stop-at-et 08:45 --fetch --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

The elapsed time and remaining estimate cover this invocation's selected
files, including validation. The historical GET durations alone omit
parsing and storage. For a final check, run the full offline audit outside
polling hours. It can take considerably longer than the preview.

```bat
python -B probes\probe_minute_archive.py --through 2026-12-15
```

The goal for that fixed window is 501 verified dates, zero due and zero
pending. Future dates can be added by advancing the end of the range.
The command does not start a background job or modify the daily controller.

## Fixed range validation and recovery

- Planning reads all existing compressed files in range, including dates
  beyond the download limit. It checks receipt identity, SHA-256 and size.
  It trusts plausible recorded row and ticker counts. The separate
  [offline audit](Minute_Archive_2026-12-16.md) recomputes those counts.
  Both retained pilots must already exist if in the selected range.
- Only `--fetch` with eligible work needs credentials. The same encrypted
  configuration and S3 key pair as the comparison are used once per run.
  Transfers proceed oldest first, one object at a time. No automatic
  retries, redirects, HEAD requests or bucket listings.
- Each new object is limited to 64 MiB compressed. A 65 MiB free-space
  check runs before unlock and before each transfer. Each original passes
  the full gzip, CSV structure, timestamp and SHA-256 checks in staging.
  After publication the program reopens the file and matches its digest
  and receipt against the staged statistics. These are structural checks.
  They do not establish complete symbol coverage or point-in-time availability.
- Exit 0 means planning finished, there was no eligible work, or the selected
  set finished. Look at due and pending totals for remaining work.
  Exit 3 means the optional cutoff was reached. A file already in progress
  can finish after the cutoff. A cutoff already past does not roll to tomorrow.
- Exit 2 means review the reported date or phase. Ctrl+C also stops the run.
  A request failure leaves earlier completed dates in place. Inspect the
  preview again before retrying. A changed or incomplete bundle needs
  investigation. Preserve it and the original evidence. If needed, set
  `--start` and `--through` to that single date on the full offline audit.
  An abrupt termination may leave a hidden staging folder outside coverage.
