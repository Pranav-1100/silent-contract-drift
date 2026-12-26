"""Offline tests for c0_mine.py: no network, synthetic local git repo only."""
import json, os, subprocess, sys, tempfile, unittest
from decimal import Decimal
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="c0test-")
os.environ["C0_WORK"] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent))
import c0_mine as M  # noqa: E402


def sh_git(repo, *args, date=None):
    env = M.git_env()
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid")
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(["git", "-C", str(repo)] + list(args), check=True, capture_output=True, env=env)


def write(repo, path, text):
    p = Path(repo) / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


PAD = "\n".join(f"Section {chr(65 + i)} describes behaviour." for i in range(20)) + "\n"
CORE_V0 = '''"""Core."""
MAX_RETRIES = 3
TIMEOUT = 30


def fetch(n):
    for attempt in range(MAX_RETRIES):
        if n > attempt:
            return attempt
    return TIMEOUT
'''


def build_repo():
    d = M.repo_dir("owner/proj")
    d.mkdir(parents=True)
    sh_git(d, "init", "-q", "-b", "main")
    write(d, "docs/LIMITS.md", "# Limits\n\nMax retries: 3\n\nTimeout: `30s`\n\n" + PAD)
    write(d, "pkg/core.py", CORE_V0)
    write(d, "pkg/other.py", "from pkg.core import MAX_RETRIES\n\nLIMIT = MAX_RETRIES\n")
    write(d, "tests/test_core.py", "from pkg.core import fetch\n\n\ndef test_fetch():\n    assert fetch(2) == 0\n")
    sh_git(d, "add", "-A")
    sh_git(d, "commit", "-q", "-m", "init", date="2025-02-01T10:00:00+00:00")
    # S1: spec-only change (non-atomic event)
    write(d, "docs/LIMITS.md", "# Limits\n\nMax retries: 4\n\nTimeout: `30s`\n\n" + PAD)
    sh_git(d, "commit", "-qam", "docs: raise retries", date="2025-03-01T10:00:00+00:00")
    # F1: code + test follow
    write(d, "pkg/core.py", CORE_V0.replace("MAX_RETRIES = 3", "MAX_RETRIES = 4"))
    write(d, "tests/test_core.py", "from pkg.core import fetch, MAX_RETRIES\n\n\ndef test_fetch():\n"
          "    assert fetch(2) == 0\n    assert MAX_RETRIES == 4\n")
    sh_git(d, "commit", "-qam", "retries 4", date="2025-03-05T10:00:00+00:00")
    # S2: atomic timeout change, later reverted in the spec
    write(d, "docs/LIMITS.md", "# Limits\n\nMax retries: 4\n\nTimeout: `60s`\n\n" + PAD)
    write(d, "pkg/core.py", CORE_V0.replace("MAX_RETRIES = 3", "MAX_RETRIES = 4").replace("TIMEOUT = 30",
                                                                                           "TIMEOUT = 60"))
    write(d, "tests/test_core.py", "from pkg.core import fetch, MAX_RETRIES, TIMEOUT\n\n\ndef test_fetch():\n"
          "    assert fetch(2) == 0\n    assert MAX_RETRIES == 4\n    assert TIMEOUT == 60\n")
    sh_git(d, "commit", "-qam", "timeout 60", date="2025-04-01T10:00:00+00:00")
    write(d, "docs/LIMITS.md", "# Limits\n\nMax retries: 4\n\nTimeout: `30s`\n\n" + PAD)
    sh_git(d, "commit", "-qam", "docs: revert timeout", date="2025-05-01T10:00:00+00:00")
    return d


class Literals(unittest.TestCase):
    def test_pairs(self):
        self.assertEqual(M.literal_pairs("Max retries: 3", "Max retries: 5"), [("num", "3", "num", "5")])
        self.assertEqual(M.literal_pairs("Requires Python 3.9", "Requires Python 3.10"), [])
        self.assertEqual(M.literal_pairs("Copyright 2024 X", "Copyright 2025 X"), [])
        self.assertEqual(M.literal_pairs("Released in 2023.", "Released in 2024."), [])
        self.assertEqual(M.literal_pairs("See #123 for details", "See #456 for details"), [])
        self.assertEqual(M.literal_pairs("Use v1.2.3 now", "Use v1.2.4 now"), [])
        self.assertEqual(M.literal_pairs("timeout `60s`", "timeout `1min`"), [])  # equivalent
        self.assertEqual(M.literal_pairs("mode is `fast`", "mode is `safe`"), [("bt", "`fast`", "bt", "`safe`")])
        self.assertEqual(M.literal_pairs("level DEBUG_LOW", "level DEBUG_HIGH"),
                         [("word", "DEBUG_LOW", "word", "DEBUG_HIGH")])
        self.assertEqual(M.literal_pairs("the quick fox", "the slow fox"), [])

    def test_equivalents(self):
        e = M.equivalents("num", "2 MB")
        self.assertIn(("n", Decimal(2000000)), e)
        self.assertIn(("n", Decimal(2097152)), e)
        e = M.equivalents("num", "90 min")
        self.assertIn(("n", Decimal(5400)), e)
        self.assertIn(("n", Decimal("1.5")), e)
        self.assertIn(("n", Decimal("0.05")), M.equivalents("num", "5%"))
        self.assertIn(("i", "max_size"), M.equivalents("bt", "`MAX_SIZE`"))
        self.assertTrue(M.has_eq("LIMIT = 2_000_000", M.equivalents("num", "2MB")))
        self.assertTrue(M.has_eq("x = 0x10", M.equivalents("num", "16")))

    def test_paths(self):
        for p in ("README.md", "docs/limits.rst", "doc/a/b.txt", "SPEC.md", "pkg/x.schema.json",
                  "schemas/v1.yaml", "STYLE_GUIDELINES.md"):
            self.assertTrue(M.is_spec(p), p)
        for p in ("CHANGELOG.md", "docs/api/x.md", "docs/generated/x.rst", "notes.md", "src/README.txt",
                  "SECURITY.md", "docs/release-notes.md"):
            self.assertFalse(M.is_spec(p), p)
        self.assertTrue(M.is_test("tests/a.py") and M.is_test("pkg/test_a.py") and M.is_test("a_test.py"))
        self.assertFalse(M.is_impl_py("docs/conf.py"))
        self.assertEqual(M.contract_type("schemas/a.yaml", "x: 1"), "T3")
        self.assertEqual(M.contract_type("README.md", "| a | 1 |"), "T2")
        self.assertEqual(M.contract_type("docs/deprecation.md", "x"), "T4")
        self.assertEqual(M.contract_type("README.md", "x"), "T1")


class Semantic(unittest.TestCase):
    EQ = {("n", Decimal(5))}

    def ok(self, src, line):
        return M.semantic_ok(src, [line], self.EQ)

    def test_accept(self):
        self.assertEqual(self.ok("if x > 5:\n    pass\n", 1), (True, "comparison"))
        self.assertEqual(self.ok("y = x * 5\n", 1), (True, "arithmetic"))
        self.assertEqual(self.ok("def f(n=5):\n    return n\n", 1), (True, "default-arg"))
        self.assertEqual(self.ok("f(5)\n", 1), (True, "function-arg"))
        self.assertEqual(self.ok("f(retries=5)\n", 1), (True, "function-arg"))
        self.assertEqual(self.ok("D = {'a': 5}\n", 1), (True, "collection-literal"))
        self.assertEqual(self.ok("N = 5\nprint(N)\n", 1), (True, "constant-assignment"))

    def test_reject(self):
        self.assertEqual(self.ok("N = 5\n", 1), (False, "unreferenced-assignment"))
        self.assertEqual(self.ok("logger.info('x %d', 5)\n", 1), (False, "log-arg"))
        self.assertEqual(self.ok("print(5)\n", 1), (False, "log-arg"))
        self.assertEqual(self.ok("raise ValueError(f'over {5}')\n", 1)[0], False)
        self.assertEqual(M.semantic_ok('"""max 5 items"""\n', [1], {("s", "max 5 items")})[1], "docstring")
        self.assertEqual(self.ok("# 5\nx = 1\n", 1), (False, "no-literal"))
        self.assertEqual(M.semantic_ok("N = 5\n", [1], self.EQ, elsewhere=lambda n: n == "N")[0], True)


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = build_repo()
        cls.res = M.mine_repo("owner/proj", "A")
        cls.by_v = {(c["v1"], c["v2"]): c for c in cls.res["cands"]}

    def test_nonatomic_event(self):
        c = self.by_v[("3", "4")]
        self.assertEqual(c["fail"], "rubric-pending")
        self.assertFalse(c["atomic"])
        self.assertEqual(c["impl_files"], ["pkg/core.py"])
        self.assertEqual(c["test_files"], ["tests/test_core.py"])
        self.assertEqual(c["m6"], "constant-assignment")
        self.assertTrue(c["strict"])
        self.assertEqual(c["type"], "T1")

    def test_reverted(self):
        c = self.by_v[("`30s`", "`60s`")]
        self.assertTrue(c["atomic"])
        self.assertEqual(c["fail"], "M8")

    def test_revert_itself_is_candidate(self):
        c = self.by_v[("`60s`", "`30s`")]
        self.assertEqual(c["fail"], "M3")  # no code follows the revert

    def test_isolation_and_relative_outputs(self):
        blob = json.dumps(self.res)
        self.assertNotIn(TMP, blob)
        self.assertNotIn(str(Path.home()), blob)

    def test_finalize(self):
        out = Path(TMP) / "out"
        out.mkdir(exist_ok=True)
        M.OUT = out
        (out / "pool.json").write_text(json.dumps({"status": "ok", "pool": ["owner/proj"],
                                                   "listed": [{"repo": "owner/proj", "fail": None}]}))
        with open(out / "candidates-A.jsonl", "w") as f:
            for c in self.res["cands"]:
                f.write(json.dumps(c) + "\n")
        (out / "repos-A.json").write_text(json.dumps([{"repo": "owner/proj", "m1": 3,
                                                       "merges_firstparent": [0, 5], "error": None}]))
        cid = self.by_v[("3", "4")]["id"]
        M.main(["rubric", cid, "KEEP", "test"])
        M.main(["finalize"])
        ev = json.loads((out / "events.json").read_text())
        self.assertEqual(ev["n_events"], 1)
        self.assertFalse(ev["go"])
        self.assertIn("EVENT", (out / "FUNNEL.md").read_text())
        spot = json.loads((out / "spot_sample.json").read_text())
        self.assertEqual(len(spot["keep"]), 1)
        finals = [json.loads(l)["final"] for l in (out / "candidates.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(finals), ["EVENT", "M3", "M8"])


if __name__ == "__main__":
    unittest.main()
