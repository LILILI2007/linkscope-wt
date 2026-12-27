import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import linkscope


class Worktrees(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a = self.root / "main"
        self.b = self.root / "linked tree 中文"
        self.git("init", "-q", str(self.a))
        self.git("-C", str(self.a), "-c", "user.name=test", "-c",
                 "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "empty", "--allow-empty")
        self.add_tree(self.b)

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def add_tree(self, path):
        self.git("-C", str(self.a), "worktree", "add", "-q", "--detach", str(path))

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, linkscope.__file__, "-C", str(self.a),
                                 "--json", *map(str, args)], capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if result.stdout else None

    def test_link_groups(self):
        for name, n in [("internal", 2), ("shared", 3), ("cache", 5), ("both", 7)]:
            (self.a / name).write_bytes(b"x" * n)
        os.link(self.a / "internal", self.a / "second")
        os.link(self.a / "shared", self.b / "shared")
        os.link(self.a / "cache", self.root / "store")
        os.link(self.a / "both", self.root / "store2")
        os.link(self.a / "both", self.b / "both")
        one = self.cli("--select", self.a)
        self.assertEqual(one["path_bytes"], 19)
        self.assertEqual(one["distinct_bytes"], 17)
        self.assertEqual(one["bytes_by_link_scope"], dict(
            selected_only=2, also_in_other_trees=3, unobserved_links=5,
            both=7, uncertain=0))
        all_roots = self.cli("--select", self.a, "--select", self.b)
        self.assertEqual(all_roots, self.cli())
        self.assertEqual(all_roots["path_bytes"], 29)
        self.assertEqual(all_roots["distinct_bytes"], 17)
        self.assertEqual(all_roots["bytes_by_link_scope"]["selected_only"], 5)
        self.assertEqual(all_roots["bytes_by_link_scope"]["unobserved_links"], 12)

    def test_copies_are_distinct(self):
        for root in (self.a, self.b):
            (root / "copy").write_bytes(b"same")
        self.assertEqual(self.cli()["distinct_bytes"], 8)

    def test_nested(self):
        inner = self.a / "nested"
        self.add_tree(inner)
        (inner / "payload").write_bytes(b"abc")
        self.assertEqual(self.cli()["path_bytes"], 3)
        self.assertEqual(self.cli("--select", self.a)["path_bytes"], 0)

    def test_bad_selection(self):
        self.assertIsNone(self.cli("--select", self.root, code=2))

    def test_list(self):
        self.assertEqual(set(map(linkscope.key, self.cli("--list"))),
                         set(map(linkscope.key, [self.a, self.b])))

    def test_non_repository(self):
        self.assertIsNone(self.cli("-C", self.root, code=2))

    def test_missing(self):
        self.b.rename(self.root / "moved")
        self.assertTrue(self.cli(code=1)["errors"])

    def test_directory_link(self):
        target = self.root / "external"
        target.mkdir()
        (target / "payload").write_bytes(b"outside")
        alias = self.a / "alias"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias),
                            str(target)], check=True, capture_output=True)
        else:
            alias.symlink_to(target, target_is_directory=True)
        report = self.cli()
        self.assertEqual(report["path_bytes"], 0)
        self.assertEqual(report["skipped"]["links_or_reparse_points"], 1)


if __name__ == "__main__":
    unittest.main()
