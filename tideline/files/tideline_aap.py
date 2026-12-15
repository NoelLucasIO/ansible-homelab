#!/usr/bin/env python3
"""Tideline's AAP calls, run on the controller side by plan.yml and apply.yml.

Connection from the environment (the "Red Hat Ansible Automation Platform" credential sets
AAP_HOSTNAME, AAP_TOKEN, AAP_VALIDATE_CERTS). JSON on stdin, JSON on stdout.

  reconcile  {"jobs": ["123", ...]}
             -> [{"job", "state": "waiting"|"denied"|"expired"|"failed", "detail"}]
             What became of each "Tideline approve" workflow job that still has rows awaiting it:
             waiting (approval open, or the apply is running), denied, expired (timed out,
             cancelled, gone), failed (approved, but its apply never took the rows).
  launch     {"workflow": "Tideline approve", "extra_vars": {...}} -> {"job": "123"}
  pins       {"inventory": "homelab", "changes": [{"from": ref, "to": ref}]}
             -> {"pins": {...}, "changed": bool}. image_pins maps the image a Quadlet template
             asks for to the image it runs: an entry already pointing at "from" moves on to
             "to", otherwise from -> to is added. Entries mapping an image to itself are dropped.
"""
import json
import os
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

API = "/api/controller/v2"


def env(*names, default=""):
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    return default


HOST = env("AAP_HOSTNAME", "CONTROLLER_HOST").rstrip("/")
TOKEN = env("AAP_TOKEN", "CONTROLLER_OAUTH_TOKEN")
VERIFY = env("AAP_VALIDATE_CERTS", "CONTROLLER_VERIFY_SSL", default="false").lower() in ("1", "true", "yes")
if HOST and not HOST.startswith("http"):
    HOST = "https://" + HOST


# Inside AAP's job containers (podman with pasta) the VM's own address belongs to the
# container, so a name resolving to the AAP VM itself is refused there. podman's
# host.containers.internal reaches the VM; it's tried when the configured host is refused.
FALLBACK = "https://host.containers.internal"
_base = [HOST]
_tried = []


def resolved(url):
    name = urllib.parse.urlsplit(url).hostname or ""
    try:
        return "%s=%s" % (name, ",".join(sorted({a[4][0] for a in socket.getaddrinfo(name, 443)})))
    except OSError as e:
        return "%s unresolved (%s)" % (name, e)


def call(method, path, body=None, ok=(200, 201, 202, 204)):
    try:
        return _call(_base[0], method, path, body, ok)
    except urllib.error.URLError as e:
        if isinstance(e, urllib.error.HTTPError) or _base[0] == FALLBACK:
            raise
        _tried.append("%s (%s): %s" % (_base[0], resolved(_base[0]), e.reason))
        _base[0] = FALLBACK
        return call(method, path, body, ok)


def _call(base, method, path, body, ok):
    ctx = ssl.create_default_context() if VERIFY else ssl._create_unverified_context()
    if base == FALLBACK:
        ctx = ssl._create_unverified_context()   # the certificate names the real host, not this alias
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=60) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code in ok:
            return e.code, {}
        if e.code == 404 and 404 in ok:
            return 404, {}
        raise SystemExit("AAP %s %s: HTTP %s %s" % (method, path, e.code, e.read()[:300].decode("utf-8", "replace")))
    except urllib.error.URLError as e:
        if base != FALLBACK:
            raise
        raise SystemExit("AAP %s %s: can't reach the API. Tried: %s; then %s (%s): %s. Set "
                         "tideline_aap_internal_url to an address the execution environment reaches."
                         % (method, path, "; ".join(_tried), base, resolved(base), e.reason))


def reconcile(req):
    out = []
    for job in req.get("jobs") or []:
        st, wj = call("GET", "%s/workflow_jobs/%s/" % (API, urllib.parse.quote(str(job))), ok=(200, 404))
        if st == 404:
            out.append({"job": job, "state": "expired", "detail": "approval workflow %s no longer exists" % job})
            continue
        if wj.get("status") in ("new", "pending", "waiting", "running"):
            out.append({"job": job, "state": "waiting", "detail": ""})
            continue
        _, nodes = call("GET", "%s/workflow_jobs/%s/workflow_nodes/?page_size=50" % (API, job))
        appr = None
        for n in nodes.get("results", []):
            j = (n.get("summary_fields") or {}).get("job") or {}
            if j.get("type") == "workflow_approval":
                _, appr = call("GET", "%s/workflow_approvals/%s/" % (API, j["id"]))
                break
        if appr and appr.get("status") == "successful":
            out.append({"job": job, "state": "failed",
                        "detail": "approved, but the apply step never ran (workflow %s ended %s)" % (job, wj.get("status"))})
        elif appr and appr.get("status") == "failed" and not appr.get("timed_out"):
            who = ((appr.get("summary_fields") or {}).get("approved_or_denied_by") or {}).get("username", "")
            out.append({"job": job, "state": "denied",
                        "detail": "approval denied%s in workflow %s" % (" by " + who if who else "", job)})
        else:
            why = "timed out" if appr and appr.get("timed_out") else "ended %s" % wj.get("status")
            out.append({"job": job, "state": "expired", "detail": "approval %s (workflow %s); asked again" % (why, job)})
    return out


def launch(req):
    name = req["workflow"]
    _, q = call("GET", "%s/workflow_job_templates/?name=%s" % (API, urllib.parse.quote(name)))
    if not q.get("count"):
        raise SystemExit("no workflow %r visible to this credential (run aap-setup.yml)" % name)
    _, j = call("POST", "%s/workflow_job_templates/%s/launch/" % (API, q["results"][0]["id"]),
                {"extra_vars": req.get("extra_vars") or {}})
    return {"job": str(j.get("workflow_job") or j.get("id"))}


def pins(req):
    name = req.get("inventory") or "homelab"
    _, q = call("GET", "%s/inventories/?name=%s" % (API, urllib.parse.quote(name)))
    if not q.get("count"):
        raise SystemExit("no inventory %r visible to this credential" % name)
    inv = q["results"][0]
    variables = yaml.safe_load(inv.get("variables") or "") or {}
    current = dict(variables.get("image_pins") or {})
    new = dict(current)
    for ch in req.get("changes") or []:
        src, dst = ch["from"], ch["to"]
        keys = [k for k, v in new.items() if v == src]
        for k in keys:
            new[k] = dst
        if not keys:
            new[src] = dst
    new = {k: v for k, v in new.items() if k != v}
    if new != current:
        variables["image_pins"] = new
        call("PATCH", "%s/inventories/%s/" % (API, inv["id"]),
             {"variables": yaml.safe_dump(variables, default_flow_style=False, sort_keys=False, width=200)})
    return {"pins": new, "changed": new != current}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("reconcile", "launch", "pins"):
        raise SystemExit(__doc__)
    if not HOST or not TOKEN:
        raise SystemExit("no AAP connection: attach the Tideline AAP credential (aap-setup.yml creates it)")
    req = json.load(sys.stdin)
    out = {"reconcile": reconcile, "launch": launch, "pins": pins}[sys.argv[1]](req)
    if _tried:
        sys.stderr.write("note: %s refused; used %s. Set tideline_aap_internal_url=%s to skip the retry.\n"
                         % ("; ".join(_tried), _base[0], _base[0]))
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
