import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from atlassian_tools import wiki_sync


class AfterSyncTest(unittest.TestCase):
    def test_commands(self):
        for command, deleted, status, expected in [
            (["pull"], 0, 0, True),
            (["pull", "123"], 0, 0, True),
            (["pull", "--dry-run"], 0, 0, False),
            (["pull"], 0, 1, False),
            (["clean"], 0, 0, False),
            (["clean"], 1, 0, True),
            (["clean", "--dry-run"], 0, 0, False),
        ]:
            with self.subTest(command=command, deleted=deleted, status=status):
                with tempfile.TemporaryDirectory() as root:
                    script = Path(root, "build index.py")
                    script.write_text("with open('calls', 'a') as f: f.write('x')")
                    with patch.object(wiki_sync.config, "ROOT", root), patch.dict(
                        os.environ, WIKI_AFTER_SYNC=script.name
                    ), patch.object(sys, "argv", ["wiki-sync", *command]), patch.object(
                        wiki_sync, "Wiki"
                    ), patch.object(wiki_sync, "cmd_pull", return_value=status), patch.object(
                        wiki_sync, "read_docs"
                    ), patch.object(wiki_sync, "scope_pages"), patch.object(
                        wiki_sync, "cleanup", return_value=deleted
                    ), self.assertRaises(SystemExit) as result:
                        wiki_sync.main()
                    self.assertEqual(result.exception.code, status)
                    calls = Path(root, "calls")
                    self.assertEqual(calls.read_text() if calls.exists() else "", "x" if expected else "")

    def test_hook_failure(self):
        with tempfile.TemporaryDirectory() as root, patch.object(wiki_sync.config, "ROOT", root):
            Path(root, "hook.py").write_text("raise SystemExit(7)")
            with patch.dict(os.environ, WIKI_AFTER_SYNC="hook.py"), self.assertRaisesRegex(
                wiki_sync.WikiError, "7"
            ):
                wiki_sync.after_sync()
