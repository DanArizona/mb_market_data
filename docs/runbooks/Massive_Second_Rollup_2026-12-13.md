# Massive historical second-to-minute rollup pilot — 2026-12-13

Base 1a72151. One bounded research sample: MSFT, December 9, 2026,
regular session only. Reuse the already retained Massive minute REST history
range and the original flat file; verify the saved REST request/receipt/raw
hash, qualified result, pinned flat-file digest and exact agreement of all
six fields across the 390 minute bars before requesting anything new.

## Qualification

In mb_mainline_qa_20261210, closeout-qa:

    python -B -m unittest discover -s tests -p test_massive_second_rollup.py -v
    python -B probes\probe_massive_second_rollup.py

Expect 12 offline tests, PLAN_ONLY, 390 reference minutes / 2340 exact
reference fields, 23400 possible seconds, zero application requests.
Plan-only re-reads the existing evidence but does not write files, unlock
credentials or issue network requests.

After offline and plan-only acceptance, operator explicitly runs:

    python -B probes\probe_massive_second_rollup.py --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg" --fetch

One fixed-host HTTPS GET, existing hidden local vault unlock and Bearer
authentication. No redirect, pagination follow, retry, Schwab requests,
production changes or additional dependencies. The inclusive end is one
millisecond before the calendar-derived session close. Limit 50000, raw
response bounded to 8 MiB; reject pagination, invalid status, adjustment,
ticker, count, time ordering, range, OHLC, or unsupported volume precision.
Do not print API keys or passwords.

A unique output/massive-second-rollup-pilot folder retains plan, original
raw successful response, receipt with actual request/receipt times and
SHA-256, normalized reference minutes, derived minutes and compact result.
Volumes use exact integer microshares. For each minute, open=first returned
second open, close=last returned second close, high/low extrema, sum volume
and sum transaction counts only if every constituent has one. Never invent
seconds or prices; no inference that sparse intervals independently prove
absence of trades. Missing minutes, unknown counts or numerical disagreement
are REVIEW, not a reason to discard evidence. Report field-level comparison,
maximum absolute differences, examples, missing-minute keys and total volume.
PASS requires all reference minute timestamps and six fields to match exactly.
The reference comparison is same-provider, not independent trade-feed validation.

Retained retrospective bars are not historical real-time receipts. No
facsimile generation, strategy engine, live streaming, whole-Uni collection,
production deployment or general archive design in this pilot. No actual
MasterBot verification or new provider acquisition claimed at commit time.
If a valid response disagrees, inspect retained evidence before making
another request or choosing a volume basis.
