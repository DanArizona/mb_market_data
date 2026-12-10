# Historical Overlay: reuse existing native candle evidence

The completed-session historical reader now discovers exact symbol/date evidence
from the existing one-minute experiment directory, the daily plan's live OHLCV
root and the shared history catalog. No provider calls or writes.

Choose one source without splicing generations:
1. Nonempty retained one-minute evidence with full requested session bounds.
2. Nonempty saved live cache whose original request covers the regular close.
3. Nonempty native five-minute shared-history slice for the exact regular schedule.
4. Nonempty partial saved live cache.
5. Retained empty response or no source (distinguished explicitly).

The shared-history lookup uses its existing raw/hash/normalized validation and
read-only SQLite connection. The native regular-only cache has a separate
validated display-cache version, not an extended-hours source or live update.
Native five-minute evidence is never represented as one-minute aggregation.
Missing bars remain absent, independent of the request scope. Corruption of an
examined source is surfaced instead of falling back silently. Native five-minute
bars alone do not create one-minute halt-price anchors.

This step does not acquire MSFT or other missing symbols, change indicator
baselines, or modify the existing live acquisition cadence. Date selection and
controlled historical acquisition remain separate subsequent steps.

Offline verification: 510 tests (502 existing plus eight discovery tests).
For desktop verification, use the existing historical evidence launch command.
MSFT on December 4 was confirmed absent from all three checked locations and
should still be quote-only until a new acquisition or other valid source appears.
