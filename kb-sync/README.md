# kb-sync

Keeps the Trilium copy of a git repo (notes.noellucas.io) in step with the working copy: one note per tracked file, rewritten only when the file changed. It replaces re-pasting files into Trilium after each commit.

```
kb-sync/kb_sync.py ~/ansible/ansible-homelab --root-note dQxT6YwygFay   # first run only
kb-sync/kb_sync.py ~/ansible/ansible-homelab                            # after that
kb-sync/kb_sync.py ~/ansible/ansible-homelab ipam-vm                    # one project
kb-sync/kb_sync.py ~/ansible/ansible-homelab --dry-run                  # plan only
kb-sync/kb_sync.py ~/ansible/ansible-homelab --prune                    # also delete notes of removed files
```

`dQxT6YwygFay` is the "ansible-homelab" note. The first run labels it `#kbRepo`, so later runs find it themselves. Other repos work the same way: give `--root-note` once with the note that mirrors that repo.

## Setup

1. In Trilium, go to Options > ETAPI and create a token named `kb-sync`.
2. Save the token on the P620:
   ```
   install -d -m 700 ~/.config/kb-sync
   install -m 600 /dev/stdin ~/.config/kb-sync/token   # paste the token, then Ctrl-D
   ```
   `$TRILIUM_ETAPI_TOKEN` also works and takes precedence over the file.
3. Install `python3-markdown` (`sudo dnf install python3-markdown`). It's needed for `*.md` files only.

## What it does

| | |
| --- | --- |
| Which files | Files git tracks (`git ls-files`). Ignored files such as `vault.yml`, `inventory.yml` and `site-vars.yml` are never sent. Symlinks and binary files are skipped. |
| Matching | Each file note has `#kbSource=p620:<absolute path>`, the same label the existing mirror uses, so notes are found wherever they sit under the root. Directory notes are matched by title, and missing ones are created. |
| Change detection | `#kbSha` holds the file's SHA-256. A note is written only when the hash changes, so a rerun with no changes makes no writes. On the first run, a code note that already matches its file only gets the label. Markdown notes are rewritten once. |
| Note types | `*.md` files become text notes (Markdown rendered to HTML). Everything else becomes a code note, with the mime type taken from the extension (minus any `.j2`). Existing notes keep their mime type. |
| Removed files | Listed as `? gone`. `--prune` deletes them; Trilium keeps deleted notes in "Recent changes" until they're erased. |

The output has one line per change (`+ new`, `~ upd`, `- del`) plus a summary. `-q` hides the "skip" lines.

## Running it after every commit

A post-commit hook keeps Trilium current without you thinking about it. Hooks aren't committed, so install one in each working copy you want synced. The hook calls the script by its absolute path, so the same one works in every repo:

```
install -m 755 ~/ansible/ansible-homelab/kb-sync/post-commit .git/hooks/post-commit
```

The hook (`kb-sync/post-commit`) runs the sync in the background, so a slow or unreachable Trilium never holds up a commit. Install it only after that repo's first `--root-note` run: until then the hook can't find the repo's note.

Check `.git/kb-sync.log` to see what the last run did.

## Other repos and plain directories

The same script works for any working copy: run it once with `--root-note` set to the note that holds that repo's copy, and from then on it finds the note itself. For a directory that isn't a git repo (homelab-private), add `--all-files`. Every file in it is sent, so don't use it on a directory with secrets in it. No commits means no hook, so run it by hand after you change something there.

| Repo | Trilium note |
| --- | --- |
| ansible-homelab | `dQxT6YwygFay` |
| homelab | `gw45odRS8CKE` |
| NoelLucasIO | `7lPhXHba8tAF` |
| homelab-private (`--all-files`) | `90PGHelNJhYZ` |
