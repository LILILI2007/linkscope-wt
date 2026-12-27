"""Inspect hard-link ownership for a selection of Git worktrees."""
import argparse
import json
import os
import stat
import subprocess
import sys
from collections import Counter


def key(path):
    return os.path.normcase(os.path.abspath(path))


def worktrees(repo):
    data = subprocess.check_output(
        ["git", "-C", repo, "worktree", "list", "--porcelain", "-z"],
        stderr=subprocess.PIPE)
    roots = []
    for block in data.split(b"\0\0"):
        fields = block.split(b"\0")
        if b"bare" in fields or not fields[0].startswith(b"worktree "):
            continue
        raw = fields[0][9:]
        roots.append(raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw))
    if not roots or len(set(map(key, roots))) != len(roots):
        raise ValueError("No working trees or ambiguous paths")
    return roots


def indirect(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def files(root, boundaries, skipped, errors, visited):
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            info = os.lstat(folder)
            if indirect(info) or not stat.S_ISDIR(info.st_mode):
                errors.append(f"Not a plain directory: {folder}")
                continue
            directory = (info.st_dev, info.st_ino)
            if not info.st_ino or directory in visited:
                errors.append(f"Missing or duplicate directory identity: {folder}")
                continue
            visited.add(directory)
            with os.scandir(folder) as entries:
                for item in entries:
                    if os.path.normcase(item.name) == ".git":
                        continue
                    try:
                        # Windows DirEntry.stat may omit the file ID and link count.
                        info = os.lstat(item.path)
                    except OSError as exc:
                        errors.append(str(exc))
                        continue
                    if indirect(info):
                        skipped["links_or_reparse_points"] += 1
                    elif stat.S_ISDIR(info.st_mode):
                        if key(item.path) not in boundaries:
                            pending.append(item.path)
                    elif stat.S_ISREG(info.st_mode):
                        yield info
                    else:
                        skipped["special"] += 1
        except OSError as exc:
            errors.append(str(exc))


def scan(roots, selected):
    boundaries = set(map(key, roots))
    chosen = set(map(key, selected)) if selected else boundaries
    if not chosen <= boundaries:
        raise ValueError("--select must match a registered worktree root")
    errors, skipped, groups = [], Counter(), {}
    sizes = dict.fromkeys(["selected_only", "also_in_other_trees",
                           "unobserved_links", "both", "uncertain"], 0)
    total = 0
    visited = set()
    for root in roots:
        included = key(root) in chosen
        for info in files(root, boundaries, skipped, errors, visited):
            if included:
                total += info.st_size
            if info.st_nlink == 1:
                if included:
                    sizes["selected_only"] += info.st_size
                continue
            if not info.st_ino or info.st_nlink < 1:
                errors.append("Unavailable file identity or link count")
                if included:
                    sizes["uncertain"] += info.st_size
                continue
            identity = (info.st_dev, info.st_ino)
            row = groups.setdefault(identity, [info.st_size, info.st_nlink, 0, 0])
            if (row[0], row[1]) != (info.st_size, info.st_nlink):
                row[1] = -1
            row[2 if included else 3] += 1
    for size, links, inside, outside in groups.values():
        if not inside:
            continue
        missing = links - inside - outside
        if missing < 0:
            errors.append("Inconsistent link counts; retry on a stable filesystem")
            category = "uncertain"
        elif outside:
            category = "both" if missing else "also_in_other_trees"
        else:
            category = "unobserved_links" if missing else "selected_only"
        sizes[category] += size
    return dict(selected=[r for r in roots if key(r) in chosen],
                scanned_roots=roots, path_bytes=total, distinct_bytes=sum(sizes.values()),
                bytes_by_link_scope=sizes, skipped=dict(skipped), errors=sorted(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-C", default=".", help="repository directory")
    parser.add_argument("--select", action="append", metavar="ROOT",
                        help="worktree root, repeat for a group (default all)")
    parser.add_argument("--list", action="store_true", help="list roots without scanning")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        roots = worktrees(args.C)
        if args.list:
            print(json.dumps(roots) if args.json else "\n".join(map(repr, roots)))
            return 0
        report = scan(roots, args.select)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        reason = exc.stderr if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(ascii(reason), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Selected roots:", ", ".join(map(ascii, report["selected"])))
        print("Logical bytes only. Physical savings unknown.")
        print("By path:", report["path_bytes"], "Distinct:", report["distinct_bytes"])
        for name, size in report["bytes_by_link_scope"].items():
            print(f"  {name:24} {size:16,}")
        print("Skipped:", report["skipped"])
        for error in report["errors"]:
            print("Incomplete:", ascii(error), file=sys.stderr)
    return int(bool(report["errors"]))


if __name__ == "__main__":
    sys.exit(main())
