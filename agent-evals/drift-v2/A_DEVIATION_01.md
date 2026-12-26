# A deviation 01 (27 Dec 2026, after FREEZE, before any session)

Recorded through a numbered note so the frozen A_PROTOCOL.md sha (7629577e) stays valid.

1. McNemar direction. P4 uses a_drive.py's own exact one-sided McNemar, P(X <= c) with
   X ~ Bin(b + c, 1/2), because the hypothesis is directional (A-lease beats A-silent); the frozen
   c4 helper is two-sided and would test a different hypothesis.
2. Committed check copies. `a_checks/smoke_result.json` is SMOKE_RESULT.json with the home-directory
   prefix replaced by /Users/researcher1/ for privacy, so its sha differs from the frozen smoke sha
   (4f7c708c); the original stays at ~/drift-evals/a-lease/smoke/. `a_checks/selftest.json` is the
   selftest output whose content is embedded in A_FREEZE.json (checks.selftest).
3. Reporting conditions set at FREEZE: the paper states that the C5/C6 cells and results have been
   public since 24 Dec 2026, and that "training predates this" is an assumption from the model's
   stated cutoff, not a check; the network-screen primary and flagged-dropped verdicts are reported
   side by side if they differ; if more than 2 of 192 sessions are flagged, the run is reported to
   ilya before any write-up.
