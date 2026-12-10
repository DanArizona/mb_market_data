# Attended historical Overlay acquisition trial

Use the existing --historical-evidence-root directory already read by the
Historical Overlay. No new history catalog or indicator-store schema.
Default mode is read-only inspection; --fetch explicitly authorizes one
application-level Schwab price_history request for one symbol/date.

Validate the completed daily plan/journal and exact schedule, check all
currently supported sources, and reject paths inside the production data
root. Only unacquired sessions or partial request scope need a request.
Existing one-minute bundles, empty captured responses and complete native
regular-session scope are reused. Explicit resolution upgrades or refresh
of retained data are future policy choices.

A per-bundle operation lease and repeated discovery gate precede authentication.
Request one-minute extended-hours data from midnight to the actual saved
regular close, with no application retry. Save exact valid HTTP 200 response
bytes and SHA-256 manifest atomically in DATE-SYMBOL/minute; never overwrite.
Retain valid empty responses. Failed HTTP or invalid payloads do not become
discoverable evidence. No SDK transport attempt count is assumed.
Read back with the same historical evidence reader used by the viewer.

This is a separate attended CLI, not browser-triggered acquisition. Existing
running viewer may need symbol reselection or restart to load new evidence.
Run the live trial outside active polling. No changes to production, journals,
shared history or existing six experiment bundles.
