# Three-date Massive minute archive trial

## Starting evidence

On December 16, 2026 the Windows operator ran 33 offline tests at
`d018322` and then the [one-file comparison](Massive_Minute_S3_2026-12-16.md).
One signed GET for December 9 returned HTTP 200 and 29,152,299 bytes in
1.61 seconds. The compressed SHA-256 matched the retained original.

```text
76a167617d856254eb866c61aab6b0be1f3f61826ebd4673feb2140024dde226
```

The comparison left the archive unchanged. Access to earlier dates and
the whole two-year range still needs testing. This trial checks five
specific sessions and can request at most three new objects.

| Trade date | Action | Reason |
|---|---|---|
| 2024-12-16 | Fetch if missing | Oldest session in the initial plan |
| 2025-11-28 | Fetch if missing | XNYS early close |
| 2026-12-04 | Verify existing | Retained pilot before the overnight boundary |
| 2026-12-07 | Fetch if missing | First date using the previous evening in the archive validator |
| 2026-12-09 | Verify existing | Retained pilot matched by the signed GET |

## Windows CMD with closeout-qa active

Use the new checkout revision for all archive reads once the trial has
written S3 receipts. It reads the original local receipts as well.
The earlier verifier at `d018322` does not recognize the new S3 metadata.

```bat
cd /d "%USERPROFILE%\mb_minute_qa_20261216"
python -B -m unittest discover -s tests -p "test_minute*.py"
python -B probes\probe_minute_batch.py
```

Expect 45 passing tests at this revision. With only the two original pilots
in `%USERPROFILE%\mb_history`, expect `Verified 2/5 | Missing 3` and
`PLAN_ONLY`. An existing date is verified before reuse. A missing pilot or
a damaged bundle stops the command before the password prompt.

## Explicit download and offline read-back

Use one archive writer. Enter the password only at the hidden local prompt.
If using a different archive root, pass the same `--archive-root` on every
command. Keep the archive separate from the checkout and live output.

```bat
python -B probes\probe_minute_batch.py --fetch --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

The probe checks the plan again, unlocks the encrypted file once if needed
and sends one signed HTTPS GET per missing date in chronological order.
It uses the S3 pair and has no REST or broker fallback. No automatic retry,
redirect, bucket listing or HEAD request. It buffers one compressed object
at a time with a 64 MiB limit. The 30-second timeout applies to socket
operations. The displayed GET duration excludes archive validation.

Each new date must pass the byte count, SHA-256, gzip, CSV structure and
trade-date checks before its staged directory is renamed into place. The
probe reopens the published file and verifies the receipt before moving on.
The SHA-256 checks the saved bytes against the response. Only the existing
pilots have independently pinned digests. A valid file may still have
gaps in symbol or minute coverage. Review the counts, especially the
previous-evening count for December 7.

The receipt records local UTC request and transfer completion times, the
object key, source host and bucket, HTTP status and archive statistics.
These times describe the download. They cannot establish when historical
data became available to a strategy.

Expect `PASS | Verified 5/5 | Imported 3 | Reused 2 | GETs 3` on a clean
first fetch. Verify again offline.

```bat
python -B probes\probe_minute_batch.py
python -B probes\probe_minute_archive.py --through 2026-12-15
```

Expect five verified, zero missing from the trial and zero new imports.
The full plan still has 496 unarchived dates if these five are the only
ones stored. Before 11 ET on December 16, one of those is still pending
under the publication estimate. After that cutoff all 496 count as due.

## If the command stops

Exit 2 means review the reported stage and date. The first failure stops
new requests. For example, a 403 on the oldest file requires investigation
before assuming historical access. Inspect the plan offline first. A
rerun skips all verified bundles and requests only remaining dates.
An interruption can leave a hidden staging directory outside the inventory.
Never delete or overwrite an archived original to resolve a discrepancy.
After all five are verified, even a repeat with `--fetch` has no reason
to unlock the file or contact Massive. For the separate bulk command and the recorded operator results, see
[Resumable minute backfill](Massive_Minute_Backfill_2026-12-16.md).
