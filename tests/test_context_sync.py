import json
import os
import urllib.error
import unittest
from unittest.mock import patch
from pathlib import Path
from scripts.sync_context import report_text, stable_json, ROOT, build_state, get_json

class ContextSnapshotTests(unittest.TestCase):
    def test_deterministic_md(self):
        payload = {"schema": 1, "sources": [{"repository": "x/y", "purpose": "reference", "branch": "main", "sha": "a" * 40, "commit_date": "2026-01-01T00:00:00Z"}]}
        self.assertEqual(report_text(payload), report_text(payload))
        self.assertIn("NON certifica", report_text(payload))
    def test_bootstrap_does_not_claim_verified(self):
        text = report_text({"schema": 1, "sources": []})
        self.assertIn("prima esecuzione", text)
    def test_repo_does_not_track_self(self):
        cfg = json.loads((ROOT / "automation" / "SOURCES.json").read_text(encoding="utf-8"))
        own = Path.cwd().name
        self.assertNotIn("riccardopinato/" + own, [r["full_name"] for r in cfg["repositories"]])
    def test_source_visibility_fails_closed_without_commit_read(self):
        config = {"repositories": [{"full_name": "example/sensitive", "purpose": "test"}]}
        for metadata in (
            {"private": True, "visibility": "private"},
            {"private": False, "visibility": "internal"},
            {"private": False},
            {"visibility": "public"},
            {"private": True, "visibility": "public"},
            {"private": 0, "visibility": "public"},
            {},
        ):
            with self.subTest(metadata=metadata), patch("scripts.sync_context.get_json",
                                                       return_value=metadata) as api:
                with self.assertRaisesRegex(ValueError, "Source visibility is not verified public"):
                    build_state(config)
                api.assert_called_once_with("https://api.github.com/repos/example/sensitive")

    def test_verified_public_source_is_still_supported(self):
        config = {"repositories": [{"full_name": "example/public", "purpose": "reference"}]}
        metadata = {"private": False, "visibility": "public", "default_branch": "main"}
        commit = {"sha": "a" * 40, "commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}
        with patch("scripts.sync_context.get_json", side_effect=[metadata, commit]) as api:
            result = build_state(config)
        self.assertEqual(result["sources"][0]["repository"], "example/public")
        self.assertEqual(result["sources"][0]["sha"], "a" * 40)
        self.assertEqual(api.call_count, 2)
        api.assert_called_with("https://api.github.com/repos/example/public/commits/main",
                               authenticated=False)

    def test_anonymous_commit_get_never_sends_workflow_token(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "synthetic-token"}), patch(
            "scripts.sync_context.urllib.request.urlopen"
        ) as request:
            request.return_value.__enter__.return_value.read.return_value = "{}"
            self.assertEqual(get_json("https://api.github.com/repos/example/public/commits/main",
                                      authenticated=False), {})
            sent = request.call_args.args[0]
            self.assertIsNone(sent.get_header("Authorization"))
            self.assertEqual(request.call_args.kwargs["timeout"], 20)

    def test_visibility_change_during_snapshot_fails_closed(self):
        config = {"repositories": [{"full_name": "example/public", "purpose": "reference"}]}
        metadata = {"private": False, "visibility": "public", "default_branch": "main"}
        denied = urllib.error.HTTPError("https://api.github.com/repos/example/public/commits/main",
                                       404, "Not Found", None, None)
        with patch("scripts.sync_context.get_json", side_effect=[metadata, denied]) as api:
            with self.assertRaises(urllib.error.HTTPError):
                build_state(config)
            api.assert_called_with("https://api.github.com/repos/example/public/commits/main",
                                   authenticated=False)

    def test_json_stable(self):
        self.assertEqual(stable_json({"b":2, "a":1}), '{\n  "a": 1,\n  "b": 2\n}\n')

if __name__ == "__main__":
    unittest.main()
