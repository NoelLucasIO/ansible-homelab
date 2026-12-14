#!/usr/bin/env python3
"""Compare every Grafana dashboard with the provisioning files on disk and write the result
for node_exporter's textfile collector. Standard library only.

  GRAFANA_TOKEN=... grafana_drift.py --url http://127.0.0.1:3001 \
      --provisioning /990/grafana-provisioning --out /var/lib/node_exporter/textfile_collector/grafana_drift.prom \
      [--external uid ...]

grafana_dashboard_drift{uid,title,reason} is 1 for: changed (live JSON differs from its file, e.g. a
UI save on a provider that allows it), unmanaged (no file provisions it and no other repo owns it),
missing (a file exists but Grafana doesn't have the dashboard). 0 otherwise (reason ok/external).
"""
import argparse, json, os, sys, tempfile, time, urllib.request

def api(url, token, path):
    req = urllib.request.Request(url + path, headers={'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def norm(d):
    d = dict(d)
    for k in ('id', 'version', 'iteration'):
        d.pop(k, None)
    return d

def esc(v):
    return str(v).replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', default='http://127.0.0.1:3001')
    ap.add_argument('--provisioning', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--external', nargs='*', default=[])
    a = ap.parse_args()
    token = os.environ.get('GRAFANA_TOKEN', '')
    if not token:
        sys.exit('GRAFANA_TOKEN is not set')

    files = {}
    for root, _, names in os.walk(os.path.join(a.provisioning, 'dashboards')):
        for n in names:
            if n.endswith('.json'):
                p = os.path.join(root, n)
                try:
                    d = json.load(open(p))
                except (OSError, ValueError) as e:
                    print('unreadable %s: %s' % (p, e), file=sys.stderr)
                    continue
                if d.get('uid'):
                    files[d['uid']] = (p, d)
    # Only files that a provider actually reads count (an orphaned directory is ignored).
    providers = []
    for n in os.listdir(os.path.join(a.provisioning, 'dashboards')):
        if n.endswith(('.yaml', '.yml')):
            for line in open(os.path.join(a.provisioning, 'dashboards', n)):
                if line.strip().startswith('path:'):
                    providers.append(line.split(':', 1)[1].strip().replace('/etc/grafana/provisioning', a.provisioning))
    files = {u: v for u, v in files.items() if any(v[0].startswith(p.rstrip('/') + '/') for p in providers)}

    rows, seen = [], set()
    for s in api(a.url, token, '/api/search?type=dash-db&limit=5000'):
        uid, title = s['uid'], s['title']
        seen.add(uid)
        if uid in files:
            live = api(a.url, token, '/api/dashboards/uid/' + uid)['dashboard']
            reason = 'ok' if norm(live) == norm(files[uid][1]) else 'changed'
        elif uid in a.external:
            reason = 'external'
        else:
            reason = 'unmanaged'
        rows.append((uid, title, reason))
    for uid, (p, d) in files.items():
        if uid not in seen:
            rows.append((uid, d.get('title', ''), 'missing'))

    bad = [r for r in rows if r[2] in ('changed', 'unmanaged', 'missing')]
    lines = ['# HELP grafana_dashboard_drift 1 when a dashboard differs from git, has no file, or is missing.',
             '# TYPE grafana_dashboard_drift gauge']
    for uid, title, reason in sorted(rows):
        lines.append('grafana_dashboard_drift{uid="%s",title="%s",reason="%s"} %d'
                     % (esc(uid), esc(title), reason, reason in ('changed', 'unmanaged', 'missing')))
    lines += ['# HELP grafana_drift_last_run_timestamp_seconds When the drift check last completed.',
              '# TYPE grafana_drift_last_run_timestamp_seconds gauge',
              'grafana_drift_last_run_timestamp_seconds %d' % time.time()]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(a.out), prefix='.grafana_drift.')
    with os.fdopen(fd, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    os.chmod(tmp, 0o644)
    os.replace(tmp, a.out)

    print('%d dashboards, %d need attention' % (len(rows), len(bad)))
    for uid, title, reason in bad:
        print('  %-9s %s (%s)' % (reason, title, uid))

if __name__ == '__main__':
    main()
