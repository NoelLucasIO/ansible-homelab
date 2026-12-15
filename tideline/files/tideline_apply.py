#!/usr/bin/env python3
"""Tideline apply: carry out the auto-tier plan for this host. Run as root by apply.yml.

stdin:  {"actions": [{id, source, name, arch, advisory_type, ...}],
         "snapshot": true, "require_snapshot": true, "snapshot_unit": "pbs-backup-host.service",
         "snapshot_timeout": 14400, "health_timeout": 180, "dry_run": false,
         "restart_first": ["postgres", "pg-*", "*-db", ...]}
stdout: {"snapshot": "...", "results": [{"id": n, "status": "...", "detail": "..."}]}
status: applied | rolled_back | failed | skipped

Order: a PBS file backup first (database dumps included), then dnf, then container rebuilds.
 dnf        one transaction for every planned package (name.arch); undo with
            `dnf history undo <id>` (the id is in the detail).
 container  same-tag rebuilds only, databases and caches first (restart_first: globs on the
            image name, e.g. pg-gvm in .../community/pg-gvm:stable), so the services that use
            them restart onto a database that is already back. Each: pull the tag, restart the
            systemd units (Quadlets) of the
            containers that ran the old image, wait until each unit is active and its container
            healthy. If it isn't, the tag goes back to the old image and the units restart again
            (rolled_back). Containers not started by systemd are skipped, never touched.
Standard library only, Python 3.6+.
"""
import fnmatch
import json
import os
import pwd
import subprocess
import sys
import time


def run(cmd, timeout=900):
    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, env=env, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "%s: not found" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "%s: timed out after %ss" % (cmd[0], timeout)


def tail(text, n=400):
    text = (text or "").strip()
    return text if len(text) <= n else "..." + text[-n:]


def as_user(user, cmd):
    """cmd as a rootless user (with its runtime dir, so systemctl --user reaches its manager)."""
    if user in ("root", "") or (os.getuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == user):
        return cmd
    pw = pwd.getpwnam(user)
    rt = "/run/user/%d" % pw.pw_uid
    return ["runuser", "-u", user, "--", "env", "XDG_RUNTIME_DIR=" + rt,
            "DBUS_SESSION_BUS_ADDRESS=unix:path=%s/bus" % rt, "HOME=" + pw.pw_dir] + cmd


def systemctl(user, *args):
    return as_user(user, ["systemctl"] + (["--user"] if user not in ("root", "") else []) + list(args))


# --------------------------------------------------------------------------- snapshot
def snapshot(cfg):
    unit = cfg.get("snapshot_unit") or "pbs-backup-host.service"
    rc, out, _ = run(["systemctl", "show", "-p", "LoadState", "--value", unit], timeout=30)
    if out.strip() != "loaded":
        return False, "no %s on this host" % unit
    if cfg.get("dry_run"):
        return True, "dry run: would start %s" % unit
    started = time.time()
    rc, _, err = run(["systemctl", "start", unit], timeout=int(cfg.get("snapshot_timeout", 14400)))
    _, res, _ = run(["systemctl", "show", "-p", "Result", "--value", unit], timeout=30)
    ok = rc == 0 and res.strip() == "success"
    return ok, "%s %s in %ds%s" % (unit, "succeeded" if ok else "FAILED (result=%s)" % res.strip(),
                                    time.time() - started, "" if ok else ": " + tail(err, 200))


# --------------------------------------------------------------------------- dnf
def dnf_apply(acts, cfg):
    pkgs = sorted({a["name"] + ("." + a["arch"] if a.get("arch") else "") for a in acts})
    if cfg.get("dry_run"):
        return [(a["id"], "skipped", "dry run: dnf upgrade " + " ".join(pkgs)) for a in acts]
    rc, out, err = run(["dnf", "-y", "upgrade", "--"] + pkgs, timeout=3600)
    if rc != 0:
        return [(a["id"], "failed", "dnf rc=%d: %s" % (rc, tail(err or out))) for a in acts]
    _, hist, _ = run(["dnf", "history", "list"], timeout=60)
    tid = ""
    for line in hist.splitlines():
        first = line.strip().split(" ", 1)[0]
        if first.isdigit():
            tid = first
            break
    detail = "dnf transaction %s (undo: dnf history undo %s)" % (tid, tid) if tid else "dnf upgrade done"
    return [(a["id"], "applied", detail) for a in acts]


# --------------------------------------------------------------------------- containers
def image_id(user, ref):
    rc, out, _ = run(as_user(user, ["podman", "image", "inspect", "--format", "{{.Id}}", ref]), timeout=60)
    return out.strip() if rc == 0 else ""


def containers_of(user, img):
    rc, out, err = run(as_user(user, ["podman", "ps", "-a", "--format", "json"]), timeout=120)
    if rc != 0:
        raise RuntimeError("podman ps: " + tail(err, 200))
    found = []
    for c in json.loads(out or "[]"):
        if c.get("ImageID") == img:
            names = c.get("Names") or []
            found.append({"name": names[0] if names else c.get("Id", "")[:12],
                          "unit": (c.get("Labels") or {}).get("PODMAN_SYSTEMD_UNIT", "")})
    return found


def healthy(user, units, names, timeout):
    """(True, '') once every unit is active and every container running and not unhealthy."""
    deadline, why = time.time() + timeout, ""
    while True:
        why = ""
        for u in units:
            _, st, _ = run(systemctl(user, "is-active", u), timeout=30)
            if st.strip() != "active":
                why = "%s is %s" % (u, st.strip() or "unknown")
                break
        if not why:
            for n in names:
                rc, out, _ = run(as_user(user, ["podman", "inspect", "--type", "container", n]), timeout=60)
                state = ((json.loads(out) or [{}])[0].get("State") or {}) if rc == 0 else {}
                health = ((state.get("Health") or state.get("Healthcheck") or {}).get("Status") or "")
                if not state.get("Running"):
                    why = "%s not running" % n
                elif health and health != "healthy":
                    why = "%s health: %s" % (n, health)
                if why:
                    break
        if not why or time.time() > deadline:
            return not why, why
        time.sleep(5)


def restart(user, units):
    for u in units:
        rc, _, err = run(systemctl(user, "restart", u), timeout=600)
        if rc != 0:
            return "restart %s: %s" % (u, tail(err, 200))
    return ""


def container_apply(a, cfg):
    user, ref = a.get("arch") or "root", a["name"]
    if a.get("advisory_type") != "rebuild":
        return "skipped", "only same-tag rebuilds are applied (this is %s)" % a.get("advisory_type")
    try:
        pwd.getpwnam(user)
    except KeyError:
        return "failed", "no user %s here" % user
    old = image_id(user, ref)
    if not old:
        return "failed", "no local image %s for %s" % (ref, user)
    users_of = containers_of(user, old)
    if not users_of:
        return "skipped", "no container runs %s any more" % ref
    loose = [c["name"] for c in users_of if not c["unit"]]
    if loose:
        return "skipped", "not started by systemd, left alone: " + ", ".join(loose)
    units = sorted({c["unit"] for c in users_of})
    names = [c["name"] for c in users_of]
    if cfg.get("dry_run"):
        return "skipped", "dry run: would pull %s and restart %s" % (ref, ", ".join(units))
    rc, _, err = run(as_user(user, ["podman", "pull", "-q", ref]), timeout=1800)
    if rc != 0:
        return "failed", "pull: " + tail(err, 300)
    new = image_id(user, ref)
    if new == old:
        return "applied", "already the newest build (%s)" % old[:12]
    why = restart(user, units)
    ok, why2 = (False, why) if why else healthy(user, units, names, int(cfg.get("health_timeout", 180)))
    if ok:
        return "applied", "%s -> %s; restarted %s" % (old[:12], new[:12], ", ".join(units))
    # roll back: the tag points at the old image again, the same units restart on it
    run(as_user(user, ["podman", "tag", old, ref]), timeout=60)
    restart(user, units)
    back, why3 = healthy(user, units, names, int(cfg.get("health_timeout", 180)))
    return ("rolled_back" if back else "failed",
            "new build %s failed (%s); %s" % (new[:12], why2,
                                             "back on %s" % old[:12] if back else "ROLLBACK ALSO FAILED: " + why3))


def image_base(ref):
    """pg-gvm from registry.example.net/community/pg-gvm:stable (or @sha256:...)."""
    last = ref.rsplit("/", 1)[-1]
    return last.split("@", 1)[0].split(":", 1)[0]


def restart_order(acts, first):
    """Stable sort: images matching a restart_first glob, in glob order, before the rest."""
    def rank(a):
        base = image_base(a["name"])
        for i, g in enumerate(first):
            if fnmatch.fnmatchcase(base, g):
                return i
        return len(first)
    return sorted(acts, key=rank)


def main():
    cfg = json.load(sys.stdin)
    acts = cfg.get("actions") or []
    out = {"snapshot": "", "results": []}
    if acts and cfg.get("snapshot", True):
        ok, msg = snapshot(cfg)
        out["snapshot"] = msg
        if not ok and cfg.get("require_snapshot", True):
            out["results"] = [{"id": a["id"], "status": "skipped", "detail": "no snapshot, nothing changed: " + msg}
                              for a in acts]
            json.dump(out, sys.stdout)
            return
    dnf = [a for a in acts if a["source"] == "dnf"]
    for a in acts:
        if a["source"] not in ("dnf", "container"):
            out["results"].append({"id": a["id"], "status": "skipped", "detail": "no apply method for " + a["source"]})
    if dnf:
        for i, st, d in dnf_apply(dnf, cfg):
            out["results"].append({"id": i, "status": st, "detail": d})
    first = cfg.get("restart_first") or []
    for a in restart_order([a for a in acts if a["source"] == "container"], first):
        try:
            st, d = container_apply(a, cfg)
        except Exception as e:  # one image never stops the others
            st, d = "failed", "%s: %s" % (type(e).__name__, e)
        out["results"].append({"id": a["id"], "status": st, "detail": d})
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
