# First Massive historical REST pilot — 2026-12-10

Base ca51b7a. A bounded operator-invoked probe, not a production acquisition service.

Massive Stocks Basic includes end-of-day minute aggregates and 5 API calls
per minute. Official references:
- https://massive.com/stocks
- https://massive.com/docs/rest/quickstart
- https://massive.com/docs/rest/stocks/aggregates/custom-bars

Use one completed earlier trading session, initially MSFT 2026-12-08, midnight
ET through actual regular close. Resolve schedule through the existing XNYS
calendar in closeout-qa. Request unadjusted 1-minute bars in ascending order
with limit 5000, inclusive final millisecond. One HTTPS GET to api.massive.com
with Authorization Bearer header. No redirects, retries, SDK, environment
changes, Schwab calls or subscription purchase. Plan-only default. --fetch
requires explicit operator action, --ecfg pointing to the existing shared
encrypted configuration, and a hidden local vault-password prompt. The
operator has chosen to keep MASSIVE_API_KEY alongside the existing Schwab
entries in secure_schwabdev.ecfg. Use mb_tools.secure_config.read_ecfg_value
to retrieve only MASSIVE_API_KEY; the generic reader decrypts the dictionary
locally. No Schwab client, token database access, vault write or credential
migration. Do not paste the key or password in a chat, command line, output
file or Git. If terminal cannot hide input the prompt fails closed. A
separate pilot still needs its own unlock; no cross-process password sharing.
No live session request.

Retain immutable evidence in a unique output/massive-rest-pilot directory:
plan, HTTP receipt, raw successful response, coverage/rollup manifest, exact
microshare normalized five-minute bars and compact result. Reject non-200,
unmatched, paginated, malformed, oversized or key-echo responses. No
credential-bearing exception text or HTTP error body. Empty regular data is
not a numerical pass. Compare direct minute totals with the established
five-minute computation; PASS proves that local arithmetic agrees for this
returned REST payload, not completeness against another provider or stream.
Do not assume current-day feed coverage or historical-reference readiness.

Offline gate: call verify_overlay_workspace.cmd in dashing (654 expected,
644 previous plus six synthetic pilot tests and four vault integration tests).
Then in closeout-qa with the existing encrypted file populated by the operator:
python -B probes\probe_massive_rest_pilot.py --session-date 2026-12-08 --symbol MSFT --ecfg "%USERPROFILE%\MBV\secure_schwabdev.ecfg" --fetch

Actual HTTP acceptance, documented feed semantics, native stream revisions
and REST compatibility, 30-session reference acquisition, and durable
continuous acquisition/indicator publishing remain unqualified. Retain
existing polling checkout and all Schwab production behavior unchanged.
