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

    def cli(self, *args, code=0, env=None):
        result = subprocess.run([sys.executable, linkscope.__file__, "-C", str(self.a),
                                 "--json", *map(str, args)], capture_output=True, env=env)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if result.stdout else None

    def test_inventory(self):
        report = self.cli("--inventory-under", self.root, code=1)
        self.assertEqual({(Path(r["root"]), r["marker"]) for r in report["roots"]},
                         {(self.a, "directory"), (self.b, "file")})
        self.assertTrue(all(r["registries"] == [str(self.a)] for r in report["roots"]))

    def test_inventory_missing(self):
        (self.b / ".git").unlink()
        row, = self.cli("--inventory-under", self.b, code=1)["roots"]
        self.assertIsNone(row["marker"])
        self.assertEqual(row["registries"], [str(self.a)])

    def test_inventory_nested(self):
        other = self.b / "nested"
        other.mkdir()
        (other / ".git").write_text("invalid gitfile")
        results = self.cli("--inventory-under", self.b, code=1)
        self.assertEqual(results["roots"][1],
                         dict(root=str(other), marker="file", registries=[], states=[]))

    def test_inventory_locked(self):
        self.git("-C", self.a, "worktree", "lock", "--reason", "private note", self.b)
        report = self.cli("--inventory-under", self.b, code=1)
        self.assertNotIn("private note", json.dumps(report))
        self.assertEqual(report["roots"][0]["states"],
                         [dict(locked=True, detached=True, prunable=False)])

    def test_inventory_moved(self):
        pool = self.root / "pool"
        pool.mkdir()
        self.add_tree(pool / "topic")
        (pool / "topic").rename(self.root / "moved")
        row, = self.cli("--inventory-under", pool, code=1)["roots"]
        self.assertIsNone(row["marker"])
        self.assertEqual(row["states"], [dict(locked=False, detached=True, prunable=True)])

    def test_inventory_two_lists(self):
        self.git("-C", self.a, "worktree", "lock", self.b)
        row, = self.cli("--inventory-under", self.b, "--registry", self.b, code=1)["roots"]
        self.assertEqual(row["registries"], [str(self.a), str(self.b)])
        self.assertEqual(row["states"], [dict(locked=True, detached=True, prunable=False)] * 2)

    def test_inventory_empty(self):
        empty = self.root / "main-copy"
        empty.mkdir()
        self.assertEqual(self.cli("--inventory-under", empty)["roots"], [])

    def test_inventory_args(self):
        self.cli("--inventory-under", self.root, "--select", self.a, code=2)
        self.cli("--registry", self.a, code=2)
        self.cli("--inventory-under", self.b / ".git", code=2)

    def test_inventory_offline(self):
        result = subprocess.run([sys.executable, linkscope.__file__, "--json",
                                 "--inventory-under", self.b], capture_output=True,
                                env=dict(os.environ, PATH=""))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["roots"][0]["registries"], [])

    def test_ignored_empty(self):
        (self.b / "untracked").write_bytes(b"x")
        rows = self.cli("--ignored-size")
        self.assertEqual([r["files"] for r in rows], [0, 0])

    def test_ignored_groups(self):
        (self.b / ".gitignore").write_bytes(b"*.tmp\n!keep.tmp\nout/\n")
        (self.b / "out").mkdir()
        (self.b / "out/one").write_bytes(b"123")
        (self.b / "out/two").write_bytes(b"123")
        (self.b / "keep.tmp").write_bytes(b"skip")
        (self.b / "omit.tmp").write_bytes(b"exclude")
        self.git("-C", self.b, "add", "-f", "omit.tmp")
        (self.b / "space 文.tmp").write_bytes(b"1234")
        r, = self.cli("--ignored-size", "--select", self.b, code=1)
        self.assertEqual(r["bytes"], 10)
        self.assertEqual(r["files"], 3)
        self.assertEqual([g["line"] for g in r["rules"]], [3, 1])
        self.assertNotIn("space", json.dumps(r["rules"]))

    def test_ignored_nested_rule(self):
        (self.a / "src").mkdir()
        (self.a / "src/.gitignore").write_bytes(b"\n*.hidden\n")
        (self.a / "src/file.hidden").touch()
        r, = self.cli("--ignored-size", "--select", self.a, code=1)
        self.assertEqual(r["rules"], [dict(source="src/.gitignore", line=2, files=1, bytes=0)])

    def test_ignored_exclude(self):
        (self.a / ".git/info/exclude").write_bytes(b"*.local\n")
        (self.b / "blob.local").write_bytes(b"test")
        r, = self.cli("--ignored-size", "--select", self.b, code=1)
        self.assertTrue(r["rules"][0]["source"].endswith("info/exclude"))

    def test_ignored_link(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "item").write_bytes(b"outside")
        (self.a / ".gitignore").write_bytes(b"cache\n")
        self.directory_link(self.a / "cache", outside)
        r, = self.cli("--ignored-size", "--select", self.a)
        self.assertEqual(r["bytes"], 0)

    def test_ignored_hardlinks(self):
        (self.a / ".gitignore").write_bytes(b"*.hid\n")
        (self.a / "one.hid").write_bytes(b"data")
        os.link(self.a / "one.hid", self.a / "two.hid")
        r, = self.cli("--ignored-size", "--select", self.a, code=1)
        self.assertEqual(r["bytes"], 8)


    def test_fanout_plain(self):
        (self.a / "src/data").mkdir(parents=True)
        r, = self.cli("--link-fanout", 2, "--select", self.a)
        self.assertEqual(r["visits_by_depth"], [1, 1, 1])
        self.assertEqual(r["extra_visits"], 0)

    def test_fanout_acyclic(self):
        (self.a / "src/deep").mkdir(parents=True)
        self.directory_link(self.a / "alias", self.a / "src")
        r, = self.cli("--link-fanout", 2, "--select", self.a, code=1)
        self.assertEqual(r["visits_by_depth"], [1, 2, 2])
        self.assertEqual(r["extra_visits"], 2)
        self.assertEqual(r["unique"], 3)
        self.assertEqual(r["repeated_directories"], 2)

    def test_fanout_external(self):
        self.directory_link(self.a / "external", self.b)
        r, = self.cli("--link-fanout", 1, "--select", self.a)
        self.assertEqual(r["unmapped"], 1)
        self.assertEqual(r["visits"], 1)

    def test_fanout_depth_zero(self):
        self.directory_link(self.a / "self", self.a)
        r, = self.cli("--link-fanout", 0, "--select", self.a)
        self.assertEqual(r["visits_by_depth"], [1])

    def test_fanout_cycle(self):
        self.directory_link(self.a / "first", self.a)
        self.directory_link(self.a / "second", self.a)
        r, = self.cli("--link-fanout", 64, "--select", self.a, code=1)
        self.assertEqual(r["visits"], 2**65 - 1)
        self.assertEqual(r["most_visited"], [dict(path=".", visits=2**65 - 1)])

    def test_fanout_bounds(self):
        self.cli("--link-fanout", -1, code=2)
        self.cli("--link-fanout", 65, code=2)


    def commit_detached(self, root):
        self.git("-C", str(root), "-c", "user.name=test", "-c",
                 "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "local", "--allow-empty")
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                       text=True).strip()

    def directory_link(self, path, target):
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
                            "-Path $env:TEST_LINK -Target $env:TEST_TARGET | Out-Null"],
                           env=dict(os.environ, TEST_LINK=str(path), TEST_TARGET=str(target)),
                           capture_output=True, check=True)
            self.addCleanup(path.rmdir)
            return "mount-point"
        path.symlink_to(target, target_is_directory=True)
        self.addCleanup(path.unlink)
        return "symlink"

    def test_verify_ignored_copy(self):
        name = "AGENTS.override.md"
        data = b"private-test" * 20000
        for root in (self.a, self.b):
            (root / ".gitignore").write_text(name)
        (self.a / name).write_bytes(data)
        args = ["--select", self.b, "--verify-copy", name]
        self.assertEqual(self.cli(*args, code=1)[0]["copies"], [dict(path=name, state="missing")])
        (self.b / name).write_bytes(data[:-1] + b"X")
        self.assertEqual(self.cli(*args, code=1)[0]["copies"][0]["state"], "different")
        (self.b / name).write_bytes(data)
        self.assertEqual(self.cli(*args)[0]["copies"], [dict(path=name, state="match")])

    def test_verify_shared(self):
        (self.a / "local").write_bytes(b"shared")
        os.link(self.a / "local", self.b / "local")
        args = ["--select", self.b, "--verify-copy", "local"]
        self.assertEqual(self.cli(*args, code=1)[0]["copies"][0]["state"], "shared")
        (self.b / "local").unlink()
        (self.b / "local").write_bytes(b"shared")
        os.link(self.b / "local", self.root / "outside")
        self.assertEqual(self.cli(*args, code=1)[0]["copies"][0]["state"], "shared")

    def test_verify_junction(self):
        (self.a / "config").mkdir()
        (self.a / "config" / "local").write_bytes(b"private")
        self.directory_link(self.b / "config", self.a / "config")
        rows = self.cli("--verify-copy", "config/local", "--select", self.b, code=1)
        self.assertEqual(rows[0]["copies"][0]["state"], "link")

    def test_verify_nested(self):
        for root in (self.a, self.b):
            (root / "dir").mkdir()
            (root / "dir" / "x").touch()
        (self.b / "dir" / ".git").touch()
        (self.a / "another").touch()
        (self.b / "another").mkdir()
        rows = self.cli("--verify-copy", "dir/x", "--verify-copy", "another",
                        "--select", self.b, code=1)
        self.assertEqual([i["state"] for i in rows[0]["copies"]], ["nested", "not-regular"])

    def test_verify_selection(self):
        (self.a / "file").touch()
        self.cli("--verify-copy", "file", code=2)
        self.cli("--verify-copy", "file", "--select", self.a, code=2)
        for name in ("absent", ".git/config", "../main/file", "C:/file", "x\\y", "/file"):
            self.cli("--verify-copy", name, "--select", self.b, code=2)

    def test_verify_multiple(self):
        other = self.root / "other"
        self.add_tree(other)
        for root in (self.a, self.b):
            (root / "file").touch()
        rows = self.cli("--verify-copy", "file", "--select", self.b, "--select", other, code=1)
        self.assertEqual(sorted(r["copies"][0]["state"] for r in rows), ["match", "missing"])

    def test_ignored_link_stops_before_target(self):
        external = self.root / "outside"
        external.mkdir()
        self.directory_link(external / "deeper", self.a)
        (self.b / ".gitignore").write_text("cache/\\n")
        cache = self.b / "cache"
        cache.mkdir()
        kind = self.directory_link(cache / "shared", external)
        rows = self.cli("--link-paths", code=1)
        self.assertEqual(rows[0]["links"], [])
        self.assertEqual(rows[1]["links"], [
            dict(path=str(Path("cache") / "shared"), kind=kind)])
        self.cli("--link-paths", "--select", self.a)

    def test_link_in_nested_worktree_once(self):
        nested = self.a / "nested"
        self.add_tree(nested)
        self.directory_link(nested / "back", self.a)
        self.cli("--link-paths", "--select", self.a)
        rows = self.cli("--link-paths", code=1)
        self.assertEqual([x["path"] for row in rows for x in row["links"]], ["back"])

    def test_hard_links_are_regular_files(self):
        source = self.a / "data"
        source.write_bytes(b"x")
        os.link(source, self.b / "copy")
        self.cli("--link-paths")

    def test_missing_checkout_fails_link_scan(self):
        self.b.rename(self.root / "moved")
        self.cli("--link-paths", code=2)

    def test_cycles_with_incoming_alias(self):
        x, y = self.b / "x", self.b / "y"
        x.mkdir()
        y.mkdir()
        self.directory_link(self.b / "alias", x)
        self.directory_link(x / "to-y", y)
        self.directory_link(y / "to-x", x)
        rows = self.cli("--link-cycles", code=1)
        self.assertEqual(rows[0]["links"], [])
        self.assertEqual(rows[1]["links_seen"], 3)
        self.assertEqual([(v["path"], v["target"]) for v in rows[1]["links"]],
                         [(str(Path("x/to-y")), "y"), (str(Path("y/to-x")), "x")])

    def test_self_and_parent_cycles(self):
        cache = self.a / "cache"
        cache.mkdir()
        self.directory_link(cache / "back", self.a)
        self.directory_link(cache / "self", cache)
        row, = self.cli("--link-cycles", "--select", self.a, code=1)
        self.assertEqual([v["target"] for v in row["links"]], [".", "cache"])

    def test_cross_root_is_unmapped(self):
        self.directory_link(self.a / "external", self.b)
        row, = self.cli("--link-cycles", "--select", self.a)
        self.assertEqual(row["unmapped"], 1)
        self.assertEqual(row["links"], [])

    def test_deep_graph(self):
        edges = {n: [n + 1] for n in range(3000)}
        edges[3000] = [1500]
        edges[0].append(2000)
        labels = linkscope.components(edges)
        self.assertEqual(len(set(labels.values())), 1501)
        self.assertEqual(labels[1500], labels[3000])

    def test_snapshot_ignored_staged_and_untracked(self):
        (self.a / ".gitignore").write_bytes(b"cache/\n")
        self.git("-C", self.a, "add", ".gitignore")
        self.commit_detached(self.a)
        (self.a / ".gitignore").write_bytes(b"cache/\n# modified\n")
        (self.a / "cache").mkdir()
        (self.a / "cache/task-base").write_bytes(b"0" * 40 + b"\n")
        (self.a / "staged").write_bytes(b"aa")
        self.git("-C", self.a, "add", "staged")
        (self.a / "中文 x").touch()
        row, = self.cli("--missing-from", "HEAD", "--select", self.a, code=1)
        self.assertEqual(row["missing_bytes"], 43)
        self.assertEqual(row["missing"], [dict(path="cache/task-base", bytes=41),
                                          dict(path="staged", bytes=2),
                                          dict(path="中文 x", bytes=0)])

    def test_snapshot_different_revision(self):
        (self.b / "new").touch()
        self.git("-C", self.b, "add", "new")
        self.commit_detached(self.b)
        self.cli("--missing-from", "HEAD")
        row, = self.cli("--missing-from", "HEAD~1", "--select", self.b, code=1)
        self.assertEqual(row["missing"], [dict(path="new", bytes=0)])

    def test_snapshot_boundaries(self):
        nested = self.a / "nested"
        self.add_tree(nested)
        (nested / "extra").touch()
        self.directory_link(self.a / "alias", nested)
        row, = self.cli("--missing-from", "HEAD", "--select", self.a)
        self.assertEqual(row["skipped"]["links_or_reparse_points"], 1)
        self.assertEqual(row["missing"], [])

    def test_snapshot_invalid(self):
        self.cli("--missing-from", "no-such-tree", code=2)
        self.cli("--missing-from", "HEAD", "--local-changes", code=2)

    def test_link_modes_exclusive(self):
        self.cli("--link-paths", "--operations", code=2)

    def test_bisect_clean_status(self):
        self.git("-C", str(self.b), "bisect", "start")
        self.cli("--local-changes")
        env = dict(os.environ, GIT_DIR=str(self.a / ".git"), GIT_WORK_TREE=str(self.a))
        rows = self.cli("--operations", code=1, env=env)
        self.assertEqual([r["markers"] for r in rows], [[], ["BISECT_START"]])
        self.cli("--operations", "--select", self.a)
        self.git("-C", str(self.b), "bisect", "reset")
        self.cli("--operations")

    def test_rebase_paused_after_exec(self):
        self.commit_detached(self.b)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("-C", str(self.b), "-c", "user.name=test",
                     "-c", "user.email=test@example.invalid",
                     "rebase", "--exec", "exit 1", "HEAD~")
        self.cli("--local-changes", "--select", self.b)
        row = self.cli("--operations", "--select", self.b, code=1)[0]
        self.assertIn("rebase-merge", row["markers"])
        self.git("-C", str(self.b), "rebase", "--abort")
        self.cli("--operations")

    def test_marker_names_only(self):
        for name in ("MERGE_HEAD", "REVERT_HEAD", "CHERRY_PICK_HEAD"):
            (self.a / ".git" / name).write_text("private message")
        report = self.cli("--operations", "--select", self.a, code=1)
        self.assertEqual(report[0]["markers"], ["CHERRY_PICK_HEAD", "MERGE_HEAD", "REVERT_HEAD"])
        self.assertNotIn("private message", str(report))

    def test_replaced_checkout(self):
        self.b.rename(self.root / "moved")
        self.git("init", "-q", str(self.b))
        for mode in ("--operations", "--local-changes"):
            self.assertIsNone(self.cli(mode, code=2))
            self.cli(mode, "--select", self.a)

    def test_redirected_gitfile(self):
        third = self.root / "other"
        self.add_tree(third)
        for target in ((third / ".git").read_bytes(),
                       ("gitdir: " + (self.a / ".git").as_posix() + "\n").encode()):
            # Git for Windows marks the file hidden. Update it in place.
            with (self.b / ".git").open("r+b") as stream:
                stream.write(target)
                stream.truncate()
            self.assertIsNone(self.cli("--operations", "--select", self.b, code=2))

    def test_missing_and_invalid(self):
        self.b.rename(self.root / "missing")
        self.assertIsNone(self.cli("--operations", code=2))
        self.assertIsNone(self.cli("--operations", "--select", self.root, code=2))
        self.assertIsNone(self.cli("--operations", "--local-changes", code=2))

    def test_hidden_edits_preserve_index(self):
        root = str(self.b)
        names = ["secret name", "same", "gone", "skip", "missing", "both"]
        for name in names:
            (self.b / name).write_bytes(b"base\n")
        self.git("-C", root, "add", ".")
        self.commit_detached(self.b)
        self.git("-C", root, "update-index", "--assume-unchanged", *names[:3], "both")
        self.git("-C", root, "update-index", "--skip-worktree", *names[3:])
        for name in ("secret name", "skip", "both"):
            (self.b / name).write_bytes(b"edit\n")
        for name in ("gone", "missing"):
            (self.b / name).unlink()
        self.cli("--local-changes")
        index = Path(subprocess.check_output(
            ["git", "-C", root, "rev-parse", "--absolute-git-dir"]).decode().strip()) / "index"
        before = index.read_bytes()
        rows = self.cli("--flagged-changes", code=1, env=dict(os.environ, GIT_INDEX_FILE="wrong"))
        self.assertEqual(rows[0]["flagged"], 0)
        self.assertEqual(rows[1]["flagged"], 6)
        self.assertEqual(rows[1]["changed"], 4)
        self.assertEqual(rows[1]["skipped_deletions"], 1)
        self.assertNotIn("secret name", str(rows))
        self.assertEqual(index.read_bytes(), before)
        self.cli("--flagged-changes", "--select", self.a)

    def test_flagged_normalization_and_staging(self):
        (self.a / ".gitattributes").write_bytes(b"sample text eol=crlf\n")
        sample = self.a / "sample"
        sample.write_bytes(b"staged\r\n")
        self.git("-C", str(self.a), "add", ".")
        self.git("-C", str(self.a), "update-index", "--assume-unchanged", "sample")
        self.assertEqual(self.cli("--flagged-changes")[0]["changed"], 0)
        sample.write_bytes(b"edited\r\n")
        self.assertEqual(self.cli("--flagged-changes", code=1)[0]["changed"], 1)

    def test_real_sparse_checkout(self):
        for sub in ("keep", "omit"):
            (self.b / sub).mkdir()
            (self.b / sub / "item").write_bytes(b"data")
        self.git("-C", str(self.b), "add", ".")
        self.commit_detached(self.b)
        self.git("-C", str(self.b), "sparse-checkout", "set", "--cone", "--sparse-index", "keep")
        self.assertFalse((self.b / "omit" / "item").exists())
        row = self.cli("--flagged-changes", "--select", self.b)[0]
        self.assertEqual(row["skipped_deletions"], 1)
        self.assertEqual(row["changed"], 0)

    def make_module(self, parent, name):
        child = parent / name
        self.git("init", "-q", str(child))
        (child / ".gitignore").write_text("local.txt\n")
        self.git("-C", str(child), "add", ".gitignore")
        oid = self.commit_detached(child)
        self.git("-C", str(parent), "update-index", "--add", "--cacheinfo",
                 "160000", oid, name)
        return child

    def test_module_counts(self):
        child = self.make_module(self.b, "child 中文")
        self.cli("--submodules")
        self.git("-C", str(child), "config", "status.showUntrackedFiles", "no")
        (child / "local.txt").write_text("ignored")
        (child / "other").write_text("untracked")
        (child / ".gitignore").write_text("local.txt\ncache/\n")
        rows = self.cli("--submodules", code=1)
        self.assertEqual(rows[0]["modules"], [])
        self.assertEqual(rows[1]["modules"], [
            dict(path=child.name, state="match", ignored=1, tracked=1, untracked=1)])
        self.cli("--submodules", "--select", self.a)

    def test_nested_module_ignored(self):
        child = self.make_module(self.b, "dep")
        nested = self.make_module(child, "nested")
        oid = self.commit_detached(child)
        self.git("-C", str(self.b), "update-index", "--cacheinfo", "160000", oid, "dep")
        self.cli("--submodules")
        (nested / "local.txt").write_text("ignored")
        modules = self.cli("--submodules", "--select", self.b, code=1)[0]["modules"]
        self.assertEqual([(m["path"], m["ignored"]) for m in modules],
                         [("dep", 0), (str(Path("dep") / "nested"), 1)])

    def test_module_commit_mismatch(self):
        self.commit_detached(self.make_module(self.b, "dep"))
        rows = self.cli("--submodules", code=1)
        self.assertEqual(rows[1]["modules"][0]["state"], "different-head")

    def test_module_missing_metadata(self):
        oid = self.commit_detached(self.a)
        self.git("-C", str(self.b), "update-index", "--add", "--cacheinfo",
                 "160000", oid, "dep")
        for exists in (False, True):
            if exists:
                (self.b / "dep").mkdir()
            rows = self.cli("--submodules", code=1)
            self.assertEqual(rows[1]["modules"], [dict(path="dep", state="no-checkout")])

    def test_module_indirect_parent(self):
        oid = self.commit_detached(self.a)
        self.git("-C", str(self.b), "update-index", "--add", "--cacheinfo",
                 "160000", oid, "deps/child")
        self.directory_link(self.b / "deps", self.a)
        self.cli("--submodules", code=2)

    def test_module_broken_gitfile(self):
        child = self.make_module(self.b, "dep")
        (child / ".git").rename(child / "old")
        (child / ".git").write_text("gitdir: missing\n")
        self.cli("--submodules", code=2)

    def test_flagged_gitlink(self):
        oid = self.commit_detached(self.a)
        self.git("-C", str(self.a), "update-index", "--add", "--cacheinfo", "160000", oid, "nested")
        self.git("-C", str(self.a), "update-index", "--assume-unchanged", "nested")
        self.assertIsNone(self.cli("--flagged-changes", code=2))

    def test_detached(self):
        self.assertEqual(self.cli("--detached-commits")["exposed_commits"], [])
        oid = self.commit_detached(self.b)
        self.assertEqual(self.cli("--detached-commits", code=1)["exposed_commits"], [oid])
        self.git("-C", str(self.a), "tag", "saved", oid)
        self.assertEqual(self.cli("--detached-commits")["exposed_commits"], [])

    def test_joint_selection(self):
        oid = self.commit_detached(self.b)
        third = self.root / "third"
        self.git("-C", str(self.a), "worktree", "add", "-q", "--detach", str(third), oid)
        args = ["--detached-commits", "--select", self.b]
        self.assertEqual(self.cli(*args)["exposed_commits"], [])
        self.assertEqual(self.cli(*args, "--select", third, code=1)["exposed_commits"], [oid])
        child = self.commit_detached(third)
        self.assertEqual(self.cli(*args)["exposed_commits"], [])
        self.assertEqual(self.cli("--detached-commits", "--select", third, code=1)["exposed_commits"],
                         [child])
        self.assertEqual(set(self.cli("--detached-commits", code=1)["exposed_commits"]), {oid, child})

    def test_detached_arguments(self):
        self.assertIsNone(self.cli("--detached-commits", "--select", self.root, code=2))
        self.assertIsNone(self.cli("--detached-commits", "--list", code=2))

    def test_remote_tracking(self):
        oid = self.commit_detached(self.b)
        self.git("-C", str(self.a), "update-ref", "refs/remotes/demo/topic", oid)
        self.assertEqual(self.cli("--detached-commits")["exposed_commits"], [])

    def test_shallow(self):
        dest = self.root / "shallow"
        self.git("clone", "-q", "--depth=1", self.a.as_uri(), str(dest))
        self.assertIsNone(self.cli("-C", dest, "--detached-commits", code=2))

    def test_hidden_untracked(self):
        self.git("-C", str(self.a), "config", "status.showUntrackedFiles", "no")
        (self.b / "private draft").write_text("mock")
        default = subprocess.check_output(["git", "-C", str(self.b), "status", "--porcelain"])
        self.assertEqual(default, b"")
        result = self.cli("--local-changes", "--select", self.b, code=1)
        self.assertEqual(result[0]["untracked"], 1)
        self.assertNotIn("private draft", str(result))
        self.assertEqual(self.cli("--local-changes", "--select", self.a)[0]["untracked"], 0)
        self.assertEqual(subprocess.check_output(["git", "-C", str(self.b), "status", "--porcelain"]), b"")

    def test_hook_environment(self):
        (self.b / "draft").write_text("local")
        env = dict(os.environ, GIT_DIR=str(self.a / ".git"), GIT_WORK_TREE=str(self.a))
        row = self.cli("--local-changes", "--select", self.b, code=1, env=env)[0]
        self.assertEqual(row["untracked"], 1)

    def test_foreign_repo_and_index(self):
        foreign = self.root / "foreign"
        self.git("init", "-q", str(foreign))
        (self.b / "staged").write_text("local")
        self.git("-C", str(self.b), "add", "staged")
        oid = self.commit_detached(self.b)
        (self.b / "staged").write_text("modified")
        env = dict(os.environ, GIT_DIR=str(foreign / ".git"), GIT_WORK_TREE=str(foreign),
                   GIT_INDEX_FILE=str(foreign / ".git" / "index"))
        self.assertEqual(len(self.cli("--list", env=env)), 2)
        self.assertEqual(self.cli("--detached-commits", code=1, env=env)["exposed_commits"], [oid])
        row = self.cli("--local-changes", "--select", self.b, code=1, env=env)[0]
        self.assertEqual((row["tracked"], row["untracked"]), (1, 0))

    def test_ignored_and_staged(self):
        (self.b / ".gitignore").write_bytes(b"cache/\n")
        self.git("-C", str(self.b), "add", ".gitignore")
        (self.b / "cache").mkdir()
        for name in ("first", "second"):
            (self.b / "cache" / name).write_bytes(b"example")
        row = self.cli("--local-changes", "--select", self.b, code=1)[0]
        self.assertEqual((row["tracked"], row["untracked"], row["ignored"]), (1, 0, 1))

    def test_missing_local(self):
        self.b.rename(self.root / "moved")
        self.assertIsNone(self.cli("--local-changes", code=2))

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
