#!/usr/bin/env python3
"""Mirror a git working copy into Trilium as notes, one note per tracked file.

  kb_sync.py ~/ansible/ansible-homelab --root-note dQxT6YwygFay   # first run: links the repo
  kb_sync.py ~/ansible/ansible-homelab                            # later runs
  kb_sync.py ~/ansible/ansible-homelab ipam-vm pki                # only these subtrees
  kb_sync.py ~/ansible/ansible-homelab --dry-run                  # show what would change
  kb_sync.py ~/ansible/ansible-homelab --prune                    # also delete notes of removed files

Only files git tracks are sent, so vault.yml, inventory.yml and anything else .gitignore'd
never reaches Trilium. Symlinks and binary files are skipped. For a plain directory that
isn't a git repo (homelab-private), --all-files sends every file in it instead.

How notes are matched:
  * each file note carries #kbSource=<host>:<absolute path> (the scheme the existing
    mirror uses) and #kbSha=<sha256 of the file>. A note is rewritten only when the hash
    differs, so a rerun with nothing changed makes no writes. Notes are found by
    #kbSource wherever they sit under the root, so moving them around in Trilium is fine.
  * directories are text notes matched by title under their parent; missing ones are created.
  * the root note gets #kbRepo=<host>:<repo path>, so --root-note is only needed once.
  * *.md files become text notes (Markdown rendered to HTML); everything else is a code note.

Notes of files git no longer tracks are listed; --prune deletes them (Trilium keeps
deleted notes recoverable under "Recent changes" until they're erased).

Token: an ETAPI token (Trilium: Options > ETAPI), from $TRILIUM_ETAPI_TOKEN or the file
~/.config/kb-sync/token (chmod 600). Server: --url or $TRILIUM_URL.
Needs python3-markdown for *.md files.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "https://notes.noellucas.io"
DEFAULT_HOST = "p620"          # host part of #kbSource, as the existing mirror wrote it
TOKEN_FILE = os.path.expanduser("~/.config/kb-sync/token")

# Code-note mime by extension (after dropping a trailing .j2). Only used for new notes:
# existing notes keep the mime they have.
MIMES = {
    ".yml": "text/x-yaml", ".yaml": "text/x-yaml", ".py": "text/x-python",
    ".sh": "text/x-sh", ".bash": "text/x-sh", ".ps1": "application/x-powershell",
    ".json": "application/json", ".xml": "text/xml", ".toml": "text/x-toml",
    ".ini": "text/x-ini", ".cfg": "text/x-ini", ".conf": "text/plain",
    ".sql": "text/x-sql", ".html": "text/html", ".css": "text/css",
    ".js": "application/javascript", ".go": "text/x-go", ".alloy": "text/plain",
    ".container": "text/x-ini", ".service": "text/x-ini", ".timer": "text/x-ini",
}
NAMED_MIMES = {"Dockerfile": "text/x-dockerfile", "Containerfile": "text/x-dockerfile",
               "Makefile": "text/x-cmake"}


class Etapi:
    def __init__(self, url, token, dry_run):
        self.base = url.rstrip("/") + "/etapi"
        self.token = token
        self.dry_run = dry_run

    def call(self, method, path, body=None, raw=False):
        if self.dry_run and method != "GET":
            return {}
        data, headers = None, {"Authorization": self.token}
        if body is not None:
            if isinstance(body, str):
                data, headers["Content-Type"] = body.encode(), "text/plain; charset=utf-8"
            else:
                data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                text = r.read().decode()
        except urllib.error.HTTPError as e:
            sys.exit(f"ETAPI {method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:300]}")
        if raw:
            return text
        return json.loads(text) if text else {}

    def note(self, note_id):
        return self.call("GET", f"/notes/{note_id}")

    def search(self, query, ancestor=None):
        q = {"search": query, "limit": "100000"}
        if ancestor:
            q["ancestorNoteId"] = ancestor
        return self.call("GET", "/notes?" + urllib.parse.urlencode(q))["results"]

    def content(self, note_id):
        return self.call("GET", f"/notes/{note_id}/content", raw=True)

    def set_content(self, note_id, text):
        self.call("PUT", f"/notes/{note_id}/content", text)

    def create(self, parent, title, ntype, mime, text):
        body = {"parentNoteId": parent, "title": title, "type": ntype, "content": text}
        if mime:
            body["mime"] = mime
        r = self.call("POST", "/create-note", body)
        return r.get("note", {}).get("noteId", f"(new {parent}/{title})")

    def label(self, note, name, value):
        """Create or update an owned label on a note (note = ETAPI note dict)."""
        for a in note.get("attributes", []):
            if a["type"] == "label" and a["name"] == name and a.get("noteId") == note["noteId"]:
                if a["value"] != value:
                    self.call("PATCH", f"/attributes/{a['attributeId']}", {"value": value})
                return
        if note["noteId"].startswith("(new"):
            return
        self.call("POST", "/attributes",
                  {"noteId": note["noteId"], "type": "label", "name": name, "value": value})

    def delete(self, note_id):
        self.call("DELETE", f"/notes/{note_id}")


def labels(note):
    return {a["name"]: a["value"] for a in note.get("attributes", [])
            if a["type"] == "label" and a.get("noteId", note["noteId"]) == note["noteId"]}


def all_files(repo, subpaths):
    out = []
    for base in [os.path.join(repo, p) for p in subpaths] or [repo]:
        if os.path.isfile(base):
            out.append(os.path.relpath(base, repo))
            continue
        for d, dirs, names in os.walk(base):
            dirs[:] = [x for x in dirs if x != ".git"]
            out += [os.path.relpath(os.path.join(d, n), repo) for n in names]
    return sorted(out)


def tracked_files(repo, subpaths):
    out = subprocess.run(["git", "-C", repo, "ls-files", "-z", "--", *subpaths],
                         check=True, capture_output=True).stdout
    return sorted(p for p in out.decode().split("\0") if p)


def kind(rel, data):
    """(type, mime, content) for a file, or None to skip it."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\0" in text:
        return None
    name = os.path.basename(rel)
    if name.lower().endswith(".md"):
        import markdown  # python3-markdown
        html = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
        return "text", None, html
    stem = name[:-3] if name.endswith(".j2") else name
    mime = NAMED_MIMES.get(stem) or MIMES.get(os.path.splitext(stem)[1].lower(), "text/plain")
    return "code", mime, text


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repo", help="git working copy to mirror")
    ap.add_argument("subpaths", nargs="*", help="limit to these paths inside the repo")
    ap.add_argument("--root-note", help="Trilium note that mirrors the repo root (first run)")
    ap.add_argument("--url", default=os.environ.get("TRILIUM_URL", DEFAULT_URL))
    ap.add_argument("--source-host", default=os.environ.get("KB_SOURCE_HOST", DEFAULT_HOST),
                    help=f"host part of #kbSource (default {DEFAULT_HOST})")
    ap.add_argument("--dry-run", action="store_true", help="change nothing, print the plan")
    ap.add_argument("--prune", action="store_true", help="delete notes of files git no longer tracks")
    ap.add_argument("--all-files", action="store_true",
                    help="not a git repo: send every file in the directory")
    ap.add_argument("-q", "--quiet", action="store_true", help="print only changes and the summary")
    args = ap.parse_args()

    token = os.environ.get("TRILIUM_ETAPI_TOKEN")
    if not token and os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    if not token:
        sys.exit(f"No ETAPI token: set TRILIUM_ETAPI_TOKEN or put it in {TOKEN_FILE}")

    repo = os.path.realpath(os.path.expanduser(args.repo))
    if not os.path.isdir(repo):
        sys.exit(f"{args.repo} isn't a directory")
    if not args.all_files:
        top = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True)
        if top.returncode != 0:
            sys.exit(f"{args.repo} isn't a git working copy (use --all-files to send every file)")
        if os.path.realpath(top.stdout.strip()) != repo:
            sys.exit(f"{args.repo} isn't the top of a git working copy (that's {top.stdout.strip()})")
    api = Etapi(args.url, token, args.dry_run)
    src = lambda rel: f"{args.source_host}:{os.path.join(repo, rel)}"  # noqa: E731
    repo_key = f"{args.source_host}:{repo}"

    # --- the root note ---------------------------------------------------------------
    if args.root_note:
        root = api.note(args.root_note)
        if labels(root).get("kbRepo") != repo_key:
            print(f"linking {root['title']} ({root['noteId']}) to {repo_key}")
            api.label(root, "kbRepo", repo_key)
    else:
        found = [n for n in api.search(f'#kbRepo = "{repo_key}"')]
        if len(found) != 1:
            sys.exit(f"{len(found)} notes carry #kbRepo={repo_key}; pass --root-note <noteId>")
        root = found[0]

    # --- what Trilium has ------------------------------------------------------------
    by_source = {}
    for n in api.search("#kbSource", ancestor=root["noteId"]):
        s = labels(n).get("kbSource")
        if s:
            by_source.setdefault(s, []).append(n)
    dups = {s: ns for s, ns in by_source.items() if len(ns) > 1}
    for s, ns in dups.items():
        print(f"WARNING: {len(ns)} notes for {s}: {', '.join(n['noteId'] for n in ns)} "
              "(updating the first; delete the others)", file=sys.stderr)

    dir_cache = {}   # note id -> {title: note id} of its children

    def child_dir(parent_id, title):
        if parent_id not in dir_cache:
            kids = {}
            if not parent_id.startswith("(new"):
                for cid in api.note(parent_id).get("childNoteIds", []):
                    c = api.note(cid)
                    if c["type"] == "text" and "kbSource" not in labels(c):
                        kids.setdefault(c["title"], cid)
            dir_cache[parent_id] = kids
        if title not in dir_cache[parent_id]:
            print(f"  + dir   {title}")
            dir_cache[parent_id][title] = api.create(parent_id, title, "text", None, "")
            dir_cache[dir_cache[parent_id][title]] = {}
        return dir_cache[parent_id][title]

    # --- sync -------------------------------------------------------------------------
    stats = dict(created=0, updated=0, unchanged=0, skipped=0, pruned=0)
    files = (all_files if args.all_files else tracked_files)(repo, args.subpaths)
    wanted = set()
    for rel in files:
        path = os.path.join(repo, rel)
        if os.path.islink(path) or not os.path.isfile(path):
            stats["skipped"] += 1
            continue
        with open(path, "rb") as f:
            data = f.read()
        k = kind(rel, data)
        if k is None:
            if not args.quiet:
                print(f"  skip  {rel} (binary)")
            stats["skipped"] += 1
            continue
        ntype, mime, text = k
        sha = hashlib.sha256(data).hexdigest()
        key = src(rel)
        wanted.add(key)
        existing = by_source.get(key, [None])[0]

        if existing is None:
            parent = root["noteId"]
            for part in rel.split("/")[:-1]:
                parent = child_dir(parent, part)
            print(f"  + new   {rel}")
            nid = api.create(parent, os.path.basename(rel), ntype, mime, text)
            new = {"noteId": nid, "attributes": []}
            api.label(new, "kbSource", key)
            api.label(new, "kbSha", sha)
            stats["created"] += 1
            continue

        have = labels(existing).get("kbSha")
        if have == sha:
            stats["unchanged"] += 1
            continue
        # No hash yet (notes from the hand-made mirror): a code note whose text already
        # matches only needs the label. Text notes can't be compared (HTML), so rewrite.
        if have is None and existing["type"] == "code" and existing["type"] == ntype \
                and api.content(existing["noteId"]) == text:
            api.label(existing, "kbSha", sha)
            stats["unchanged"] += 1
            continue
        if existing["type"] != ntype:
            print(f"  WARNING: {rel} is a {existing['type']} note, file wants {ntype}; "
                  "updating its content anyway", file=sys.stderr)
        print(f"  ~ upd   {rel}")
        api.set_content(existing["noteId"], text)
        api.label(existing, "kbSha", sha)
        stats["updated"] += 1

    # --- notes of files that are gone ------------------------------------------------
    scope = [src(p.rstrip("/")) for p in args.subpaths] or [repo_key]
    for key, ns in sorted(by_source.items()):
        if key in wanted or not any(key == s or key.startswith(s + "/") for s in scope):
            continue
        rel = key[len(repo_key) + 1:] if key.startswith(repo_key + "/") else key
        for n in ns:
            if args.prune:
                print(f"  - del   {rel} ({n['noteId']})")
                api.delete(n["noteId"])
                stats["pruned"] += 1
            else:
                print(f"  ? gone  {rel} ({n['noteId']}): not tracked any more (--prune deletes it)")

    print(("DRY RUN: " if args.dry_run else "") +
          ", ".join(f"{v} {k}" for k, v in stats.items()))


if __name__ == "__main__":
    main()
