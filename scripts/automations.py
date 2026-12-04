#!/usr/bin/env python3
"""automations: inspect and toggle Codex desktop automations stored in ~/.codex/automations/<id>/automation.toml.

Usage:
  automations.py list
  automations.py show ID
  automations.py pause ID | resume ID      (edits only the status line; creates a .bak copy first)

The desktop app owns these files. Prefer pause/resume over deleting; ask the user before any other edit.
"""
import json
import os
import re
import shutil
import sys
import tempfile
try:
    import tomllib
except ImportError:  # Python 3.9/3.10
    try:
        import tomli as tomllib
    except ImportError:
        sys.exit('Automation commands require Python 3.11+ or tomli installed in this interpreter.')

ROOT = os.path.join(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'automations')
KEYS = ('id', 'kind', 'name', 'status', 'rrule', 'target_thread_id', 'created_at', 'updated_at')


def read(aid):
    if not aid or aid in ('.', '..') or any(ch in aid for ch in '/\\:'):
        sys.exit('invalid automation id')
    p = os.path.join(ROOT, aid, 'automation.toml')
    if not os.path.isfile(p):
        sys.exit('automation not found: %s' % aid)
    with open(p, encoding='utf-8', newline='') as f:
        return p, f.read()


def parse(text):
    data = tomllib.loads(text)
    return {k: data[k] for k in KEYS + ('prompt',) if k in data}


def change_status(path, text, new):
    original = tomllib.loads(text)
    if original.get('status') == new:
        return
    expected = dict(original, status=new)
    # Accept a candidate only when a full TOML parse proves the sole semantic edit.
    pattern = r"""(?m)^(?:[ \t]*)(?:status|"status"|'status')[ \t]*=[ \t]*(["'])([A-Z]+)\1"""
    for match in re.finditer(pattern, text):
        candidate = text[:match.start(2)] + new + text[match.end(2):]
        if tomllib.loads(candidate) == expected:
            break
    else:
        sys.exit('could not locate top-level status; original preserved')
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as tmp:
        tmp.write(candidate.encode('utf-8'))
    try:
        with open(path, 'rb') as current:
            if current.read() != text.encode('utf-8'):
                sys.exit('automation changed concurrently; retry after reading it')
        shutil.copy2(path, path + '.bak')
        os.replace(tmp.name, path)
        with open(path, 'rb') as current:
            if tomllib.load(current) != expected:
                sys.exit('automation changed before verification')
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == 'list':
        rows = []
        for aid in sorted(os.listdir(ROOT)) if os.path.isdir(ROOT) else []:
            if os.path.isfile(os.path.join(ROOT, aid, 'automation.toml')):
                d = parse(read(aid)[1])
                rows.append({k: d.get(k) for k in ('id', 'name', 'kind', 'status', 'rrule')})
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif cmd == 'show' and len(sys.argv) > 2:
        print(json.dumps(parse(read(sys.argv[2])[1]), ensure_ascii=False, indent=2))
    elif cmd in ('pause', 'resume') and len(sys.argv) > 2:
        p, text = read(sys.argv[2])
        new = 'PAUSED' if cmd == 'pause' else 'ACTIVE'
        change_status(p, text, new)
        print(json.dumps({'id': sys.argv[2], 'status': new}))
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main()
