# Linkscope WT

Which files in a group of Git worktrees also have hard links elsewhere?
A package store can keep a link even when every worktree is selected.
Linkscope counts each file identity once and shows where its links remain.
It reads directory metadata and Git's worktree list, with no cleanup commands.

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
Git worktrees and require hard-link support. Verified on Windows with
Python 3.9.13 and Git 2.54.0. MIT license.
