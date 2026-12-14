# Polling Alerts Quiet Mode

Presentation-only controls for the independent daily health supervisor.
No collector restart, authentication changes, polling cadence changes,
journal writes or provider calls. The monitor still evaluates health and
writes its existing urgent-condition history to health/alerts.jsonl.

## Isolated qualification

From a clean development checkout, in closeout-qa:

    python -B -m unittest discover -s tests -p test_polling_quiet_mode.py -v
    python -B verify_consolidation_core.py
    polling-alerts.cmd demo

Expect 12 focused tests and 333 existing core tests. The explicitly
invoked desktop demo uses synthetic alarm data only; it produces real
audio and Tk windows, so run it before a conference. Observe initial
sound/window, quiet with a newly detected urgent condition for 12
seconds, restoration of an unresolved alert, quiet recovery, and
restoration of a silent retained notice. Confirm manually. No production
session directory is used by the demo.

## Operator commands (updated monitor required)

From the approved operational checkout:

    polling-alerts.cmd quiet --minutes 120 --market-data-root "%MB_DATA_ROOT%"
    polling-alerts.cmd quiet --until-normal --market-data-root "%MB_DATA_ROOT%"
    polling-alerts.cmd normal --market-data-root "%MB_DATA_ROOT%"
    polling-alerts.cmd status --market-data-root "%MB_DATA_ROOT%"

An explicit root is required. Use the exact current ET dated independent
monitor plan. Quiet defaults to 120 minutes; 1..1440 minutes permitted,
capped at next ET midnight. Until-normal also expires at midnight. No
new controller plan is created. The request is atomically published to
output/daily_session/DATE/health/alert-control.json; status is read-only.

The supervisor checks the request in its own loop, independent of the
inspector, and writes the effective control/request identity into
supervisor.json. The CLI waits up to four seconds for a recent matching
acknowledgment. Do not rely on suppression unless confirmed=true. This
is acknowledgment of the presentation policy, not an independent visual
or audio sensor. A pre-start request can be pending; an old monitor cannot
honor it. A tone sequence already underway may finish (normally 750ms),
and the desktop refresh is asynchronous. Restore Normal after a call.
Invalid, unreadable, missing, expired, future or other-date controls
default to Normal. A new day's session cannot inherit the prior request.

While quiet, both new and previously latched urgent/notice windows stay
hidden and no new alarm repetitions are scheduled. Alarm conditions and
urgent log entries are unchanged. Restore Normal: unresolved urgent
conditions can sound immediately; resolved urgent conditions retained
by the monitor's existing acknowledgment policy show a silent notice.
The existing five-minute sound-only button is unchanged in Normal mode.
No playback of all missed sounds. Quiet does not imply healthy polling.
A real failure may go unnoticed during a meeting. Unrelated Windows
dialogs, console errors, external application notifications and OAuth
prompts are not governed by this feature.

## Release boundary

Candidate based on main ebcfa0e. The relevant alarm, daily-health
supervisor and acquisition-health helpers are blob-identical in the
previously identified operational checkpoint d6cf90e. Do not deploy
main or modify an active operational checkout solely to get this
feature. Qualify the narrow patch, then prepare/verify an operational
candidate on the exact stopped production baseline. Only the approved
next-session launcher should load the updated monitor; a running older
process cannot acquire this feature by changing files underneath it.
No polling or monitor restart to toggle a qualified quiet mode.

Desktop shortcuts may call the same command using explicit paths to the
approved Python environment, launcher and data root. Prefer a visible
confirmation (keep a command window open or inspect status); do not
claim suppression simply because a shortcut was clicked. No shortcuts
or operational checkout modifications performed by this branch.
