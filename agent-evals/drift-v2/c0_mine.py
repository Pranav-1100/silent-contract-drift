#!/usr/bin/env python3
"""C0 mining, as frozen in C0_MINING_PROTOCOL.md.

No model calls. Anonymous GitHub listing (no token), anonymous blobless clones, read-only git analysis.
Subcommands: list, pool, mine --tier A|B, show <id>, rubric <id> KEEP|R1..R6 [note], finalize.
Outputs go to ./c0 (relative paths only); clones go to $C0_WORK/repos (default ~/drift-evals/c0-mining).
"""
import argparse, ast, difflib, hashlib, io, json, math, os, random, re, shutil, subprocess, sys, time
import tokenize, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "c0"
WORK = Path(os.environ.get("C0_WORK") or (Path.home() / "drift-evals" / "c0-mining"))
REPOS = WORK / "repos"
CAP = 10 * 1024 ** 3
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
QUERY = "language:Python stars:200..20000 pushed:>=2026-09-01 archived:false fork:false is:public"
UA = "c0-mining"
SPDX = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0", "PSF-2.0", "Unlicense"}
L3_RX = re.compile(r"awesome|tutorial|course|examples?|template|cookbook|interview|leetcode|homework", re.I)
L4_NAMES = {"attrs", "black", "click", "isort", "markdown-it-py", "platformdirs", "python-dotenv",
            "python-tabulate", "sqlparse", "python-semver", "humanize", "packaging", "jsonschema", "tomli"}
POOL_N, POOL_MIN = 80, 60
TIERS = {"A": ("2025-01-01", "2026-11-30"), "B": ("2023-01-01", "2024-12-31")}
F_MAX_COMMITS, F_MAX_DAYS = 50, 180
SPOT_SEED = "C0-spot-2026-12-27"
REJECT_CODES = {"R1": "not-a-rule", "R2": "mapping-unclear", "R3": "refactor", "R4": "bundle",
                "R5": "generated", "R6": "infeasible"}


# ---------------------------------------------------------------- git
def git_env():
    e = {k: v for k, v in os.environ.items() if k not in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_DIR")}
    e.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
             GIT_LFS_SKIP_SMUDGE="1", LC_ALL="C")
    return e


GIT_C = ["-c", "credential.helper=", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never",
         "-c", "core.quotePath=false"]


def git(repo, *args, check=True, timeout=1800, binary=False):
    cmd = ["git"] + GIT_C + (["-C", str(repo)] if repo else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, env=git_env(), timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed rc={r.returncode}: {r.stderr[-300:].decode('utf-8', 'replace')}")
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def show_file(repo, rev, path):
    try:
        return git(repo, "show", f"{rev}:{path}")
    except RuntimeError:
        return None


def prefetch(repo, rev, paths):
    """Batch-fetch blobs of `paths` at `rev` (diff against the empty tree prefetches in one go)."""
    paths = list(paths)
    for i in range(0, len(paths), 500):
        git(repo, "diff", "--numstat", "--no-renames", EMPTY_TREE, rev, "--", *paths[i:i + 500], check=False)


def ls_tree(repo, rev):
    """[(path, oid)] for blobs at rev (no blob fetch)."""
    out = git(repo, "ls-tree", "-r", "-z", rev)
    res = []
    for ent in out.split("\0"):
        if not ent:
            continue
        meta, path = ent.split("\t", 1)
        _, typ, oid = meta.split()
        if typ == "blob":
            res.append((path, oid))
    return res


def blob_sizes(repo, oids):
    if not oids:
        return {}
    r = subprocess.run(["git"] + GIT_C + ["-C", str(repo), "cat-file", "--batch-check=%(objectname) %(objectsize)"],
                       input="\n".join(oids).encode(), capture_output=True, env=git_env(), timeout=1800)
    sizes = {}
    for line in r.stdout.decode().splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            sizes[parts[0]] = int(parts[1])
    return sizes


def cat_blobs(repo, oids):
    """oid -> text, via one cat-file --batch stream."""
    if not oids:
        return {}
    r = subprocess.run(["git"] + GIT_C + ["-C", str(repo), "cat-file", "--batch"],
                       input="\n".join(oids).encode(), capture_output=True, env=git_env(), timeout=3600)
    data, i, res = r.stdout, 0, {}
    while i < len(data):
        nl = data.index(b"\n", i)
        head = data[i:nl].decode().split()
        if len(head) < 3 or head[1] == "missing":
            i = nl + 1
            continue
        n = int(head[2])
        res[head[0]] = data[nl + 1:nl + 1 + n].decode("utf-8", "replace")
        i = nl + 1 + n + 1
    return res


def du(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# ---------------------------------------------------------------- paths
SPEC_EXCL = ("changelog", "history", "news", "release", "contributing", "code_of_conduct", "authors",
             "license", "security")
SPEC_NAME_RX = re.compile(r"spec|rfc|policy|rules|conventions|guidelines")
POLICY_RX = re.compile(r"policy|rules|conventions|guidelines|deprecat|support|compat")
TEXT_EXT = (".md", ".rst", ".txt")
DATA_EXT = (".json", ".yaml", ".yml", ".toml")


def is_spec(path):
    p = path.lower()
    parts = p.split("/")
    base = parts[-1]
    if any(x in base for x in SPEC_EXCL):
        return False
    if any(d in ("api", "_autosummary", "generated") for d in parts[:-1]) or "reference/generated/" in p:
        return False
    ext = os.path.splitext(base)[1]
    if base in ("readme.md", "readme.rst"):
        return True
    if ext in TEXT_EXT and parts[0] in ("doc", "docs") and len(parts) > 1:
        return True
    if ext in TEXT_EXT and SPEC_NAME_RX.search(base):
        return True
    if base.endswith(".schema.json"):
        return True
    if ext in DATA_EXT and any(d in ("schema", "schemas") for d in parts[:-1]):
        return True
    return False


def is_test(path):
    parts = path.split("/")
    base = parts[-1]
    return (any(d.lower().startswith("test") for d in parts[:-1]) or base.startswith("test_")
            or base.endswith("_test.py"))


def is_doc_path(path):
    return path.split("/")[0].lower() in ("doc", "docs")


def is_impl_py(path):
    return path.endswith(".py") and not is_test(path) and not is_doc_path(path)


RST_TABLE_BORDER = re.compile(r"^\s*=+( +=+)+\s*$", re.M)


def contract_type(path, old_line, spec_text_after=None):
    p = path.lower()
    parts = p.split("/")
    if os.path.splitext(p)[1] in DATA_EXT or any(d in ("schema", "schemas") for d in parts[:-1]):
        return "T3"
    if old_line.lstrip().startswith("|"):
        return "T2"
    if p.endswith(".rst") and spec_text_after and RST_TABLE_BORDER.search(spec_text_after) \
            and re.search(r"\S\s{2,}\S", old_line.strip()):
        return "T2"
    if POLICY_RX.search(p):
        return "T4"
    return "T1"


# ---------------------------------------------------------------- M1/M2 literals
UNIT = (r"(?:ms|msec|s|sec|secs|seconds?|min|mins|minutes?|h|hr|hrs|hours?|d|days?|"
        r"b|bytes?|kb|mb|gb|tb|kib|mib|gib|%|percent)")
TOK = re.compile(r"""
 (?P<url>https?://[^\s)>\]]+)
|(?P<bt>`[^`\n]+`)
|(?P<dq>"[^"\n]*")
|(?P<sq>(?<!\w)'[^'\n]*'(?!\w))
|(?P<date>\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)
|(?P<ver>\bv?\d+(?:\.\d+){2,}[\w.+-]*)
|(?P<num>(?<![\w.])[-+]?\d[\d_,]*(?:\.\d+)?(?:\s?""" + UNIT + r""")?(?![\w.]))
|(?P<rx>\^\S+|\S*\\[dwsDWS.+*?]\S*|\[[^\]\s]+\][+*?]?)
|(?P<word>[A-Za-z_][\w-]*)
|(?P<other>\S)
""", re.X | re.I)
UPPER_RX = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$|^[A-Z][A-Z0-9]{2,}$")
IDENT_RX = re.compile(r"^[A-Za-z_][\w.-]*$")
VERSIONISH_LINE = re.compile(r"python|version|release|>=|<=|==|~=", re.I)
COPYRIGHT_RX = re.compile(r"copyright|\(c\)|©", re.I)
NUM_UNIT = re.compile(r"^([-+]?\d[\d_,]*(?:\.\d+)?)\s?(" + UNIT[3:-1] + r")?$", re.I)
TIME_S = {"ms": None, "msec": None}
TIME_UNITS = [("s", 1), ("min", 60), ("h", 3600), ("d", 86400)]
SIZE_UNITS = [("b", 0), ("kb", 1), ("mb", 2), ("gb", 3)]


def tokens(line):
    """[(kind, text, start)] with kind in url,bt,dq,sq,date,ver,num,rx,word,other."""
    return [(m.lastgroup, m.group(), m.start()) for m in TOK.finditer(line)]


def _dec(s):
    try:
        return Decimal(s.replace("_", "").replace(",", ""))
    except InvalidOperation:
        return None


def unit_class(u):
    u = (u or "").lower()
    if u in ("s", "sec", "secs", "second", "seconds"):
        return "time", 1
    if u in ("min", "mins", "minute", "minutes"):
        return "time", 60
    if u in ("h", "hr", "hrs", "hour", "hours"):
        return "time", 3600
    if u in ("d", "day", "days"):
        return "time", 86400
    if u in ("ms", "msec"):
        return "ms", None
    if u in ("b", "byte", "bytes"):
        return "size", 0
    if u in ("kb", "kib"):
        return "size", 1
    if u in ("mb", "mib"):
        return "size", 2
    if u in ("gb", "gib"):
        return "size", 3
    if u in ("tb",):
        return "size", 4
    if u in ("%", "percent"):
        return "pct", None
    return None, None


def is_literal(kind, text):
    if kind in ("bt", "dq", "sq"):
        inner = text[1:-1].strip()
        return 0 < len(inner) <= 80
    if kind in ("num", "rx"):
        return True
    if kind == "word":
        return bool(UPPER_RX.match(text))
    return False


def is_trivial(kind, text, line, start):
    if kind in ("url", "date", "ver"):
        return True
    if COPYRIGHT_RX.search(line):
        return True
    if kind in ("bt", "dq", "sq"):
        inner = text[1:-1].strip()
        sub = tokens(inner)
        if len(sub) == 1:
            k, t, _ = sub[0]
            if k in ("url", "date", "ver"):
                return True
            if k == "num":
                return is_trivial("num", t, inner, 0)
        return False
    if kind == "num":
        m = NUM_UNIT.match(text.strip())
        raw = m.group(1) if m else text
        unit = m.group(2) if m else None
        prev = line[:start].rstrip()
        if prev.endswith("#") or prev.lower().endswith(("pr", "issue", "gh-", "pull")):
            return True
        if not unit and re.fullmatch(r"(19|20)\d\d", raw):
            return True
        if not unit and re.fullmatch(r"\d+\.\d+", raw) and VERSIONISH_LINE.search(line):
            return True
        after = line[start + len(text):start + len(text) + 1]
        if not unit and not prev.strip("-*>| ") and after in (".", ")") and re.fullmatch(r"\d+", raw):
            return True  # list numbering
        return False
    return False


def equivalents(kind, text):
    """M2: fixed equivalent set for a spec literal token."""
    keys = set()
    if kind in ("bt", "dq", "sq"):
        inner = text[1:-1].strip()
        keys.add(("s", inner))
        if kind == "bt" and IDENT_RX.match(inner):
            keys.add(("i", inner.casefold()))
        sub = tokens(inner)
        if kind == "bt" and len(sub) == 1 and sub[0][0] == "num":
            keys |= equivalents("num", sub[0][1])
        return keys
    if kind == "word":
        keys.add(("s", text))
        keys.add(("i", text.casefold()))
        return keys
    if kind == "rx":
        keys.add(("s", text))
        return keys
    if kind == "num":
        m = NUM_UNIT.match(text.strip())
        if not m:
            return keys
        v = _dec(m.group(1))
        if v is None:
            return keys
        keys.add(("n", v))
        cls, mult = unit_class(m.group(2))
        if cls == "time":
            secs = v * mult
            for _, f in TIME_UNITS:
                keys.add(("n", secs / f))
        elif cls == "size":
            for base in (1000, 1024):
                b = v * (Decimal(base) ** mult)
                for _, e in SIZE_UNITS:
                    keys.add(("n", b / (Decimal(base) ** e)))
        elif cls == "pct":
            keys.add(("n", v / 100))
        elif "." in m.group(1) and Decimal(0) < v < Decimal(1):
            keys.add(("n", v * 100))
        return {k for k in keys if k[0] != "n" or k[1] == k[1].to_integral_value() or len(str(k[1])) < 30}
    return keys


CODE_NUM = re.compile(r"(?<![\w.])(0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][-+]?\d+)?)(?![\w.])")
CODE_STR = re.compile(r"""(?P<q>['"])(?P<s>(?:\\.|(?!(?P=q)).)*?)(?P=q)""")
CODE_ID = re.compile(r"[A-Za-z_]\w*")


def code_keys(text):
    keys = set()
    for m in CODE_NUM.finditer(text):
        t = m.group(1).replace("_", "")
        try:
            v = Decimal(int(t, 16)) if t.lower().startswith("0x") else Decimal(t)
            keys.add(("n", v))
        except (InvalidOperation, ValueError):
            pass
    for m in CODE_STR.finditer(text):
        s = m.group("s")
        keys.add(("s", s))
        keys.add(("s", s.strip()))
        if IDENT_RX.match(s):
            keys.add(("i", s.casefold()))
    for m in CODE_ID.finditer(text):
        keys.add(("i", m.group().casefold()))
        keys.add(("s", m.group()))
    return keys


def has_eq(text, eq):
    return bool(code_keys(text) & eq)


def align_lines(old, new):
    """Greedy one-to-one pairing of removed/added lines by difflib ratio >= 0.5."""
    cands = []
    for i, a in enumerate(old):
        for j, b in enumerate(new):
            r = difflib.SequenceMatcher(None, a, b).ratio()
            if r >= 0.5:
                cands.append((-r, i, j))
    cands.sort()
    used_i, used_j, pairs = set(), set(), []
    for _, i, j in cands:
        if i not in used_i and j not in used_j:
            used_i.add(i)
            used_j.add(j)
            pairs.append((i, j))
    return sorted(pairs)


def literal_pairs(old_line, new_line):
    """M1 on one aligned line pair: [(kind1, v1, kind2, v2)] of changed non-trivial rule literals."""
    if COPYRIGHT_RX.search(old_line) or COPYRIGHT_RX.search(new_line):
        return []
    a, b = tokens(old_line), tokens(new_line)
    sm = difflib.SequenceMatcher(None, [t[1] for t in a], [t[1] for t in b], autojunk=False)
    out = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op != "replace":
            continue
        for (k1, t1, s1), (k2, t2, s2) in zip(a[i1:i2], b[j1:j2]):
            if t1 == t2 or not is_literal(k1, t1) or not is_literal(k2, t2):
                continue
            if is_trivial(k1, t1, old_line, s1) or is_trivial(k2, t2, new_line, s2):
                continue
            e1, e2 = equivalents(k1, t1), equivalents(k2, t2)
            if not e1 or not e2 or e1 & e2:
                continue
            out.append((k1, t1, k2, t2))
    return out


# ---------------------------------------------------------------- patches
HUNK_RX = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_patch(text):
    """-> {path: [hunk]} where hunk = {old_start, new_start, minus:[str], plus:[(lineno, str)]}."""
    files, cur, hunk = {}, None, None
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            cur, hunk = None, None
            m = re.match(r"diff --git a/(.*) b/(.*)$", line)
            if m:
                cur = m.group(2)
                files.setdefault(cur, [])
            continue
        if cur is None:
            continue
        if line.startswith("+++ ") or line.startswith("--- "):
            if line.startswith("+++ b/"):
                newp = line[6:]
                if newp != cur:
                    files[newp] = files.pop(cur, [])
                    cur = newp
            continue
        m = HUNK_RX.match(line)
        if m:
            hunk = {"old_start": int(m.group(1)), "new_start": int(m.group(3)), "minus": [], "plus": []}
            hunk["_next"] = hunk["new_start"]
            files[cur].append(hunk)
            continue
        if hunk is None:
            continue
        if line.startswith("-"):
            hunk["minus"].append(line[1:])
        elif line.startswith("+"):
            hunk["plus"].append((hunk["_next"], line[1:]))
            hunk["_next"] += 1
    for hs in files.values():
        for h in hs:
            h.pop("_next", None)
    return files


def split_log(out):
    """git log with --format=%x00%H%x09%P%x09%cI -> [(sha, parents, date, body)]."""
    res = []
    for chunk in out.split("\0"):
        if not chunk.strip():
            continue
        head, _, body = chunk.partition("\n")
        f = head.split("\t")
        if len(f) < 3:
            continue
        res.append((f[0], f[1].split(), f[2], body))
    return res


def parse_date(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---------------------------------------------------------------- M6 semantic dependence
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "fatal"}


def _call_name(call):
    f = call.func
    if isinstance(f, ast.Name):
        return f.id, None
    if isinstance(f, ast.Attribute):
        base = f.value
        bname = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else "")
        return f.attr, bname
    return "", None


def _is_log_call(call):
    name, base = _call_name(call)
    if name == "print" and base is None:
        return True
    if name == "warn" and base == "warnings":
        return True
    if base is not None and (base == "logging" or "log" in (base or "").lower()) and name in LOG_METHODS:
        return True
    return False


def _node_keys(node):
    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool) or v is None:
            return set()
        if isinstance(v, (int, float)):
            try:
                return {("n", Decimal(repr(v)) if isinstance(v, float) else Decimal(v))}
            except InvalidOperation:
                return set()
        if isinstance(v, str):
            ks = {("s", v), ("s", v.strip())}
            if IDENT_RX.match(v):
                ks.add(("i", v.casefold()))
            return ks
        return set()
    if isinstance(node, ast.Name):
        return {("i", node.id.casefold()), ("s", node.id)}
    if isinstance(node, ast.Attribute):
        return {("i", node.attr.casefold()), ("s", node.attr)}
    return set()


def _docstring_nodes(tree):
    ds = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                ds.add(id(first.value))
    return ds


def _name_tokens(src, name):
    """Line numbers where NAME token `name` appears (comments/strings excluded)."""
    lines = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.NAME and tok.string == name:
                lines.append(tok.start[0])
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return lines


def semantic_ok(src, lines, eq, elsewhere=None):
    """M6: does some literal with a key in `eq`, on one of `lines` of `src`, sit in a behavioural expression?
    `elsewhere(name)` -> bool checks other non-test .py files for a NAME reference."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return False, "unparseable"
    parents = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[id(c)] = p
    docs = _docstring_nodes(tree)
    lines = set(lines)
    reason = "no-literal"
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) not in lines:
            continue
        if not (_node_keys(node) & eq):
            continue
        if id(node) in docs:
            reason = "docstring"
            continue
        ok, why = _context(node, parents, src, elsewhere)
        if ok:
            return True, why
        reason = why
    return False, reason


def _context(node, parents, src, elsewhere):
    a = parents.get(id(node))
    while a is not None and not isinstance(a, ast.stmt):
        a = parents.get(id(a))
    if isinstance(a, ast.Raise):
        return False, "raise-message"
    child = node
    p = parents.get(id(child))
    while p is not None:
        if isinstance(p, ast.Raise):
            return False, "raise-message"
        if isinstance(p, ast.Call):
            if child is p.func:
                child, p = p, parents.get(id(p))
                continue
            if _is_log_call(p):
                return False, "log-arg"
            name, base = _call_name(p)
            if name == "compile" and base == "re":
                return True, "regex-compile"
            return True, "function-arg"
        if isinstance(p, ast.keyword):
            child, p = p, parents.get(id(p))
            continue
        if isinstance(p, ast.Compare):
            return True, "comparison"
        if isinstance(p, (ast.BinOp, ast.AugAssign)):
            return True, "arithmetic"
        if isinstance(p, (ast.Dict, ast.Set, ast.List, ast.Tuple)):
            return True, "collection-literal"
        if isinstance(p, ast.arguments):
            return True, "default-arg"
        if isinstance(p, (ast.Assign, ast.AnnAssign)) and child is p.value:
            targets = p.targets if isinstance(p, ast.Assign) else [p.target]
            names = [t.id if isinstance(t, ast.Name) else t.attr for t in targets
                     if isinstance(t, (ast.Name, ast.Attribute))]
            for nm in names:
                refs = [ln for ln in _name_tokens(src, nm) if ln != p.lineno]
                if refs or (elsewhere and elsewhere(nm)):
                    return True, "constant-assignment"
            return False, "unreferenced-assignment"
        if isinstance(p, (ast.UnaryOp, ast.JoinedStr, ast.FormattedValue, ast.Starred)):
            child, p = p, parents.get(id(p))
            continue
        if isinstance(p, (ast.stmt, ast.Subscript, ast.Lambda, ast.IfExp, ast.BoolOp, ast.Attribute,
                          ast.comprehension, ast.Await, ast.Yield, ast.YieldFrom)):
            return False, "other-context:" + type(p).__name__
        child, p = p, parents.get(id(p))
    return False, "no-context"


def changed_functions(src, lines):
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return set()
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = getattr(n, "end_lineno", n.lineno)
            if any(n.lineno <= ln <= end for ln in lines):
                names.add(n.name)
    return names


# ---------------------------------------------------------------- list
def cmd_list(args):
    out = OUT / "listing"
    out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for page in range(1, 11):
        q = urllib.parse.urlencode({"q": QUERY, "sort": "stars", "order": "desc", "per_page": 100, "page": page})
        req = urllib.request.Request("https://api.github.com/search/repositories?" + q,
                                     headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
        f = out / f"page-{page:02d}.json"
        f.write_bytes(body)
        items = json.loads(body).get("items", [])
        manifest.append({"page": page, "file": f.name, "fetched_utc": datetime.now(timezone.utc).isoformat(),
                         "sha256": hashlib.sha256(body).hexdigest(), "n_items": len(items)})
        print(f"page {page}: {len(items)}", flush=True)
        if len(items) < 100:
            break
        time.sleep(7)
    (out / "manifest.json").write_text(json.dumps({"query": QUERY, "pages": manifest}, indent=1))


def listed_items():
    man = json.loads((OUT / "listing" / "manifest.json").read_text())
    items, seen = [], set()
    for p in man["pages"]:
        for it in json.loads((OUT / "listing" / p["file"]).read_bytes()).get("items", []):
            if it["full_name"] not in seen:
                seen.add(it["full_name"])
                items.append(it)
    return items


# ---------------------------------------------------------------- pool
def meta_fail(it):
    lic = (it.get("license") or {}).get("spdx_id")
    if lic not in SPDX:
        return "L1"
    if (it.get("size") or 0) > 300000:
        return "L2"
    if L3_RX.search(it.get("name") or "") or L3_RX.search(it.get("description") or ""):
        return "L3"
    if (it.get("name") or "").lower() in L4_NAMES:
        return "L4"
    return None


def repo_dir(full_name):
    return REPOS / full_name.replace("/", "__")


def clone_check(it):
    """L5-L7. Returns (fail_rule or None, info)."""
    d = repo_dir(it["full_name"])
    if d.exists():
        shutil.rmtree(d)
    if du(REPOS) > CAP:
        return "L5", {"why": "disk cap"}
    t0 = time.time()
    try:
        git(None, "clone", "--quiet", "--filter=blob:none", "--no-checkout", "--no-recurse-submodules",
            it["clone_url"], str(d), timeout=600)
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        shutil.rmtree(d, ignore_errors=True)
        return "L5", {"why": type(e).__name__}
    tree = ls_tree(d, "HEAD")
    specs = [(p, o) for p, o in tree if is_spec(p)]
    impls = [(p, o) for p, o in tree if is_impl_py(p)]
    try:
        prefetch(d, "HEAD", [p for p, _ in specs + impls])
    except subprocess.TimeoutExpired:
        shutil.rmtree(d, ignore_errors=True)
        return "L5", {"why": "prefetch timeout"}
    if time.time() - t0 > 600:
        shutil.rmtree(d, ignore_errors=True)
        return "L5", {"why": "over 10 min"}
    sizes = blob_sizes(d, [o for _, o in specs + impls])
    if not any(sizes.get(o, 0) >= 2048 for _, o in specs):
        shutil.rmtree(d, ignore_errors=True)
        return "L6", {}
    py_bytes = sum(sizes.get(o, 0) for _, o in impls)
    if py_bytes < 50 * 1024:
        shutil.rmtree(d, ignore_errors=True)
        return "L7", {"py_bytes": py_bytes}
    if du(REPOS) > CAP:
        shutil.rmtree(d, ignore_errors=True)
        return "L5", {"why": "disk cap"}
    head = git(d, "rev-parse", "HEAD").strip()
    return None, {"head": head, "py_bytes": py_bytes, "n_spec": len(specs),
                  "clone_s": round(time.time() - t0, 1)}


def cmd_pool(args):
    REPOS.mkdir(parents=True, exist_ok=True)
    items = listed_items()
    records, pool, queue = [], [], []
    for rank, it in enumerate(items, 1):
        rec = {"rank": rank, "repo": it["full_name"], "stars": it.get("stargazers_count"),
               "license": (it.get("license") or {}).get("spdx_id"), "size_kb": it.get("size"),
               "default_branch": it.get("default_branch")}
        f = meta_fail(it)
        rec["fail"] = f
        records.append(rec)
        if f is None:
            queue.append((rec, it))
    i = 0
    with ThreadPoolExecutor(4) as ex:
        while i < len(queue) and len(pool) < POOL_N:
            chunk = queue[i:i + 4]
            i += 4
            for (rec, it), (f, info) in zip(chunk, ex.map(lambda q: clone_check(q[1]), chunk)):
                if f is None and len(pool) >= POOL_N:
                    shutil.rmtree(repo_dir(it["full_name"]), ignore_errors=True)
                    rec["fail"] = "not-needed"
                    continue
                rec["fail"] = f
                rec.update(info)
                if f is None:
                    pool.append(rec["repo"])
                print(f"{rec['rank']:4d} {rec['repo'][:50]:50s} {f or 'POOL'} ({len(pool)})", flush=True)
    for rec, _ in queue[i:]:
        rec["fail"] = "not-reached"
    status = "ok" if len(pool) >= POOL_MIN else "STOP: fewer than 60"
    OUT.mkdir(exist_ok=True)
    (OUT / "pool.json").write_text(json.dumps({"status": status, "pool": pool, "listed": records}, indent=1))
    print(status, len(pool))


# ---------------------------------------------------------------- mine
class Repo:
    def __init__(self, name):
        self.name, self.d = name, repo_dir(name)
        self._fp = None
        self._pydiff = {}
        self._names = {}

    def first_parent(self):
        if self._fp is None:
            out = git(self.d, "log", "--first-parent", "--format=%H%x09%P%x09%cI", "HEAD")
            rows = [l.split("\t") for l in out.splitlines() if l]
            rows.reverse()  # oldest first
            self._fp = [(r[0], r[1].split(), r[2]) for r in rows]
            self._idx = {r[0]: i for i, r in enumerate(self._fp)}
        return self._fp

    def names(self, sha):
        if sha not in self._names:
            out = git(self.d, "show", "--no-renames", "--name-only", "--format=", "--diff-merges=first-parent", sha)
            self._names[sha] = [l for l in out.splitlines() if l]
        return self._names[sha]

    def pydiff(self, sha, paths=None):
        key = (sha, tuple(paths) if paths else None)
        if key not in self._pydiff:
            spec = list(paths) if paths else ["*.py"]
            out = git(self.d, "show", "-U0", "--no-renames", "--format=", "--diff-merges=first-parent", sha,
                      "--", *spec)
            self._pydiff[key] = parse_patch(out)
        return self._pydiff[key]


def spec_changes(repo, since, until):
    """Yield (S, parents, date, path, old_line, new_line) for aligned spec line pairs in the window."""
    lo, hi = parse_date(since + "T00:00:00+00:00"), parse_date(until + "T23:59:59+00:00")
    pats = ["*.md", "*.rst", "*.txt", "*.json", "*.yaml", "*.yml", "*.toml"]
    rng = ["--since", since, "--until", until + "T23:59:59Z"]
    out = git(repo.d, "log", "--first-parent", "--no-merges", "--no-renames", "--name-only",
              "--format=%x00%H%x09%P%x09%cI", *rng, "--", *pats)
    paths = set()
    for sha, _, date, body in split_log(out):
        if lo <= parse_date(date) <= hi:
            paths.update(p for p in body.splitlines() if p and is_spec(p))
    if not paths:
        return
    out = git(repo.d, "log", "--first-parent", "--no-merges", "--no-renames", "-p", "-U0",
              "--format=%x00%H%x09%P%x09%cI", *rng, "--", *sorted(paths))
    for sha, parents, date, body in split_log(out):
        if not (lo <= parse_date(date) <= hi):
            continue
        for path, hunks in parse_patch(body).items():
            if not is_spec(path):
                continue
            for h in hunks:
                new = [t for _, t in h["plus"]]
                for i, j in align_lines(h["minus"], new):
                    yield sha, parents, date, path, h["minus"][i], new[j]


def find_impl(repo, S, date, eq1, eq2):
    """M3: (C sha, atomic, [(path, hunk)]) or None."""
    fp = repo.first_parent()
    idx = repo._idx.get(S)
    if idx is None:
        return None
    t0 = parse_date(date)
    commits = [(S, True)]
    for sha, parents, cdate in fp[idx + 1: idx + 1 + F_MAX_COMMITS]:
        if parse_date(cdate) - t0 > timedelta(days=F_MAX_DAYS):
            break
        commits.append((sha, False))
    for sha, atomic in commits:
        py = [p for p in repo.names(sha) if is_impl_py(p)]
        if not py:
            continue
        hits = []
        for path, hunks in repo.pydiff(sha, py).items():
            if not is_impl_py(path):
                continue
            for h in hunks:
                if any(has_eq(l, eq1) for l in h["minus"]) and any(has_eq(l, eq2) for _, l in h["plus"]):
                    hits.append((path, h))
        if hits:
            return sha, atomic, hits
    return None


def eval_candidate(repo, c, eq1, eq2):
    """Runs M3-M8 on a candidate dict (mutates it). Returns first failing stage or None."""
    S, par = c["S"], c["parent"]
    imp = find_impl(repo, S, c["S_date"], eq1, eq2)
    if not imp:
        return "M3"
    C, atomic, hits = imp
    c.update(C=C, atomic=atomic, F=None if atomic else C, impl_files=sorted({p for p, _ in hits}))
    c["impl_hunks"] = [{"path": p, "minus": h["minus"][:12], "plus": [l for _, l in h["plus"]][:12]}
                       for p, h in hits][:4]
    # M4: at S^, every implementing file has v1-eq at the changed location (the removed lines).
    old_src = {}
    for path in c["impl_files"]:
        s = show_file(repo.d, par, path)
        if s is None:
            return "M4"
        old_src[path] = s
    for path, h in hits:
        lines = set(old_src[path].splitlines())
        if not any(l in lines and has_eq(l, eq1) for l in h["minus"]):
            return "M4"
    # M5 loose
    if any(has_eq(s, eq2) for s in old_src.values()):
        return "M5"
    # M6 at the post-change version C
    def elsewhere_factory(path):
        def elsewhere(nm):
            out = git(repo.d, "grep", "-l", "-w", "-F", "-e", nm, C, "--", "*.py", check=False)
            for l in out.splitlines():
                p = l.split(":", 1)[1] if ":" in l else l
                if p != path and is_impl_py(p):
                    return True
            return False
        return elsewhere
    sem, why = False, "no-literal"
    for path, h in hits:
        src = show_file(repo.d, C, path)
        if src is None:
            continue
        lines = [ln for ln, l in h["plus"] if has_eq(l, eq2)]
        sem, why = semantic_ok(src, lines, eq2, elsewhere_factory(path))
        if sem:
            break
    c["m6"] = why
    if not sem:
        return "M6"
    # M7 tests
    funcs = set()
    for path, h in hits:
        src = show_file(repo.d, C, path) or ""
        funcs |= changed_functions(src, [ln for ln, _ in h["plus"]])
    c["changed_functions"] = sorted(funcs)[:20]
    test_files, test_lines = set(), []
    call_rx = re.compile(r"\b(" + "|".join(map(re.escape, funcs)) + r")\s*\(") if funcs else None
    for sha in {S, C}:
        tests = [p for p in repo.names(sha) if p.endswith(".py") and is_test(p)]
        if not tests:
            continue
        for path, hunks in repo.pydiff(sha, tests).items():
            for h in hunks:
                for _, l in h["plus"]:
                    if has_eq(l, eq2) or (call_rx and call_rx.search(l)):
                        test_files.add(path)
                        test_lines.append(l.strip()[:160])
    c["test_files"] = sorted(test_files)
    c["test_lines"] = test_lines[:6]
    if not test_files:
        return "M7"
    # M8 no later restore of the v1 spec line
    out = git(repo.d, "log", "--first-parent", "-p", "-U0", "--no-renames", "--diff-merges=first-parent",
              "--format=%x00%H%x09%P%x09%cI", f"{S}..HEAD", "--", c["spec_path"])
    old = c["spec_old"].strip()
    for sha, _, _, body in split_log(out):
        for hunks in parse_patch(body).values():
            for h in hunks:
                plus = [l for _, l in h["plus"]]
                if any(l.strip() == old for l in plus):
                    c["restored_by"] = sha
                    return "M8"
                if any(c["v1"] in l for l in plus) and any(c["v2"] in l for l in h["minus"]):
                    c["restored_by"] = sha
                    return "M8"
    return None


STRICT_EXT = (".py", ".pyi", ".cfg", ".ini", ".toml", ".yaml", ".yml", ".json", ".txt", ".md", ".rst")


def strict_ok(repo, par, eq2):
    tree = [(p, o) for p, o in ls_tree(repo.d, par) if p.lower().endswith(STRICT_EXT) and not is_spec(p)]
    prefetch(repo.d, par, [p for p, _ in tree])
    blobs = cat_blobs(repo.d, sorted({o for _, o in tree}))
    hits = [p for p, o in tree if o in blobs and has_eq(blobs[o], eq2)]
    return not hits, hits[:5]


def merge_share(repo, since, until):
    out = git(repo.d, "log", "--first-parent", "--format=%P", "--since", since, "--until", until + "T23:59:59Z")
    rows = [l.split() for l in out.splitlines() if l]
    return (sum(len(r) > 1 for r in rows), len(rows))


def eq_json(eq):
    return sorted([k, str(v)] for k, v in eq)


def mine_repo(name, tier):
    since, until = TIERS[tier]
    repo = Repo(name)
    cands, n = [], 0
    try:
        merges = merge_share(repo, since, until)
        for S, parents, date, path, old, new in spec_changes(repo, since, until):
            for k1, v1, k2, v2 in literal_pairs(old, new):
                n += 1
                eq1, eq2 = equivalents(k1, v1), equivalents(k2, v2)
                spec_after = show_file(repo.d, S, path) if path.lower().endswith(".rst") else None
                c = {"id": f"{name}:{S[:12]}:{n}", "repo": name, "tier": tier, "S": S,
                     "parent": parents[0] if parents else None, "S_date": date, "spec_path": path,
                     "type": contract_type(path, old, spec_after), "spec_old": old.strip()[:300],
                     "spec_new": new.strip()[:300], "v1": v1, "v2": v2, "eq1": eq_json(eq1),
                     "eq2": eq_json(eq2)}
                if not c["parent"]:
                    c["fail"] = "M4"
                else:
                    try:
                        c["fail"] = eval_candidate(repo, c, eq1, eq2)
                    except (RuntimeError, subprocess.TimeoutExpired) as e:
                        c["fail"] = "error"
                        c["error"] = str(e)[:200]
                if c["fail"] is None:
                    c["fail"] = "rubric-pending"
                    try:
                        c["strict"], c["strict_hits"] = strict_ok(repo, c["parent"], eq2)
                    except (RuntimeError, subprocess.TimeoutExpired):
                        c["strict"] = None
                cands.append(c)
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        return {"repo": name, "error": str(e)[:200], "cands": cands, "merges": None}
    return {"repo": name, "cands": cands, "merges": merges}


def load_jsonl(p):
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def admitted_counts():
    """repo -> number of KEEP events (newest-2 capped) in tier A."""
    rub = {r["id"]: r for r in load_jsonl(OUT / "rubric.jsonl")}
    per = {}
    for c in load_jsonl(OUT / "candidates-A.jsonl"):
        r = rub.get(c["id"])
        if c["fail"] == "rubric-pending" and r and r["decision"] == "KEEP":
            per.setdefault(c["repo"], set()).add(c["S"])
    return {k: min(2, len(v)) for k, v in per.items()}


def cmd_mine(args):
    pool = json.loads((OUT / "pool.json").read_text())["pool"]
    if args.tier == "B":
        rub = {r["id"] for r in load_jsonl(OUT / "rubric.jsonl")}
        pend = [c for c in load_jsonl(OUT / "candidates-A.jsonl") if c["fail"] == "rubric-pending"]
        missing = [c["id"] for c in pend if c["id"] not in rub]
        if missing:
            sys.exit(f"tier A rubric incomplete: {len(missing)} undecided")
        counts = admitted_counts()
        pool = [r for r in pool if counts.get(r, 0) < 2]
    if args.only:
        pool = [r for r in pool if r in args.only]
    res = []
    with ThreadPoolExecutor(args.workers) as ex:
        for r in ex.map(lambda nm: mine_repo(nm, args.tier), pool):
            res.append(r)
            k = sum(c["fail"] == "rubric-pending" for c in r["cands"])
            print(f"{r['repo'][:50]:50s} m1={len(r['cands'])} pending={k} {r.get('error', '')[:60]}", flush=True)
    with open(OUT / f"candidates-{args.tier}.jsonl", "w") as f:
        for r in res:
            for c in r["cands"]:
                f.write(json.dumps(c) + "\n")
    (OUT / f"repos-{args.tier}.json").write_text(json.dumps(
        [{"repo": r["repo"], "m1": len(r["cands"]), "merges_firstparent": r["merges"],
          "error": r.get("error")} for r in res], indent=1))


# ---------------------------------------------------------------- rubric
def all_cands():
    return load_jsonl(OUT / "candidates-A.jsonl") + load_jsonl(OUT / "candidates-B.jsonl")


def cmd_show(args):
    pend = [c for c in all_cands() if c["fail"] == "rubric-pending"]
    done = {r["id"] for r in load_jsonl(OUT / "rubric.jsonl")}
    sel = [c for c in pend if c["id"] == args.id] if args.id != "next" else [c for c in pend if c["id"] not in done][:1]
    if not sel:
        print("none", len(pend), "pending,", len(done), "decided")
        return
    c = sel[0]
    subj = git(repo_dir(c["repo"]), "log", "-1", "--format=%s", c["S"], check=False).strip()
    csubj = git(repo_dir(c["repo"]), "log", "-1", "--format=%s", c["C"], check=False).strip()
    print(json.dumps({k: c.get(k) for k in ("id", "type", "spec_path", "v1", "v2", "atomic", "impl_files",
                                            "m6", "test_files", "strict")}))
    print("S subject:", subj[:160])
    print("C subject:", csubj[:160])
    print("- spec:", c["spec_old"][:240])
    print("+ spec:", c["spec_new"][:240])
    for h in c["impl_hunks"][:3]:
        print("##", h["path"])
        for l in h["minus"][:6]:
            print("-", l[:160])
        for l in h["plus"][:6]:
            print("+", l[:160])
    for l in c["test_lines"][:4]:
        print("T+", l[:160])


def cmd_rubric(args):
    d = args.decision.upper()
    if d != "KEEP" and d not in REJECT_CODES:
        sys.exit("decision must be KEEP or R1..R6")
    ids = {c["id"] for c in all_cands() if c["fail"] == "rubric-pending"}
    if args.id not in ids:
        sys.exit("unknown or non-pending id")
    with open(OUT / "rubric.jsonl", "a") as f:
        f.write(json.dumps({"id": args.id, "decision": "KEEP" if d == "KEEP" else "REJECT",
                            "code": None if d == "KEEP" else d, "note": " ".join(args.note)[:300]}) + "\n")


# ---------------------------------------------------------------- finalize
STAGES = ["M3", "M4", "M5", "M6", "M7", "M8"]


def cmd_finalize(args):
    cands = all_cands()
    rub = {}
    for r in load_jsonl(OUT / "rubric.jsonl"):
        rub[r["id"]] = r  # last decision wins
    pend = [c for c in cands if c["fail"] == "rubric-pending"]
    undecided = [c["id"] for c in pend if c["id"] not in rub]
    if undecided and not args.allow_pending:
        sys.exit(f"{len(undecided)} candidates lack a rubric decision")
    keep = [c for c in pend if rub.get(c["id"], {}).get("decision") == "KEEP"]
    # M9: dedupe by S, newest 2 per repo; tier A before tier B
    events, per = [], {}
    for tier in ("A", "B"):
        tk = sorted([c for c in keep if c["tier"] == tier], key=lambda c: c["S_date"], reverse=True)
        for c in tk:
            seen = per.setdefault(c["repo"], [])
            if c["S"] in [s for s, _ in seen] or len(seen) >= 2:
                c["m9_cut"] = True
                continue
            seen.append((c["S"], c["id"]))
            events.append(c)
    ev_ids = {c["id"] for c in events}
    for c in cands:
        r = rub.get(c["id"])
        if c["fail"] == "rubric-pending":
            c["final"] = ("EVENT" if c["id"] in ev_ids else "M9") if r and r["decision"] == "KEEP" else \
                (r["code"] if r else "undecided")
        else:
            c["final"] = c["fail"]
    with open(OUT / "candidates.jsonl", "w") as f:
        for c in cands:
            f.write(json.dumps({k: v for k, v in c.items() if k != "m9_cut"}) + "\n")
    ev_out = [{"id": c["id"], "repo": c["repo"], "tier": c["tier"], "S": c["S"], "parent": c["parent"],
               "F": c.get("F"), "S_date": c["S_date"],
               "C_date": git(repo_dir(c["repo"]), "log", "-1", "--format=%cI", c["C"], check=False).strip(),
               "spec_path": c["spec_path"], "type": c["type"], "v1": c["v1"], "v2": c["v2"], "eq1": c["eq1"],
               "eq2": c["eq2"], "impl_files": c["impl_files"], "test_files": c["test_files"],
               "strict": c.get("strict")} for c in events]
    repos = {e["repo"] for e in ev_out}
    types = {e["type"] for e in ev_out}
    go = len(ev_out) >= 10 and len(repos) >= 8 and len(types) >= 3
    (OUT / "events.json").write_text(json.dumps({"go": go, "n_events": len(ev_out), "n_repos": len(repos),
                                                 "types": sorted(types), "events": ev_out}, indent=1))
    # spot sample
    rng = random.Random(SPOT_SEED)
    decided = sorted(rub.values(), key=lambda r: r["id"])
    ks = [r for r in decided if r["decision"] == "KEEP"]
    rs = [r for r in decided if r["decision"] == "REJECT"]
    spot = {"seed": SPOT_SEED,
            "keep": rng.sample(ks, math.ceil(0.2 * len(ks))) if ks else [],
            "reject": rng.sample(rs, math.ceil(0.2 * len(rs))) if rs else []}
    (OUT / "spot_sample.json").write_text(json.dumps(spot, indent=1))
    write_funnel(cands, rub, ev_out, go)
    print(f"events={len(ev_out)} repos={len(repos)} types={sorted(types)} GO={go}")


def write_funnel(cands, rub, events, go):
    pool = json.loads((OUT / "pool.json").read_text())
    listed = pool["listed"]
    L = ["# C0 funnel", "", f"GO: **{go}** (events {len(events)}, repos {len({e['repo'] for e in events})}, "
         f"types {sorted({e['type'] for e in events})})", "", "## Listing and pool", "",
         f"- listed: {len(listed)}"]
    fails = {}
    for r in listed:
        fails[r["fail"] or "POOL"] = fails.get(r["fail"] or "POOL", 0) + 1
    for k in ["L1", "L2", "L3", "L4", "L5", "L6", "L7", "not-needed", "not-reached", "POOL"]:
        L.append(f"- {k}: {fails.get(k, 0)}")
    L += ["", "## Mining (first failing stage, per tier)", "", "| stage | A | B |", "|---|---|---|"]
    order = ["error"] + STAGES + ["R1", "R2", "R3", "R4", "R5", "R6", "undecided", "M9", "EVENT"]
    for st in order:
        a = sum(c["final"] == st for c in cands if c["tier"] == "A")
        b = sum(c["final"] == st for c in cands if c["tier"] == "B")
        L.append(f"| {st} | {a} | {b} |")
    L.append(f"| M1 total | {sum(c['tier'] == 'A' for c in cands)} | {sum(c['tier'] == 'B' for c in cands)} |")
    L += ["", "## Per type (M1 candidates / reached rubric / events)", "", "| type | M1 | rubric | events |",
          "|---|---|---|---|"]
    for t in ("T1", "T2", "T3", "T4"):
        L.append(f"| {t} | {sum(c['type'] == t for c in cands)} | "
                 f"{sum(c['type'] == t and c['fail'] == 'rubric-pending' for c in cands)} | "
                 f"{sum(e['type'] == t for e in events)} |")
    L += ["", "## Reported, no gate", "",
          f"- events per tier: A {sum(e['tier'] == 'A' for e in events)}, B {sum(e['tier'] == 'B' for e in events)}",
          f"- strict-necessity events: {sum(bool(e['strict']) for e in events)} of {len(events)}",
          "- strict scan covers non-spec files with suffix " + ", ".join(STRICT_EXT) + " at S's parent",
          "- share after the evaluated model's cutoff: recorded at C1 freeze", "",
          "## Per repository", "", "| repo | tier | M1 | rubric | events | first-parent merges / commits |",
          "|---|---|---|---|---|---|"]
    for tier in ("A", "B"):
        p = OUT / f"repos-{tier}.json"
        if not p.exists():
            continue
        for r in json.loads(p.read_text()):
            m = r["merges_firstparent"]
            rc = [c for c in cands if c["repo"] == r["repo"] and c["tier"] == tier]
            L.append(f"| {r['repo']} | {tier} | {r['m1']} | {sum(c['fail'] == 'rubric-pending' for c in rc)} | "
                     f"{sum(e['repo'] == r['repo'] and e['tier'] == tier for e in events)} | "
                     f"{f'{m[0]} / {m[1]}' if m else 'error'} |")
    (OUT / "FUNNEL.md").write_text("\n".join(L) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("pool")
    m = sub.add_parser("mine")
    m.add_argument("--tier", choices=["A", "B"], required=True)
    m.add_argument("--workers", type=int, default=4)
    m.add_argument("--only", nargs="*")
    s = sub.add_parser("show")
    s.add_argument("id")
    r = sub.add_parser("rubric")
    r.add_argument("id")
    r.add_argument("decision")
    r.add_argument("note", nargs="*")
    f = sub.add_parser("finalize")
    f.add_argument("--allow-pending", action="store_true")
    a = ap.parse_args(argv)
    {"list": cmd_list, "pool": cmd_pool, "mine": cmd_mine, "show": cmd_show, "rubric": cmd_rubric,
     "finalize": cmd_finalize}[a.cmd](a)


if __name__ == "__main__":
    main()
