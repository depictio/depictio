"""Tests for ready.py. Run: python3 -m unittest tools/autopilot/test_ready.py"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).with_name("ready.py")
T0 = 1_800_000_000.0
OWNER = "weber8thomas"
GREEN = [{"name": "unit", "status": "completed", "conclusion": "success"}]
RED = [{"name": "unit", "status": "completed", "conclusion": "failure"}]
PENDING = [{"name": "unit", "status": "in_progress", "conclusion": None}]


def issue(n, labels=(), author=OWNER):
    return {"number": n, "title": f"issue {n}", "author": author, "labels": list(labels)}


def pull(n, sha, author=OWNER, draft=False, ref=None, body=""):
    return {
        "number": n,
        "title": f"pr {n}",
        "author": author,
        "draft": draft,
        "head_ref": ref or f"feat/{n}",
        "head_sha": sha,
        "body": body,
    }


class Ready(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / ".autopilot").mkdir()
        self.gh = {"issues": [], "pulls": [], "branches": [], "checks": {}}
        self.state = {}

    def tearDown(self):
        self.tmp.cleanup()

    def triaged(self, sizes, at=T0):
        self.state["triage"] = {"at": at, "issues": {str(n): {"size": s} for n, s in sizes.items()}}

    def run_r(self, *args):
        (self.root / ".autopilot/state.json").write_text(json.dumps(self.state))
        fx = self.root / "gh.json"
        fx.write_text(json.dumps(self.gh))
        env = {
            **os.environ,
            "DEPICTIO_AUTOPILOT_ROOT": str(self.root),
            "DEPICTIO_BUDGET_NOW": str(T0 + 60),
            "DEPICTIO_AUTOPILOT_OWNER": OWNER,
        }
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--fixture", str(fx), *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(r.stdout)

    def ids(self, *args):
        return [c["id"] for c in self.run_r(*args)["batch"]]

    def test_no_triage_means_triage_alone(self):
        self.gh["issues"] = [issue(1)]
        self.gh["pulls"] = [pull(9, "a")]
        self.assertEqual(self.ids(), ["triage"])

    def test_new_issue_since_triage_triggers_triage(self):
        self.triaged({1: "S"})
        self.gh["issues"] = [issue(1), issue(2)]
        self.assertEqual(self.ids(), ["triage"])

    def test_stale_triage_triggers_triage(self):
        self.triaged({1: "S"}, at=T0 - 8 * 24 * 3600)
        self.gh["issues"] = [issue(1)]
        self.assertEqual(self.ids(), ["triage"])

    def test_order_pr_then_review_then_issues_bugs_and_small_first(self):
        self.triaged({1: "M", 2: "S", 3: "M", 4: "L"})
        self.gh["issues"] = [issue(1, ["bug"]), issue(2), issue(3), issue(4)]
        self.gh["pulls"] = [pull(9, "red"), pull(8, "green")]
        self.gh["checks"] = {"red": RED, "green": GREEN}
        self.assertEqual(
            self.ids("--max-parallel", "9"),
            ["pr#9", "review#9", "review#8", "issue#1", "issue#2", "issue#3"],
        )

    def test_issue_filters(self):
        self.triaged({n: "S" for n in range(1, 7)})
        self.gh["issues"] = [
            issue(1),
            issue(2, ["epic"]),
            issue(3, ["needs-thomas"]),
            issue(4),
            issue(5),
            issue(6, author="someone"),
        ]
        self.gh["pulls"] = [pull(9, "x", draft=True, body="Closes #4")]
        self.gh["branches"] = ["autopilot/5-fix"]
        self.assertEqual(self.ids("--max-parallel", "9"), ["issue#1"])

    def test_parked_task_and_ci_cycle_cap(self):
        self.triaged({1: "S", 2: "S"})
        self.gh["issues"] = [issue(1), issue(2)]
        self.gh["pulls"] = [pull(9, "red")]
        self.gh["checks"] = {"red": RED}
        self.state["tasks"] = {
            "issue#1": {"status": "needs-thomas"},
            "pr#9": {"ci_cycles": 3},
            "review#9": {"head": "red"},
        }
        self.assertEqual(self.ids("--max-parallel", "9"), ["issue#2"])

    def test_needs_work_review_of_the_head_is_a_pr_task(self):
        self.triaged({})
        self.gh["pulls"] = [pull(9, "h2"), pull(8, "g")]
        self.gh["checks"] = {"h2": GREEN, "g": GREEN}
        self.state["tasks"] = {
            "review#9": {"head": "h2", "verdict": "needs-work"},
            "review#8": {"head": "old", "verdict": "needs-work"},
        }
        self.assertEqual(self.ids(), ["pr#9", "review#8"])

    def test_pending_ci_is_not_a_pr_task(self):
        self.triaged({})
        self.gh["pulls"] = [pull(9, "p")]
        self.gh["checks"] = {"p": PENDING}
        self.assertEqual(self.ids(), ["review#9"])

    def test_max_parallel_counts_running_and_areas_are_disjoint(self):
        self.triaged({1: "S", 2: "S", 3: "S"})
        self.state["triage"]["issues"]["1"]["area"] = "viewer"
        self.state["triage"]["issues"]["2"]["area"] = "viewer"
        self.gh["issues"] = [issue(1), issue(2), issue(3)]
        self.state["tasks"] = {"issue#7": {"status": "running"}}
        self.assertEqual(self.ids("--max-parallel", "3"), ["issue#1", "issue#3"])

    def test_only(self):
        self.triaged({1: "S", 2: "S"})
        self.gh["issues"] = [issue(1), issue(2)]
        self.assertEqual(self.ids("--only", "issue#2"), ["issue#2"])

    def test_only_hands_over_someone_elses_issue(self):
        self.triaged({1: "S"})
        self.gh["issues"] = [issue(1), issue(5, author="someone")]
        batch = self.run_r("--only", "issue#5")["batch"]
        self.assertEqual(
            [(c["id"], c["size"], c["public"]) for c in batch], [("issue#5", "M", False)]
        )

    def test_status_lines(self):
        self.triaged({1: "S", 2: "M"})
        self.state["tasks"] = {"issue#1": {"status": "needs-thomas"}}
        self.gh["issues"] = [issue(1), issue(2)]
        out = self.run_r()
        self.assertTrue(out["status_line"].startswith("AUTOPILOT  triage="))
        self.assertIn("S=1 M=1", out["status_line"])
        self.assertIn("budget=none", out["status_line"])
        self.assertIn("next ready: issue#2", out["next_line"])
        self.assertIn("waiting on Thomas: issue#1", out["next_line"])


if __name__ == "__main__":
    unittest.main()
