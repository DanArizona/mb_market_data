# Historical halt-anchor batch screening

Extends the isolated experiment, without altering its original GOVX probe.
Default symbols: GSIW AGXI NTHI JAGX NCI. Use the same completed dated journal.
Reuse the complete Nasdaq raw XML and normalized feed already acquired under
the GOVX directory, checking its date, identity, and SHA-256 hashes. No new
Nasdaq request is needed.

Run the new probe without --fetch-minute first. Inspect halt counts, valid
quote counts, constant-price episodes, missing quote evidence and existing
history inventory. AGXI is intentionally retained as a sparse-history stress
case. Missing quotes or missing candles do not constitute a price mismatch.

The explicit --fetch-minute option checks existing immutable minute bundles,
then uses a single authenticated client for at most five missing eligible
symbols. No application retry; one second between requests. A rate limit,
authentication failure, ambiguous error, or unexpected HTTP failure stops the
batch. An HTTP 404 is recorded and the next symbol may be tried. Never overwrite
existing successful raw bundles. A saved but empty response is not refetched.
Use --details on a subsequent offline invocation for full per-halt JSON.

The original accepted Overlay, journal, shared history and indicator sources
remain untouched. This is a diagnostic, not production qualification.
