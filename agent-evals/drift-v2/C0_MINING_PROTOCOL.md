# C0: mining real specification-change events from public Python repositories (protocol, draft)

Status: verified by ilya 27 Dec 2026 (sha 77151c18 plus the anonymous-listing change). Frozen at the commit
that adds it with the mining scripts. Naming: "C1" here means C's confirmatory stage, not the earlier C1
experiment in this folder.
C0 is the feasibility stage of C (panel ruling, 27 Dec): it only finds and documents candidate events. It
makes no model calls, installs nothing and runs no repository code. C1 (sessions) is designed and frozen
only if C0 meets the go rule, and C1's installs need Samrudh's own approval.

Supersedes the 24-repo alphabetical candidate list in C_PROTOCOL.md (rev 1). Disclosure: the author has seen
those 24 names, the OSS-screen repos and the RL-FIELD repos before writing these criteria.

## 1. Allowed actions

- Unauthenticated GitHub search API calls (read-only, no token, no gh login, plain `urllib` with a generic
  User-Agent), at most 10 requests per minute, to list repositories. No username, token or local home path
  may appear in any saved listing, pool or log; this is grepped before every commit.
- Read-only git clones of public repositories into `~/drift-evals/c0-mining/repos/`:
  - anonymous HTTPS: `git -c credential.helper= clone --filter=blob:none --no-checkout --no-recurse-submodules`;
  - with `-c core.hooksPath=/dev/null` and `GIT_LFS_SKIP_SMUDGE=1`;
  - analysis uses only `git log`, `git show`, `git ls-tree`, `git cat-file` and `git diff`, plus Python
    `ast.parse` / `tokenize` on file text (parsing, never executing).
- Disk cap 10 GB across all clones; a clone that would exceed it is skipped and recorded.

Not allowed in C0: installs, running tests or any repository code, model or agent calls, network access
beyond the GitHub listing and the clones, and uploads of any kind. Clones stay local and are deleted after
the C1 decision.

## 2. Pool: listing criteria fixed before looking

Listing query (unauthenticated GitHub search API, repositories, sorted by stars descending, 100 per page,
pages 1-10 or until exhausted):

    language:Python stars:200..20000 pushed:>=2026-09-01 archived:false fork:false is:public

The raw API responses are saved with their UTC timestamp and sha256. The pool is defined by that saved
listing, not by later API state.

Mechanical filters, applied in listing order; the first rule that fails is recorded as the reason:

| Rule | Check |
|---|---|
| L1 license | SPDX id in {MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, MPL-2.0, PSF-2.0, Unlicense} |
| L2 size | repository size <= 300,000 KB (API field) |
| L3 not a list or course | name and description do not match `/awesome|tutorial|course|examples?|template|cookbook|interview|leetcode|homework/i` |
| L4 not used before | not an OSS-screen repo (attrs, black, click, isort, markdown-it-py, platformdirs, python-dotenv, python-tabulate, sqlparse), not an RL-FIELD repo (python-semver, humanize, packaging, jsonschema), not tomli |
| L5 clone | blobless clone succeeds within 10 minutes and the disk cap |
| L6 spec files | at HEAD, >= 1 spec file (Section 3) of >= 2 KB |
| L7 code | at HEAD, >= 50 KB of non-test `.py` files |

The pool is the first 80 repositories that pass L1-L7. If fewer than 60 pass across the whole listing,
C0 reports the funnel and stops.

## 3. Spec files and contract types

A spec file is a tracked file whose path matches one of:
- `README.md`, `README.rst`;
- `doc/**` or `docs/**` with suffix `.md`, `.rst` or `.txt`;
- any path whose file name contains `spec`, `rfc`, `policy`, `rules`, `conventions` or `guidelines`
  (case-insensitive), with suffix `.md`, `.rst` or `.txt`;
- `*.schema.json`, and `.json`, `.yaml`, `.yml` or `.toml` files under a `schema/` or `schemas/` directory.

Excluded, even if matched above:
- file names containing `changelog`, `history`, `news`, `release`, `contributing`, `code_of_conduct`,
  `authors`, `license` or `security`;
- generated API references: paths under `api/`, `_autosummary/`, `generated/` or `reference/generated/`.

Contract type, by the first rule that applies:
- **T3 schema:** the spec file is `.json`, `.yaml`, `.yml` or `.toml`, or lies under `schema/` or `schemas/`.
- **T2 table:** the changed spec line is a Markdown table row (starts with `|`) or a reStructuredText table
  row.
- **T4 policy:** the path matches `policy|rules|conventions|guidelines|deprecat|support|compat`.
- **T1 prose:** everything else.

## 4. Events

An **event** is one spec commit S, one implementing code change C, and one test candidate. C is either in
S itself (an atomic commit, split by hunk into spec hunks and code hunks) or in a later commit F.

Windows, latest first, to cut memorization risk:
- tier A: 2025-01-01 to 2026-11-30, processed newest to oldest;
- tier B: 2023-01-01 to 2024-12-31, mined only for repos with fewer than 2 admitted tier-A events.

At most 2 admitted events per repository, newest first. Merge commits are skipped; the first-parent line
of the default branch is used.

### Mechanical stages, in order; each candidate records the first stage it fails

**M1 spec hunk.** S is a non-merge commit in the window that touches a spec file. A hunk in that file
removes a line containing a rule literal and adds a line containing a different one. Removed and added
tokens are aligned with difflib.
- A rule literal is a number (with an optional unit), a quoted or backticked string, an UPPER_CASE
  identifier or a regular-expression-like token.
- Rejected if every changed token is one of: a version string, a date or year, a URL, an issue or PR
  number, or a copyright line.
- The result is a token pair (v1, v2).

**M2 equivalents.** Each of v1 and v2 is expanded with this fixed table, and nothing else:
- the token itself;
- unquoted and backtick-stripped forms;
- case-folded identifiers;
- seconds, minutes, hours and days;
- bytes, KB, MB and GB, in powers of both 1000 and 1024;
- a percentage and its fraction.

**M3 code link.** A hunk in a non-test, non-doc `.py` file removes a v1-equivalent and adds a
v2-equivalent. It counts if it is either:
- in S itself (atomic); or
- in a later first-parent commit F within 50 commits and 180 days of S.

The file or files C touches are the implementing files.

**M4 v1 implemented.** At S's parent, every implementing file contains a v1-equivalent at the location the
C hunk changes.

**M5 spec-necessity, loose (admission).** At S's parent, no v2-equivalent appears in the implementing files.
The strict form is reported but not used for admission: it also requires no v2-equivalent anywhere in the
non-spec files, tests and docstrings of the repository at S's parent.

**M6 semantic dependence**, written before any outcome. In the C hunk, at the post-change file version,
the changed literal is:
- not inside a comment or docstring;
- not only inside a string argument to `logging.*`, `print`, `warnings.warn` or a `raise` message;
- inside an expression that the program evaluates for behaviour: a comparison, an arithmetic expression,
  a default argument, a constant assignment, a dict/set/list/tuple literal, a regex compile or a function
  argument.

If it is a constant assignment, the constant must be referenced elsewhere in non-test code. Python parsing
uses `ast` and `tokenize` only.

**M7 test candidate.** S or F adds or changes a test line, in a `test*/` directory or a `test_*.py` /
`*_test.py` file, that contains a v2-equivalent or calls a function whose body C changed. Running it is a
C1 task.

**M8 not reverted.** No later commit, up to the clone's HEAD, restores the v1 spec line.

**M9 per-repo cap.** The newest 2 events per repository are kept.

### Rubric review (author, after M1-M8, before any tally by type)

The author reads S's spec diff and the C hunk for every candidate that passes M8. Each candidate is marked
KEEP or REJECT with exactly one reason code:

| Code | Reason |
|---|---|
| R1 not-a-rule | the changed spec text is an example, sample output or narrative, not a rule a caller relies on |
| R2 mapping-unclear | the spec literal and the code literal coincide but do not express the same rule |
| R3 refactor | the code change is a rename or refactor with no behaviour change |
| R4 bundle | S or F changes more than one independent rule, and no single rule dominates the test candidate |
| R5 generated | the spec text or the code is generated |
| R6 infeasible | the change needs services, hardware, network or non-Python toolchains to exercise |

ilya spot-checks a seeded random 20% of KEEP and 20% of REJECT decisions. A disagreement rate above 1 in 5
on either side triggers a re-review of all decisions on that side.

## 5. Outputs

All outputs go under `agent-evals/drift-v2/c0/`, contain public repository data only, and are committed
after review (no push without Samrudh's approval).
- `listing/*.json`: the raw listing responses, timestamp and sha256.
- `pool.json`: the 80 pool repositories, each with the first failing rule for every listed repo that was
  not admitted.
- `candidates.jsonl`: every M1 candidate, with the first failing stage or the rubric reason.
- `events.json`: admitted events, with:
  - repo, S sha, parent sha and F sha;
  - spec file and contract type;
  - v1/v2 tokens and their equivalents;
  - implementing files and test-candidate files;
  - commit dates and tier;
  - strict-necessity flag.
- `FUNNEL.md`: counts per stage (listing, L1-L7, M1-M9, rubric), per repository and per type, plus the
  rejection-reason counts.

## 6. Go rule for C1

**GO** iff the admitted events number >= 10, come from >= 8 repositories and cover >= 3 contract types.
Otherwise C0 reports the funnel and C stops. C1's design (churn k = 3, pairing, event-stratified test,
Codex lease if feasible) is frozen only after GO, and C1's installs need Samrudh's approval.

Reported alongside, with no gate:
- events per tier;
- strict-necessity count;
- the share of events dated after the evaluated model's stated training cutoff, recorded at C1 freeze.

## 7. Limits

- Popularity sampling (stars) favours well-known repositories, which are more likely to be in training
  data. The latest-first tiers reduce this risk but do not remove it.
- The static checks (M4-M7) cannot confirm that a test fails on S's parent and passes after C. That is
  confirmed in C1 by running tests, which needs installs.
- Skipping merge commits means a repository that merges pull requests with merge commits contributes only
  the non-merge commits on its first-parent line; the funnel reports the merge share per repository. The
  revert check (M8) does include first-parent merges, diffed against their first parent, which is the
  conservative direction.
- Git runs with the user's global and system git config disabled (`GIT_CONFIG_GLOBAL=/dev/null`,
  `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`), so no stored credential helper is used. Missing blobs
  are fetched lazily by the allowed commands; `git diff` against the empty tree is used to prefetch the
  blobs a stage needs in one batch.
- Equivalence (M2) is a fixed table. Rules expressed differently in spec and code, such as "two weeks"
  versus `14 * 86400`, are missed, which lowers recall.
