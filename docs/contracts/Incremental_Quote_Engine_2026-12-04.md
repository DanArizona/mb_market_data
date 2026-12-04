# Incremental quote indicator engine — first offline increment

## Scope

December 4, 2026. Continue the accepted all-symbol engine objective without changing running collection, Overlay, authentication, historical acquisition, or production. The initial common explicit active target set consists of the unnormalized rolling quote-counter volume and Range, pRange and nRange. Reuse the existing calculation definitions, input eligibility, freshness allowances and range finalization. The existing selected-symbol full-prefix path remains the comparison reference. Normalized #1 still needs the dated historical daily candle median; this increment does not claim to implement its all-symbol baseline integration. #2–5, whole-session quote-counter variants, persistence and continuous publication remain separate.

## State and update semantics

- Consume complete schema-v2 membership/acquisition events in the existing causal replay order. Reject duplicate/out-of-order events and incomplete membership revision sequences. Validate acquisition/row identities before modifying affected symbols. This is not a replacement for the journal audit or a live-tail adapter.
- Track each admitted symbol separately. Membership identifies the currently active roster; retain compact prior state through demotion and re-admission, including delayed outcomes from earlier revisions. Do not replay all symbols for each acquisition.
- Counter receipts are sorted by receipt time, then acquisition availability and identity. Ordinary updates append; overlapping requests can insert earlier receipts. Retain the maximum supported rolling horizon (300 seconds) relative to the latest valid receipt plus the immediately preceding entire equal-receipt group. The retained predecessor is needed to reproduce the exact gap and equal-receipt-conflict policy. This bounds retained history by the sample density in that horizon (not a hard count under arbitrary identical-time inputs). A later old receipt may refine that window. Never clamp counters or infer unobserved volume. Full-day counter decreases remain the separate selected-symbol investigation.
- Price state retains the latest coherent OH(L) reference and latest eligible outcome key/reason. Allow provider revisions that narrow a range. Do not substitute chart-sampled extrema.
- Evaluation uses an explicit time at/after the last applied availability; time-only evaluation can age existing results without new observations. Backward seek rebuilds from the replay prefix. No scheduled stale-result publishing yet.
- Configuration allows an explicit common subset of supported targets. Share the same normalized evidence; range composition uses existing dependencies. Do not add a general graph resolver, tier-specific policies or per-tier scheduling yet.

## Verification

12 synthetic test methods added to the existing 430-test workspace verifier (442 expected). Compare entire rolling-window and range result records against existing selected-symbol full-prefix evaluation at successive cutoffs, including all supported rolling durations, overlaps, conflicts, gaps, provisional opening, staleness, revised price references, late admissions, demotion, target selection and a 600-symbol fixture. Bounded-state check exercises 1000 successive observations. No provider calls, live writes or new history requests are required. The source refactor extracts shared input normalization and range finalization rather than changing the accepted arithmetic/quality policies. New tests are authored, not executed on MasterBot yet.

## Next

Run the workspace suite. Then integrate normalized #1 with explicitly supplied/updated validated dated references and measure one-pass saved-journal processing, including agreement against full-prefix selected-symbol results at selected checkpoints. Follow with derived-series retention and a read-only continuous worker only after performance/correctness evidence. The separate automatic history pilots remain independent. Tier-based activation remains an accepted future option.
