import unittest
import subprocess
from unittest.mock import patch

from gate import problems
from plan import ALL, changed_paths, select


class Selection(unittest.TestCase):
    def test_narrow_changes(self):
        for path, expected in {
            "docs/translations/README.hi.md": {"docs"},
            "README.md": {"docs", "wheel"},
            "website/src/pages/Index.tsx": {"website", "docs", "docker"},
            "extensions/vscode/src/extension.ts": {"vscode"},
            "extensions/vscode/src/mcp/startup.ts": {"vscode", "binary"},
            "funding.json": set(),
            ".github/funding.json": set(),
        }.items():
            with self.subTest(path=path):
                self.assertEqual(set(select([path])["suites"]), expected | {"security"})

    def test_union_and_deployments(self):
        result = select(["docs/docs/index.md", "website/package-lock.json", "extensions/vscode/README.md"])
        self.assertTrue(result["publish_docs"] and result["publish_image"])
        self.assertTrue({"docs", "website", "vscode", "docker"} <= set(result["suites"]))
        for path in ("funding.json", "README.md", "docs/translations/README.es.md", "unknown"):
            result = select([path])
            self.assertFalse(result["publish_docs"] or result["publish_image"])

    def test_coverage(self):
        for path in ("src/codegraphcontext/tools/languages/java.py", "tests/fixtures/index.py"):
            self.assertTrue({"python", "timings", "parity", "relate"} <= set(select([path])["suites"]))
        self.assertIn("macos", select(["src/codegraphcontext/core/watcher.py"])["suites"])
        self.assertTrue(select(["Dockerfile"])["arm"])
        for path in ("pyproject.toml", "unknown", "scripts/ci/plan.py", ".github/workflows/test.yml"):
            self.assertEqual(set(select([path])["suites"]), ALL)
        self.assertEqual(set(select([], full=True)["suites"]), ALL)

    def test_diff_is_null_delimited_and_includes_deletions(self):
        with patch.object(subprocess, "check_output", return_value=b"docs/a b\0website/c\nd\0") as diff:
            self.assertEqual(changed_paths("a", "b", True), ["docs/a b", "website/c\nd"])
            self.assertIn("--no-renames", diff.call_args.args[0])
            self.assertIn("a...b", diff.call_args.args[0])
        self.assertEqual(changed_paths("0000", "b", False), [])
        with patch.object(subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, "git")):
            self.assertEqual(changed_paths("a", "b", False), [])

    def test_gate(self):
        plan = {"result": "success", "outputs": {"suites": '["security", "python"]'}}
        needs = {"plan": plan, "security": {"result": "success"}, "docs": {"result": "skipped"}}
        self.assertTrue(problems(needs))
        for state in ("failure", "cancelled", "skipped"):
            self.assertTrue(problems(dict(needs, python={"result": state})))
        needs["python"] = {"result": "success"}
        self.assertEqual(problems(needs), [])
        self.assertTrue(problems(dict(needs, plan={"result": "failure"})))
        self.assertTrue(problems(dict(needs, docs={"result": "failure"})))

    def test_workflow_gate_tracks_selected_suites(self):
        from pathlib import Path
        import re

        workflow = Path(".github/workflows/ci.yml").read_text()
        defined = set(re.findall(r"contains\(fromJSON\(needs.plan.outputs.suites\), '(\w+)'\)", workflow))
        gate = workflow.split("  ci-gate:\n", 1)[1].split("    runs-on:", 1)[0]
        needs = re.search(r"needs: \[(.*?)\]", gate).group(1).split(", ")
        self.assertEqual(defined, ALL)
        self.assertEqual(set(needs), ALL | {"plan"})
        self.assertIn("if: always()", gate)

    def test_workflow_dependencies_are_pinned(self):
        from pathlib import Path
        import re

        for workflow in Path(".github/workflows").glob("*.yml"):
            for action in re.findall(r"uses:\s+([^\s]+)", workflow.read_text()):
                if not action.startswith("./"):
                    self.assertRegex(action, r"@[0-9a-f]{40}$", str(workflow))

    def test_timings_keep_queue_delay_out_of_runtime(self):
        from timings import summarize

        job = {
            "id": 10,
            "name": "pytest",
            "html_url": "https://example.test/10",
            "created_at": "2026-01-01T00:00:00Z",
            "started_at": "2026-01-01T00:01:30Z",
            "completed_at": "2026-01-01T00:02:00Z",
            "conclusion": "success",
            "runner_id": 42,
        }
        rows = list(summarize([job, dict(job, runner_id=None, conclusion="cancelled")]))
        self.assertIn("success | 90 | 30", rows[-2])
        self.assertIn("cancelled | unassigned | unassigned", rows[-1])
