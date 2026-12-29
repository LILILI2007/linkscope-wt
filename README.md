# Linkscope WT

Which files in a group of Git worktrees also have hard links elsewhere?
A package store can keep a link even when every worktree is selected.
Linkscope counts each file identity once and shows where its links remain.
It reads directory metadata and Git's worktree list, with no cleanup commands.

Run from the intended repository or specify it with `-C`. Linkscope clears
repository-local Git environment variables reported by
`git rev-parse --local-env-vars` for its Git queries. This avoids scanning
the caller's worktree repeatedly when invoked from a hook. It checks each
worktree's normal index. Temporary hook indexes, environment-supplied
Git configuration overrides listed by that command and repositories
requiring custom object directory variables are outside this mode of use.

## Inventory a shared directory before cleanup

Temporary folders can contain linked checkouts from many repositories.
See [Codex #70969](https://github.com/openai/codex/issues/70969).
Start with a metadata scan. No Git executable is needed for the first command.

```sh
python linkscope.py --inventory-under /scratch/runs
python linkscope.py --inventory-under /scratch/runs --registry /src/app --registry /src/lib --json
```

For each root, read the marker and registries together.

* A directory often marks a primary checkout. A file could belong to a
  worktree, submodule or separate Git directory. Links and special markers
  need manual review. Marker contents and targets are never read by the scanner.
* Registries list the supplied repositories whose Git worktree lists
  contain that path. An empty array means no supplied list matched.
  A null marker (unseen in text output) means Git listed the path but
  the scan saw no marker there. Check skipped links and missing directories.
* The states array follows registries in the same order. Each entry
  carries Git's detached, locked and prunable flags. A missing directory
  on an offline drive can still be locked. Prunable refers to registration
  metadata and says nothing about the value of files or commits.
  Lock and prune reasons are omitted. See
  [Codex #54891](https://github.com/openai/codex/issues/54891) and
  [Git worktree details](https://git-scm.com/docs/git-worktree).
* Compare by absolute path with platform case normalization. A match
  does not validate ownership, contents or the Git backpointer.
  Check the trusted repository's worktree list and inspect local changes
  separately before deciding what to keep.

Only supply trusted repositories. Explicit -C adds another registry.
Git runs only for supplied repositories. Omit --select in this mode.
The metadata walk includes nested and ignored directories, skips .git
contents and counts other links or reparse points as skipped_links.
Use stable directories with trusted parent paths. Mounts can be crossed.
Bare repositories, changes without a marker and paths through aliases
can be missed. Keep reported paths private.

Exit 1 requests review of any row or skipped link. Exit 0 means neither
was found. Exit 2 indicates an inspection or usage error. No result
authorizes deletion.

## Locate links before archiving a worktree

Extract the release ZIP and run from that directory with Python 3.9+
and Git supporting `git worktree list --porcelain -z` on PATH.

```sh
python linkscope.py -C /work/main --link-paths --select /work/topic
python linkscope.py -C /work/main --link-paths --json
```

A cache or dependency folder can point outside the checkout. Before
using an archive or cleanup tool, review the paths and check how that
tool treats links. See [Codex #34702](https://github.com/openai/codex/issues/34702).

The report includes ignored entries. Each JSON row gives a root and a
links list with relative path and kind. On Windows, mount-point includes
directory junctions and volume mount points. Other kinds are symlink
and reparse-point. Hard links count as regular files here. The scanner
stops at detected links and does not print their targets. Review root
and file names before sharing output.

Exit 1 means links were found, 0 means none detected and 2 means an
inspection or argument error. Use stable, trusted checkouts and Git
metadata. The scan skips .git and handles nested registered roots
separately. Ordinary mounts may be crossed. Filesystem changes during
the scan and platform-specific reparse behavior can hide links.
This cannot certify that deletion is safe.

## Find potential directory traversal cycles

A recursive tool following links can keep revisiting the same packages.
For a Windows example involving ignored dependencies, see
[Codex #62662](https://github.com/openai/codex/issues/62662).

```sh
python linkscope.py -C /work/main --link-cycles
python linkscope.py -C /work/main --link-cycles --select /work/topic --json
```

For example, if a/node_modules/b points at b and b/node_modules/a
points at a, both links appear. An alias leading into this cycle with
no route back to its parent stays out of the results.

Each worktree is checked independently. The scanner reads symlink and
junction destinations with readlink and compares them lexically with
the plain directories it scanned, without walking through those links.
It builds a graph of directory children and mapped links. A link counts
when its destination can reach its parent, including a direct self-link.

JSON reports links_seen, unmapped and a links list containing only
cycle participants with worktree-relative path and target plus kind.
Unmapped entries can include file links, broken links, external targets,
chains through other links and unknown reparse points. Use --link-paths
for the full inventory. Path aliases, case rules, and normalizing ..
across a missing or linked component can produce misses or false alarms.
Memory grows with the number of directories and links.

Exit 1 means potential cycles, 0 means none in the mapped graph even
if some entries were unmapped, and 2 means inspection or argument errors.
Check the unmapped count before drawing conclusions.

## Estimate repeated directory visits

Multiple links to the same directory can multiply a recursive scan even
without a cycle. Use this before enabling an application that walks
directory links. See [Codex #62453](https://github.com/openai/codex/issues/62453)
for a discovery problem involving aliases.

```sh
python linkscope.py -C /work/main --link-fanout 8
python linkscope.py -C /work/main --select /work/topic --link-fanout 4 --json
```

Supply a maximum depth from 0 to 64, with the worktree root at zero.
The scanner inventories the whole worktree once using the same mapping
and exclusions as `--link-cycles`. Depth limits the **model**, not the
inventory. At each depth it adds counts for every ordinary directory
edge and every mapped directory alias. It never recursively walks the
aliases. The model assumes no visited set, no ignore filtering and no
OS link limits. Actual applications can use different policies.

For example, with src/deep and another root entry pointing to src,
depth 2 gives levels [1, 2, 2], five visits to three directories and
two extra visits. A shortcut to a deeper directory can also give a
first visit without repetition within your chosen depth.

JSON includes depth, visits_by_depth (stops at the first empty level),
visits, unique, extra_visits, repeated_directories, up to ten most_visited
repeated paths with counts, links_seen and unmapped. Counts can exceed
the exact integer range of JavaScript numbers. Use an arbitrary precision
JSON reader for large counts. Exit 1 means at least one repeated visit,
0 means none in scope and 2 indicates an error. Review unmapped links
separately. Counts describe potential traversal, not actual application
timing or a recommendation to remove links.


## Verify copies after worktree creation

Ignored files can be missing even when both checkouts have clean Git
status. See [Codex #60015](https://github.com/openai/codex/issues/60015).
Check the actual destinations after any worktree setup command.

```sh
python linkscope.py -C /work/main --select /work/topic --verify-copy AGENTS.override.md --verify-copy config/local.txt --json
```

The checkout containing `-C` supplies the originals. Provide at least
one other registered worktree root with `--select`. Repeat it to check
several destinations. Give literal source-root-relative paths using
forward slashes. Include only files that should be independent copies.
Paths use host filesystem lookup rules. No pattern expansion or
`.worktreeinclude` parsing is involved.

JSON lists each destination `root` and its `copies` with `path` and
`state`. Keep the output private if filenames are sensitive. No file
contents or hashes are printed. Only named files are compared, in
chunks, without copying or executing them.

* `match` means identical bytes and no indication of a hard-linked
  destination. File permissions and timestamps are outside the check.
* `shared` means the same file as the source or an identical destination
  with multiple hard links. Edits may affect another path.
* `different` means the sizes or contents differ, including line endings.
* `missing`, `not-regular`, `link` and `nested` flag missing files,
  unexpected types, symbolic links or reparse points, and directories
  containing another .git entry along the destination path.

Exit 0 means all copies match. Exit 1 means at least one failed.
Exit 2 includes invalid or missing originals and invalid selections.
Use stable, trusted checkouts with reliable file identities and link
counts. This check cannot identify which tool created a file.

## Locate paths missing from a snapshot

A clean Git status can hide local files omitted from a recovery tree.
See [Codex #65385](https://github.com/openai/codex/issues/65385).
Use Git 2.31+ and specify the actual commit or tree ID if known.

```sh
python linkscope.py -C /work/main --missing-from HEAD
python linkscope.py -C /work/main --missing-from HEAD~1 --select /work/topic --json
```

Each selected checkout resolves the revision independently. HEAD compares
against that checkout's last commit. The tool has no access to private
application snapshots unless you supply a corresponding local Git tree.
For a quick ignored-only listing in one checkout, Git also offers
`git ls-files --others --ignored --exclude-standard`.

The scanner compares local regular files, including ignored files and
staged additions, against regular file names in the tree. It leaves the
index alone. Names match exactly, including case, with / separators.
JSON includes root, resolved tree, missing (path and logical bytes),
missing_bytes and skipped counts. Largest files come first. For example,
a 41-byte ignored marker can show as `41 '.local-state/task-base'`.
Keep output private if file names are sensitive.

Exit 1 means missing paths, 0 means none found in scope and 2 indicates
an error such as an unavailable revision. Links, reparse points and
special files are skipped. Registered nested worktrees are separate.
Other nested checkouts including initialized submodules may contribute
many paths since the parent records only a Git link. The scan skips
.git entries. It counts hard-linked paths separately and keeps tree
paths and results in memory. Use stable trusted trees.

**A match says nothing about file contents.** Changes at an existing
path, deleted files and empty directories are outside this check.
Inspect local changes and preserve important files independently before
removing a checkout.

## Check for interrupted operations

A worktree can have an empty porcelain status during a bisect or a
rebase paused after a failed command. Before cleanup, run both checks
separately and review any findings.

```sh
python linkscope.py -C /work/main --operations --json
python linkscope.py -C /work/main --operations --select /work/topic
```

Each JSON row contains a root and a markers array. For example,
`{"root": "/work/topic", "markers": ["BISECT_START"]}` identifies a
possible bisect session. Inspect it with `git -C /work/topic status`.
Exit 1 means at least one marker was found. Stale markers are possible.
Exit 0 means none of these names appeared in the selected private Git
directories: BISECT_START, CHERRY_PICK_HEAD, MERGE_HEAD, REBASE_HEAD,
REVERT_HEAD, rebase-apply (including git am), rebase-merge and sequencer.
This only examines directory entries. Other operations, concurrent
changes and state stored elsewhere can escape detection.

Both this mode and `--local-changes` require accessible, stable checkouts.
They verify the common Git directory and linked worktree back-pointers
and exit 2 on inspection errors. Use a standard .git directory for the
main checkout. Missing worktrees and separate main Git directories
require manual inspection. Always use trusted repositories.

## Which ignore rules account for the most data?

A clean Git status can hide large build directories and small local state.
Before archiving a checkout, compare the rules that account for these
files across worktrees:

```sh
python linkscope.py -C /work/main --ignored-size
python linkscope.py -C /work/main --ignored-size --select /work/topic --json
```

For example, `1124250 bytes in 1500 files from '.gitignore' line 1`
points to a rule to investigate. The output does not include individual
ignored filenames, patterns or file contents. Keep it local if checkout
roots or rule source paths are sensitive. To inspect a specific path,
run `git check-ignore -v -- path/to/file` in the relevant checkout.

Each JSON row has root, files, bytes, skipped and rules. Rules list
source, line, files and bytes in descending byte order. Exit 1 means at
least one ignored regular file (including empty files), 0 means none in
scope, and 2 indicates an error. This does not determine whether files
are backed up or safe to remove.

Git enumerates untracked ignored paths with `ls-files --others --ignored
--exclude-standard`. Linkscope reads filesystem metadata, then asks
`git check-ignore -v -z --stdin` for the matching rules. Forced tracked
files and paths outside Git's listing do not count. The size pass skips
links, reparse points, special files and entries under nested .git roots.
Skipped counts cover listed entries only. Hard-linked paths count
separately. These are logical sizes, not recoverable disk space. Use
stable trusted worktrees. The scan holds names and rule data in memory
and can take time for large dependency trees.


## Check for local work

```sh
python linkscope.py -C /work/main --local-changes --json
python linkscope.py -C /work/main --local-changes --select /work/topic
```

This mode requests all untracked paths even when status.showUntrackedFiles
is set to no. It counts Git status entries for tracked changes (including
staged changes), untracked paths and ignored matches in each selected
worktree. It disables rename detection, so a rename can count twice.
An ignored directory can count as one entry. Results include root paths
but omit individual filenames. Git errors may include paths.

Exit 1 means at least one entry, including ignored build caches. Exit 2
indicates an error, including Git status warnings on stderr. To review individual names locally, run
`git status --porcelain=v1 --untracked-files=all --ignored=matching --no-renames --ignore-submodules=none`
in the relevant worktree. Check nested repositories separately.
Exit 0 only covers visible Git status entries. Index flags such as
assume-unchanged can hide edits. This mode requests no optional Git locks
and does not change persistent Git configuration. Git status can invoke
configured filters. Use only trusted repositories.

## Check submodules in each worktree

An ignored file inside a submodule can be absent from the parent
status even with `--ignored --ignore-submodules=none`. A matching
commit in `git submodule status` also tells you little about local files.
Run this alongside `--local-changes` before archiving a checkout.

```sh
python linkscope.py -C /work/main --submodules --json
python linkscope.py -C /work/main --submodules --select /work/topic
```

Each root has a modules list. The path is relative to that root.
The scanner follows gitlinks in the index recursively, without running
submodule init or update. A missing directory or absent .git entry
gives **no-checkout**. This can be intentional, for example in a sparse
checkout. Inspect the directory separately for any remaining files.
Only initialized checkouts can reveal deeper modules.

**match** and **different-head** compare the child HEAD with the commit
in its immediate parent's index. Independently, tracked, untracked and
ignored count status entries inside the child. For example,
`deps/child match tracked=0 untracked=0 ignored=1` calls for inspecting
`git -C deps/child status --short --ignored --untracked-files=all`.
Nested modules are checked separately using `--ignore-submodules=dirty`
for each status query. Changed gitlinks can also affect parent counts.

Exit 1 indicates a missing checkout, a different commit or nonzero
counts. Exit 2 indicates an inspection error such as a conflicted
gitlink or a detected symlink in a module path. Exit 0 includes the
case of no indexed gitlinks. Ordinary nested repositories, hidden
index edits, removed gitlinks and unpushed history need separate review.
Use stable trusted checkouts, including their Git metadata and filters.

## Check edits hidden by index flags

Use this alongside `--local-changes` if you have ever asked Git to
assume a tracked file is unchanged or to skip a worktree path.

```sh
python linkscope.py -C /work/main --flagged-changes --json
python linkscope.py -C /work/main --flagged-changes --select /work/topic
```

For each selected checkout, `flagged` counts paths reported by
`git ls-files -v --stage` as assume-unchanged, skip-worktree or both.
The tool loads their staged versions into a temporary index with the
flags cleared and asks Git to compare the working files. It leaves the
real flags in place. Exit 1 means at least one difference in `changed`,
including deleted assume-unchanged files. A deletion with skip-worktree
set counts separately in `skipped_deletions` and does not cause exit 1.
Sparse checkouts routinely omit these files. Review both counts.
Exit 0 covers only the reported flagged entries. To locate candidates,
run `git ls-files -v` locally and look for h, S or s. File names are
omitted from normal Linkscope output.

Use trusted, idle repositories. Git can invoke clean filters. Comparisons
use Git's normalization and mode rules, with safecrlf checks disabled
for these commands. Only flagged paths populate the temporary index,
so keep relevant .gitattributes files present on disk. Git can clear
skip bits on materialized sparse paths before reporting flags. The
scan can expand a sparse index in memory and take time on large trees.
Flagged submodules, unexpected Git diagnostics and inspection failures
return 2. The same checkout layout requirements as `--operations` apply.

## Before retiring detached worktrees

Use this separate read-only mode to check a group for commits that
would lose their last visible worktree reference. It does not scan files.

```sh
python linkscope.py -C /work/main --detached-commits --select /work/a --select /work/b
python linkscope.py -C /work/main --detached-commits --json
```

Use the paths from --list. Omit --select to consider all detached heads.
For example, two detached worktrees at the same unnamed commit protect
each other if considered separately. Selecting both reports it once.

JSON lists selected detached_heads by root and exposed_commits as full
object IDs. The latter are reachable from the selected detached heads,
excluding history reachable from remaining worktree heads, local branches,
tags and locally known remote-tracking branches. Exit 1 means exposed
commits, 0 means none and 2 indicates an error. Requires full history.

Inspect the commits with `git show <id>`. To keep a tip, create a new
branch with `git branch keep-topic <id>` and check again. This mode does
not query a server. Remote-tracking refs can be stale. Reflogs, stashes
and custom refs are outside this model. A finding does not imply immediate
object deletion. A clean result says nothing about uncommitted files.
Check each worktree's status separately. Avoid concurrent ref changes.

## Quick start

Extract the source ZIP from Releases. Copy linkscope.py anywhere with Python
3.9+ and Git supporting `worktree list --porcelain -z` on PATH. No pip install.
Try this in the extracted directory with a disposable local repository:

```sh
git init demo
python linkscope.py -C demo --list
python linkscope.py -C demo --select demo --json
```

An empty repository shows zero bytes in every category. For a real project,
use the roots printed by --list. Relative selections resolve from your shell's
current directory, independently of -C. Repeat --select to analyze a group:

```sh
python linkscope.py -C /work/main --select /work/feature --select /work/fix
```

Omit --select to group all registered non-bare trees. Each run scans **all**
those trees so links into unselected siblings can be identified. Use trusted
repositories and inspect --list first. JSON includes local paths.

## Reading a report

All figures are logical file lengths in bytes. In the integration fixture,
two worktrees contain 29 bytes by path but only 17 distinct bytes. Selecting
the first tree alone produces 19 path bytes and these disjoint categories:

| bytes_by_link_scope | Bytes | Meaning |
| --- | ---: | --- |
| selected_only | 2 | All links observed in the selection |
| also_in_other_trees | 3 | Some links in unselected siblings, all accounted for |
| unobserved_links | 5 | Links missing from the scan, none in observed siblings |
| both | 7 | Links in siblings and additional unobserved links |
| uncertain | 0 | Unusable identity or inconsistent link counts |

Selecting both trees moves the 3 bytes to selected_only and the 7 bytes
to unobserved_links. The 12 bytes with unseen links might belong to a
package store. The scan cannot locate those links or measure physical
space that deletion would free. Compression, sparse files and copy-on-write
can all change actual storage. Equal content on distinct inodes counts twice.

## Scope and failures

- Includes ignored files, caches and untracked files. Excludes .git metadata,
  symlinks, Windows reparse points and special files. Nested registered roots
  are scanned separately. Ordinary mount points may be crossed.
- Uses device and inode plus the filesystem link count. Use stable local
  filesystems with reliable IDs. Pause builds first. Concurrent changes may
  escape detection. Memory scales with directories and hard-linked files.
- Exit 0 means the scan completed within scope. Exit 1 means a partial
  report (inspect errors). Exit 2 indicates invalid arguments or discovery
  failure. Never infer that a worktree is safe to remove from these figures.

Run `python -m unittest -v` from the source directory. Tests create temporary
Git worktrees and require hard-link support. Link tests use PowerShell
and junctions on Windows or directory symlinks elsewhere. Verified on Windows with
Python 3.9.13 and Git 2.54.0. MIT license.
