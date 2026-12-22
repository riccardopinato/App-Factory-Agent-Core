"""Offline integration of the exact shell entry point with local Git and a fake gh."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/reconcile_context_snapshot.sh"
BOT = "refs/heads/automation/context-snapshot"


class ContextSnapshotWorkflowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bare = self.root / "origin"
        self.exec("git", "init", "-q", "--bare", str(self.bare), cwd=self.root)
        self.repo = self.root / "repo"
        self.exec("git", "init", "-qb", "trunk", str(self.repo), cwd=self.root)
        (self.repo / "docs").mkdir()
        (self.repo / "scripts").mkdir()
        (self.repo / "docs/AUTO_CONTEXT.json").write_text("base")
        (self.repo / "docs/AUTO_CONTEXT.md").write_text("base")
        (self.repo / "scripts/sync_context.py").write_text(
            "import os, sys\nfrom pathlib import Path\n"
            "if sys.argv[1] == '--write':\n"
            " for name in ('json', 'md'):\n"
            "  Path('docs/AUTO_CONTEXT.' + name).write_text(os.environ['FAKE_SNAPSHOT'])\n"
        )
        shutil.copyfile(SCRIPT, self.repo / "scripts/reconcile_context_snapshot.sh")
        self.git("remote", "add", "origin", str(self.bare))
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("push", "-q", "origin", "trunk")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(
            '#!/bin/sh\n'
            'echo "$*" >> "$GH_CALLS"\n'
            'if [ "$1" = "api" ]; then\n'
            ' if [ "$GH_MODE" = "ref-race" ]; then git --git-dir="$RACE_BARE" update-ref "$RACE_REF" "$RACE_SHA" || exit 1; fi\n'
            ' if [ "$GH_MODE" = "concurrent-pr" ] && grep -q "^pr create" "$GH_CALLS"; then echo 42; fi\n'
            ' [ "$GH_MODE" != "lookup-fail" ] || exit 1\n'
            ' [ "$GH_MODE" != "existing" ] || echo 42\n'
            ' exit 0\n'
            'fi\n'
            'case "$GH_MODE" in\n'
            '  denied) echo "GraphQL: GitHub Actions is not permitted to create or approve pull requests" >&2; exit 1;;\n'
            '  unknown) echo "Unknown error" >&2; exit 1;;\n'
            '  concurrent-pr) echo "pull request already exists" >&2; exit 1;;\n'
            '  *) echo "https://github.com/o/r/pull/42";;\n'
            'esac\n'
        )
        gh.chmod(0o755)
        self.calls_path = self.root / "calls"
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                        BASE_BRANCH="trunk", GITHUB_REPOSITORY="o/r", GH_CALLS=str(self.calls_path))

    def exec(self, *args, cwd=None, env=None, check=True):
        return subprocess.run(args, cwd=cwd or self.repo, env=env, check=check,
                              text=True, capture_output=True)

    def git(self, *args):
        return self.exec("git", *args).stdout.strip()

    def bot(self):
        return self.git("ls-remote", "origin", BOT).split("\t", 1)[0]

    def run_snapshot(self, snapshot="next", mode="ok"):
        return self.exec("bash", "scripts/reconcile_context_snapshot.sh",
                         env=dict(self.env, FAKE_SNAPSHOT=snapshot, GH_MODE=mode), check=False)

    def calls(self):
        return self.calls_path.read_text() if self.calls_path.exists() else ""

    def test_equal_to_base_creates_no_branch_and_does_not_query_github(self):
        run = self.run_snapshot("base")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("NO_OP", run.stdout)
        self.assertEqual(self.bot(), "")
        self.assertEqual(self.calls(), "")

    def test_prior_pending_branch_is_preserved_if_base_now_matches(self):
        self.assertEqual(self.run_snapshot().returncode, 0)
        pending = self.bot()
        self.git("switch", "trunk")
        (self.repo / "docs/AUTO_CONTEXT.json").write_text("next")
        (self.repo / "docs/AUTO_CONTEXT.md").write_text("next")
        self.git("commit", "-qam", "base caught up independently")
        self.git("push", "-q", "origin", "trunk")
        self.calls_path.unlink()
        run = self.run_snapshot()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("NO_OP", run.stdout)
        self.assertEqual(self.bot(), pending)
        self.assertIn("api --method GET", self.calls())
        self.assertNotIn("pr create", self.calls())

    def test_permission_denial_preserves_branch_and_remains_failure(self):
        run = self.run_snapshot(mode="denied")
        self.assertEqual(run.returncode, 1)
        self.assertIn("BLOCKED_PR_PERMISSION", run.stderr)
        self.assertTrue(self.bot())
        self.assertIn("base=trunk", self.calls())
        self.assertIn("--base trunk", self.calls())

    def test_pending_delta_can_create_pr_without_another_commit(self):
        self.assertEqual(self.run_snapshot(mode="denied").returncode, 1)
        pending = self.bot()
        run = self.run_snapshot()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("/pull/42", run.stdout)
        self.assertEqual(self.bot(), pending)

    def test_existing_matching_pr_is_not_duplicated(self):
        run = self.run_snapshot(mode="existing")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(self.bot())
        self.assertIn("PR_EXISTS", run.stdout)
        self.assertNotIn("pr create", self.calls())

    def test_lookup_failure_does_not_push_or_create(self):
        run = self.run_snapshot(mode="lookup-fail")
        self.assertEqual(run.returncode, 1)
        self.assertIn("BLOCKED_PR_LOOKUP", run.stderr)
        self.assertEqual(self.bot(), "")
        self.assertNotIn("pr create", self.calls())

    def test_unknown_create_error_is_not_classified_as_permission_denial(self):
        run = self.run_snapshot(mode="unknown")
        self.assertEqual(run.returncode, 1)
        self.assertIn("BLOCKED_PR_CREATE", run.stderr)
        self.assertTrue(self.bot())

    def test_unrelated_branch_change_is_never_published(self):
        (self.repo / "unrelated.txt").write_text("keep out")
        self.git("add", "unrelated.txt")
        self.git("commit", "-qm", "foreign change on bot branch")
        self.git("push", "-q", "origin", f"HEAD:{BOT}")
        pending = self.bot()
        run = self.run_snapshot()
        self.assertEqual(run.returncode, 1)
        self.assertIn("BLOCKED_NON_METADATA_CHANGE", run.stderr)
        self.assertEqual(self.bot(), pending)
        self.assertEqual(self.calls(), "")

    def test_ref_change_during_lookup_blocks_push(self):
        base = self.git("rev-parse", "HEAD")
        self.git("commit", "--allow-empty", "-qm", "racing base update")
        moved = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "HEAD:refs/heads/race-candidate")
        self.git("reset", "--hard", base)
        self.env.update(RACE_BARE=str(self.bare), RACE_REF="refs/heads/trunk", RACE_SHA=moved)
        run = self.run_snapshot(mode="ref-race")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("BLOCKED_BASE_CHANGED", run.stderr)
        self.assertEqual(self.bot(), "")
        self.assertNotIn("pr create", self.calls())

    def test_concurrent_pr_creation_is_observed_not_retried(self):
        run = self.run_snapshot(mode="concurrent-pr")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("PR_EXISTS: observed after create error", run.stdout)
        self.assertEqual(self.calls().count("pr create"), 1)

    def test_symlink_output_path_is_rejected(self):
        path = self.repo / "docs/AUTO_CONTEXT.json"
        path.unlink()
        path.symlink_to("../scripts/sync_context.py")
        self.git("add", str(path))
        self.git("commit", "-qm", "symlink snapshot entry")
        self.git("push", "-q", "origin", f"HEAD:{BOT}")
        pending = self.bot()
        run = self.run_snapshot()
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("BLOCKED_SNAPSHOT_PATH", run.stderr)
        self.assertEqual(self.bot(), pending)
        self.assertEqual(self.calls(), "")

    def test_stale_open_pr_is_not_a_green_no_op(self):
        self.assertEqual(self.run_snapshot().returncode, 0)
        pending = self.bot()
        self.git("switch", "trunk")
        (self.repo / "docs/AUTO_CONTEXT.json").write_text("next")
        (self.repo / "docs/AUTO_CONTEXT.md").write_text("next")
        self.git("commit", "-qam", "main independently matches snapshot")
        self.git("push", "-q", "origin", "trunk")
        self.calls_path.unlink()
        run = self.run_snapshot(mode="existing")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("BLOCKED_STALE_PR", run.stderr)
        self.assertEqual(self.bot(), pending)
        self.assertNotIn("pr create", self.calls())

    def test_bot_ref_change_during_lookup_blocks_push(self):
        self.assertEqual(self.run_snapshot(mode="denied").returncode, 1)
        previous = self.bot()
        self.git("commit", "--allow-empty", "-qm", "concurrent bot update")
        moved = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "HEAD:refs/heads/race-candidate")
        self.git("reset", "--hard", previous)
        self.calls_path.unlink()
        self.env.update(RACE_BARE=str(self.bare), RACE_REF=BOT, RACE_SHA=moved)
        run = self.run_snapshot(snapshot="updated", mode="ref-race")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("BLOCKED_BOT_BRANCH_CHANGED", run.stderr)
        self.assertEqual(self.bot(), moved)
        self.assertNotIn("pr create", self.calls())

    def test_workflow_stays_default_branch_only_with_serial_execution(self):
        workflow = (ROOT / ".github/workflows/context-snapshot.yml").read_text()
        self.assertIn("if: github.ref_type == 'branch' && github.ref_name == github.event.repository.default_branch", workflow)
        self.assertIn("group: context-snapshot", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("run: bash scripts/reconcile_context_snapshot.sh", workflow)
        self.assertNotIn("deploy-pages", workflow)
