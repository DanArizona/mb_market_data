# Historical session calendar (experimental)

Enable with --enable-historical-date-selection in the completed historical
Overlay launch command. The Time Controls pop-up calendar contains only
identity-validated completed daily journals with matching saved session
bounds. Weekends and every gap between accepted dates are disabled. Previous
and Next step through the actual accepted dates, not a weekday approximation.

Calendar selection prepares an entirely new dated replay controller, selected
symbol projector, history and halt readers, baseline lookup, information and
polling-health source. Only a completed matching candidate replaces the old
context. A failed load leaves the previous session selected. The same server
and controls stay mounted. Date changes open at the completed session end;
retain the symbol if it was ever a member that day, otherwise choose the
alphabetically first final Hot, Focus or Uni member, in that priority.
Graph display settings and replay speed are retained; dated references and
viewports reset. All callbacks which read the session are serialized during
replacement; no cross-date evidence reuse.

Initial trial is read-only, with no acquisition flag and no provider calls.
The independently attended historical worker remains single-session. If
acquisition is separately enabled, the viewer binds to only the selected
date's channel; an old in-flight request may finish under its original date.
A cross-date service with one shared client is future work. A completed saved
journal is not necessarily a full-session audit pass. The catalog is a
snapshot at viewer launch; restart the viewer to discover newly finished days.

No changes to production, ordinary Real Time, existing evidence or journals.
Ten additional offline tests, expected total 539. Desktop verification of
the portal, both themes and actual cross-date load latency remains required.
