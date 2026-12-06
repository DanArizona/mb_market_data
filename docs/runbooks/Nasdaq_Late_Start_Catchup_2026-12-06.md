# Nasdaq late-start catch-up trial

Base: December 4 collector checkpoint d6cf90e. Only explicit late-start
plans with the existing automatic Nasdaq service enabled qualify.
The source starts with a dated historical RSS request, then retains the
existing alternating CURRENT/HISTORICAL one-request-per-minute cadence.

Freeze the first valid history snapshot's latest eligible regular-session
pre-source-start LUDP/M episode per symbol. Keep all raw captures and full
episode receipt history. Already-resumed symbols qualify. Queue most recent
halt first (symbol tie-break) under the existing Nasdaq command identity,
and use the same membership writer, identity proof, manual precedence,
future-effective revision and capacity rules. Already-Hot catch-up requests
are ignored with a receipt instead of issuing a redundant revision.
The immutable candidate roster is retained in nasdaq/startup_catchup.json;
submission progress uses the existing inbox and receipt identities.
A source restart reuses the frozen roster; partial submission resumes.
No late-discovered older episode changes the frozen roster after completion.
Ordinary post-cutoff episodes still qualify independently.
Normal start policy is unchanged.

Status reports distinguish waiting for history, submitted, pending, effective
as published, ignored, rejected and failed. SUBMITTED is not successful
admission. Current membership may subsequently change. On a whole-controller
restart, the existing owner-bound inbox rules still reject obsolete pending
commands; the catch-up does not silently retry or bypass this safeguard.
Capacity rejection and other failures are retained for operator inspection;
there is no automatic capacity increase, eviction or forced repromotion.
No pre-open, previous-day or future halt is admitted by catch-up.
No earlier quote observations or membership effective times are invented.

Offline tests cover history-first startup, normal-start cutoff, duplicate
and resumed episodes, invalid feed/date, frozen roster, partial submission
recovery, fresh episode admission, already-Hot no-op, future-effective nested
membership, manual demotion, capacity rejection, and status reporting.
Live qualification remains separate. Do not use a production data root
for synthetic tests or resume the already-completed December 4 journal.
