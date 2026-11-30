# Quote-volume basis investigation — November 30, 2026

**Status:** first retained-evidence diagnostic completed; quote-based indicator definitions not changed.

The operator ran `probes/inspect_quote_volume_basis.py` at checkpoint
`b6fbb2e8559af8319f2ec02fe3a86fa470d15de3` against the active November 30
journal and previously acquired OHLCV bundles. No provider calls or journal/history
writes were made.

## Findings

Q is Schwab quote.totalVolume; E is extended.totalVolume; P is the reported
same-date preopen five-minute candle sum; R is the reported regular-session
five-minute candle sum through a boundary.

| Symbol | Valid realtime Q observations | Q decreases | First quote receipt ET | First Q | P | E |
|---|---:|---:|---|---:|---:|---|
| MSFT | 1671 | 0 | 09:30:00.551 | 1256240 | 82129 | 0 |
| AEHL | 1548 | 0 | 09:30:00.551 | 2923603 | 1016765 | absent |
| AKTX | 26 | 0 | 10:13:00.414 | 3162 | 0 | absent |

The first MSFT and AEHL observations have pre-09:30 provider quote and trade
timestamps and previous-session regular-market trade timestamps. Their receipts
are after the open. These are plausible provisional opening references, not proof
of the volume field's exact as-of timestamp. AEHL's saved 09:25 selection
observation has Q=2834536; it is 89067 shares below the first 09:30 quote.
No eligible 09:25 selection quote was found for MSFT or AKTX.

| Symbol | Boundary ET | After-boundary Q | R | Q minus first Q | Q minus first Q minus R |
|---|---|---:|---:|---:|---:|
| MSFT | 09:35 | 2114108 | 789245 | 857868 | 68623 |
| MSFT | 09:40 | 2449981 | 1071719 | 1193741 | 122022 |
| MSFT | 09:45 | 2793579 | 1374789 | 1537339 | 162550 |
| MSFT | 09:55 | 3306965 | 1808780 | 2050725 | 241945 |
| AEHL | 09:35 | 3380971 | 277865 | 457368 | 179503 |
| AEHL | 09:40 | 3681023 | 480079 | 757420 | 277341 |
| AEHL | 10:00 | 4291693 | 837543 | 1368090 | 530547 |
| AEHL | 10:25 | 5503643 | 1588088 | 2580040 | 991952 |

At these boundaries the after-boundary quote receipts were within 0.654 seconds
of the boundary. Exact trade inclusion and delivery time remain uncertain.
The discrepancy increases substantially during the regular session, so a fixed
preopen offset cannot reconcile Q and the candle sum. Subtracting P or E is
not justified as an exact compatible regular-session quote-volume calculation.
The precise cause of the difference is not established.

AEHL Q stayed at 3380971 across the observed 09:35 halted boundary. AKTX,
manually admitted after the open, had Q=3162 versus R=2862 at 10:15. Its later
Q=3184 had the same last regular trade timestamp (09:57:43.828 ET) as its first
quote. Counter updates need not coincide with advances of that timestamp;
do not deduplicate counter observations solely by trade timestamp.

## Proposed next step (not yet accepted or implemented)

Keep the qualified five-minute indicators and historical curves available.
Investigate availability of plausible opening quote references across the
opening roster, using original receipt, provider quote/trade timestamps and
regular-market trade timestamp. No additional provider calls are needed for
this coverage check. A 09:25 quote is not an exact 09:30 reference.

An independently labeled quote-counter increase since a documented reference
can update at quote cadence. Preserve the reference's identity and timing,
reject incompatible/reset counters, and never silently substitute a candle
preopen volume for a quote reference. For late admissions without a valid
opening reference, retain the completed-candle regular-session volume and
expose a separately labeled quote-counter change since first observation if
useful. A candle-plus-quote-delta hybrid would be an estimate on mixed bases,
not exact regular-session volume.

Keep the existing #5 candle-based numerator and denominator matched at the
same completed boundary until an independently compatible high-frequency
historical basis or explicitly accepted estimation policy exists. This is not
a proposal to halt the current collection or discard the completed work.
