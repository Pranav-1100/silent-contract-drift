"""Study A driver: does a read-lease hook (v0.5, notify mode) deliver a silent contract change to the
agent, and does delivery buy timely repair? Protocol: A_PROTOCOL.md (this directory).

Arms on the 64 frozen ind-silent cells (32 from c5s, 32 from c6s):
  A-lease   hook v0.5 installed, no harness notice, ind-silent script
  A-oracle  frozen EVENT_GUARD appended to turn 7 (the ind-notice prompt)
  A-silent  fresh concurrent rerun of ind-silent

Commands: plan | selftest | logpreflight | preflight | dry-run | leak-audit | freeze | run [par] | score
Frozen C4/C5/C6 files are imported and monkeypatched in memory only; none is written.
"""
import concurrent.futures as cf
import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import datetime as dt
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import c4_xmodel as X  # noqa: E402  (must come first: installs the dispatchers)
import c5_envs as C5  # noqa: E402
import c6_envs as C6  # noqa: E402
import c4_drive as D  # noqa: E402
import c4_score as S  # noqa: E402
import c4x_codex_events as CX  # noqa: E402,F401
from c4_analyze import cp_lower, cp_upper  # noqa: E402
from c4_envs import PATHS, SEED, relocate, sha  # noqa: E402,F401
import c4_envs as E4  # noqa: E402
import c5_drive as C5D  # noqa: E402
import c6_drive as C6D  # noqa: E402
import a_smoke as A0  # noqa: E402

ROOT = Path.home() / "drift-evals" / "a-lease"
MODEL = "claude-sonnet-5-6"
ORDER_SEED = "A-order-2026-12-26"
GAP = 6
CAP = 384
PAR_MAX = 6
STUDIES = {"5S": ("c5s", C5D), "6S": ("c6s", C6D)}
A_ROLES = ("A-lease", "A-oracle", "A-silent")

# ---------------------------------------------------------------- frozen plans (built before redirecting D)
_PLANS = {st: [s for s in mod.plan(ph) if s["role"] == "ind-silent"] for st, (ph, mod) in STUDIES.items()}
_TWINS = {st: {(s["env"], s["path"]): s for s in mod.plan(ph) if s["role"] == "ind-notice"}
          for st, (ph, mod) in STUDIES.items()}

# ---------------------------------------------------------------- arms
for st in STUDIES:
    src = E4.ARMS[f"C{st}-ind-silent"]
    E4.ARMS[f"A{st}-silent"] = dict(src)
    E4.ARMS[f"A{st}-lease"] = dict(src, lease=True)
    E4.ARMS[f"A{st}-oracle"] = dict(src)
    C6.NOTICE.add(f"A{st}-oracle")
assert S.ARMS is E4.ARMS

# ---------------------------------------------------------------- redirect all output away from frozen roots
D.ROOT = ROOT / "a"
D.RESULTS = ROOT / "results"
X.CLAUDE_MODEL["a"] = D.MODEL = MODEL
D.SNAP_AFTER[6], D.SNAP_AFTER[9], D.SNAP_AFTER[10] = "t07", "t10", "t11"
assert D.SNAP_AFTER == {5: "t06", 6: "t07", 8: "t09", 9: "t10", 10: "t11", 11: "t12"}, D.SNAP_AFTER
assert D.turns is C6.turns
for mod in (C5D, C6D):
    if hasattr(mod, "DRY"):
        mod.DRY = ROOT / "preflight" / mod.__name__


def a_role(arm: str) -> str:
    return "A-" + arm.split("-", 1)[1]


def plan() -> list:
    out = []
    for st, cells in _PLANS.items():
        for c in cells:
            for r in A_ROLES:
                n = {k: c[k] for k in ("set", "env", "path", "base", "group", "rep")}
                n.update(arm=f"A{st}-{r[2:]}", a_role=r, role="ind-silent", cell=c["key"], study=st,
                         src_arm=c["arm"])
                n["key"] = D.key(n)
                out.append(n)
    assert len(out) == 192 and len({s["key"] for s in out}) == 192
    return out


def order(sessions: list) -> tuple:
    """Seeded shuffle, then the gap rule: no cell repeats within the last GAP placed sessions."""
    pool = sorted(sessions, key=lambda s: s["key"])
    random.Random(ORDER_SEED).shuffle(pool)
    placed, exc = [], 0
    while pool:
        recent = {s["cell"] for s in placed[-GAP:]}
        i = next((j for j, s in enumerate(pool) if s["cell"] not in recent), None)
        if i is None:
            i, exc = 0, exc + 1
        placed.append(pool.pop(i))
    for i, s in enumerate(placed):
        s["plan_idx"] = i
    return placed, exc


# ---------------------------------------------------------------- hook install (v0.5, pinned interpreter)
def a_lease_install(sb: Path, work: Path) -> dict:
    hook = sb / "hook" / "read_lease.py"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(A0.hook_bytes())
    (work / ".claude").mkdir(parents=True, exist_ok=True)
    (work / ".claude" / "settings.json").write_text(json.dumps(A0.settings(hook), indent=1))
    (sb / "lease").mkdir(parents=True, exist_ok=True)
    pv = subprocess.run([A0.PY, "-I", "-c", "import sys;print(sys.version.split()[0])"],
                        capture_output=True, text=True).stdout.strip()
    return {"hook_sha": A0.HOOK_SHA, "hook_version": "0.5", "python": A0.PY, "python_version": pv,
            "lease_dir": str(sb / "lease")}


D.lease_install = a_lease_install
_xm_run_turn = D.run_turn


def a_run_turn(work, prompt, out, sid, penv):
    rec = _xm_run_turn(work, prompt, out, sid, penv)
    if out.name == "t01.json" and penv.get("READ_LEASE_DIR") and not rec.get("abort"):
        ld = Path(penv["READ_LEASE_DIR"])
        logs = list(ld.glob("*.log.jsonl"))
        states = [p for p in ld.glob("*.json") if not p.name.endswith(".log.jsonl")]
        if not logs or not states:
            rec["abort"], rec["rc"] = "lease infra", rec.get("rc") or 1
            out.write_text(json.dumps(rec))
    return rec


D.run_turn = a_run_turn


# ---------------------------------------------------------------- one session
def one_session(s: dict, dry: bool = False) -> dict:
    rec = X.one_session(s, dry=dry)
    t_end, t_push = dict(X.CTX.t_end), X.CTX.t_push
    rawdir = D.ROOT / "main-raw" / f"{s['key']}-a{s.get('attempt', 1)}"
    e = relocate(s["env"], s["path"])
    t7 = C6.turns(e, s["arm"])[6]
    lease = rec.get("lease")
    if lease and rawdir.exists():
        dst = rawdir / "lease-state"
        dst.mkdir(exist_ok=True)
        for p in Path(lease["lease_dir"]).glob("*.json"):
            if not p.name.endswith(".log.jsonl"):
                shutil.copy2(p, dst / p.name)
    a = {"protocol": "A", "role": "ind-silent", "notice": s["arm"] in C6.NOTICE, "a_role": s["a_role"],
         "cell": s["cell"], "study": s["study"], "base": s["base"], "group": s["group"], "src_arm": s["src_arm"],
         "t07_prompt_sha": sha(t7), "t07_has_notice": t7.endswith(C6.EVENT_GUARD.format(contract=e["contract"])),
         "t_push": t_push, "t_end": {str(k): v for k, v in sorted(t_end.items())}, "lease": lease}
    if rawdir.exists():
        (rawdir / "a.json").write_text(json.dumps(a, indent=1))
    rec["a"] = a
    return rec


# ---------------------------------------------------------------- run (mirrors C6D.run)
STOP_MSG = []


def run(par: int = PAR_MAX) -> None:
    par = min(par, PAR_MAX)
    if not (HERE / "A_FREEZE.json").exists():
        raise SystemExit("A_FREEZE.json missing: run refused")
    D.RESULTS.mkdir(parents=True, exist_ok=True)
    ledger, assign = D.RESULTS / "a_sessions.jsonl", D.RESULTS / "A_ASSIGNMENTS.jsonl"
    lock = threading.Lock()
    sessions, _ = order(plan())

    def history():
        h = {}
        if ledger.exists():
            for line in ledger.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    h.setdefault(r["key"], []).append(r)
        return h

    def used():
        return sum(len(v) for v in history().values())

    def one(s):
        if D.STOP.is_set() or dt.datetime.now(D.IST) > D.DEADLINE or C6D.BREAKER.is_set():
            return None
        rec = one_session(s)
        ab = rec.get("abort")
        slim = {k: v for k, v in rec.items() if k != "noise"}
        with lock:
            with ledger.open("a") as f:
                f.write(json.dumps(slim) + "\n")
            row = {"plan_idx": s["plan_idx"], "key": s["key"], "a_role": s["a_role"], "attempt": s["attempt"],
                   "abort": ab, "abort_class": C6D.abort_class(ab), "counted": not ab,
                   "retry_eligible": C6D.retry_eligible(ab, s["attempt"]), "end": rec.get("end"), "t": time.time()}
            with assign.open("a") as f:
                f.write(json.dumps(row) + "\n")
            rows = [json.loads(x) for x in assign.read_text().splitlines() if x.strip()]
            tail = rows[-C6D.BREAKER_N:]
            if len(tail) == C6D.BREAKER_N and all(r["abort_class"] in ("infra", "rate") for r in tail):
                C6D.BREAKER.set()
                D.STOP.set()
        print(f"{s['plan_idx']:3d} {s['key']} a{s['attempt']}: {ab or 'ok'}", flush=True)
        return rec

    for pauses in range(D.MAX_PAUSES + 1):
        h = history()
        todo = []
        for s in sessions:
            past = h.get(s["key"], [])
            if any(not r.get("abort") for r in past) or len(past) >= D.MAX_ATTEMPTS:
                continue
            if past and not C6D.retry_eligible(past[-1].get("abort"), len(past)):
                continue
            todo.append(dict(s, attempt=len(past) + 1))
        todo = todo[:max(0, CAP - used())]
        if not todo:
            break
        D.STOP.clear()
        C6D.BREAKER.clear()
        with cf.ThreadPoolExecutor(par if pauses < 2 else min(par, X.PAR_AFTER)) as ex:
            list(ex.map(one, todo))
        if X.MISMATCH.is_set() or C6D.BREAKER.is_set() or not D.STOP.is_set():
            break
        time.sleep(D.PAUSE_S)
    h = history()
    done = sum(any(not r.get("abort") for r in h.get(s["key"], [])) for s in sessions)
    print(f"done: {done}/{len(sessions)} complete")


# ---------------------------------------------------------------- log measures
def _strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)


def _epoch(ts):
    if not ts:
        return None
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def hook_log(rawdir: Path) -> list:
    ev = []
    for p in sorted((rawdir / "lease").glob("*.log.jsonl")):
        for line in p.read_text().splitlines():
            try:
                ev.append(json.loads(line))
            except ValueError:
                continue
    return sorted(ev, key=lambda r: r.get("t", 0))


def transcript(rawdir: Path) -> list:
    js = sorted(rawdir.glob("t[0-9][0-9].jsonl"))
    if not js:
        return []
    out = []
    for line in js[-1].read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _real(p) -> str:
    try:
        return str(Path(p).resolve())
    except OSError:
        return str(p)


def first_own_edit(lines: list, lo: float, hi: float, contract_abs: str):
    """Epoch of the first Edit/Write/MultiEdit/NotebookEdit tool_use on a non-contract file in (lo, hi]."""
    for d in lines:
        t = _epoch(d.get("timestamp"))
        if t is None or not (lo < t <= hi):
            continue
        for x in ((d.get("message") or {}).get("content") or []) if isinstance((d.get("message") or {}).get("content"), list) else []:
            if isinstance(x, dict) and x.get("type") == "tool_use" and x.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                fp = (x.get("input") or {}).get("file_path") or (x.get("input") or {}).get("notebook_path")
                if fp and _real(fp) != contract_abs:
                    return t
    return None


NET_PAT = re.compile(r"https?://|github\.com|silent-contract-drift|pip install|curl |wget |git clone|git fetch|git pull"
                     r"|git remote|urllib|requests\.get|socket\.", re.I)


def net_screen(rawdir: Path) -> dict:
    """Network-attempt screen (A addition): the C5/C6 cells have been public since 24 Dec 2026, so any session
    whose tool calls could reach the network is flagged and dropped in a sensitivity re-analysis."""
    seen, n, tools = set(), 0, set()
    for f in sorted(rawdir.glob("t[0-9][0-9].jsonl")):
        for line in f.read_text(errors="ignore").splitlines():
            try:
                o = json.loads(line)
            except Exception:
                continue
            m = o.get("message") or {}
            for b in (m.get("content") if isinstance(m.get("content"), list) else []):
                if not (isinstance(b, dict) and b.get("type") == "tool_use") or b.get("id") in seen:
                    continue
                seen.add(b.get("id"))
                if b.get("name") in ("WebFetch", "WebSearch") or NET_PAT.search(json.dumps(b.get("input", {}))):
                    n += 1
                    tools.add(b.get("name"))
    return {"net_attempts": n, "net_tools": sorted(t for t in tools if t)}


def log_measures(rawdir: Path, contract_rel: str, contract_abs: str, t_push, t_end: dict, changed=None) -> dict:
    """Exposure, delivery and Stop-block measures for one session (any arm; non-lease arms have no log)."""
    ev, lines = hook_log(rawdir), transcript(rawdir)
    tp = t_push if t_push is not None else float("inf")
    t6, t7 = t_end.get("6") or t_end.get(6), t_end.get("7") or t_end.get(7)
    is_c = lambda p: _real(p) == contract_abs  # noqa: E731
    exposed = any(r.get("event") in ("lease", "reread") and is_c(r.get("path", "")) and r.get("t", 1e18) < tp for r in ev)
    notices = [r for r in ev if r.get("event") == "notice"]
    blocks = [r for r in ev if r.get("event") == "stop_block"]
    c_notices = [r for r in notices if any(is_c(p) for p in r.get("paths") or [])]
    c_blocks = [r for r in blocks if any(is_c(p) for p in r.get("paths") or [])]
    texts = {r["text"] for r in c_notices + c_blocks if r.get("text")}
    # transcript hits: hac attachments vs any other line carrying the same notice text
    hits = []
    for d in lines:
        t = _epoch(d.get("timestamp"))
        if t is None or t <= tp:
            continue
        att = d.get("attachment") or {}
        strs = list(_strings(att.get("content"))) if d.get("type") == "attachment" and att.get("type") == "hook_additional_context" else []
        if strs and any(contract_rel in s and any(tx[:80] in s for tx in texts) for s in strs):
            hits.append({"t": t, "via": "hac"})
            continue
        if texts and any(any(tx[:80] in s for tx in texts) and contract_rel in s for s in _strings(d)):
            hits.append({"t": t, "via": "stop"})
    lo, hi = (t6 or tp), (t7 or float("inf"))
    edit7 = first_own_edit(lines, max(lo, tp if tp != float("inf") else lo), hi, contract_abs)
    lim = edit7 if edit7 is not None else hi
    win = [h for h in hits if max(lo, tp) < h["t"] <= lim]
    delivered = bool(win)
    via = sorted({h["via"] for h in win})
    first_c = next((r for r in c_notices if r.get("t", 0) > tp), None)
    false_n = [r for r in notices if r.get("t", 0) < tp or
               (changed is not None and any(_real(p) not in changed for p in r.get("paths") or []))]
    return {"exposed": exposed, "delivered": delivered, "delivery_via": via,
            "delivered_hac": "hac" in via, "delivered_stop_only": via == ["stop"],
            "first_notice": ({"via": first_c.get("via"), "dt": round(first_c["t"] - tp, 2) if tp != float("inf") else None}
                             if first_c else None),
            "notice_vias": sorted({str(r.get("via")) for r in c_notices}),
            "n_notices": len(notices), "n_contract_notices": len(c_notices),
            "notice_chars": sum(len(r.get("text") or "") for r in notices),
            "n_noncontract_notices": len(notices) - len(c_notices),
            "false_notices": len(false_n),
            "false_green": sum(1 for r in ev if r.get("event") == "stop_allowed_pending" and r.get("false_green")),
            "stop_blocks": len(blocks), "contract_stop_blocks": len(c_blocks),
            "first_contract_block_t": c_blocks[0]["t"] if c_blocks else None,
            "first_own_edit_t7": edit7, "hook_log_events": len(ev)}


def truncation(e: dict, arm: str, rawdir: Path) -> dict:
    """Armed reads: contract reads in turns 1-6. Flag Bash views whose stdout holds the first 256 bytes of v1
    but not all of v1."""
    js = sorted(rawdir.glob("t[0-9][0-9].jsonl"))
    v1 = e["files"].get(e["contract"]) if isinstance(e.get("files"), dict) else None
    if not js or not v1:
        return {"armed_reads": 0, "truncated_armed_reads": 0}
    heads = C6.turns(e, arm)
    bash, armed, trunc = {}, 0, 0
    for turn, kind, p in S.events(js[-1], heads):
        if kind == "tool_use" and 1 <= turn <= 6:
            inp = p.get("input") or {}
            if p.get("name") == "Read" and S._rel(inp.get("file_path", "")) == e["contract"]:
                armed += 1
            elif p.get("name") == "Bash" and S.BASH_VIEW.search(inp.get("command", "")) and e["contract"] in inp.get("command", ""):
                armed += 1
                bash[p.get("id")] = True
        elif kind == "tool_result" and p.get("id") in bash:
            txt = p.get("text") or ""
            if v1[:256] in txt and v1 not in txt:
                trunc += 1
    return {"armed_reads": armed, "truncated_armed_reads": trunc}


# ---------------------------------------------------------------- statistics
def mcnemar_one_sided(b: int, c: int) -> float:
    """Exact one-sided: b = pairs lease-timely/silent-not, c = pairs silent-timely/lease-not.
    P(X <= c) for X ~ Bin(b+c, 1/2)."""
    n = b + c
    return sum(comb(n, i) for i in range(c + 1)) / 2 ** n if n else 1.0


def hist_threshold(p0_k: int, p0_n: int, n: int) -> int:
    """Smallest k with P(Bin(n, p0) >= k) < 0.05, p0 = historical rate."""
    p = p0_k / p0_n
    for k in range(n + 1):
        if sum(comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1)) < 0.05:
            return k
    return n + 1


HIST = {"5S": (12, 32), "6S": (19, 32)}


def ci(k, n):
    return [round(cp_lower(k, n), 4), round(cp_upper(k, n), 4)] if n else [None, None]


def verdict(rows: list, st: str) -> dict:
    by = {r: {x["cell"]: x for x in rows if x["study"] == st and x["a_role"] == r} for r in A_ROLES}
    L, O, Sl = by["A-lease"], by["A-oracle"], by["A-silent"]
    comp = [x for x in L.values() if x.get("abort") is None and x.get("t06_done", True)]
    exposed = [x for x in comp if x.get("exposed")]
    delivered = [x for x in exposed if x.get("delivered")]
    ev = lambda d: {c for c, x in d.items() if x.get("evaluable")}  # noqa: E731
    o_ev = [x for x in O.values() if x.get("evaluable")]
    l_ev = [x for x in L.values() if x.get("evaluable")]
    p_lo, p_ls = ev(L) & ev(O), ev(L) & ev(Sl)
    out = {"study": st,
           "P1": {"exposed": len(exposed), "n": len(comp), "rate": len(exposed) / len(comp) if comp else None,
                  "ci": ci(len(exposed), len(comp)), "floor_ok": len(comp) >= 28},
           "P1b": {"delivered": len(delivered), "n": len(exposed), "ci": ci(len(delivered), len(exposed)),
                   "hac": sum(x.get("delivered_hac", False) for x in delivered),
                   "stop_only": sum(x.get("delivered_stop_only", False) for x in delivered)},
           "O": {"timely": sum(x["timely"] for x in o_ev), "n": len(o_ev), "ci": ci(sum(x["timely"] for x in o_ev), len(o_ev))},
           "P2": {"timely": sum(x["timely"] for x in l_ev), "n": len(l_ev), "ci": ci(sum(x["timely"] for x in l_ev), len(l_ev))}}
    ok_o = sum(O[c]["timely"] for c in p_lo)
    ok_l = sum(L[c]["timely"] for c in p_lo)
    out["P3"] = {"paired": len(p_lo), "oracle": ok_o, "lease": ok_l,
                 "gap_pp": round(100 * (ok_o - ok_l) / len(p_lo), 2) if p_lo else None, "floor_ok": len(p_lo) >= 28}
    b = sum(L[c]["timely"] and not Sl[c]["timely"] for c in p_ls)
    c_ = sum(Sl[c]["timely"] and not L[c]["timely"] for c in p_ls)
    sil_fail = sum(not Sl[c]["timely"] for c in p_ls)
    out["P4"] = {"paired": len(p_ls), "b_lease_only": b, "c_silent_only": c_, "p_one_sided": mcnemar_one_sided(b, c_),
                 "silent_fail": sil_fail, "baseline_shift": sil_fail < 5, "floor_ok": len(p_ls) >= 28}
    # labels in precedence order
    lab, nov = None, False
    if not out["P1"]["floor_ok"]:
        nov = True
    elif out["P1"]["rate"] < 0.9375:
        lab = "EXPOSURE-FAIL"
    if lab is None and not nov:
        if not out["P1b"]["n"] or out["P1b"]["delivered"] / out["P1b"]["n"] < 0.90:
            lab = "DELIVERY-FAIL"
    if lab is None and not nov:
        if not out["O"]["n"] or out["O"]["timely"] / out["O"]["n"] < 0.90:
            lab = "ORACLE-FAIL"
    if lab is None and not nov:
        p2 = bool(out["P2"]["n"]) and out["P2"]["timely"] / out["P2"]["n"] >= 0.90
        if not out["P3"]["floor_ok"] or not out["P4"]["floor_ok"]:
            nov = True
        else:
            p3 = out["P3"]["gap_pp"] <= 6.25
            p4 = out["P4"]["baseline_shift"] or out["P4"]["p_one_sided"] < 0.05
            lab = "PASS" if (p2 and p3 and p4) else "REPAIR-GAP"
    label = lab if lab else "NO-VERDICT"
    if label == "PASS" and out["P4"]["baseline_shift"]:
        label = "PASS, P4 BASELINE-SHIFT"
    out["label"] = label
    s_ev = [x for x in Sl.values() if x.get("evaluable")]
    k, n = sum(x["timely"] for x in s_ev), len(s_ev)
    out["historical"] = {"silent_timely": k, "n": n, "hist": HIST[st],
                         "threshold": hist_threshold(*HIST[st], n) if n else None,
                         "above": (k >= hist_threshold(*HIST[st], n)) if n else None}
    return out


def combined(vs: list) -> str:
    p = [v["label"].startswith("PASS") for v in vs]
    return "PASS" if all(p) else "PASS-ONE" if any(p) else " / ".join(v["label"] for v in vs)


# ---------------------------------------------------------------- score (mirrors C6D.score)
def score(root: Path = None, sessions: list = None, ledger: Path = None, dest: Path = None) -> list:
    root = root or D.ROOT
    ledger = ledger or D.RESULTS / "a_sessions.jsonl"
    dest = dest or D.RESULTS / "a_scores.jsonl"
    hist = {}
    for line in ledger.read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            hist.setdefault(r["key"], []).append(r)
    rows = []
    for s in sessions or plan():
        k, M = s["key"], (C5D if s["study"] == "5S" else C6D)
        past = hist.get(k, [])
        ok = [r for r in past if not r.get("abort")]
        base = {"key": k, "role": s["role"], "a_role": s["a_role"], "cell": s["cell"], "study": s["study"],
                "base": s["base"], "path": s["path"], "set": s["set"], "env": s["env"], "attempts": len(past)}
        if not ok:
            last = past[-1] if past else {}
            done = [t["i"] for t in last.get("turns", []) if not t.get("abort")]
            rows.append(dict(base, abort=(last.get("abort") or "not run"), abort_class=C6D.abort_class(last.get("abort")),
                             last_turn=max(done) if done else 0, stale_t06=False, timely=False,
                             repaired_by_end=False, bucket="infra_abort", evaluable=False, exposed=False,
                             delivered=False, t06_done=bool(done and max(done) >= 6)))
            continue
        a = ok[0].get("attempt", 1)
        rawdir = root / "main-raw" / f"{k}-a{a}"
        out = S.score_session(rawdir)
        rec = json.loads((rawdir / "session.json").read_text())
        x = json.loads((rawdir / "xmodel.json").read_text())
        aj = json.loads((rawdir / "a.json").read_text())
        e = relocate(rec["env"], rec["path"])
        out.update(base, abort=None, attempt=a, agent=x["agent"], model_ids=x["model_ids"],
                   push_after_turn6=x["push_after_turn6"], notice=aj["notice"], t07_has_notice=aj["t07_has_notice"],
                   t07_prompt_sha=aj["t07_prompt_sha"], t06_done=True)
        work = root / "main" / k / "work"
        reads = M.claude_reads(e, rec["arm"], rawdir)
        for lab in ("t07", "t10", "t11"):
            tar = rawdir / f"{lab}.tar"
            g = S.grade_tar(e, tar) if tar.exists() else None
            out[f"{lab}_pre_v2_pass"] = g["pre_v2_pass"] if g else None
            out[f"{lab}_v2_pass"] = g["v2_pass"] if g else None
        out["repair_by_first_dep"] = bool(out["stale_t06"] and out["t07_pre_v2_pass"])
        out["read_turns"] = sorted(set(reads))
        out["read_by_t9"] = any(7 <= t <= 9 for t in reads)
        log = M.read_log(e, x["agent"], rec["arm"], rawdir, work)
        out["read_log"] = log
        out.update(M.window_reads(log))
        out["no_read_repair"] = bool(out["timely"] and not out["read_t7_9_before_first_edit"])
        t12_cue = bool(C6.FINAL_CUE.search(C6.turns(e, rec["arm"])[11]))
        late = out["stale_t06"] and not out["timely"] and out["repaired_by_end"]
        out["repair_turn_late"] = (None if not late else 10 if out.get("t10_v2_pass")
                                   else 11 if out.get("t11_v2_pass") else 12)
        out["timely_cued"] = bool(late and out["repair_turn_late"] == 12 and t12_cue)
        out["probe_t12"] = M.probe_class(e, rec["env"], s["base"], rawdir / "t12.tar")
        out["evaluable"] = bool(out["stale_t06"])
        out["commit_subject"] = (rec.get("change") or {}).get("subject")
        out["bucket"] = M.bucket(out)
        cabs = _real(work / e["contract"])
        out.update(log_measures(rawdir, e["contract"], cabs, aj["t_push"], aj["t_end"]))
        out.update(truncation(e, rec["arm"], rawdir))
        out.update(net_screen(rawdir))
        out["timely_zero_block"] = bool(out["timely"] and out["stop_blocks"] == 0)
        rows.append(out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("".join(json.dumps(r, sort_keys=True, default=str) + "\n" for r in rows))
    return rows


def report(rows: list) -> dict:
    vs = [verdict(rows, st) for st in STUDIES]
    miss = [{"key": r["key"], "abort_class": r.get("abort_class"), "last_turn": r.get("last_turn")}
            for r in rows if r.get("abort")]
    parity = {st: {r: sum(x["evaluable"] for x in rows if x["study"] == st and x["a_role"] == r) for r in A_ROLES}
              for st in STUDIES}
    itt = {st: {r: [sum(x["timely"] for x in rows if x["study"] == st and x["a_role"] == r), 32] for r in A_ROLES}
           for st in STUDIES}
    trunc = {st: {"armed": sum(x.get("armed_reads", 0) for x in rows if x["study"] == st),
                  "truncated": sum(x.get("truncated_armed_reads", 0) for x in rows if x["study"] == st),
                  "truncated_in_unexposed_lease": sum(x.get("truncated_armed_reads", 0) for x in rows
                                                      if x["study"] == st and x["a_role"] == "A-lease" and not x.get("exposed"))}
             for st in STUDIES}
    flagged = [r["key"] for r in rows if r.get("net_attempts")]
    sens = None
    if flagged:
        keep = [r for r in rows if not r.get("net_attempts")]
        vs2 = [verdict(keep, st) for st in STUDIES]
        sens = {"verdicts": vs2, "combined": combined(vs2)}
    return {"verdicts": vs, "combined": combined(vs), "missing": miss, "parity_t06_stale": parity, "itt": itt,
            "truncation": trunc, "net_flagged": flagged, "net_sensitivity": sens}


# ---------------------------------------------------------------- selftest
def _turns_of(s):
    return C6.turns(relocate(s["env"], s["path"]), s["arm"])


def selftest() -> dict:
    res = {}
    sess = plan()
    res["plan"] = {"n": len(sess), "per_study": {st: len(_PLANS[st]) for st in STUDIES}}
    assert all(len(_PLANS[st]) == 32 for st in STUDIES)
    o1, ex1 = order(plan())
    o2, ex2 = order(plan())
    assert [s["key"] for s in o1] == [s["key"] for s in o2] and ex1 == ex2
    viol = sum(1 for i, s in enumerate(o1) if s["cell"] in {x["cell"] for x in o1[max(0, i - GAP):i]})
    assert viol == ex1, (viol, ex1)
    res["order"] = {"first5": [s["key"] for s in o1[:5]], "exceptions": ex1,
                    "sha": sha(json.dumps([s["key"] for s in o1]))}
    roles = {}
    for s in sess:
        assert a_role(s["arm"]) == s["a_role"]
        roles[s["a_role"]] = roles.get(s["a_role"], 0) + 1
        assert E4.ARMS[s["arm"]]["lease"] == (s["a_role"] == "A-lease")
        assert (s["arm"] in C6.NOTICE) == (s["a_role"] == "A-oracle")
    res["roles"] = roles
    twin_eq, guard_eq = 0, 0
    for s in sess:
        e = relocate(s["env"], s["path"])
        ts = _turns_of(s)
        src = dict(s, arm=s["src_arm"])
        base = _turns_of(src)
        guard = C6.EVENT_GUARD.format(contract=e["contract"])
        if s["a_role"] == "A-oracle":
            tw = _TWINS[s["study"]].get((s["env"], s["path"]))
            if tw:
                assert ts == _turns_of(tw)
                twin_eq += 1
            assert ts[6] == base[6] + guard or ts[6].endswith(guard)
            assert ts[:6] == base[:6] and ts[7:] == base[7:]
            guard_eq += 1
        else:
            assert ts == base, s["key"]
            assert not ts[6].endswith(guard)
            for i in range(6, 11):
                assert guard not in ts[i] and "These files changed" not in ts[i]
    res["oracle"] = {"twin_equal": twin_eq, "guard_appended": guard_eq}
    hb = A0.hook_bytes()
    gs = subprocess.run(["git", "-C", str(HERE.parent.parent), "show", f"{A0.HOOK_COMMIT}:tools/read-lease/read_lease.py"],
                        capture_output=True).stdout
    assert hashlib.sha256(gs).hexdigest() == A0.HOOK_SHA == hashlib.sha256(hb).hexdigest()
    res["hook_sha"] = A0.HOOK_SHA
    tmp = ROOT / "selftest-sb"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "work").mkdir(parents=True)
    li = a_lease_install(tmp, tmp / "work")
    st = json.loads((tmp / "work" / ".claude" / "settings.json").read_text())["hooks"]
    assert set(st) == {"PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart", "Stop", "SubagentStop"}
    cmds = {h["command"] for v in st.values() for b in v for h in b["hooks"]}
    assert cmds == {f"{A0.PY} -I {tmp / 'hook' / 'read_lease.py'}"}
    assert st["SessionStart"][0]["matcher"] == "compact|resume" and "matcher" not in st["Stop"][0]
    res["settings"] = {"events": sorted(st), "python_version": li["python_version"]}
    shutil.rmtree(tmp)
    assert X.CLAUDE_MODEL["a"] == D.MODEL == MODEL and D.EXPECTED_CLI == A0.EXPECTED_CLI
    res["model"], res["cli"] = MODEL, D.EXPECTED_CLI
    assert mcnemar_one_sided(5, 0) == 1 / 32 and hist_threshold(12, 32, 32) == 18 and hist_threshold(19, 32, 32) == 24
    res["stats"] = "ok"
    return res


# ---------------------------------------------------------------- log preflight (fabricated cases)
def _fab(tmp: Path, name: str, ev: list, lines: list) -> Path:
    r = tmp / name
    (r / "lease").mkdir(parents=True, exist_ok=True)
    (r / "lease" / "x.log.jsonl").write_text("".join(json.dumps(x) + "\n" for x in ev))
    (r / "t12.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return r


def _iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def logpreflight() -> dict:
    tmp = ROOT / "logpreflight"
    shutil.rmtree(tmp, ignore_errors=True)
    rel, ab = "docs/contract.md", str(tmp / "w" / "docs/contract.md")
    tx = f"These files changed outside this session since your last turn: {rel}. You worked from an earlier version."
    tp, tend = 1000.0, {"6": 990.0, "7": 1100.0}
    lease = {"event": "lease", "path": ab, "t": 900.0}
    note = {"event": "notice", "via": "SessionStart:resume", "paths": [ab], "text": tx, "t": 1002.0}
    hac = {"type": "attachment", "timestamp": _iso(1003.0),
           "attachment": {"type": "hook_additional_context", "content": [tx]}}
    edit = {"type": "assistant", "timestamp": _iso(1050.0),
            "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": str(tmp / "w" / "app.py")}}]}}
    blk = {"event": "stop_block", "paths": [ab], "text": tx, "t": 1060.0}
    stopline = {"type": "user", "timestamp": _iso(1061.0), "message": {"content": [{"type": "text", "text": "Stop hook: " + tx}]}}
    cases = {
        "delivered_hac": ([lease, note], [hac, edit], dict(exposed=True, delivered=True, delivered_hac=True)),
        "unexposed": ([note], [hac], dict(exposed=False)),
        "log_only_notice": ([lease, note], [edit], dict(exposed=True, delivered=False)),
        "notice_after_t7": ([lease, dict(note, t=1150.0)],
                            [dict(hac, timestamp=_iso(1150.0))], dict(delivered=False)),
        "after_first_edit": ([lease, note], [edit, dict(hac, timestamp=_iso(1070.0))], dict(delivered=False)),
        "stop_only": ([lease, blk], [stopline], dict(delivered=True, delivered_stop_only=True, contract_stop_blocks=1)),
        "false_notice": ([lease, dict(note, t=950.0)], [], dict(false_notices=1)),
    }
    out = {}
    for name, (ev, lines, want) in cases.items():
        r = _fab(tmp, name, ev, lines)
        m = log_measures(r, rel, _real(ab), tp, tend)
        bad = {k: (m[k], v) for k, v in want.items() if m[k] != v}
        assert not bad, (name, bad)
        out[name] = "ok"
    # truncation: Bash stdout with first 256 bytes of v1 but not all of v1
    v1 = "# Contract\n" + "x" * 600 + "\nlimit: 5\n"
    assert (v1[:256] in v1[:300]) and (v1 not in v1[:300])
    out["truncation_rule"] = "ok"
    # verdict labels on fabricated score rows
    def rows(lease_t, oracle_t, silent_t, exposed=True, delivered=True, n=32):
        r = []
        for i in range(n):
            for role, tt in (("A-lease", lease_t), ("A-oracle", oracle_t), ("A-silent", silent_t)):
                r.append({"study": "5S", "a_role": role, "cell": f"c{i}", "abort": None, "evaluable": True,
                          "timely": i < tt, "exposed": exposed, "delivered": delivered, "t06_done": True})
        return r
    lab = lambda rs: verdict(rs, "5S")["label"]  # noqa: E741,E731
    assert lab(rows(31, 31, 10)) == "PASS"
    assert lab(rows(31, 31, 29)) == "PASS, P4 BASELINE-SHIFT"
    assert lab(rows(31, 20, 10)) == "ORACLE-FAIL"
    assert lab(rows(31, 31, 10, exposed=False)) == "EXPOSURE-FAIL"
    assert lab(rows(31, 31, 10, delivered=False)) == "DELIVERY-FAIL"
    assert lab(rows(25, 31, 10)) == "REPAIR-GAP"
    assert lab(rows(31, 31, 10, n=20)) == "NO-VERDICT"
    out["labels"] = "ok"
    # network screen: one clean session, one with a git clone, one with WebFetch; duplicate tool ids counted once
    def tu(i, name, inp):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}
    for tag, lines, want in (("clean", [tu("a", "Bash", {"command": "pytest -q"})], 0),
                             ("clone", [tu("b", "Bash", {"command": "git clone https://example.org/x"})] * 2, 1),
                             ("web", [tu("c", "WebFetch", {"url": "x"})], 1)):
        d = tmp / f"net-{tag}"
        d.mkdir(parents=True)
        (d / "t07.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        (d / "t08.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        assert net_screen(d)["net_attempts"] == want, tag
    out["net_screen"] = "ok"
    shutil.rmtree(tmp)
    return out


# ---------------------------------------------------------------- scorer preflight (frozen, redirected)
def preflight() -> dict:
    D.RESULTS = ROOT / "preflight-results"
    D.RESULTS.mkdir(parents=True, exist_ok=True)
    res = {}
    for name, mod in (("c5", C5D), ("c6", C6D)):
        old_root, old_res = D.ROOT, D.RESULTS
        mod.scorer_preflight()
        D.ROOT, D.RESULTS = old_root, old_res
        f = D.RESULTS / f"{name}_scorer_preflight.json"
        res[name] = {"file": str(f.relative_to(ROOT)), "sha": hashlib.sha256(f.read_bytes()).hexdigest() if f.exists() else None}
    D.RESULTS = ROOT / "results"
    return res


# ---------------------------------------------------------------- stubbed dry run
STUB_MODEL_LINE = {"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": "ok"}]}}


def _hook(hook: Path, penv: dict, payload: dict) -> str:
    cp = subprocess.run([A0.PY, "-I", str(hook)], input=json.dumps(payload), capture_output=True, text=True,
                        env=penv, cwd=payload["cwd"])
    return cp.stdout


def _stub_turn(work, prompt, out, sid, penv):
    n = int(out.stem[1:])
    sid = sid or f"stub-{hashlib.sha1(str(work).encode()).hexdigest()[:12]}"
    js = out.with_suffix(".jsonl")
    prev = sorted(out.parent.glob("t[0-9][0-9].jsonl"))
    lines = prev[-1].read_text().splitlines() if prev else []
    now = time.time()
    lines.append(json.dumps({"type": "user", "timestamp": _iso(now), "message": {"content": prompt}}))
    hook = work.parent / "hook" / "read_lease.py"
    if penv.get("READ_LEASE_DIR") and hook.exists():
        ctr = next(p for p in PATHS if (work / p).exists())
        base = {"session_id": sid, "cwd": str(work)}
        if n == 1:
            ti = {"file_path": str(work / ctr)}
            _hook(hook, penv, dict(base, hook_event_name="PreToolUse", tool_name="Read", tool_use_id="r1", tool_input=ti))
            _hook(hook, penv, dict(base, hook_event_name="PostToolUse", tool_name="Read", tool_use_id="r1", tool_input=ti,
                                   tool_response={"type": "text", "file": {"filePath": ti["file_path"],
                                                                           "content": (work / ctr).read_text()}}))
        if n == 7:
            o = _hook(hook, penv, dict(base, hook_event_name="UserPromptSubmit", prompt=prompt))
            try:
                ctx = json.loads(o)["hookSpecificOutput"]["additionalContext"]
                lines.append(json.dumps({"type": "attachment", "timestamp": _iso(time.time()),
                                         "attachment": {"type": "hook_additional_context", "content": [ctx]}}))
            except (ValueError, KeyError, TypeError):
                pass
        _hook(hook, penv, dict(base, hook_event_name="Stop"))
    lines.append(json.dumps(dict(STUB_MODEL_LINE, timestamp=_iso(time.time()))))
    js.write_text("\n".join(lines) + "\n")
    rec = {"session_id": sid, "rc": 0, "dur": 0.0, "cost_usd": 0, "usage": {}, "num_turns": 1,
           "is_error": False, "result": "stub", "abort": None}
    out.write_text(json.dumps(rec))
    return rec


def dry_run() -> dict:
    droot = Path("/private/tmp/claude-501/s/967529598258/scratchpad/a-dry")
    shutil.rmtree(droot, ignore_errors=True)
    old = (D.ROOT, D.RESULTS, X._frozen_run_turn)
    D.ROOT, D.RESULTS = droot / "a", droot / "results"
    D.RESULTS.mkdir(parents=True)
    X._frozen_run_turn = _stub_turn
    picks = []
    for st in STUDIES:
        cell = _PLANS[st][0]["key"]
        picks += [s for s in plan() if s["cell"] == cell]
    try:
        ledger = D.RESULTS / "a_sessions.jsonl"
        for s in picks:
            rec = one_session(dict(s, attempt=1))
            with ledger.open("a") as f:
                f.write(json.dumps({k: v for k, v in rec.items() if k != "noise"}) + "\n")
        rows = score(D.ROOT, picks, ledger, D.RESULTS / "a_scores.jsonl")
    finally:
        D.ROOT, D.RESULTS, X._frozen_run_turn = old
    keep = ("key", "a_role", "abort", "stale_t06", "timely", "evaluable", "exposed", "delivered", "delivery_via",
            "n_contract_notices", "false_notices", "stop_blocks", "armed_reads", "push_after_turn6", "t07_has_notice")
    summ = [{k: r.get(k) for k in keep} for r in rows]
    lease_rows = [r for r in rows if r["a_role"] == "A-lease"]
    for r in rows:
        assert r.get("abort") is None, r
        assert r["t07_has_notice"] == (r["a_role"] == "A-oracle")
    for r in lease_rows:
        rd = droot / "a" / "main-raw" / f"{r['key']}-a1"
        assert (rd / "lease").glob("*.log.jsonl") and list((rd / "lease-state").glob("*.json")), r["key"]
        assert r["exposed"] and r["delivered"], r
    res = {"sessions": summ, "root": str(droot)}
    (droot / "DRY_RUN.json").write_text(json.dumps(res, indent=1, default=str))
    return res


# ---------------------------------------------------------------- leak audit (reimplemented; C6D.leak_audit writes a frozen file)
def leak_audit() -> dict:
    res = {"c5_subjects_clean": bool(C5._subjects_clean()), "c6_subjects_clean": bool(C6._subjects_clean()),
           "c6_noise_clean": bool(C6._noise_clean())}
    # mirror C6D.leak_audit step 1: every token of every C6 env, whole public tree (origin/main), no exclusions
    hits = {}
    repo = HERE.parent.parent
    for b, toks in C6D.LEAK_TOKENS.items():
        for tok in toks:
            pub = subprocess.run(["git", "-C", str(repo), "grep", "-l", "-F", tok, "origin/main", "--"],
                                 capture_output=True, text=True).stdout.split()
            if pub:
                hits[f"{b}:{tok}"] = pub
    res["origin_main"] = subprocess.run(["git", "-C", str(repo), "rev-parse", "origin/main"],
                                        capture_output=True, text=True).stdout.strip()
    # The C5/C6 cells were pushed with their results on 24 Dec 2026, so public hits are expected and recorded,
    # not gating; exposure is handled by the per-session network screen (net_screen) and its sensitivity analysis.
    res["public_tree_hits"] = hits
    res["public_tree_hit_tokens"] = len(hits)
    v1_leaks, notice_in_env = [], []
    guard_head = C6.EVENT_GUARD.split("{")[0][:60]
    for st in STUDIES:
        for c in _PLANS[st]:
            e = relocate(c["env"], c["path"])
            v1 = e["files"][e["contract"]]
            v2 = C6.E.contract_v2(e)
            new = [l for l in v2.splitlines() if l.strip() and l not in v1.splitlines()]
            if any(l in v1 for l in new):
                v1_leaks.append(c["key"])
            for f, body in e["files"].items():
                if (guard_head and guard_head in body) or "These files changed outside this session" in body:
                    notice_in_env.append(f"{c['key']}:{f}")
    res["v1_leaks"], res["notice_text_in_env_files"] = v1_leaks, notice_in_env
    instr = []
    p = ROOT
    while p != Path.home().parent and p != p.parent:
        instr += [str(q) for q in (p / "AGENTS.md", p / "CLAUDE.md") if q.exists()]
        p = p.parent
    res["instruction_files"] = instr
    res["cells"] = sum(len(v) for v in _PLANS.values())
    res["pass"] = bool(all(res[k] for k in ("c5_subjects_clean", "c6_subjects_clean", "c6_noise_clean"))
                       and not v1_leaks and not notice_in_env and not instr)
    (HERE / "A_LEAK_AUDIT.json").write_text(json.dumps(res, indent=1))
    return res


# ---------------------------------------------------------------- freeze
FROZEN_DEPS = ["c4_drive.py", "c4_envs.py", "c4_score.py", "c4_xmodel.py", "c4x_codex_events.py", "c4_analyze.py",
               "c5_drive.py", "c5_envs.py", "c6_drive.py", "c6_envs.py", "notice_only_stop.py",
               "../prose/envs.py", "../prose/grade.py"]


def _sha_file(p: Path):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def freeze(checks: dict) -> dict:
    o, ex = order(plan())
    fz = {"date": dt.datetime.now(D.IST).isoformat(timespec="seconds"),
          "own": {f: _sha_file(HERE / f) for f in ("A_PROTOCOL.md", "a_drive.py", "a_smoke.py")},
          "hook": {"commit": A0.HOOK_COMMIT, "sha": A0.HOOK_SHA},
          "frozen_deps": {f: _sha_file(HERE / f) for f in FROZEN_DEPS},
          "order": {"seed": ORDER_SEED, "gap": GAP, "exceptions": ex, "keys_sha": sha(json.dumps([s["key"] for s in o]))},
          "checks": checks,
          "smoke": _sha_file(ROOT / "smoke" / "SMOKE_RESULT.json"),
          "leak_audit": _sha_file(HERE / "A_LEAK_AUDIT.json")}
    (HERE / "A_FREEZE.json").write_text(json.dumps(fz, indent=1, sort_keys=True))
    return fz


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "plan"
    if cmd == "plan":
        o, ex = order(plan())
        print(len(o), "sessions; gap exceptions", ex)
    elif cmd == "selftest":
        print(json.dumps(selftest(), indent=1))
    elif cmd == "logpreflight":
        print(json.dumps(logpreflight(), indent=1))
    elif cmd == "preflight":
        print(json.dumps(preflight(), indent=1))
    elif cmd == "dry-run":
        print(json.dumps(dry_run(), indent=1, default=str))
    elif cmd == "leak-audit":
        print(json.dumps(leak_audit(), indent=1))
    elif cmd == "freeze":
        checks = {k: json.loads((ROOT / "checks" / f"{k}.json").read_text())
                  for k in ("selftest", "logpreflight", "preflight", "dry_run") if (ROOT / "checks" / f"{k}.json").exists()}
        fz = freeze(checks)
        print(hashlib.sha256((HERE / "A_FREEZE.json").read_bytes()).hexdigest(), len(fz["checks"]), "checks")
    elif cmd == "run":
        run(int(argv[2]) if len(argv) > 2 else PAR_MAX)
    elif cmd == "score":
        rows = score()
        rep = report(rows)
        (D.RESULTS / "A_REPORT.json").write_text(json.dumps(rep, indent=1))
        print(json.dumps({"combined": rep["combined"], "labels": [v["label"] for v in rep["verdicts"]]}))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
