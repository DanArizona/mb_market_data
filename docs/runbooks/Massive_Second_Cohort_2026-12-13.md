# Massive second-level cohort pilot — December 4, 2026

Follow-up to the MSFT December 9 experiment, retaining that experiment
and its exact-match acceptance criterion. Reuse the six symbols from
the historical halt-anchor investigation: GOVX, GSIW, AGXI, NTHI, JAGX,
NCI. MSFT remains a liquid control from a different session, not a
same-day market control.

## Offline and reference gates

From mb_mainline_qa_20261210 in closeout-qa:

    python -B -m unittest discover -s tests -p "test_massive_second*.py" -v
    python -B probes\probe_massive_second_cohort.py

Expected 20 focused offline tests (12 original and 8 cohort).
Plan-only uses the December 4 compressed minute flat file, validates the
CSV schema, parses the selected regular-session rows once, and reports
the file digest, reference counts and exact volume totals. No requirement
for 390 returned minute bars; missing minutes are not evidence of no
trades. No API, credential or output writes during plan-only operation.

## Bounded acquisition (after review of the plan)

    python -B probes\probe_massive_second_cohort.py --expected-flat-sha <reviewed-sha256> --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg" --fetch

Exactly the six fixed cohort symbols by default, one request per symbol,
no automatic retry or pagination follow, at least two seconds between
completed comparisons and the next request, one hidden local credential
unlock. The reviewed file digest must match before any credential prompt.
An explicit --symbols subset of the six may be used to resume after a
failure; do not repeat successful acquisitions unnecessarily.

The original REST probe's ticker and acquisition identity are now
parameterized; defaults preserve the MSFT experiment. Unique directories
under output/massive-second-cohort-pilot retain per-symbol plan, reference
minute rows, raw second response, actual receipt and digest, derived minute
rows, result, and diagnostic.json. No overwrite of earlier evidence.
The native minute comparison source is the local flat file, not a newly
requested REST minute reference. The prior MSFT flat/REST match is evidence
for that sample only, not proof of equivalence across these six securities.

Field comparisons use exact decimal prices and integer microshare volumes.
Missing seconds, unmatched minutes, unknown transaction counts and empty
responses are explicit. Both-empty is NO_DATA_BOTH, never equivalence PASS.
Matched-minute deficit groups are conditional on matched minute keys; whole
session volume totals and counts of unmatched minutes are separate. A
completed comparison may be REVIEW. Stop on acquisition/validation failures;
no inference that a sparse response is an actual halt or independently
complete. Preserve source evidence rather than filling gaps or choosing a
volume correction. No production data, journals or collector writes.

This increment qualifies the comparative acquisition/rollup experiment,
not a polling facsimile or trading strategy. The December 4 Schwab journal
is partial-session; later comparisons must restrict to actual recorded
observations and separately model receipt timing. Use retained Nasdaq halt
evidence to investigate halt intervals; missing bars alone are insufficient.
No additional Nasdaq or Schwab requests are planned here.
