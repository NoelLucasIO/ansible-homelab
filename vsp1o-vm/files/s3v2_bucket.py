#!/usr/bin/env python3
"""Inspect, create or reset an S3 bucket with Signature V2 (VSP One Object S Series), stdlib only.

  s3v2_bucket.py --endpoint hs3.snode.example.com --bucket vsp1o inspect|create|reset [--cafile chain.pem]

Credentials come from S3_ACCESS_KEY and S3_SECRET_KEY. Prints one JSON object:
  {"exists": bool, "objects": n, "marker": bool, "created": bool, "deleted": n}
"marker" is a _hcpcs* object: the ownership marker a VSP One Object installation writes when it
adds the bucket as a storage component. reset deletes every object version and delete marker,
deletes the bucket and creates it again, empty.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import formatdate

SIGNED_SUB = ("versionId", "versions", "uploads", "uploadId", "partNumber", "delete")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--port", type=int, default=443)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--cafile")
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("action", choices=["inspect", "create", "reset"])
    a = ap.parse_args()
    ak, sk = os.environ.get("S3_ACCESS_KEY", ""), os.environ.get("S3_SECRET_KEY", "")
    if not ak or not sk:
        sys.exit("S3_ACCESS_KEY and S3_SECRET_KEY must be set")
    if a.insecure:
        ctx = ssl._create_unverified_context()
    else:
        ctx = ssl.create_default_context(cafile=a.cafile) if a.cafile else ssl.create_default_context()
    base = f"https://{a.endpoint}" + ("" if a.port == 443 else f":{a.port}")

    def s3(method, key="", query=None):
        """query: list of (name, value) pairs; signed sub-resources are included in the signature."""
        query = query or []
        path = f"/{a.bucket}" + (f"/{urllib.parse.quote(key, safe='/~')}" if key else "")
        signed = sorted((k, v) for k, v in query if k in SIGNED_SUB)
        res = path + ("?" + "&".join(k if v is None else f"{k}={v}" for k, v in signed) if signed else "")
        date = formatdate(usegmt=True)
        sig = base64.b64encode(hmac.new(sk.encode(), f"{method}\n\n\n{date}\n{res}".encode(),
                                        hashlib.sha1).digest()).decode()
        qs = "&".join(k if v is None else f"{k}={urllib.parse.quote(v, safe='')}" for k, v in query)
        req = urllib.request.Request(base + path + (f"?{qs}" if qs else ""), method=method,
                                     headers={"Date": date, "Authorization": f"AWS {ak}:{sig}",
                                              "Content-Length": "0"})
        try:
            with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def listing():
        """Every (key, versionId) in the bucket: versions and delete markers, else plain objects."""
        out, q = [], [("versions", None)]
        while True:
            st, body = s3("GET", query=q)
            if st != 200:
                break
            root = ET.fromstring(body)
            ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            for tag in ("Version", "DeleteMarker"):
                for e in root.iter(ns + tag):
                    out.append((e.findtext(ns + "Key"), e.findtext(ns + "VersionId")))
            if root.findtext(ns + "IsTruncated") != "true":
                return out
            q = [("versions", None), ("key-marker", root.findtext(ns + "NextKeyMarker") or ""),
                 ("version-id-marker", root.findtext(ns + "NextVersionIdMarker") or "")]
        out, q = [], []
        while True:
            st, body = s3("GET", query=q)
            if st != 200:
                sys.exit(f"listing {a.bucket} failed ({st}): {body[:300].decode(errors='replace')}")
            root = ET.fromstring(body)
            ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            keys = [e.findtext(ns + "Key") for e in root.iter(ns + "Contents")]
            out += [(k, None) for k in keys]
            if root.findtext(ns + "IsTruncated") != "true" or not keys:
                return out
            q = [("marker", keys[-1])]

    def head():
        st, _ = s3("HEAD")
        if st in (200, 404):
            return st == 200
        sys.exit(f"HEAD {a.bucket}: HTTP {st} (wrong credentials, or the bucket belongs to another user)")

    def create():
        for _ in range(10):
            st, body = s3("PUT")
            if st == 200:
                return True
            if st == 409 and b"BucketAlreadyOwnedByYou" in body:
                return False
            time.sleep(6)
        sys.exit(f"creating {a.bucket} failed ({st}): {body[:300].decode(errors='replace')}")

    r = {"exists": head(), "objects": 0, "marker": False, "created": False, "deleted": 0}
    if r["exists"]:
        items = listing()
        r["objects"] = len(items)
        r["marker"] = any((k or "").startswith("_hcpcs") for k, _ in items)
        if a.action == "reset":
            for k, v in items:
                st, body = s3("DELETE", k, [("versionId", v)] if v and v != "null" else [])
                if st not in (200, 204):
                    sys.exit(f"deleting {k} ({v}) failed ({st}): {body[:300].decode(errors='replace')}")
                r["deleted"] += 1
            st, body = s3("DELETE")
            if st != 204:
                sys.exit(f"deleting bucket {a.bucket} failed ({st}): {body[:300].decode(errors='replace')}")
            r["exists"] = False
    if a.action in ("create", "reset") and not r["exists"]:
        r["created"] = create()
        r["exists"] = True
        if a.action == "reset":
            r["objects"], r["marker"] = 0, False
    print(json.dumps(r))


if __name__ == "__main__":
    main()
