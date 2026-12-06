# Known Issues

## KI-1 — Bake elapsed time sometimes found reset

**Status:** Open — under investigation.

**Symptom.** Operators report that the bake elapsed time shown for
a bake in progress is sometimes found to be lower than expected —
in some reports at or near zero — although the bake was started
considerably earlier and was not stopped or restarted. Bake timing
therefore appears inconsistent with the bake's actual start time.

**Impact.** A bake whose elapsed time is misread may be run long
or judged complete at the wrong time. Operators should treat
unexpected elapsed-time readings as suspect and verify bake timing
against their own records until this issue is resolved.

**Cause.** Not yet identified.

**Fix.** None available. This entry will be updated when the
investigation concludes.
