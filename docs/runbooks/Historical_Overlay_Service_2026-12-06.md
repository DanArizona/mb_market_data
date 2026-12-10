# Attended Historical Overlay acquisition service

Opt-in experimental two-window workflow, for a completed session outside active
polling. Start the separate foreground service with --serve and an explicit
--max-requests (1..20; initial qualification 5). Then start the existing
historical viewer with --historical-evidence-root and
--enable-historical-acquisition on exact loopback 127.0.0.1.

The worker owns one lazy authenticated client. No password prompt until an
eligible missing/partial source is selected. A nonsecret selection heartbeat
identifies the latest symbol, exact day, data/evidence roots and unique worker
run ID. Old or expired intent and nonmembers are ignored; rapidly superseded
selections are coalesced before request dispatch. An already in-flight request
cannot be cancelled. The viewer does not import credentials or create a client.

Each request reuses the existing attended acquisition checks and per-bundle
operation lease. No application retry; minimum 12 seconds after a completed
request before the next; fixed total application request budget for that
explicit invocation. A provider or validation error stops the service; no
automatic restart. Ctrl+C or exhaustion closes the client. Restart requires
explicit operator action and a new budget. Retained successful/empty responses
remain protected across restarts.

The historical refresh tick detects newly published exact-symbol minute
evidence, rebuilds only the selected overlay through the same indexed replay
cutoff, and notifies Charts and Indicators. It never advances replay, adds quote
observations or changes membership. Missing/partial caches and read errors
remain visible. The viewer's local status reports worker state and budget;
stopping the viewer does not stop an independent service, but selection intent
expires after 12 seconds. Stop both terminals when done.

This is an isolated historical QA service: no production writes, no changes to
daily polling or live OHLCV worker, no date selection yet. SDK transport retries
are not measured. New tests use fake clients and no external network.
