"""Inspect hard-link ownership for a selection of Git worktrees."""
import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
from collections import Counter


def key(path):
    return os.path.normcase(os.path.abspath(path))


def git_env():
    # A hook's worktree and index can otherwise override git -C.
    local = subprocess.check_output(["git", "rev-parse", "--local-env-vars"],
                                    stderr=subprocess.PIPE).decode("ascii").splitlines()
    env = os.environ.copy()
    for name in local:
        env.pop(name, None)
    env.update(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    return env


def registration_details(repo):
    data = subprocess.check_output(
        ["git", "-C", repo, "worktree", "list", "--porcelain", "-z"],
        stderr=subprocess.PIPE, env=git_env())
    records = {}
    for block in data.split(b"\0\0"):
        fields = block.split(b"\0")
        if b"bare" in fields or not fields[0].startswith(b"worktree "):
            continue
        raw = fields[0][9:]
        root = raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw)
        head = next((field[5:] for field in fields if field.startswith(b"HEAD ")), None)
        if root in records:
            raise ValueError("Duplicate worktree")
        flags = {field.partition(b" ")[0] for field in fields[1:]}
        records[root] = (head, dict(detached=b"detached" in flags,
                                    locked=b"locked" in flags,
                                    prunable=b"prunable" in flags))
    if not records or len(set(map(key, records))) != len(records):
        raise ValueError("No working trees or ambiguous paths")
    return records


def registrations(repo):
    return {path: (head, state["detached"])
            for path, (head, state) in registration_details(repo).items()}


def worktrees(repo):
    return list(registrations(repo))


def selected_roots(repo, selected):
    roots = worktrees(repo)
    chosen = set(map(key, selected)) if selected else set(map(key, roots))
    if not chosen <= set(map(key, roots)):
        raise ValueError("--select must match a registered worktree root")
    return [root for root in roots if key(root) in chosen]


def metadata(root, env, option):
    raw = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "--path-format=absolute", option],
        env=env, stderr=subprocess.PIPE)
    path = raw.removesuffix(b"\n")
    return path.decode("utf8") if os.name == "nt" else os.fsdecode(path)


def checked_roots(repo, selected, env):
    common = metadata(repo, env, "--git-common-dir")
    for root in selected_roots(repo, selected):
        dot = os.path.join(root, ".git")
        if not (os.path.isfile(dot) or os.path.isdir(dot)):
            raise ValueError(f"Missing worktree metadata: {root}")
        private = metadata(root, env, "--git-dir")
        if not os.path.samefile(common, metadata(root, env, "--git-common-dir")):
            raise ValueError(f"Different repository at registered path: {root}")
        if os.path.samefile(private, common):
            if not os.path.samefile(dot, common):
                raise ValueError(f"Unexpected main Git directory: {root}")
        else:
            with open(os.path.join(private, "gitdir"), "rb") as stream:
                raw = stream.read().removesuffix(b"\n")
            link = raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw)
            if not os.path.samefile(dot, os.path.join(private, link)):
                raise ValueError(f"Different worktree at registered path: {root}")
        yield root, private


OPERATION_MARKERS = ("BISECT_START", "CHERRY_PICK_HEAD", "MERGE_HEAD",
                     "REBASE_HEAD", "REVERT_HEAD", "rebase-apply",
                     "rebase-merge", "sequencer")


def operations(repo, selected):
    reports = []
    for root, private in checked_roots(repo, selected, git_env()):
        names = set(os.listdir(private))
        reports.append(dict(root=root, markers=[m for m in OPERATION_MARKERS if m in names]))
    return reports


def flagged_changes(repo, selected):
    env = git_env()
    reports = []
    for root, _ in checked_roots(repo, selected, env):
        def run(*args, data=b"", context=env):
            proc = subprocess.run(
                ["git", "-C", root, "-c", "core.fsmonitor=false",
                 "-c", "core.splitIndex=false", "-c", "core.ignoreStat=false",
                 "-c", "advice.sparseIndexExpanded=false", "-c", "core.safecrlf=false", *args],
                env=context, input=data, capture_output=True, check=True)
            if proc.stderr:
                raise ValueError("Git emitted diagnostics: " + os.fsdecode(proc.stderr))
            return proc.stdout

        entries = []
        flags = {}
        for record in run("ls-files", "-v", "--stage", "-z").split(b"\0"):
            if not record:
                continue
            tag, entry = record.split(b" ", 1)
            if tag != b"S" and not tag.islower():
                continue
            header, path = entry.split(b"\t", 1)
            mode, _, stage = header.split()
            if stage != b"0" or mode == b"160000" or tag not in (b"h", b"S", b"s"):
                raise ValueError("Unsupported flagged index entry")
            flags[path] = tag
            entries.append(entry + b"\0")

        changed = omitted = 0
        if entries:
            # A fresh index has no skip bits or trusted stat cache.
            with tempfile.TemporaryDirectory() as tmp:
                alt = dict(env, GIT_INDEX_FILE=os.path.abspath(os.path.join(tmp, "index")))
                options = ("-c", "core.sparseCheckout=false", "-c", "index.sparse=false")
                run(*options, "update-index", "-z", "--index-info",
                    data=b"".join(entries), context=alt)
                diff = run(*options, "diff", "--name-status", "-z", "--no-renames",
                           "--no-ext-diff", "--no-textconv", context=alt)
            fields = diff.split(b"\0")
            if fields.pop() or len(fields) % 2:
                raise ValueError("Unexpected Git diff format")
            for status, path in zip(fields[::2], fields[1::2]):
                if path not in flags or status not in (b"D", b"M", b"T"):
                    raise ValueError("Unexpected flagged difference")
                if status == b"D" and flags[path] in (b"S", b"s"):
                    omitted += 1
                else:
                    changed += 1
        reports.append(dict(root=root, flagged=len(flags), changed=changed,
                            skipped_deletions=omitted))
    return reports


def status_counts(root, env, ignore="none"):
    proc = subprocess.run(
        ["git", "-C", root, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
         "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
         "--ignored=matching", f"--ignore-submodules={ignore}"], env=env, capture_output=True,
        check=True)
    if proc.stderr:
        raise ValueError("Git status emitted diagnostics: " + os.fsdecode(proc.stderr))
    counts = dict(tracked=0, untracked=0, ignored=0)
    for row in proc.stdout.split(b"\0"):
        if not row:
            continue
        if len(row) < 4 or row[2:3] != b" ":
            raise ValueError("Unexpected Git status record")
        category = {b"??": "untracked", b"!!": "ignored"}.get(row[:2], "tracked")
        counts[category] += 1
    return counts


def local_changes(repo, selected):
    env = git_env()
    return [dict(root=root, **status_counts(root, env))
            for root, _ in checked_roots(repo, selected, env)]


def indexed_modules(parent, env):
    proc = subprocess.run(["git", "-C", parent, "ls-files", "--stage", "-z"],
                          env=env, capture_output=True, check=True)
    if proc.stderr:
        raise ValueError(os.fsdecode(proc.stderr))
    for entry in proc.stdout.split(b"\0"):
        if not entry.startswith(b"160000 "):
            continue
        header, raw = entry.split(b"\t", 1)
        _, expected, stage = header.split()
        if stage != b"0":
            raise ValueError("Unmerged submodule in index")
        name = raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw)
        parts = name.split("/")
        if any(part in ("", ".", "..") or os.path.splitdrive(part)[0]
               or os.sep in part for part in parts):
            raise ValueError("Unexpected gitlink path")
        yield parts, expected


def checkout_present(parent, parts):
    path = parent
    try:
        for part in parts:
            path = os.path.join(path, part)
            info = os.lstat(path)
            if indirect(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"Expected a plain submodule directory: {path}")
        dot = os.lstat(os.path.join(path, ".git"))
    except FileNotFoundError:
        return False
    if indirect(dot) or not (stat.S_ISDIR(dot.st_mode) or stat.S_ISREG(dot.st_mode)):
        raise ValueError(f"Unsupported submodule metadata: {path}")
    return True


def submodules(repo, selected):
    env = git_env()
    rows = []
    for root, _ in checked_roots(repo, selected, env):
        pending = [root]
        modules = []
        visited = set()
        while pending:
            parent = pending.pop()
            for parts, expected in indexed_modules(parent, env):
                child = os.path.join(parent, *parts)
                row = dict(path=os.path.relpath(child, root), state="no-checkout")
                modules.append(row)
                if not checkout_present(parent, parts):
                    continue
                if not os.path.samefile(child, metadata(child, env, "--show-toplevel")):
                    raise ValueError(f"Wrong submodule worktree: {child}")
                info = os.stat(child)
                identity = info.st_dev, info.st_ino
                if not info.st_ino or identity in visited:
                    raise ValueError(f"Ambiguous submodule directory: {child}")
                visited.add(identity)
                head = subprocess.check_output(
                    ["git", "-C", child, "rev-parse", "--verify", "HEAD"],
                    env=env, stderr=subprocess.PIPE).strip()
                row.update(status_counts(child, env, "dirty"))
                row["state"] = "match" if head == expected else "different-head"
                pending.append(child)
        rows.append(dict(root=root, modules=sorted(modules, key=lambda m: m["path"])))
    return rows


def detached_commits(repo, selected):
    records = registrations(repo)
    roots = set(map(key, records))
    chosen = set(map(key, selected)) if selected else roots
    if not chosen <= roots:
        raise ValueError("--select must match a registered worktree root")
    env = git_env()

    def git(*args, data=b""):
        return subprocess.check_output(["git", "-C", repo, *args], input=data,
                                       stderr=subprocess.PIPE, env=env).strip()

    if git("rev-parse", "--is-shallow-repository") != b"false":
        raise ValueError("Commit checks require full history")
    tips, keep = {}, set()
    for root, (head, detached) in records.items():
        if not head or len(head) not in (40, 64) or head.strip(b"0123456789abcdef"):
            raise ValueError("Invalid worktree HEAD")
        if not head.strip(b"0"):
            if detached:
                raise ValueError("Missing detached HEAD")
            continue
        if key(root) in chosen and detached:
            tips[root] = head.decode("ascii")
        else:
            keep.add(b"^" + head)
    commits = []
    if tips:
        revisions = {oid.encode("ascii") for oid in tips.values()} | keep
        result = git("rev-list", "--not", "--branches", "--remotes", "--tags", "--stdin",
                     data=b"\n".join(sorted(revisions)) + b"\n")
        commits = result.decode("ascii").splitlines()
    return dict(detached_heads=tips, exposed_commits=commits)


def indirect(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def files(root, boundaries, skipped, errors, visited, links=None, directories=None,
          regular=None):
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
            if directories is not None:
                directories[key(folder)] = folder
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
                        if links is not None:
                            kind = "reparse-point"
                            if stat.S_ISLNK(info.st_mode):
                                kind = "symlink"
                            elif getattr(info, "st_reparse_tag", None) == 0xA0000003:
                                kind = "mount-point"
                            links.append(dict(path=os.path.relpath(item.path, root), kind=kind))
                    elif stat.S_ISDIR(info.st_mode):
                        if key(item.path) not in boundaries:
                            pending.append(item.path)
                    elif stat.S_ISREG(info.st_mode):
                        if regular is not None:
                            regular(item.path, info.st_size)
                        yield info
                    else:
                        skipped["special"] += 1
        except OSError as exc:
            errors.append(str(exc))


def snapshot_gaps(repo, selected, revision):
    """Compare regular file paths against a tree, independently of the index."""
    env = git_env()
    boundaries = set(map(key, worktrees(repo)))
    rows, visited = [], set()
    for root, _ in checked_roots(repo, selected, env):
        def query(*args):
            return subprocess.check_output(["git", "-C", root, *args], env=env,
                                           stderr=subprocess.PIPE)

        tree = query("rev-parse", "--verify", "--end-of-options",
                     revision + "^{tree}").strip().decode("ascii")
        entries = query("ls-tree", "-rz", "--full-tree", tree)
        covered = set()
        for entry in entries.split(b"\0"):
            if entry.startswith(b"100"):
                name = entry.split(b"\t", 1)[1]
                covered.add(name.decode("utf8") if os.name == "nt" else os.fsdecode(name))

        missing, errors, skipped = [], [], Counter()

        def compare(path, size):
            name = os.path.relpath(path, root).replace(os.sep, "/")
            if name not in covered:
                missing.append(dict(path=name, bytes=size))

        for _ in files(root, boundaries, skipped, errors, visited, regular=compare):
            pass
        if errors:
            raise ValueError(errors[0])
        missing.sort(key=lambda item: (-item["bytes"], item["path"]))
        rows.append(dict(root=root, tree=tree, missing=missing, skipped=skipped,
                         missing_bytes=sum(item["bytes"] for item in missing)))
    return rows


def components(edges):
    """Iterative Kosaraju traversal so depth is independent of Python's stack."""
    reverse = {v: [] for v in edges}
    for src, targets in edges.items():
        for dst in targets:
            reverse[dst].append(src)
    seen, order = set(), []
    for start in edges:
        if start in seen:
            continue
        stack = [(start, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in edges[node])
    labels = {}
    for start in reversed(order):
        if start in labels:
            continue
        pending = [start]
        while pending:
            node = pending.pop()
            if node not in labels:
                labels[node] = start
                pending.extend(reverse[node])
    return labels


def directory_graph(root, directories, links):
    edges = {v: [] for v in directories}
    for child in directories:
        if child != key(root):
            edges[os.path.dirname(child)].append(child)
    mapped = []
    for link in links:
        if link["kind"] == "reparse-point":
            continue
        path = os.path.join(root, link["path"])
        parent = os.path.dirname(path)
        target = os.readlink(path)
        if os.name == "nt":
            if target.lower().startswith("\\\\?\\unc\\"):
                target = "\\\\" + target[8:]
            elif target.startswith("\\\\?\\"):
                target = target[4:]
            if os.path.splitdrive(target)[0] and not os.path.isabs(target):
                continue
        src, dst = key(parent), key(os.path.join(parent, target))
        if dst in directories:
            edges[src].append(dst)
            mapped.append((link, src, dst))
    return edges, mapped


def fanout(root, directories, links, depth):
    if not 0 <= depth <= 64:
        raise ValueError("Use a depth from 0 to 64")
    edges, mapped = directory_graph(root, directories, links)
    frontier = Counter({key(root): 1})
    totals = Counter()
    levels = []
    for level in range(depth + 1):
        totals.update(frontier)
        levels.append(sum(frontier.values()))
        if level == depth or not frontier:
            break
        following = Counter()
        for src, count in frontier.items():
            for dst in edges[src]:
                following[dst] += count
        frontier = following
    repeated = [dict(path=os.path.relpath(directories[node], root), visits=count)
                for node, count in totals.items() if count > 1]
    repeated.sort(key=lambda row: (-row["visits"], row["path"]))
    return dict(root=root, depth=depth, links_seen=len(links), unmapped=len(links) - len(mapped),
                visits_by_depth=levels, visits=sum(levels), unique=len(totals),
                extra_visits=sum(levels) - len(totals), repeated_directories=len(repeated),
                most_visited=repeated[:10])


def directory_cycles(root, directories, links):
    edges, mapped = directory_graph(root, directories, links)
    labels = components(edges)
    cycles = [dict(link, target=os.path.relpath(directories[dst], root))
              for link, src, dst in mapped if labels[src] == labels[dst]]
    return dict(root=root, links=cycles, links_seen=len(links),
                unmapped=len(links) - len(mapped))


def link_paths(repo, selected, cycles=False, depth=None):
    boundaries = set(map(key, worktrees(repo)))
    visited = set()
    rows = []
    for root, _ in checked_roots(repo, selected, git_env()):
        links, errors = [], []
        directories = {} if cycles or depth is not None else None
        for _ in files(root, boundaries, Counter(), errors, visited, links, directories):
            pass
        if errors:
            raise ValueError(errors[0])
        links.sort(key=lambda link: link["path"])
        if depth is not None:
            rows.append(fanout(root, directories, links, depth))
            continue
        rows.append(directory_cycles(root, directories, links) if cycles
                    else dict(root=root, links=links))
    return rows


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


def copy_path(root, name):
    parts = name.split("/")
    if ("\\" in name or ":" in name or any(
            p in ("", ".", "..") or p.lower() == ".git" or p.endswith((" ", "."))
            for p in parts)):
        raise ValueError("Expected a relative file path outside Git metadata")
    path = root
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return "missing", None
        if indirect(info):
            return "link", None
        if i < len(parts) - 1:
            if not stat.S_ISDIR(info.st_mode):
                return "not-regular", None
            if os.path.lexists(os.path.join(path, ".git")):
                return "nested", None
    if not stat.S_ISREG(info.st_mode):
        return "not-regular", None
    return "regular", info


def same_bytes(left, right):
    with open(left, "rb") as a, open(right, "rb") as b:
        while True:
            block = a.read(131072)
            if block != b.read(131072):
                return False
            if not block:
                return True


def verify_copies(repo, selected, names):
    if not selected:
        raise ValueError("--verify-copy needs at least one --select destination")
    env = git_env()
    source = metadata(repo, env, "--show-toplevel")
    if key(source) in map(key, selected):
        raise ValueError("Select a different destination worktree")
    roots = [root for root, _ in checked_roots(repo, [source, *selected], env)]
    if any(indirect(os.lstat(root)) for root in roots):
        raise ValueError("Expected ordinary worktree directories")
    originals = {}
    for name in dict.fromkeys(names):
        state, info = copy_path(source, name)
        if state != "regular":
            raise ValueError(f"Invalid source file ({state}): {name}")
        originals[name] = info
    rows = []
    for root in roots:
        if key(root) == key(source):
            continue
        copies = []
        for name, original in originals.items():
            state, info = copy_path(root, name)
            if state == "regular":
                if os.path.samestat(original, info):
                    state = "shared"
                elif original.st_size != info.st_size or not same_bytes(
                        os.path.join(source, name), os.path.join(root, name)):
                    state = "different"
                elif info.st_nlink > 1:
                    state = "shared"
                else:
                    state = "match"
            copies.append(dict(path=name, state=state))
        rows.append(dict(root=root, copies=copies))
    return rows


def ignored_sizes(repo, selected):
    env = git_env()
    rows = []
    for root, _ in checked_roots(repo, selected, env):
        cmd = ["git", "-C", root]
        listing = subprocess.check_output(
            cmd + ["ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
            env=env, stderr=subprocess.PIPE)
        sizes = {}
        skipped = Counter()
        parents = {"": True}
        for raw in listing.split(b"\0"):
            if not raw:
                continue
            name = raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw)
            parts = name.removesuffix("/").split("/")
            if any(p in ("", ".", "..") or p.lower() == ".git" or
                   (os.name == "nt" and (":" in p or "\\" in p)) for p in parts):
                raise ValueError("Unexpected ignored path")
            parent = ""
            for part in parts[:-1]:
                parent = os.path.join(parent, part)
                if parent not in parents:
                    path = os.path.join(root, parent)
                    info = os.lstat(path)
                    parents[parent] = (not indirect(info) and stat.S_ISDIR(info.st_mode)
                                       and not os.path.lexists(os.path.join(path, ".git")))
                if not parents[parent]:
                    break
            if not parents[parent]:
                skipped["indirect_or_nested"] += 1
                continue
            info = os.lstat(os.path.join(root, *parts))
            if indirect(info) or not stat.S_ISREG(info.st_mode):
                skipped["non_regular"] += 1
                continue
            sizes[raw] = info.st_size
        groups = {}
        if sizes:
            data = subprocess.check_output(
                cmd + ["check-ignore", "--stdin", "-v", "-z"],
                input=b"\0".join(sizes) + b"\0", env=env, stderr=subprocess.PIPE)
            fields = data.split(b"\0")
            if fields.pop() or len(fields) != 4 * len(sizes):
                raise ValueError("Incomplete ignore metadata")
            for i, expected in enumerate(sizes):
                source, number, pattern, raw = fields[4*i:4*i+4]
                if raw != expected or not number.isdigit() or pattern.startswith(b"!"):
                    raise ValueError("Inconsistent ignore metadata")
                label = source.decode("utf8") if os.name == "nt" else os.fsdecode(source)
                group = groups.setdefault((label, number), dict(source=label, line=int(number),
                                                                files=0, bytes=0))
                group["files"] += 1
                group["bytes"] += sizes[raw]
        rules = sorted(groups.values(), key=lambda r: (-r["bytes"], r["source"], r["line"]))
        rows.append(dict(root=root, rules=rules, files=len(sizes), bytes=sum(sizes.values()),
                         skipped=skipped))
    return rows



def inventory(folder, repos):
    if not folder:
        raise ValueError("Expected a scan directory")
    root = os.path.abspath(folder)
    info = os.lstat(root)
    if indirect(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Expected a direct directory")
    rows = {}
    skipped = 0
    pending = [root]
    while pending:
        current = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if os.path.normcase(entry.name) == ".git":
                    marker = "special"
                    if indirect(info):
                        marker = "link"
                    elif stat.S_ISDIR(info.st_mode):
                        marker = "directory"
                    elif stat.S_ISREG(info.st_mode):
                        marker = "file"
                    if key(current) in rows:
                        raise ValueError("Ambiguous marker paths")
                    rows[key(current)] = dict(root=current, marker=marker, registries=[], states=[])
                elif indirect(info):
                    skipped += 1
                elif stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
    for repo in repos:
        for path, (_, state) in registration_details(repo).items():
            try:
                common = os.path.commonpath([key(root), key(path)])
            except ValueError:  # Different drives.
                continue
            if common == key(root):
                row = rows.setdefault(key(path), dict(root=path, marker=None, registries=[], states=[]))
                row["registries"].append(repo)
                row["states"].append(state)
    return dict(roots=[rows[k] for k in sorted(rows)], skipped_links=skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-C", help="repository directory")
    parser.add_argument("--select", action="append", metavar="ROOT",
                        help="worktree root, repeat for a group (default all)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inventory-under", metavar="DIR",
                       help="find .git markers and compare supplied registrations")
    parser.add_argument("--registry", action="append", default=[], metavar="REPO",
                        help="trusted repository for inventory comparison, repeatable")
    modes.add_argument("--ignored-size", action="store_true",
                       help="group ignored regular files by ignore source and line")
    modes.add_argument("--verify-copy", action="append", metavar="PATH",
                       help="compare a file from -C with copies under --select roots (repeatable)")
    modes.add_argument("--submodules", action="store_true",
                       help="inspect indexed submodule checkouts and local changes recursively")
    modes.add_argument("--missing-from", metavar="TREE",
                       help="list local regular file paths absent as regular files in a Git tree")
    modes.add_argument("--link-fanout", type=int, metavar="DEPTH", choices=range(65),
                       help="model repeated directory visits via mapped links to depth 0-64")
    modes.add_argument("--link-cycles", action="store_true",
                       help="find potential directory cycles within each worktree")
    modes.add_argument("--link-paths", action="store_true",
                       help="locate symlinks and reparse points including ignored entries")
    modes.add_argument("--operations", action="store_true",
                       help="list Git operation markers in each selected worktree")
    modes.add_argument("--list", action="store_true", help="list roots without scanning")
    modes.add_argument("--detached-commits", action="store_true",
                       help="find commits unique to selected detached heads, no file scan")
    modes.add_argument("--flagged-changes", action="store_true",
                       help="compare assume-unchanged and skip-worktree entries using a temporary index")
    modes.add_argument("--local-changes", action="store_true",
                       help="count tracked changes, untracked paths and ignored entries per root")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.registry and args.inventory_under is None:
        parser.error("--registry requires --inventory-under")
    try:
        if args.inventory_under is not None:
            if args.select:
                parser.error("--inventory-under scans the entire directory")
            repos = ([] if args.C is None else [args.C]) + args.registry
            report = inventory(args.inventory_under, repos)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                for row in report["roots"]:
                    print(ascii(row["root"]), row["marker"] or "unseen")
                    for repo, state in zip(row["registries"], row["states"]):
                        flags = [name for name, active in state.items() if active]
                        print("  registry", ascii(repo), *flags)
                print("Skipped links", report["skipped_links"])
            return int(bool(report["roots"] or report["skipped_links"]))
        if args.C is None:
            args.C = "."
        if args.ignored_size:
            rows = ignored_sizes(args.C, args.select)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "files:", row["files"], "bytes:", row["bytes"],
                          "skipped:", dict(row["skipped"]))
                    for rule in row["rules"]:
                        print(" ", rule["bytes"], "bytes in", rule["files"], "files from",
                              ascii(rule["source"]), "line", rule["line"])
            return int(any(row["files"] for row in rows))
        if args.verify_copy:
            rows = verify_copies(args.C, args.select, args.verify_copy)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]))
                    for item in row["copies"]:
                        print(" ", item["state"], ascii(item["path"]))
            return int(any(item["state"] != "match" for row in rows for item in row["copies"]))
        if args.missing_from is not None:
            if not args.missing_from:
                parser.error("expected a tree or commit")
            rows = snapshot_gaps(args.C, args.select, args.missing_from)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "tree:", row["tree"])
                    print("Missing paths:", len(row["missing"]), "bytes:", row["missing_bytes"],
                          "skipped:", dict(row["skipped"]))
                    for item in row["missing"]:
                        print(" ", item["bytes"], ascii(item["path"]))
            return int(any(row["missing"] for row in rows))
        if args.submodules:
            rows = submodules(args.C, args.select)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "submodules:", len(row["modules"]))
                    for m in row["modules"]:
                        print(" ", ascii(m["path"]), m["state"],
                              *(f"{k}={m[k]}" for k in ("tracked", "untracked", "ignored") if k in m))
            return int(any(m["state"] != "match" or m["tracked"] or m["untracked"] or m["ignored"]
                           for row in rows for m in row["modules"]))
        if args.link_fanout is not None:
            rows = link_paths(args.C, args.select, depth=args.link_fanout)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "visits:", row["visits"], "unique:", row["unique"],
                          "extra:", row["extra_visits"], "unmapped:", row["unmapped"])
                    for item in row["most_visited"]:
                        print(" ", item["visits"], "visits to", ascii(item["path"]))
            return int(any(row["extra_visits"] for row in rows))
        if args.link_paths or args.link_cycles:
            rows = link_paths(args.C, args.select, args.link_cycles)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "links:", len(row["links"]))
                    if args.link_cycles:
                        print("  total links:", row["links_seen"], "unmapped:", row["unmapped"])
                    for link in row["links"]:
                        suffix = " -> " + ascii(link["target"]) if args.link_cycles else ""
                        print(" ", link["kind"], ascii(link["path"]) + suffix)
            return int(any(row["links"] for row in rows))
        if args.flagged_changes:
            rows = flagged_changes(args.C, args.select)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "flagged:", row["flagged"],
                          "changed:", row["changed"], "skipped deletions:", row["skipped_deletions"])
            return int(any(row["changed"] for row in rows))
        if args.operations:
            rows = operations(args.C, args.select)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), ", ".join(row["markers"]) or "no markers")
            return int(any(row["markers"] for row in rows))
        if args.local_changes:
            rows = local_changes(args.C, args.select)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for row in rows:
                    print(ascii(row["root"]), "tracked:", row["tracked"],
                          "untracked:", row["untracked"], "ignored:", row["ignored"])
            return int(any(r["tracked"] or r["untracked"] or r["ignored"] for r in rows))
        if args.detached_commits:
            report = detached_commits(args.C, args.select)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                for root, oid in report["detached_heads"].items():
                    print("Detached:", ascii(root), oid)
                for oid in report["exposed_commits"]:
                    print("Exposed:", oid)
                print("Exposed commits:", len(report["exposed_commits"]))
            return int(bool(report["exposed_commits"]))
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
