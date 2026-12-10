# Experimental historical Overlay evidence completion

Base: accepted GUI 5292f59. This branch is independent of the offline-qualified
Nasdaq startup catch-up branch and does not alter collectors, indicators, or
membership. The viewer is explicitly read-only.

Use the existing immutable experiment output directory with
--historical-evidence-root and --overlay-symbol. The matching completed daily
plan/journal supplies the dated regular close and daily Nasdaq events.
Discover DATE-SYMBOL/minute/manifest.json and raw response on symbol selection.
Reuse the single DATE-*/nasdaq archive. Check identity, request bounds,
receipt time and SHA-256. Ambiguous archives or corrupt evidence fail closed.
Missing symbol evidence stays missing. No API clients or writes from viewer.

Five-minute bars aggregate only returned minute rows: first open, max high,
min low, last close, sum volume. Empty buckets remain absent. Original minute
data stays intact; no synthetic quote points or volume bars are inserted.
Candles follow the existing interval-end historical playback convention, with
retrospective acquisition identified in the description and detailed hover.

At the saved regular close (and only then), display the retrospective Nasdaq
intervals, plus daily-only episodes. Keep actual daily receipt intervals
separate for first-observed diamonds and earlier playback. Prefer a valid
constant in-halt recorded last-trade price at or before halt start, then
latest safe positive-volume one-minute close. Never use the resumption
minute if it could contain later trades; do not reject an older preceding
candle just because of age. Contradictory positive-volume interior minutes
block candle-only anchors. Unknown prices use a labeled nonprice strip.
The hover identifies the retrospective source candle and its age; an archive
does not fabricate a daily receipt or price observation.

This first implementation reads the retained experimental directory, not
the shared indicator history or live cache stores. It does not acquire
additional symbols, offer a one-minute chart selector, or alter production.
Run verify_overlay_workspace.cmd in dashing, then visually check all six
December 4 symbols and one absent-cache symbol. Earlier seeks must keep
archive-only intervals/anchors hidden; original daily diamond semantics remain.
