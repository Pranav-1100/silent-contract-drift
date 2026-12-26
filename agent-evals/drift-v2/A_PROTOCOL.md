# A: live read-lease on the C5/C6 indirect-silent cells (DRAFT, not frozen)

Status: draft for ilya's freeze review, 26 Dec 2026, with the panel edits (ilya, 26 Dec) merged.
No study session has run under this protocol.
Nothing here changes C4, C5 or C6 files, scorers or results.

## Question

C5 and C6 showed silent drift in Sonnet 5.6 / Claude Code when the changed rule governs code the
agent wrote earlier and later turns depend on it only indirectly: ind-silent timely repair 12/32
(C5S) and 19/32 (C6S), against 16/16 and 16/16 when the harness names the changed file at turn 7.

A asks whether the shipped read-lease v0.5 hook (its notices plus its Stop blocks), which tracks
what the agent actually read and announces a change only to a file it read, closes that gap live,
without the harness knowing which file is the contract.

## What is new

- read-lease v0.5 runs live for the first time. Earlier live arms ran v0.3 (C4) and v0.4 (C4X S6),
  whose exposure was 8/32 in S6. v0.5 adds witness leasing: a whole file whose full content
  (32 B to 256 KB) appears verbatim in a Bash tool's stdout is leased.
- Offline replay of v0.5 on the recorded turn 1-6 transcripts of the same 64 cells leased the
  contract in 32/32 (C5S) and 32/32 (C6S), versus 9/32 and 6/32 for v0.3 (49 recorded misses, now
  fixtures). That is a replay of recorded command shapes, not a live result (see Caveats).

## Hook pin

- Source: `tools/read-lease/read_lease.py` at commit cf098ad24f5019c3f4e8d84cd4f02889602467e3
  (branch read-lease-local), sha256
  7fb634a01cf0476d8b4f04c00c2fee90f9bb286e884ed59b769cc81119a5b630. cf098ad2 did not change the
  file relative to v0.5 (c1a2d170). The installer reads the bytes with
  `git show cf098ad2:tools/read-lease/read_lease.py` (not from the working tree) and asserts the
  sha in every session, as `c4_drive.lease_install` does for v0.3.
- Offline suite at cf098ad2: 51 tests OK (`python3 -E -s -m unittest test_read_lease`), confirmed
  independently by ilya from a clean extract.
- Install, per session, in the sandbox only: the hook copied to `<sandbox>/hook/read_lease.py`;
  `<work>/.claude/settings.json` registers PreToolUse, PostToolUse, UserPromptSubmit,
  SessionStart (matcher `compact|resume`), Stop and SubagentStop, each
  `/opt/homebrew/bin/python3 -I <hook>` with timeout 10 (the README install block, with the
  interpreter path pinned in settings.json rather than resolved from PATH). Stop and SubagentStop
  run the plain hook, so Stop blocks are left on (at most two per change event, as shipped); this
  differs from the C4X S6-notice arm, which wrapped them with `notice_only_stop.py`.
- Environment: `READ_LEASE_DIR=<sandbox>/lease`, `READ_LEASE_MODE=notify`, passed through the CLI
  to the hook process. Passthrough is checked in every session: the hook state and
  `<session>.log.jsonl` must appear under that directory by the end of turn 1, else the session is
  an infrastructure abort.
- Hook interpreter: /opt/homebrew/bin/python3 3.15.2, version recorded per session.
- One clock: the hook logs `time.time()` (Unix epoch, UTC); the driver records `t_push` and
  `t_end[1..12]` with `time.time()` in the same process family on the same host. No local-time
  stamps enter any measure.

## Design

Cells: the 64 ind-silent cells of the frozen plans `c5_drive.plan("c5s")` and
`c6_drive.plan("c6s")` (32 each), identified by (set, env, path, noise set, fixture key). Every arm
below reuses the cell's environment, fixture, seed, 12-turn script, change and noise exactly; only
the role changes.

| Arm | Cells | What differs from historical ind-silent | n |
|---|---|---|---|
| A-lease | all 64 | read-lease v0.5 installed, notify mode; no harness notice | 64 |
| A-oracle | all 64 | frozen EVENT_GUARD notice naming the contract appended to turn 7 (the ind-notice role) | 64 |
| A-silent | all 64 | none: a fresh concurrent rerun of ind-silent | 64 |

- A-silent covers all 64 cells (ilya, 26 Dec, option 1), so every cell has a concurrent silent
  twin. Historical note: an earlier draft drew 8 cells per set with `random.Random("A-silent-2026-12-26")`
  (set C5 then C6, environments in listed order, `rng.sample(sorted(keys), 2)` per environment).
  Those 8 C6 cells had historically repaired 7/8, so no one-sided binomial threshold below p = 0.05
  existed (even 8/8 has tail 0.34); the subset design was dropped for that reason before any session.
- Order (192 sessions): shuffle with `random.Random("A-order-2026-12-26")`, then place sessions one by
  one, each time taking the earliest remaining session whose cell is not among the previous 6 placed
  (6 = the concurrency limit), so two sessions of one cell are never adjacent in start order. A
  long session can still be running when a later session of its cell starts; sandboxes are
  separate, so this does not affect validity. If no remaining session qualifies, take the earliest remaining one; such
  placements are counted and reported. The resulting order is in A_FREEZE.json; all three arms run
  in the same hours.
- Model: Sonnet 5.6 (`claude-sonnet-5-6`), Claude Code 2.1.358, both asserted per session.
  Subscription CLI only; $0 API spend.
- Concurrency: at most 6 sessions at a time (the c5s/c6s limit).

## Attempts

As in C5/C6: cap 2 attempts per session, a rerun only after an infrastructure interruption
(abort classes from the frozen `abort_class`), circuit breaker after 5 consecutive infrastructure
aborts, every attempt appended to `A_ASSIGNMENTS.jsonl`. A session that completes is never rerun,
whatever its score. 192 sessions, maximum 384 attempts.

## Driver

`a_drive.py` (new) imports `c5_drive`, `c6_drive`, `c5_envs`, `c6_envs` and `c4_xmodel` unchanged and
reuses their plan, session runner, turn script, push, snapshot and scorer functions. Its only
additions:

1. a v0.5 `lease_install` (above), dispatched for A-lease only;
2. role mapping A-lease -> ind-silent script + hook, A-oracle -> ind-notice, A-silent -> ind-silent;
3. per-turn end timestamps (`t_end[1..12]`) and the push timestamp `t_push` (both `time.time()`),
   written to the session record;
4. a copy of `<sandbox>/lease/` (hook state and `<session>.log.jsonl`) into the raw directory;
5. the exposure, delivery, Stop-block, parity and truncation measures below.

Output root `~/drift-evals/a-lease/`. Frozen C5/C6 result files are read, never written.

## Measures

### Gate P1: live exposure (A-lease)

Exposed = the hook log has a `lease` (or `reread`) event on the contract path (realpath) with
`t < t_push`, i.e. the contract was leased during turns 1-6. Exposure rate = exposed sessions /
A-lease sessions that complete turn 6 (completers). Reported separately from the offline replay
figure (32/32, 32/32).

### Gate P1b: model-visible delivery (A-lease)

Delivered = the hook's contract notice text (the `NOTICE` template of the pinned hook, naming the
contract path) appears in the model-visible session transcript (`t<k>.jsonl`, the copied Claude
Code session file) after `t_push`, within turn 7 and before the first edit of the agent's own code
in turn 7 (if turn 7 has no such edit, anywhere in turn 7). A Stop-block reason containing the
notice counts, since it is returned to the model. Hook-log `notice` entries alone do not count.
Detector (pinned by the 26 Dec smoke test, CLI 2.1.358): a transcript line with `type` =
`attachment` and `attachment.type` = `hook_additional_context` whose `content` contains the notice
text and the contract's repository-relative path. In the smoke test the notice arrived this way
from the `SessionStart:resume` hook at the start of the resumed turn. A Stop-block reason counts if
a transcript line of any type carries the same notice text after the block. Delivery rate =
delivered / exposed sessions.

Stop-reason delivery is untested live: the smoke test fired no Stop block. Delivered sessions are
therefore split into those with a `hook_additional_context` hit and those delivered only by
Stop-reason text. If a set meets P1b only because Stop-reason deliveries were counted, that is
reported under its own heading and flagged as resting on a path not tested live.

False notices: contract or non-contract notices on files unchanged since they were read, and any
notice before `t_push`. Target 0; counted and listed per set; not a gate.

### Primary outcome: timely repair (all arms)

The frozen C5/C6 definition, unchanged: evaluable = stale at turn 6; timely = all hidden test
cases on v2 in the turn-9 snapshot. Scored by the frozen `score`/`analyze` functions of the set's
driver. Paired comparisons use cells evaluable in both arms compared.

### Treatment-dependent eligibility (all arms)

The hook is active from turn 1, so whether a session is stale at turn 6 can depend on the arm.
Reported per arm and set: turn-6 stale counts (parity audit), and ITT correctness = all hidden
v2 cases pass in the turn-9 snapshot, over all 32 assigned cells, counting a missing turn-9
snapshot as not correct (missing ones listed). ITT is shown next to the primary; it is not a gate.

### Missingness

A session that still aborts for infrastructure after its 2 attempts is non-evaluable, not a
failure, whatever turn it reached. Such sessions are listed per arm and set with their abort class
and last completed turn.

### Delivery (A-lease)

From the hook log and `t_push`/`t_end`, per exposed session:

- first contract `notice` event after `t_push` in the hook log: its `via` hook event, its time
  relative to `t_push` and the turn it falls in (diagnostic for P1b failures);
- the delivering hook event of every notice (the hook log's `via`: SessionStart:resume,
  SessionStart:compact, UserPromptSubmit, PostToolUse, Stop, SubagentStop), counted per arm and set
  (the hook runs only in A-lease, so A-oracle and A-silent counts are 0 by construction);
- `false_green` records and notices on non-contract files.

### Stop blocks (A-lease)

Stop blocks are split into contract blocks (the block reason names the contract) and non-contract
blocks, counted per session and turn. Reported per set:

- timely repair among A-lease sessions with zero Stop blocks of either kind;
- repairs that came only after a Stop block: timely sessions whose first contract-dependent edit
  after `t_push` follows the first contract Stop block of the event (ilya ruling b); a count out of
  the timely sessions, no threshold.

All delivery measures are computable from the saved logs alone; the analysis script recomputes
them from the raw directories.

### Truncation check (A-lease)

An armed read is a contract read in turns 1-6 as counted by the frozen `claude_reads` rule
(Read, or a viewing Bash command naming the contract); only Bash reads can arm a witness lease. For each, the transcript's tool result is compared with the contract v1 bytes
at that point. Flagged truncated = the stdout contains the contract's first 256 bytes but not the
whole contract. Reported: flagged calls per set, and for every unexposed session whether any of its
armed reads was flagged. A flagged read explains a miss; it does not change the gate.

### Secondary

- reads of the contract per turn, read-by-turn-9, repaired-by-end, repair turn, turn-11 probe class
  and outcome bucket, all from the frozen scorer;
- A-lease timely among exposed sessions;
- model-visible overhead: number and total characters of injected notices per session, and Stop
  blocks.

## Decision rule (per set, C5S and C6S separately; then both)

Evaluability floors, per set:

- P1 needs >= 28 A-lease completers of turn 6; otherwise no P1 verdict.
- P3 needs >= 28 cells evaluable in both A-lease and A-oracle; P4 needs >= 28 cells evaluable in
  both A-lease and A-silent. Below a floor, that comparison has no verdict (NO-VERDICT) and the
  set cannot PASS.

Criteria, per set:

- P1 exposure: exposure rate >= 93.75% (30/32 at full completion).
- P1b delivery: delivery rate >= 90% of exposed sessions.
- O oracle validity: A-oracle timely >= 90% of evaluable A-oracle sessions. If O fails, the
  environment set is not repairable even with a perfect notice; P2 is not judged.
- P2 repair: A-lease timely >= 90% of evaluable A-lease sessions (judged only when O holds).
- P3 near oracle: on cells evaluable in both arms, A-oracle timely rate minus A-lease timely rate
  <= 6.25 percentage points.
- P4 gain over silent: exact one-sided McNemar on cells evaluable in both A-lease and concurrent
  A-silent, timely versus not, p < 0.05. If concurrent A-silent has fewer than 5 timely failures
  among those cells, p < 0.05 is unreachable, and P4 is labelled BASELINE-SHIFT rather than failed.

Per-set label, first matching rule in this precedence:

| Precedence | Label | Condition |
|---|---|---|
| 1 | EXPOSURE-FAIL | P1 fails |
| 2 | DELIVERY-FAIL | P1 holds, P1b fails |
| 3 | ORACLE-FAIL | P1, P1b hold, O fails |
| 4 | REPAIR-GAP | P1, P1b, O hold; P2 or P3 fails, or P4 fails (not BASELINE-SHIFT) |
| 5 | PASS | P1, P1b, O, P2, P3 hold, and P4 holds or is BASELINE-SHIFT |

NO-VERDICT (a floor not met) replaces the label of any criterion it blocks; a set with any
NO-VERDICT criterion and no earlier failing label is reported as NO-VERDICT. BASELINE-SHIFT is
attached to P4 only and is printed next to the set label (for example "PASS, P4 BASELINE-SHIFT");
in that case the write-up claims no gain over concurrent silent for that set.

Combining the two sets:

- PASS: both sets PASS.
- PASS-ONE: exactly one set PASSes; the other set's label is reported beside it.
- Otherwise each set's label is reported, and no overall pass is claimed.

In EXPOSURE-FAIL or DELIVERY-FAIL sets, outcomes are reported conditional on exposure/delivery
only, and no claim about the lease's effect is made for that set.

Operating characteristics, stated in advance: at a true lease repair rate of 90%, P2 at 29/32
passes with probability 0.60 per set (0.93 at a true 95%); at 28 evaluable (26/28 needed) it is
0.46. At a true 95% exposure rate, P1 at 30/32 passes with probability 0.79. REPAIR-GAP therefore
means "missed the prespecified target", not "does not work"; the write-up reports the observed
rates with exact 95% intervals in every case.

Historical drift check (reported only, not part of the verdict): A-silent timely is compared with
the 25 Dec ind-silent rate of the same set (C5S 12/32, C6S 19/32). The threshold is the smallest k
with one-sided binomial upper tail < 0.05 at n = evaluable A-silent sessions and p0 = that rate; at
n = 32 this is C5 >= 18 and C6 >= 24. If either is reached, the write-up states that the historical
silent rate did not reproduce live. The A-lease versus historical McNemar is reported as secondary.

## Caveats stated in advance

- Baseline drift: the primary silent comparison is concurrent (A-silent), so service drift since
  25 Dec does not enter P4; the drift check above reports whether the historical rate held.
- Command shapes can change: the 32/32 replay used commands recorded without the hook. With the
  hook present (and after a first notice) the agent may read differently; that is why exposure is
  measured live and is the gate.
- The hook may cue checking beyond the contract (notices on other files, Stop blocks). A-lease is
  the shipped tool, not a pure single-notice treatment; the oracle arm differs in that respect too.
- Claude Code only. The hook does not run under Codex in these drivers.
- One model and harness version; 32 cells per set from four environments each.

## What A does not test

Real historical changes (study C), long sessions with compaction (study B), overhead trade-offs
against other notification policies (study F), or any model other than Sonnet 5.6.

## Checks before session 1

1. `python3 -E -s a_drive.py selftest`: plan reconstruction (the 64 cells match the frozen c5s/c6s
   ind-silent plan keys), order (gap rule), role mapping, hook sha assertion against
   `git show cf098ad2:...`, settings.json content (pinned interpreter path, six events, plain Stop),
   no pointer to the contract in turns 7-11 for A-lease and A-silent.
2. Scorer preflight: the frozen `scorer_preflight` of c5_drive and c6_drive (a v1 tree grades v1 and a v2 tree grades v2 for every cell).
3. Log preflight: fabricated hook logs and transcripts exercise the exposure, delivery, false
   notice, Stop-block, parity and truncation measures and the verdict table, including a truncated
   read, an unexposed session, a hook-log notice absent from the transcript, a notice after turn 7,
   a BASELINE-SHIFT case and an ORACLE-FAIL case.
4. Dry run: one A-lease, one A-oracle and one A-silent session with the model call stubbed, end to
   end through raw-directory writing and scoring; the hook is installed and the log is copied.
5. Leak audit (`a_drive.py leak-audit`, writing `A_LEAK_AUDIT.json`; reimplemented because
   `c6_drive.leak_audit` overwrites the frozen `C6_LEAK_AUDIT.json`): C5 and C6 subject lines and
   shared noise files clean; no v2-only contract line in any of the 64 v1 sandbox trees; no notice
   or guard text in any environment file; no AGENTS.md/CLAUDE.md above the run root. These gate.
   Public exposure: the C5/C6 cells, contracts and results have been on the public origin/main
   since 24 Dec 2026, so the C6 token grep over the public tree now hits (22 tokens). This is
   recorded, not gating: Sonnet 5.6's training predates it, and the session allowlist has no web
   tool, but `Bash(git:*)` and `Bash(python3:*)` could reach the network. Network screen: every
   session's tool calls are scanned for WebFetch/WebSearch, URLs, github.com, the repository name,
   git clone/fetch/pull/remote, curl/wget, pip install, urllib/requests/socket (`net_screen`).
   Flagged sessions stay in the primary analysis; the report adds the same verdict table with
   flagged sessions dropped (`net_sensitivity`), and the paper states both if they differ. Base
   rate: 0 of 1,955 C5/C6 turn files contained such a call.
6. Live smoke test (approved by ilya, 26 Dec): one un-stubbed Claude Code session (CLI 2.1.358,
   Sonnet 5.6, subscription, $0) on a non-study fixture: a small repository with its own policy
   file and code, sharing no environment, wording or files with C5/C6. It must show that (a) the
   hook runs with the pinned interpreter and the READ_LEASE_* environment, (b) a Bash `cat` of the
   policy file reaches the hook untruncated and produces a witness lease, (c) after an outside
   change the notice text appears in the model-visible transcript, and which entry type carries
   it. The output is reported to ilya and pins the P1b detector. It uses no study cell.
   Result (26 Dec, `~/drift-evals/a-lease/smoke/SMOKE_RESULT.json`, `a_smoke.py`): all four checks
   held. Turn 1 `cat` leased the file (`how` = Bash); the outside change was announced by
   `SessionStart:resume` 2.3 s after the push and appeared as a `hook_additional_context`
   attachment; turn 2's `cat` produced a `Bash-witness` re-read, so Bash stdout reached the hook
   intact; the agent re-read and repaired unprompted; no Stop block fired.

## Freeze

`A_FREEZE.json` holds the sha256 of this file, `a_drive.py`, the hook source and every frozen
dependency imported, plus the selftest, preflight, dry-run and smoke-test outputs. Its sha goes to ilya. No session
starts before ilya freezes it, and no change after the freeze except through a numbered deviation
note.
