# First volume indicators: regular-session volume and share turnover

**Version-2 update (November 29):** The strict missing-candle rules and original verification evidence below describe version 1. The active sparse-volume policy is documented in [Sparse Volume Coverage Investigation](Sparse_Volume_Coverage_Investigation_2026-11-29.md). Definition v2 sums reported volume in nonempty acquired Schwab sessions, excludes entirely empty sessions, and stops the current numerator at the supported completed request/receipt boundary. Reprepare old references locally; v1 records and raw sources are retained. The updated workspace suite expects 306 tests.

**Decision date:** November 29, 2026

**Scope:** First experimental calculation and Indicators panel. Example #5,
relative cumulative volume at the same time of day, is implemented by the
subsequent [shared-history increment](Historical_Volume_Reference_2026-11-29.md).
The original two-indicator evidence below remains specific to that earlier checkpoint.

## Accepted definitions

The operator accepted examples #3 and #4 together and clarified that price in
the original volume-times-price formula is the current price. Using the same
price to define current market capitalization makes price cancel:

```
regular_session_turnover_percent = 100 * regular_session_volume / shares_outstanding
```

There is no current-price or market-cap input in this definition. Summing
price times volume across bars is not part of the accepted first calculation.
The denominator is shares outstanding, not freely traded float. Repeated trading
can make turnover exceed 100%; this is not a percentage of distinct shares or
owners that changed hands.

## First input basis: completed five-minute bars

The first adapter deliberately uses one consistent candle dataset:

```
regular_session_volume = completed_bar_total - completed_preopen_volume
```

Both operands are sums of returned, completed, session-date candles in the same
snapshot. The total stops at the regular-session close. The preopen operand
contains the returned candles before the regular open. Their difference equals
the sum of returned completed regular-session bars.

This is displayed as **Regular-session volume — completed 5-minute bars**. It is
not a claim of instantaneous quote-counter volume, nor a claim that all overnight
trading was captured. Missing preopen bars cancel out of these two operands;
missing regular-session bars do not, and cause partial coverage.

The existing `quote.totalVolume`, `extended.totalVolume`, and opening-selection
volume around 09:25 are not mixed into this subtraction. Precise Schwab quote
counter coverage/reset behavior and a matching full preopen baseline have not
been established from genuine retained responses in the development workspace.
An exact quote-counter adapter remains a separate bounded investigation.

## Session, time and quality rules

- Opening and closing times come from the matching saved daily controller plan.
  The viewer does not assume 16:00 or infer the close from the final candle.
  A shortened session can therefore end at 13:00.
- An absent or malformed matching plan leaves the indicators unavailable while
  ordinary chart replay remains usable. The Dash environment does not need a
  new calendar dependency to read an already saved schedule.
- Include only the selected symbol and session, completed intervals, and bars
  that match the source cache. Exclude postmarket and unfinished intervals.
- Show the volume's **through time** separately from evaluation time and cache
  receipt. A currently unfinished interval contributes nothing yet.
- Compare represented intervals with expected five-minute boundaries. Missing
  opening/interior intervals and an old final interval remain visible.
- Missing bars are not zero-volume bars, including during halts. A numeric sum
  with missing intervals is explicitly **Partial data**; turnover inherits that
  status. Actual returned zero-volume bars are valid zero values.
- Before the first usable regular-session bar, show Waiting rather than zero.
- Historical mode models each bar as available at completion. A later download
  can supply historical bars, so this is not an exact reconstruction of original
  live delivery. Live mode also requires the recorded source receipt.
- Live freshness is evaluated using an explicitly supplied current time; the
  calculation core itself never reads the wall clock.

## Shares-outstanding reference

Use the latest stated positive, integral, finite `shares_outstanding` value in
eligible same-session quote observations at or before the evaluation cutoff.
Retain its acquisition identity and observation time in the result.

An absent/normalized-null field can carry the last eligible same-session
reference, with its actual observation time visible. An explicitly invalid
value (zero, negative, Boolean, nonfinite or fractional) invalidates the reference
until another valid statement is observed. Do not silently revive an older valid
value after an explicit invalid update. Never infer shares from a differently
timed market cap and price.

Missing shares leave turnover unavailable while regular-session volume can
remain visible. A percentage greater than 100 is allowed. Very small positive
values are displayed as less than 0.0001% rather than rounded to zero.

## Small framework implementation

- `indicator_core.py` registers two immutable version-1 definitions with units,
  update rules and an explicit dependency from turnover to volume. The pure
  calculation functions do no file I/O, provider calls, UI work or clock reads.
- `overlay_indicators.py` adapts one existing selected-symbol Overlay snapshot
  and returns both results with source, coverage and timing metadata.
- Recalculation over a single session's small bar tuple is intentionally
  stateless. Repeated refresh, restart, backward seek and a supplied corrected
  dataset produce fresh values without double-counting. A future incremental
  implementation can preserve this interface when measurement justifies it.
- The current live controller's strict completed-prefix acceptance rule remains
  in place. Corrected-dataset unit checks do not imply a new live correction
  ingestion policy.
- `indicator_view.py` presents the two results on the existing Indicators tab.
  Both follow the successfully selected chart symbol. No formula parameters or
  thresholds are invented for these fixed definitions.
- The existing selected-symbol OHLCV worker supplies candles. The indicator
  panel does not add provider requests or alter acquisition demand.

The broader [architecture document](Indicator_Framework_Architecture_2026-11-28.md)
remains a proposal beyond this accepted first increment. There is no strategy,
trading, optimization, multi-symbol demand manager, or general backtest engine
in this delivery.

## Offline checks and operator review

The workspace verifier includes mathematical, data-time, session-boundary and
Dash callback checks. It blocks external network access and credential prompts.
Fixtures are synthetic and identify their source accordingly. These checks do
not establish real Schwab field semantics or claim a MasterBot desktop review.

**Development verification:** 241/241 workspace tests passed in 4.508 seconds,
with zero failures, errors or skips, using Dash 2.18.2 and Plotly 6.5.2. The 41
new checks cover the core/adapter, real serialized Dash callbacks, session-plan
identity and the raw-validated saved-session launcher. A separate review ran
those 41 checks successfully and found no blocking correctness issue. A local
browser rendering check could not run because the browser executable was absent
and its download was unavailable. The subsequent MasterBot evidence below
supplies the saved-session desktop demonstration.

### MasterBot verification and saved-session display — November 29

The operator reported **241/241 PASS in 7.942 seconds**, zero failures/errors/
skips, using `dashing` with Dash 2.18.2 and Plotly 6.5.2. The verifier reported
no real provider calls or production changes. Its `desktop_visual_verified`
flag remained false because that automated suite does not inspect the desktop;
the operator subsequently supplied separate screenshot evidence.

The screenshot shows the Indicators tab in Historical mode for MSFT on the
November 27 session:

| Displayed item | Value |
| --- | --- |
| Evaluation time | 12:59:58 ET (workspace state 12:59:58.330 ET) |
| Regular-session bar volume | 2,310,071 shares |
| Volume through | 10:25:00 ET |
| OHLCV received | 10:25:07 ET |
| Shares outstanding | 7,426,194,552 |
| Shares observed | 12:59:58 ET |
| Turnover | 0.0311% |
| Coverage | 11 of 41 completed five-minute intervals; 30 absent trailing intervals |
| Result quality | Partial data on both cards |

Independent arithmetic from the displayed inputs gives
`100 * 2,310,071 / 7,426,194,552 = 0.031107062760399...%`, correctly rounded
to 0.0311%. The interval counts are consistent: 09:30 through 10:25 is eleven
five-minute intervals, and at 12:59:58 only forty-one intervals have completed.
The final 12:55-13:00 interval is still incomplete at that replay instant.
Thus the thirty absent completed intervals correctly propagate partial status
to both volume and turnover. The older MSFT candle receipt is consistent with
the known selected-symbol acquisition workflow; the screenshot alone does not
independently establish why later candles were not collected.

This completes the **saved-session desktop demonstration of the first
completed-bar indicator pair**. The two cards, formulas, status, coverage and
timing metadata render legibly. The source-details expander is collapsed in the
submitted image and is not visually verified there.

This evidence establishes displayed arithmetic and timing consistency, not an
independent audit of the raw candle sum or shares-outstanding accuracy, complete
MSFT session coverage, live update qualification, or Schwab quote-counter scope.
No additional market session is required to proceed to historical baseline #5.

On MasterBot, from the existing experimental checkout:

```bat
git -C "%USERPROFILE%\mb_overlay_unified_qa_20261124" pull --ff-only origin experiment/overlay-unified-release-20261124
```

Then:

```bat
conda activate dashing
cd /d "%USERPROFILE%\mb_overlay_unified_qa_20261124"
call verify_overlay_workspace.cmd
```

For a concrete saved-session review, this launcher finds the newest validated
saved MSFT candle bundle named by the November 27 plan:

```bat
python -u -B probes\view_saved_volume_indicators.py --plan-file "%USERPROFILE%\dailyflow_qa\daily_flow_candidate_20261106\market_data\output\daily_session\2026-11-27\plan.json" --symbol MSFT --port 8054
```

Open `http://127.0.0.1:8054` and select **Indicators**. The command reads the
existing journal, plan and immutable candle evidence. No open market,
authentication or collector restart is required. If a saved symbol bundle is
absent, it reports that fact and makes no request.

The displayed volume may end before the session close if the worker later
followed another symbol. That is displayed as partial/stale coverage rather
than filled in. The historical launcher attaches one symbol's candle bundle;
run it with another `--symbol` (and a free port) to load that symbol's bundle.
Ordinary historical chart selection may display quote-only evidence for a
symbol whose candle bundle is not attached.

Useful operator review: compare volume-through time and interval coverage with
the saved chart, inspect the shares-outstanding value/time, and confirm that the
turnover equals 100 times the displayed volume divided by that denominator.
Partial coverage should remain explicit on both cards. A desktop screenshot and
the short verification summary are sufficient; no full console transcript is
needed.

## Follow-on example: #5

Next, prepare the median cumulative regular-session volume through each aligned
time boundary across the prior 30 completed trading sessions. Accumulate within
each historical session before taking the cross-session median. Today's volume
must use the matching time boundary and a compatible volume basis.

The original two-card increment did not implement the 30-session baseline.
The later November 29 [history-store and relative-volume implementation](Historical_Volume_Reference_2026-11-29.md)
adds that calculation, its shared catalog and explicit preparation command.
Genuine provider coverage remains to be checked on MasterBot. Provider history
remains the primary broad-research source; bounded fixed-observation studies
retain decision D-031's coverage limits.
