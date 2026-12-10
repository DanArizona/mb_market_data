# Workspace mode and Time Controls

The Workspace Mode radio group is now at the top of the Time Controls activity
panel. This panel is accessible in both Historical and Real Time. The main
workspace retains its read-only mode/status and acquisition/committed-stream
messages; there is no duplicate mode selector.

In a Real Time attachment the displayed session date, calendar navigation,
play, step, restart, seek input/button, replay speed and replay tick are
disabled. Direct replay callback submissions cannot advance or change live
state. Read-only committed-stream updates remain enabled. Historical controls
continue to operate as before.

This is a layout and control-gating change only. A radio click does not attach
to a different controller, start a collector, enable membership writes, or
change historical/live authority. Explicit validated live attachment and
separate viewer launch remain required. Backtest remains disabled.

Historical date-switch performance is a separate optimization: the current
loader fully projects a new dated journal through the end before publishing
it, so changing calendar months is inexpensive while changing sessions is
not. The user observed 20+ seconds for Dec 4 and 30+ for Dec 3. Profile the
actual completed-session load and consider bounded state snapshots / caching
before changing replay semantics. No performance improvement claimed here.

Offline regression count: 540. Two existing layout expectations updated and
one additional direct live replay callback regression. Desktop qualification
of both modes remains required. No provider requests or production changes.
