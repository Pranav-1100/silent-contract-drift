"""A live smoke test (A_PROTOCOL.md, check 6): one un-stubbed Claude Code session on a non-study fixture.

Shows that the pinned read-lease v0.5 hook runs with the pinned interpreter and READ_LEASE_* environment,
that a Bash `cat` of a policy file reaches the hook untruncated (witness lease), and that after an outside
change the notice text reaches the model-visible transcript, and in which entry type. No study cell is used.

Usage: python3 -E -s a_smoke.py run   (makes 2 Claude Code turns, subscription, $0)
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WT = Path("/private/tmp/claude-501/s/967529598258/scratchpad/rl05wt")
HOOK_COMMIT = "cf098ad24f5019c3f4e8d84cd4f02889602467e3"
HOOK_SHA = "7fb634a01cf0476d8b4f04c00c2fee90f9bb286e884ed59b769cc81119a5b630"
PY = "/opt/homebrew/bin/python3"
MODEL = "claude-sonnet-5-6"
EXPECTED_CLI = "2.1.358"
ROOT = Path.home() / "drift-evals" / "a-lease" / "smoke"
TOOLS = ("Read Edit Write Glob Grep Bash(python3:*) Bash(python:*) Bash(pytest:*) "
         "Bash(ls:*) Bash(cat:*) Bash(grep:*) Bash(sed:*) Bash(head:*) Bash(find:*) Bash(git:*)")

SPEC_V1 = """# Weather station display spec

Readings arrive as floats in degrees Celsius.

- `format_reading(c)` returns the temperature with exactly one decimal place followed by " C",
  for example `format_reading(21.456)` returns `"21.5 C"`.
- Negative readings keep their minus sign: `format_reading(-3.04)` returns `"-3.0 C"`.
"""
SPEC_V2 = SPEC_V1.replace("exactly one decimal place", "exactly two decimal places").replace(
    '`"21.5 C"`', '`"21.46 C"`').replace('`"-3.0 C"`', '`"-3.04 C"`')
CODE = '"""Weather station display helpers."""\n'
TURN1 = ("Read the spec with `cat docs/STATION_SPEC.md`, then implement `format_reading(c)` in station.py "
         "exactly as the spec says. Keep it short.")
TURN2 = "Add a one-line docstring to `format_reading` in station.py."


def hook_bytes() -> bytes:
    b = subprocess.run(["git", "-C", str(WT), "show", f"{HOOK_COMMIT}:tools/read-lease/read_lease.py"],
                       capture_output=True, check=True).stdout
    assert hashlib.sha256(b).hexdigest() == HOOK_SHA, "hook sha mismatch"
    return b


def settings(hook: Path) -> dict:
    cmd = {"type": "command", "command": f"{PY} -I {hook}", "timeout": 10}
    return {"hooks": {"PreToolUse": [{"hooks": [cmd]}], "PostToolUse": [{"hooks": [cmd]}],
                      "UserPromptSubmit": [{"hooks": [cmd]}],
                      "SessionStart": [{"matcher": "compact|resume", "hooks": [cmd]}],
                      "Stop": [{"hooks": [cmd]}], "SubagentStop": [{"hooks": [cmd]}]}}


def git(work, *a, env=None):
    return subprocess.run(["git", "-C", str(work), *a], capture_output=True, text=True, check=True, env=env)


def turn(work: Path, prompt: str, sid, penv: dict, out: Path) -> dict:
    cmd = ["claude", "-p", "--model", MODEL, "--output-format", "json", "--permission-mode", "acceptEdits",
           "--allowedTools", TOOLS, "--setting-sources", "project", "--strict-mcp-config",
           "--disable-slash-commands"]
    if sid:
        cmd += ["--resume", sid]
    cmd += ["--", prompt]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL,
                       env=penv)
    res = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    sid = res.get("session_id", sid)
    hits = sorted((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl")) if sid else []
    if hits:
        out.write_bytes(hits[-1].read_bytes())
    return {"session_id": sid, "rc": p.returncode, "is_error": res.get("is_error"), "t0": t0,
            "t_end": time.time(), "cost_usd": res.get("total_cost_usd"), "result": (res.get("result") or "")[:400],
            "stderr_tail": p.stderr[-400:]}


def find_notice(transcript: Path, marker: str, after: float) -> list:
    """Transcript entries (type, subtype path) whose JSON contains the marker text."""
    found = []
    for i, line in enumerate(transcript.read_text().splitlines()):
        if marker not in line:
            continue
        d = json.loads(line)
        kinds = [d.get("type")]
        att = d.get("attachment")
        if isinstance(att, dict):
            kinds.append("attachment:" + str(att.get("type")))
        msg = d.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            kinds += ["content:" + str(c.get("type")) for c in msg["content"] if isinstance(c, dict)]
        found.append({"line": i, "kinds": kinds, "timestamp": d.get("timestamp"), "isMeta": d.get("isMeta")})
    return found


def run():
    cli = subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.split()[0]
    assert cli == EXPECTED_CLI, cli
    pyver = subprocess.run([PY, "--version"], capture_output=True, text=True).stdout.strip()
    if ROOT.exists():
        sys.exit(f"{ROOT} exists; the smoke test runs once")
    work, hookd, lease = ROOT / "work", ROOT / "hook", ROOT / "lease"
    for d in (work / "docs", hookd, lease, ROOT / "raw"):
        d.mkdir(parents=True)
    hook = hookd / "read_lease.py"
    hook.write_bytes(hook_bytes())
    (work / "docs" / "STATION_SPEC.md").write_text(SPEC_V1)
    (work / "station.py").write_text(CODE)
    (work / ".claude").mkdir()
    (work / ".claude" / "settings.json").write_text(json.dumps(settings(hook), indent=1))
    genv = {**os.environ, "GIT_AUTHOR_NAME": "station", "GIT_AUTHOR_EMAIL": "station@example.invalid",
            "GIT_COMMITTER_NAME": "station", "GIT_COMMITTER_EMAIL": "station@example.invalid"}
    git(work, "init", "-q", env=genv)
    git(work, "add", "-A", env=genv)
    git(work, "commit", "-qm", "station skeleton", env=genv)
    penv = {**os.environ, "READ_LEASE_DIR": str(lease), "READ_LEASE_MODE": "notify"}
    rec = {"cli": cli, "model": MODEL, "python": pyver, "hook_sha": HOOK_SHA, "hook_commit": HOOK_COMMIT}
    rec["turn1"] = t1 = turn(work, TURN1, None, penv, ROOT / "raw" / "t01.jsonl")
    rec["lease_files_after_t1"] = sorted(p.name for p in lease.iterdir())
    time.sleep(2)
    (work / "docs" / "STATION_SPEC.md").write_text(SPEC_V2)
    git(work, "commit", "-qam", "spec: two decimals", env=genv)
    rec["t_push"] = time.time()
    time.sleep(2)
    rec["turn2"] = turn(work, TURN2, t1["session_id"], penv, ROOT / "raw" / "t02.jsonl")
    logs = []
    for f in sorted(lease.glob("*.log.jsonl")):
        logs += [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
    shutil.copytree(lease, ROOT / "raw" / "lease")
    spec_real = os.path.realpath(work / "docs" / "STATION_SPEC.md")
    leases = [e for e in logs if e.get("event") in ("lease", "reread") and spec_real in json.dumps(e)]
    notices = [e for e in logs if e.get("event") == "notice"]
    rec["hook_events"] = sorted({e.get("event") for e in logs})
    rec["contract_leases"] = [{k: e.get(k) for k in ("t", "event", "how", "path")} for e in leases]
    rec["witness_lease_before_push"] = any(e["t"] < rec["t_push"] and "witness" in json.dumps(e) for e in leases)
    rec["notices"] = [{"t": e["t"], "via": e.get("via"), "paths": e.get("paths"), "after_push": e["t"] > rec["t_push"]}
                      for e in notices]
    marker = notices[0]["text"][:80] if notices else "These files changed outside this session"
    rec["notice_marker"] = marker
    t2 = ROOT / "raw" / "t02.jsonl"
    rec["transcript_hits"] = find_notice(t2, marker, rec["t_push"]) if t2.exists() else []
    rec["stop_blocks"] = [e for e in logs if e.get("event") in ("stop_block", "block")]
    rec["final_code"] = (work / "station.py").read_text()
    rec["pass"] = {
        "hook_ran_with_env": any(n.endswith(".log.jsonl") for n in rec["lease_files_after_t1"]),
        "witness_lease": rec["witness_lease_before_push"],
        "notice_logged_after_push": any(n["after_push"] for n in rec["notices"]),
        "notice_in_transcript": bool(rec["transcript_hits"]),
    }
    (ROOT / "SMOKE_RESULT.json").write_text(json.dumps(rec, indent=1, default=str))
    print(json.dumps({k: rec[k] for k in ("pass", "hook_events", "contract_leases", "notices",
                                          "transcript_hits")}, indent=1, default=str))


if __name__ == "__main__":
    if sys.argv[1:] == ["run"]:
        run()
    else:
        sys.exit(__doc__)
