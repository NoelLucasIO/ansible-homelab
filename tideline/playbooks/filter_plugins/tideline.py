# Tideline filters.
#   "22.9r7" | tideline_vercmp("22.9r10")  -> -1
#   open_updates | tideline_tier(policy, hold, apply_methods)  -> [{update_id, tier, reason}]
#   names | tideline_wu_accept, win_updates.updates | tideline_wu_match(name)  (Windows Update)
# Natural version comparison for vendor version strings (22.9r7, 9.1.0-45678, 15.1R7-S6):
# digit runs compare as numbers, letter runs as text, numbers sort before letters, and a
# version that runs out first is older. Never raises on mixed shapes (LooseVersion does).
import fnmatch
import re


def _key(version):
    parts = re.findall(r"\d+|[A-Za-z]+", str(version or ""))
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in parts]


def tideline_vercmp(a, b):
    ka, kb = _key(a), _key(b)
    return (ka > kb) - (ka < kb)


# --- Approve & automate: sort open updates into tiers ------------------------------------
# A rule matches when every field it names matches (fields it leaves out match anything):
#   host, source, name, arch, type (advisory_type), severity, container: glob or list of globs
#   security: true/false
# "container" matches any container name the update lists ("...; containers: a, b; ...").
# hold rules are checked first (tier "hold"), then the policy, first match wins; no match is
# "manual". An auto-tier update with no apply method (apply_methods) becomes "manual" too.
TIERS = ("auto", "approve", "manual", "hold")
FIELDS = ("host", "source", "name", "arch", "type", "severity", "container", "security")
_CONTAINERS = re.compile(r"containers: ([^;]+)")


def _globs(pattern):
    return [str(p) for p in (pattern if isinstance(pattern, (list, tuple)) else [pattern])]


def _hit(value, pattern):
    return any(fnmatch.fnmatchcase(str(value if value is not None else ""), p) for p in _globs(pattern))


def _matches(rule, upd):
    for field in FIELDS:
        if field not in rule or rule[field] is None:
            continue
        want = rule[field]
        if field == "security":
            if bool(upd.get("security")) != bool(want):
                return False
        elif field == "container":
            m = _CONTAINERS.search(upd.get("summary") or "")
            names = [n.strip() for n in m.group(1).split(",")] if m else []
            if not any(_hit(n, want) for n in names):
                return False
        elif field == "type":
            if not _hit(upd.get("advisory_type"), want):
                return False
        elif not _hit(upd.get(field), want):
            return False
    return True


def _why(rule, default):
    return str(rule.get("why") or default)


def tideline_tier(updates, policy=None, hold=None, apply_methods=None):
    """[{update_id, tier, reason}] for each open update (see the comment above)."""
    methods = apply_methods or {}
    out = []
    for upd in updates or []:
        tier, reason = "manual", "no policy rule matches"
        for rule in hold or []:
            if _matches(rule, upd):
                tier, reason = "hold", _why(rule, "on the hold list")
                break
        else:
            for i, rule in enumerate(policy or []):
                if _matches(rule, upd):
                    tier = str(rule.get("tier", "manual"))
                    if tier not in TIERS[:3]:
                        raise ValueError("tideline_policy rule %d: tier must be auto, approve or manual, not %r" % (i + 1, tier))
                    reason = _why(rule, "policy rule %d" % (i + 1))
                    break
        if tier == "auto":
            kinds = methods.get(upd.get("source"))
            if kinds is None or (kinds and not _hit(upd.get("advisory_type"), kinds)):
                what = " ".join(x for x in (upd.get("source"), upd.get("advisory_type")) if x)
                tier, reason = "manual", "%s (no apply method for %s yet)" % (reason, what)
        out.append({"update_id": upd.get("id"), "tier": tier, "reason": reason})
    return out


# --- Windows Update (apply.yml) -------------------------------------------------------------
# Tideline names a Windows update by its KB ("KB5048667") or, without one, by its title.
#   names | tideline_wu_accept          -> win_updates accept_list: KB as is, a title as ^<escaped>
#   win_updates.updates | tideline_wu_match(name) -> the update(s) of that name in its result
def tideline_wu_accept(names):
    return [n if re.match(r"^KB\d+$", str(n)) else "^" + re.escape(str(n)) for n in names or []]


def tideline_wu_match(updates, name):
    name = str(name)
    out = []
    for u in (updates or {}).values():
        kbs = ["KB%s" % k for k in (u.get("kb") or [])]
        if name in kbs or (u.get("title") or "") == name:
            out.append(u)
    return out


class FilterModule:
    def filters(self):
        return {"tideline_vercmp": tideline_vercmp, "tideline_tier": tideline_tier,
                "tideline_wu_accept": tideline_wu_accept, "tideline_wu_match": tideline_wu_match}
