import argparse
from contextlib import ExitStack, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from atlassian_tools import wiki_pull, wiki_state, wiki_sync
from atlassian_tools.confluence import WikiError


class WikiSyncTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(directory) / "wiki"
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.multiple(wiki_sync, OUT=str(self.root), PREFIX="wiki/"))
        self.pages = {}
        stack.enter_context(patch.object(wiki_sync, "scope_pages", return_value=self.pages))
        self.wiki = Mock(base="https://wiki.example.test")
        self.wiki.get.side_effect = self.get_page
        self.wiki.download.side_effect = lambda url: url.encode("utf-8")
        self.wiki.pages.side_effect = lambda ids: {pid: self.pages[pid] for pid in ids}
        self.history = {}

    def get_page(self, path, **params):
        pid = path.rsplit("/", 1)[-1]
        version = params.get("version", self.pages[pid]["version"])
        return {"title": self.pages[pid]["title"], "version": {"number": int(version)},
                "body": {"export_view": {"value": self.history[pid, version]}}}

    def page(self, pid, version, html, title="Page", parent=""):
        self.pages[pid] = {"title": title, "version": version, "parent": parent,
                           "ancestors": [parent] if parent else [], "when": "", "by": ""}
        self.history[pid, version] = html

    def pull(self, ids=(), dry_run=False, theirs=False):
        args = argparse.Namespace(ids=ids, dry_run=dry_run, theirs=theirs, no_new=False, no_clean=True, force=False)
        return wiki_sync.cmd_pull(self.wiki, args)

    def test_attachment_updates_use_saved_paths_without_history_or_merge(self):
        with patch.object(wiki_pull, "merge3") as merge:
            for version in ("1", "2", "3"):
                image = f'<img src="/download/attachments/123/chart.png?version={version}">'
                self.page("123", version, image)
                self.assertEqual(self.pull(), 0)
                text = (self.root / "page.md").read_text(encoding="utf-8")
                self.assertIn(f"_assets/page/0{version}.png", text)
                self.assertNotIn("<<<<<<<", text)
            self.page("123", "4", image + "<p>Changed text</p>")
            self.assertEqual(self.pull(), 0)

        merge.assert_not_called()
        self.assertEqual(self.wiki.get.call_count, 4)
        self.assertTrue(all("version" not in call.kwargs for call in self.wiki.get.call_args_list))
        self.assertEqual(self.wiki.download.call_count, 3)
        self.assertIn("_assets/page/03.png", (self.root / "page.md").read_text(encoding="utf-8"))
        self.assertIsNone(wiki_state.load(self.root, "123", "3"))

    def test_saved_incoming_markdown_preserves_local_edits_and_reports_real_conflict(self):
        self.page("123", "1", "<p>Remote one</p><p>Separator</p><p>Local one</p>")
        self.assertEqual(self.pull(), 0)
        path = self.root / "page.md"
        path.write_text(path.read_text(encoding="utf-8").replace("Local one", "Local two"), encoding="utf-8")

        self.page("123", "2", "<p>Remote two</p><p>Separator</p><p>Local one</p>")
        self.assertEqual(self.pull(), 0)
        self.assertIn("Remote two\n\nSeparator\n\nLocal two", path.read_text(encoding="utf-8"))
        self.assertIn("Local one", wiki_state.load(self.root, "123", "2")["markdown"])

        self.page("123", "3", "<p>Remote two</p><p>Separator</p><p>From Confluence</p>")
        self.assertEqual(self.pull(), 1)
        self.assertIn("<<<<<<< репозиторий\nLocal two\n=======\nFrom Confluence", path.read_text(encoding="utf-8"))

    def test_legacy_copy_dry_run_and_explicit_reseed(self):
        self.page("123", "1", "<p>Original</p>")
        self.assertEqual(self.pull(dry_run=True), 0)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        path = self.root / "page.md"
        text = '---\ntitle: "Page"\nwiki_page_id: "123"\nwiki_version: "1"\n---\n\n# Page\n\nOriginal\n'
        path.write_text(text, encoding="utf-8")
        self.page("123", "2", "<p>Changed</p>")
        self.assertEqual(self.pull(dry_run=True), 0)
        self.assertEqual(self.wiki.get.call_args.kwargs["version"], "1")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertFalse((self.root / ".wiki-sync").exists())

        self.assertEqual(self.pull(ids=["123"], theirs=True), 0)
        self.assertIn("Changed", wiki_state.load(self.root, "123", "2")["markdown"])
        self.assertIn('wiki_version: "2"', path.read_text(encoding="utf-8"))

    def test_failed_attachment_download_leaves_previous_document_and_base_for_retry(self):
        self.page("123", "1", "<p>Original</p>")
        self.assertEqual(self.pull(), 0)
        path = self.root / "page.md"
        original = path.read_text(encoding="utf-8")
        self.page("123", "2", '<img src="/download/attachments/123/chart.png">')
        self.wiki.download.side_effect = [WikiError("download failed"), b"image"]

        self.assertEqual(self.pull(), 1)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertIn("Original", wiki_state.load(self.root, "123", "1")["markdown"])
        self.assertIsNone(wiki_state.load(self.root, "123", "2"))

        self.assertEqual(self.pull(), 0)
        self.assertIn("_assets/page/01.png", path.read_text(encoding="utf-8"))
        self.assertEqual((self.root / "_assets/page/01.png").read_bytes(), b"image")

    def test_promoted_page_and_links_are_updated_in_saved_bases(self):
        self.page("123", "1", '<p><a href="/pages/viewpage.action?pageId=456">Child</a></p>')
        self.page("789", "1", '<p><a href="/pages/viewpage.action?pageId=123">Parent</a></p>', title="Other")
        self.assertEqual(self.pull(), 0)
        self.page("456", "1", "<p>New child</p>", title="Child", parent="123")
        self.assertEqual(self.pull(), 0)

        for pid, path, link in (("123", "page/README.md", "[Child](child.md)"),
                                ("789", "other.md", "[Parent](page/README.md)")):
            markdown = wiki_state.load(self.root, pid, "1")["markdown"]
            self.assertIn(link, markdown)
            self.assertEqual(markdown, wiki_pull.split_doc((self.root / path).read_text(encoding="utf-8"))[1])

    def test_second_writer_cannot_change_same_copy(self):
        with wiki_state.lock(self.root):
            with self.assertRaises(wiki_state.StateError), wiki_state.lock(self.root):
                self.fail("second writer acquired the lock")
        with wiki_state.lock(self.root):
            self.assertFalse(self.root.exists())
