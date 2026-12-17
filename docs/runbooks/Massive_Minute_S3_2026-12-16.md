# Compare one Massive S3 download with the minute archive

The offline archive pilot established a local December 9 reference. This
separate test checks whether one authenticated flat-file download produces
the same compressed bytes. It never writes an archive, receipt or credential
file. The remaining dates are outside this test.

## Offline check

Use Windows CMD, the candidate minute checkout and closeout-qa.

```bat
cd /d "%USERPROFILE%\mb_minute_qa_20261216"
python -B -m unittest discover -s tests -p "test_minute*.py"
python -B probes\probe_minute_s3.py
```

The original 33 tests at `d018322` passed. The current suite also includes
the [three-date trial](Massive_Minute_Batch_2026-12-16.md). Expect PLAN_ONLY. The probe reads the local archive and verifies
the receipt, compressed digest, structure, and trade date. It should report
29,152,299 bytes and the following SHA-256.

```text
76a167617d856254eb866c61aab6b0be1f3f61826ebd4673feb2140024dde226
```

If the local check fails, stop and inspect the original and receipt. The
default root is `%USERPROFILE%\mb_history`. For another archive location,
supply the same --archive-root to both the plan and fetch commands.

## Local credential preparation

Use the [Massive account dashboard](https://massive.com/dashboard/keys)
to locate the pair for S3 Flat Files. The REST key is a separate credential.
Use the existing encrypted configuration editor on MasterBot. Keep a protected
backup of the encrypted file before editing. Do this privately because the
editor can display values. Preserve all existing fields and add two strings.

| Encrypted field | Massive dashboard value |
|---|---|
| MASSIVE_S3_ACCESS_KEY_ID | S3 Access Key |
| MASSIVE_S3_SECRET_ACCESS_KEY | S3 Secret Key |

Use your usual editor environment. Where the mb_tools Qt editor and PySide6
are installed, launch it with `python -B -m mb_tools.secure_config.qt_ecfg_editor`.
Open the encrypted file, add the two entries, save and close the editor.
Keep keys and passwords out of chat, screenshots, command lines, environment
variables and source files. No AWS CLI configuration is needed.

As in the earlier REST pilot, an explicit --ecfg can point to the operator's
existing encrypted file. Without --ecfg the probe checks MB_MASSIVE_ECFG,
then secure_massive.ecfg under MB_VAULT. It does not search the checkout.
The generic mb_tools reader decrypts the local dictionary once. Only the
S3 pair is used. No Schwab client is constructed.

## Operator-initiated comparison

After reviewing the plan, run this once if using the existing shared file.
Enter the vault password only at the hidden local prompt.

```bat
python -B probes\probe_minute_s3.py --fetch --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg"
```

The probe repeats the local verification before unlocking. It issues at most
one signed HTTPS GET to files.massive.com for the following path.

```text
/flatfiles/us_stocks_sip/minute_aggs_v1/2026/12/2026-12-09.csv.gz
```

This uses a fixed AWS Signature Version 4 request with us-east-1 and s3.
No automatic retry, redirect, HEAD, listing, query parameters or SDK install.
There is a 30-second socket timeout and a 64 MiB body limit. The probe hashes
the compressed stream in memory. It reports the status, byte count, duration
and SHA-256. PASS requires HTTP 200 and matching size and digest.

Exit 2 indicates REVIEW. No HTTP error body, signed headers, decrypted fields
or credential-bearing exceptions are printed. For 403, check the S3 pair,
account entitlement and system clock locally. For a digest difference, retain
the original. Published objects can be replaced, and compression alone can
change a digest. A difference needs separate investigation. A match establishes
access and identity for this one object only. No multi-day transfer follows.

## Protocol references

- [Massive flat files setup](https://massive.com/docs/flat-files/quickstart)
- [Minute aggregates](https://massive.com/docs/flat-files/stocks/minute-aggregates)
- [Publication, object revisions and signing region](https://massive.com/knowledge-base/article/what-time-are-massives-flat-files-ready-each-day)
- [S3 header signatures](https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sig-v4-header-based-auth.html)
