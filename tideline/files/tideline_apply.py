#!/usr/bin/env python3
"""Tideline apply: carry out the auto-tier plan for this host. Run as root by apply.yml.

stdin:  {"actions": [{id, source, name, arch, advisory_type, ...}],
         "snapshot": true, "require_snapshot": true, "snapshot_unit": "pbs-backup-host.service",
         "snapshot_timeout": 14400, "health_timeout": 180, "dry_run": false,
         "restart_first": ["postgres", "pg-*", "*-db", ...]}
stdout: {"snapshot": "...", "results": [{"id": n, "status": "...", "detail": "...",
                                         "pin": {"from": ref, "to": ref}}]}   (pin: every applied
        tag bump, so apply.yml records it in image_pins and a redeploy keeps the new tag)
status: applied | rolled_back | failed | skipped

Order: a PBS file backup first (database dumps included), then dnf, then container rebuilds.
 dnf        one transaction for every planned package (name.arch); undo with
            `dnf history undo <id>` (the id is in the detail). Never reboots: when the host
            needs one afterwards the detail says so.
 container  same-tag rebuilds only, databases and caches first (restart_first: globs on the
            image name, e.g. pg-gvm in .../community/pg-gvm:stable), so the services that use
            them restart onto a database that is already back. Each: pull the tag, restart the
            systemd units (Quadlets) of the
            containers that ran the old image, wait until each unit is active and its container
            healthy. If it isn't, the tag goes back to the old image and the units restart again
            (rolled_back). Containers not started by systemd are skipped, never touched.
 tag bump   (patch/minor, approved): every Quadlet file of that user with the line
            Image=<old ref> gets Image=<new ref>; the new image is pulled first, then
            daemon-reload, restart and the same health check. On failure the files are restored
            and the units restart on the old image (rolled_back). Edited Quadlets with no
            container (one-shots such as database migrations, whose container is gone once they
            exit) run first and must succeed. A bump is skipped when another Quadlet of that
            user runs the same image at a different tag: the set is already out of step.
Standard library only, Python 3.6+.
"""
import fnmatch
import json
import os
import re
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
    rc, _, _ = run(["dnf", "needs-restarting", "-r"], timeout=120)
    if rc == 1:
        detail += "; REBOOT NEEDED (Tideline never reboots)"
    return [(a["id"], "applied", detail) for a in acts]


# --------------------------------------------------------------------------- containers
def image_id(user, ref):
    rc, out, _ = run(as_user(user, ["podman", "image", "inspect", "--format", "{{.Id}}", ref]), timeout=60)
    return out.strip() if rc == 0 else ""


def containers_of(user, img, ref):
    """Containers created from ref that run image img. Matching the reference too matters:
    nginx:alpine and nginx:1.31.11-alpine can be the same image, but only containers created
    from the tag being changed may restart."""
    rc, out, err = run(as_user(user, ["podman", "ps", "-a", "--format", "json"]), timeout=120)
    if rc != 0:
        raise RuntimeError("podman ps: " + tail(err, 200))
    found = []
    for c in json.loads(out or "[]"):
        if c.get("ImageID") == img and c.get("Image") == ref:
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


def restart_targets(user, units):
    """The units to restart: a container in a Quadlet pod (BindsTo=<name>-pod.service) is
    restarted through its pod. Restarting the member alone can stop the pod's last running
    container, the pod unit goes inactive, and the member's start fails with 'dependency'."""
    targets = []
    for u in units:
        _, out, _ = run(systemctl(user, "show", "-p", "BindsTo", "--value", u), timeout=30)
        pods = [b for b in out.split() if b.endswith("-pod.service")]
        for t in pods or [u]:
            if t not in targets:
                targets.append(t)
    return targets


def restart(user, units):
    for u in restart_targets(user, units):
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
    users_of = containers_of(user, old, ref)
    if not users_of:
        return "skipped", "no container runs %s any more" % ref
    loose = [c["name"] for c in users_of if not c["unit"]]
    if loose:
        return "skipped", "not started by systemd, left alone: " + ", ".join(loose)
    units = sorted({c["unit"] for c in users_of})
    names = [c["name"] for c in users_of]
    if cfg.get("dry_run"):
        return "skipped", "dry run: would pull %s and restart %s" % (ref, ", ".join(restart_targets(user, units)))
    rc, _, err = run(as_user(user, ["podman", "pull", "-q", ref]), timeout=1800)
    if rc != 0:
        return "failed", "pull: " + tail(err, 300)
    new = image_id(user, ref)
    if new == old:
        return "applied", "already the newest build (%s)" % old[:12]
    why = restart(user, units)
    ok, why2 = (False, why) if why else healthy(user, units, names, int(cfg.get("health_timeout", 180)))
    if ok:
        return "applied", "%s -> %s; restarted %s" % (old[:12], new[:12], ", ".join(restart_targets(user, units)))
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


# --------------------------------------------------------------------------- tag bumps
def quadlet_dirs(user):
    if user in ("root", ""):
        return ["/etc/containers/systemd"]
    return [os.path.join(pwd.getpwnam(user).pw_dir, ".config/containers/systemd")]


def quadlet_files(user, ref):
    """Quadlet files of this user (searched recursively) whose Image= line is exactly ref."""
    line = re.compile(r"^Image=" + re.escape(ref) + r"\s*$", re.M)
    found = []
    for d in quadlet_dirs(user):
        for root, _, files in os.walk(d):
            for f in files:
                if f.endswith((".container", ".pod", ".kube", ".image")):
                    path = os.path.join(root, f)
                    try:
                        with open(path) as fh:
                            text = fh.read()
                    except OSError:
                        continue
                    if line.search(text):
                        found.append((path, text))
    return found


def other_tags(user, ref, new_ref):
    """Quadlet files of this user whose Image= is the same repository as ref at another tag."""
    repo = ref.rsplit(":", 1)[0]
    line = re.compile(r"^Image=" + re.escape(repo) + r":(\S+)\s*$", re.M)
    found = []
    for d in quadlet_dirs(user):
        for root, _, files in os.walk(d):
            for f in files:
                if f.endswith((".container", ".pod", ".kube", ".image")):
                    try:
                        with open(os.path.join(root, f)) as fh:
                            tags = line.findall(fh.read())
                    except OSError:
                        continue
                    found += ["%s (%s)" % (f, t) for t in tags if repo + ":" + t not in (ref, new_ref)]
    return found


def oneshot_units(user, files, units):
    """Units of edited .container Quadlets that have no container now (one-shots that ran and
    exited, e.g. a migrations init): they must run again on the new image, before the rest."""
    out = []
    for path, _ in files:
        base = os.path.basename(path)
        if base.endswith(".container"):
            u = base[:-len(".container")] + ".service"
            if u in units:
                continue
            _, typ, _ = run(systemctl(user, "show", "-p", "Type", "--value", u), timeout=30)
            if typ.strip() == "oneshot":      # a stopped long-running service stays stopped
                out.append(u)
    return out


def write_keep(path, text):
    """Rewrite in place: same inode, so owner, group and mode stay as they were."""
    with open(path, "r+") as fh:
        fh.seek(0)
        fh.write(text)
        fh.truncate()


def container_bump(a, cfg):
    user, old_ref = a.get("arch") or "root", a["name"]
    new_tag = (a.get("to_version") or "").strip()
    if ":" not in old_ref.rsplit("/", 1)[-1] or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", new_tag):
        return "failed", "can't build the new reference from %r and %r" % (old_ref, a.get("to_version")), None
    new_ref = old_ref.rsplit(":", 1)[0] + ":" + new_tag
    try:
        pwd.getpwnam(user)
    except KeyError:
        return "failed", "no user %s here" % user, None
    files = quadlet_files(user, old_ref)
    if not files:
        return "skipped", "no Quadlet of %s has Image=%s; bump it by hand" % (user, old_ref), None
    split = other_tags(user, old_ref, new_ref)
    if split:
        return "skipped", "out of step: %s also run this image at another tag; align them by hand " \
               "or redeploy, then bump" % ", ".join(split), None
    old = image_id(user, old_ref)
    running = containers_of(user, old, old_ref) if old else []
    loose = [c["name"] for c in running if not c["unit"]]
    if loose:
        return "skipped", "not started by systemd, left alone: " + ", ".join(loose), None
    units = sorted({c["unit"] for c in running})
    names = [c["name"] for c in running]      # Quadlet containers keep their names across restarts
    first = oneshot_units(user, files, units)
    pin = {"from": old_ref, "to": new_ref}
    where = ", ".join(os.path.basename(p) for p, _ in files)
    order = first + restart_targets(user, units)
    if cfg.get("dry_run"):
        return "skipped", "dry run: would set Image=%s in %s and run %s, and pin it in image_pins" % (
            new_ref, where, ", ".join(order) or "nothing (no container running)"), None
    rc, _, err = run(as_user(user, ["podman", "pull", "-q", new_ref]), timeout=1800)
    if rc != 0:
        return "failed", "pull %s: %s (nothing changed)" % (new_ref, tail(err, 300)), None
    for path, text in files:
        write_keep(path, re.sub(r"^Image=" + re.escape(old_ref) + r"(\s*)$", "Image=" + new_ref + r"\1", text, flags=re.M))
    run(systemctl(user, "daemon-reload"), timeout=120)
    why, ran = "", []
    for u in first:                           # a one-shot's restart returns when it has finished
        rc, _, err = run(systemctl(user, "restart", u), timeout=3600)
        if rc != 0:
            why = "%s failed: %s" % (u, tail(err, 200))
            break
        ran.append(u)
    why = why or restart(user, units)
    wait = int(cfg.get("health_timeout", 180))
    if why:
        ok, why2 = False, why
    elif units:
        ok, why2 = healthy(user, units, names, wait)
    else:
        ok, why2 = True, ""
    if ok:
        return "applied", "%s -> %s in %s; ran %s" % (old_ref, new_ref, where, ", ".join(order) or "nothing"), pin
    for path, text in files:
        write_keep(path, text)
    run(systemctl(user, "daemon-reload"), timeout=120)
    restart(user, units)
    back, why3 = healthy(user, units, names, wait) if units else (True, "")
    return ("rolled_back" if back else "failed",
            "%s failed (%s); %s%s" % (new_ref, why2, "files restored, back on %s" % old_ref if back
                                      else "files restored, but ROLLBACK ALSO FAILED: " + why3,
                                      "; %s already ran on the new image (a migration can't be undone: "
                                      "restore the database backup if the old version won't start)"
                                      % ", ".join(ran) if ran else ""),
            None)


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
        pin = None
        try:
            if a.get("advisory_type") in ("patch", "minor", "major"):
                st, d, pin = container_bump(a, cfg)
            else:
                st, d = container_apply(a, cfg)
        except Exception as e:  # one image never stops the others
            st, d = "failed", "%s: %s" % (type(e).__name__, e)
        res = {"id": a["id"], "status": st, "detail": d}
        if pin and st == "applied":
            res["pin"] = pin
        out["results"].append(res)
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
