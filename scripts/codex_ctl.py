#!/usr/bin/env python3
"""codex_ctl: command-line control of Codex (ChatGPT desktop backend) via app-server JSON-RPC.

All output is JSON on stdout (UTF-8). Sessions are shared with the desktop app through ~/.codex.

Subcommands:
  models                         list models and reasoning efforts
  threads [--limit N] [--search T] [--cwd DIR] [--archived]
  read THREAD [--turns]          thread metadata (and turns/items with --turns)
  new PROMPT [--cwd DIR] [--sandbox MODE] [--approval POLICY] [--model M] [--effort E] [--ephemeral] [--name N]
  send THREAD PROMPT [--cwd DIR] [--sandbox MODE] [--model M] [--effort E]
  steer THREAD TURN_ID PROMPT    add input to a running turn
  interrupt THREAD TURN_ID
  review THREAD (--uncommitted | --base BRANCH | --commit SHA)
  rename THREAD NAME
  archive THREAD | unarchive THREAD | delete THREAD --yes
  fork THREAD [--cwd DIR]
  compact THREAD
  shell THREAD COMMAND [--timeout-ms N]
  config                         read effective config
  mcp                            list MCP server status
  skills [--cwd DIR]             list skills
  rpc METHOD [JSON_PARAMS]       raw JSON-RPC call

Approvals: default is to decline. Use --approve-commands / --approve-edits to auto-accept
(only with sandbox read-only/workspace-write; never combine with danger-full-access unless the user asked).
"""
import argparse
import uuid
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import outcome  # noqa: E402
from codex_rpc import CodexRpc, RpcError, RpcRejected, TurnTimeout, final_text  # noqa: E402


OUT_FILE = None
LONG_PROMPT_WARN = 2000


def out(obj):
    """Print JSON as UTF-8 bytes (immune to console code pages). With --out FILE also write it there."""
    text = json.dumps(obj, ensure_ascii=False, indent=2) + '\n'
    if OUT_FILE:
        with open(OUT_FILE, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        text = json.dumps({'writtenTo': OUT_FILE, 'bytes': len(text.encode('utf-8'))}, ensure_ascii=False) + '\n'
    sys.stdout.buffer.write(text.encode('utf-8'))
    sys.stdout.buffer.flush()


def clip(s, n):
    s = s or ''
    return s if len(s) <= n else s[:n] + '...[+%d chars]' % (len(s) - n)


def summarize_turn_full(t, clip_n=1500):
    """Compact view of a turn from thread/read: status, final agent text, command summaries."""
    items = t.get('items') or []
    msgs = [i.get('text') or '' for i in items if i.get('type') == 'agentMessage']
    cmds = [{'command': clip(i.get('command'), 200), 'exitCode': i.get('exitCode'), 'status': i.get('status')}
            for i in items if i.get('type') == 'commandExecution']
    user = [i for i in items if i.get('type') == 'userMessage']
    return {'turnId': t.get('id'), 'status': t.get('status'), 'startedAt': t.get('startedAt'),
            'completedAt': t.get('completedAt'), 'error': t.get('error'), 'itemCount': len(items),
            'userPrompt': clip(json.dumps(user[0], ensure_ascii=False), 400) if user else None,
            'lastAgentMessage': clip(msgs[-1], clip_n) if msgs else None,
            'commandCount': len(cmds), 'lastCommands': cmds[-8:]}


def make_handler(args):
    ac = getattr(args, 'approve_commands', False)
    ae = getattr(args, 'approve_edits', False)

    def handler(method, params):
        if method == 'item/commandExecution/requestApproval':
            return {'decision': 'accept' if ac else 'decline'}
        if method == 'item/fileChange/requestApproval':
            return {'decision': 'accept' if ae else 'decline'}
        if method == 'execCommandApproval':
            return {'decision': 'approved' if ac else 'denied'}
        if method == 'applyPatchApproval':
            return {'decision': 'approved' if ae else 'denied'}
        return {}
    return handler


def turn_params(args):
    p = {}
    if getattr(args, 'model', None):
        p['model'] = args.model
    if getattr(args, 'effort', None):
        p['effort'] = args.effort
    if getattr(args, 'cwd', None):
        p['cwd'] = os.path.abspath(args.cwd)
    return p


def summarize_turn(turn):
    return {
        'turnId': turn.get('id'),
        'status': turn.get('status'),
        'error': turn.get('error'),
        'durationMs': turn.get('durationMs'),
        'finalText': final_text(turn),
        **items_view(turn.get('items', [])),
    }


SHOW_ITEMS = False
QUEUE_CMDS = ('send', 'queue', 'queue-list', 'queue-delete', 'queue-front')
STALL_OVERRIDE = None


def items_view(items):
    """Per-type counts by default; the full type/id list only with --items."""
    counts = {}
    for i in items or []:
        counts[i.get('type')] = counts.get(i.get('type'), 0) + 1
    v = {'itemCounts': counts}
    if SHOW_ITEMS:
        v['items'] = [{'type': i.get('type'), 'id': i.get('id')} for i in items or []]
    return v


import glob
import hashlib
import subprocess
import time

CODEX_HOME = os.environ.get('CODEX_HOME') or os.path.join(os.path.expanduser('~'), '.codex')
STALE_SECONDS = 1800


def find_rollout(thread_id):
    hits = glob.glob(os.path.join(CODEX_HOME, 'sessions', '*', '*', '*', '*%s*.jsonl' % thread_id))
    return max(hits, key=os.path.getmtime) if hits else None


def session_state(thread_id):
    """Return busy | idle | stale | unknown from the last lifecycle event in the rollout log.
    busy = last event is task_started and the log changed recently; stale = task_started but untouched for 30 min."""
    path = find_rollout(thread_id)
    if not path:
        return 'unknown'
    with open(path, 'rb') as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 400000))
        tail = f.read().decode('utf-8', errors='replace')
    last = None
    for line in tail.splitlines():
        for t in ('task_started', 'task_complete', 'turn_aborted'):
            if '"type":"%s"' % t in line:
                last = t
    if last is None:
        return 'unknown'
    if last != 'task_started':
        return 'idle'
    return 'stale' if time.time() - os.path.getmtime(path) > STALE_SECONDS else 'busy'


def recent_turns(c, thread_id, limit=10, view='notLoaded'):
    """Newest turns first, via the cheap thread/turns/list (None if the call is unavailable)."""
    try:
        r = c.call('thread/turns/list', {'threadId': thread_id, 'limit': limit, 'sortDirection': 'desc',
                                         'itemsView': view}, timeout=120)
    except RpcError:
        return None
    return r.get('data') or []


def turn_finished(t):
    st = t.get('status')
    return st in ('completed', 'failed') or (st == 'interrupted' and bool(t.get('completedAt')))


def thread_updated_at(c, thread_id):
    """Unix seconds of the thread's last activity (advances while any turn works), or None."""
    try:
        return (c.call('thread/read', {'threadId': thread_id, 'includeTurns': False}, timeout=60)
                .get('thread') or {}).get('updatedAt')
    except RpcError:
        return None


def full_turn_by_id(c, thread_id, tid, limit=10):
    if not tid:
        return None
    for t in recent_turns(c, thread_id, limit=limit, view='full') or []:
        if t.get('id') == tid:
            return t
    return None


def desktop_alive():
    """True/False when the ChatGPT desktop app process is/was running, None if it cannot be determined.
    Only a False result is used as evidence for `stalled`; the app being up proves nothing."""
    if os.name != 'nt':
        return None
    try:
        r = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq ChatGPT.exe', '/FO', 'CSV', '/NH'],
                           capture_output=True, timeout=20)
        text = r.stdout.decode('utf-8', errors='replace')
        if r.returncode != 0:
            return None
        return 'ChatGPT.exe' in text
    except Exception:
        return None


def inflight_calls(thread_id):
    """Tool calls without output in the newest turn of the rollout log (a command that is executing right now)."""
    path = find_rollout(thread_id)
    if not path:
        return []
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 3000000))
            data = f.read().decode('utf-8', errors='replace')
    except OSError:
        return []
    recs = []
    for line in data.splitlines()[1:]:
        try:
            recs.append(json.loads(line))
        except ValueError:
            continue
    return outcome.inflight_from_records(recs, time.time())


def classify_for(c, thread_id, turn, stall=None):
    """Outcome for a turn; items are loaded on demand so counts are real, and running commands are taken from
    the rollout log because thread/turns/list only lists items that have finished."""
    full = turn if turn.get('items') else (full_turn_by_id(c, thread_id, turn.get('id')) or turn)
    return outcome.classify(full, time.time(), thread_updated_at(c, thread_id), owner_alive=desktop_alive(),
                            stall_seconds=stall or STALL_OVERRIDE, inflight=inflight_calls(thread_id))


def busy_snapshot(c, thread_id):
    """Which turn is running right now and for how long (None when idle)."""
    ts = recent_turns(c, thread_id, limit=3) or []
    for t in ts:
        if t.get('status') in ('inProgress', 'interrupted') and not t.get('completedAt'):
            started = t.get('startedAt')
            return {'busyTurnId': t.get('id'), 'busyTurnStatus': t.get('status'),
                    'busyForSec': int(time.time() - started) if started else None}
    return None


def turn_result(t, oc=None):
    """Same shape as a direct send: turnId/status/error/durationMs/finalText/items, plus the outcome verdict."""
    items = t.get('items') or []
    msgs = [i for i in items if i.get('type') == 'agentMessage' and i.get('text')]
    finals = [i['text'] for i in msgs if i.get('phase') == 'final_answer']
    text = '\n'.join(finals) if finals else (msgs[-1]['text'] if msgs else '')
    res = {'turnId': t.get('id'), 'status': t.get('status'), 'error': t.get('error'),
           'durationMs': t.get('durationMs'), 'finalText': text, **items_view(items)}
    if oc:
        res.update({k: oc[k] for k in ('outcome', 'retrySafe', 'advice', 'commandsRun', 'errorKind', 'httpStatus',
                                       'errorSummary', 'scene') if k in oc})
    return res


def wait_for_new_turn(c, thread_id, baseline, timeout, interval, sent=None, queued_id=None, grace=None, was_busy=True):
    """Wait for the first turn newer than `baseline` (a turn id, or None) to appear and finish.
    Turns that already existed at baseline time are never reported as the result.
    With `sent`, the delivered userMessage is compared against it (promptTruncated)."""
    t_start = time.time()
    end = t_start + timeout
    target = None

    def full_turn(tid):
        hit = [t for t in (recent_turns(c, thread_id, view='full') or []) if t.get('id') == tid]
        return hit[0] if hit else None

    texts = {}  # turn id -> delivered user text, fetched once per new turn

    def pick(newer):
        """Our turn among those newer than the baseline. With `sent`: the one whose user text equals it,
        else one that is a truncated prefix of it; turns from other senders are skipped."""
        if not newer:
            return None
        if sent is None:
            return newer[-1]
        if any(t.get('id') not in texts for t in newer):
            for ft in recent_turns(c, thread_id, view='full') or []:
                texts[ft.get('id')] = user_text(ft)
        want = norm_text(sent)
        oldest_first = list(reversed(newer))
        for t in oldest_first:
            if norm_text(texts.get(t.get('id'))) == want:
                return t
        for t in oldest_first:
            got = norm_text(texts.get(t.get('id')))
            if got and want.startswith(got):
                return t
        return None

    while True:
        turns = recent_turns(c, thread_id) or []
        newer = []
        for t in turns:  # newest first
            if baseline and t.get('id') == baseline:
                break
            newer.append(t)
        cur = pick(newer)
        if cur:
            target = cur.get('id')
            if turn_finished(cur):
                full = full_turn(target)
                oc = outcome.classify(full or cur, time.time(), None)
                res = turn_result(full or cur, oc)
                res.update(waited=True, timedOut=False, newTurnSeen=True, baselineTurnId=baseline)
                res.update(delivery_check(full or cur, sent))
                if sent is not None:
                    note = outcome.delivered_failed_note(oc)
                    if note:
                        res['deliveryNote'] = note
                return res
            # unfinished: return early only with evidence it stopped (see outcome.classify); a running command is not stalled
            oc = classify_for(c, thread_id, cur)
            if oc.get('outcome') == 'stalled':
                res = turn_result(full_turn(target) or cur, oc)
                res.update(waited=True, timedOut=False, newTurnSeen=True, baselineTurnId=baseline,
                           finalText='', logState=session_state(thread_id))
                res.update(delivery_check(full_turn(target) or cur, sent))
                note = outcome.delivered_failed_note(oc)
                if note:
                    res['deliveryNote'] = note
                return res
        if cur is None and queued_id and grace and time.time() - t_start >= grace:
            rows = queue_db_rows(thread_id)
            if rows is not None and queued_id in rows and not busy_snapshot(c, thread_id):
                return {'turnId': None, 'status': None, 'finalText': '', 'outcome': 'queued_not_started',
                        'retrySafe': False, 'waited': True, 'timedOut': False, 'newTurnSeen': False,
                        'baselineTurnId': baseline, 'queuedId': queued_id, 'stillInQueue': True,
                        'graceSec': grace, 'wasBusyWhenQueued': was_busy,
                        'advice': ('The message is still waiting in the queue after %d s and the thread is idle: a queued '
                                   'message normally starts when the running turn ends, and nothing is running now, so the '
                                   'desktop app may not start it until the thread is touched there (open the thread, or send '
                                   'anything in it). It was NOT lost and NOT executed. Ask the user to open the thread in the '
                                   'desktop app, or remove it with `queue-delete THREAD %s` and decide again. Do not keep '
                                   'waiting for hours.' % (grace, queued_id))}
        if time.time() >= end:
            res = {'turnId': target, 'status': cur.get('status') if cur else None, 'finalText': '',
                   'outcome': 'timeout', 'retrySafe': False,
                   'waited': True, 'timedOut': True, 'newTurnSeen': bool(cur), 'baselineTurnId': baseline,
                   'latestTurn': latest_turn(c, thread_id), 'logState': session_state(thread_id),
                   'hint': 'not finished yet: re-run `wait THREAD --after %s`' % (baseline or 'NONE')
                           if cur else 'no new turn appeared: the desktop app may not have picked the message up'}
            if cur:
                res.update(delivery_check(full_turn(target) or cur, sent))
            return res
        time.sleep(max(1, interval))


def latest_turn(c, thread_id):
    """Newest turn trimmed to id/status/completedAt (None if unavailable)."""
    ts = recent_turns(c, thread_id, limit=1)
    if ts:
        t = ts[0]
        return {'turnId': t.get('id'), 'status': t.get('status'), 'completedAt': t.get('completedAt')}
    if ts == []:
        return None
    try:
        r = c.call('thread/read', {'threadId': thread_id, 'includeTurns': True}, timeout=180)
    except RpcError:
        return None
    turns = (r.get('thread') or {}).get('turns') or []
    if not turns:
        return None
    t = turns[-1]
    return {'turnId': t.get('id'), 'status': t.get('status'), 'completedAt': t.get('completedAt')}


def combined_state(c, thread_id):
    """Merge log state with the newest turn. The newest turn wins over the rollout log. An unfinished turn
    (inProgress, or interrupted without completedAt) is `busy` unless classify() has evidence it stopped, in which case
    it is `stalled`: no item in progress AND silent past the threshold, or the desktop app process is gone.
    A command that is still executing is never stalled, however long it takes.
    Returns (state, logState, latestTurn); latestTurn carries idleSec/runningItem/outcome for unfinished turns."""
    log = session_state(thread_id)
    lt = latest_turn(c, thread_id)
    state = log
    if lt:
        st, done = lt.get('status'), lt.get('completedAt')
        if st in ('inProgress', 'interrupted') and not done:
            turn = full_turn_by_id(c, thread_id, lt.get('turnId'), limit=3) or {'id': lt.get('turnId'), 'status': st}
            oc = classify_for(c, thread_id, turn)
            state = 'stalled' if oc.get('outcome') == 'stalled' else 'busy'
            lt = dict(lt, idleSec=oc.get('idleSec'), outcome=oc.get('outcome'))
            if oc.get('runningItem'):
                lt['runningItem'] = oc['runningItem']
            if oc.get('ownerGone'):
                lt['ownerGone'] = True
        elif log in ('busy', 'stale'):
            state = 'idle'  # newest turn is finished (completed/failed/interrupted+completedAt): log is outdated
    return state, log, lt


def wait_for_idle(c, thread_id, timeout, interval):
    """Poll until the newest turn is finished and the thread is idle. Returns early with outcome `stalled` when a
    turn stays unfinished with no activity for STALL_SECONDS. Safe to run in the background."""
    end = time.time() + timeout
    seen_busy = False
    while True:
        state, log, lt = combined_state(c, thread_id)
        seen_busy = seen_busy or state == 'busy'
        base = {'threadId': thread_id, 'state': state, 'logState': log, 'latestTurn': lt, 'sawBusy': seen_busy}
        if state == 'stalled':
            turn = full_turn_by_id(c, thread_id, (lt or {}).get('turnId')) or {'id': (lt or {}).get('turnId')}
            oc = classify_for(c, thread_id, turn)
            return dict(base, timedOut=False, **{k: oc[k] for k in ('outcome', 'retrySafe', 'advice', 'idleSec', 'commandsRun', 'scene', 'ownerGone') if k in oc})
        if state != 'busy':
            if lt and lt.get('turnId'):
                turn = full_turn_by_id(c, thread_id, lt['turnId']) or {'id': lt['turnId'], 'status': lt.get('status')}
                oc = outcome.classify(turn, time.time(), None)
                base.update({k: oc[k] for k in ('outcome', 'retrySafe', 'advice', 'commandsRun', 'errorKind', 'httpStatus', 'errorSummary', 'scene') if k in oc})
            return dict(base, timedOut=False)
        if time.time() >= end:
            return dict(base, sawBusy=True, timedOut=True, outcome='timeout', retrySafe=False)
        time.sleep(max(1, interval))


def is_writer_conflict(err):
    return isinstance(err, RpcRejected) and 'already has an active writer' in err.message.lower()


class DirectSendError(RpcError):
    def __init__(self, args, turn_id, phase, delivery, reason, **verdict):
        self.details = dict(threadId=args.thread, turnId=turn_id, mode=getattr(args, 'mode', 'steer'),
                            phase=phase, delivery=delivery, error=str(reason), **verdict,
                            **getattr(args, 'via_info', {}))
        super().__init__(str(reason))


def owner_send_error(a, turn_id, phase, reason):
    held = writer_lock_held(a.thread)
    verdict = outcome.owner_verdict(held, desktop_alive() if held else None, 'send')
    if is_writer_conflict(reason) and not held:
        verdict['outcome'] = 'owner_unknown'  # Server observed a writer, but local evidence cannot identify it.
    return DirectSendError(a, turn_id, phase, 'not_sent', reason, writerLockHeld=held, **verdict)


QUEUED_NOTE = 'Queue submission receipt. Use the turn result to verify execution.'


def finish_queued(c, a, state, baseline, **extra):
    """Queue the prompt; unless --no-wait, block until the turn it starts has finished."""
    busy = busy_snapshot(c, a.thread)
    res = dict(threadId=a.thread, mode='queued', observedState=state, baselineTurnId=baseline, note=QUEUED_NOTE,
               **getattr(a, 'via_info', {}), **extra)
    if busy:
        res.update(busy)
        res['queueNote'] = ('The thread is busy: your message is queued behind turn %s (running %s s) and will only '
                            'start when that turn ends.' % (busy['busyTurnId'], busy.get('busyForSec')))
    reject_inherited_options(a, 'queue')
    res.update(queue_message(c, a.thread, a.prompt))
    if getattr(a, 'front', False):
        res['frontOfQueue'] = False
        if res.get('queuedId') and res.get('enqueueCheck') == 'ok':
            try:
                move_to_front(c, a.thread, res['queuedId'])
                res['frontOfQueue'] = True
            except RpcError as exc:
                res['queueNote'] = 'Submitted. Reorder unconfirmed: ' + str(exc)
        else:
            res['queueNote'] = 'The submission could not be verified for reordering.'
    emit_progress({k: res.get(k) for k in ('threadId', 'mode', 'queuedId', 'sentPromptChars', 'storedPromptChars',
                                           'enqueueCheck', 'returncode', 'baselineTurnId', 'busyTurnId', 'busyForSec')
                   if res.get(k) is not None})
    if getattr(a, 'wait', True) and res.get('returncode') == 0 and res.get('enqueueCheck') == 'ok':
        res.update(wait_for_new_turn(c, a.thread, baseline, a.timeout, getattr(a, 'interval', 10), sent=a.prompt,
                                     queued_id=res.get('queuedId'), grace=getattr(a, 'queue_grace', 180),
                                     was_busy=bool(busy)))
    else:
        res['waited'] = False
    out(res)


def queue_items(c, thread_id, full_text=False):
    """Messages waiting in the thread's queue (experimental thread/queue/list). Returns a list of dicts."""
    entries = []
    params = {'threadId': thread_id, 'limit': 100}
    while True:
        page = c.call('thread/queue/list', params)
        entries.extend(page.get('data') or [])
        if not page.get('nextCursor'):
            break
        params['cursor'] = page['nextCursor']
    rows = []
    for i in entries:
        full = ''.join(p.get('text') or '' for p in (i.get('input') or []) if p.get('type') == 'text')
        rows.append({'queuedId': i.get('id'), 'text': full if full_text else full[:300], 'textIsPreview': (len(full) > 300) and not full_text,
                     'textChars': len(full), 'textSha1': hashlib.sha1(full.encode('utf-8')).hexdigest()[:12]})
    return rows


def move_to_front(c, thread_id, queued_id):
    ids = [i['queuedId'] for i in queue_items(c, thread_id)]
    if queued_id not in ids:
        raise RpcError('queued message %s is not in the queue of %s (already started or deleted)' % (queued_id, thread_id))
    order = [queued_id] + [i for i in ids if i != queued_id]
    c.call('thread/queue/reorder', {'threadId': thread_id, 'queuedSubmissionIds': order})
    return order


QUEUE_ORDER_NOTE = ('Queue order only decides which waiting message runs first AFTER the current turn ends. It cannot '
                    'make a message run now, and it cannot stop a turn that is running in the desktop app.')


def queue_db_rows(thread_id):
    """Read-only view of the desktop queue database: {queued_id: stored text} for a thread, or None if unreadable.
    Used to prove what was actually enqueued (codex queue prints nothing about the stored text)."""
    import sqlite3
    files = sorted(glob.glob(os.path.join(CODEX_HOME, 'queue_*.sqlite')))
    if not files:
        return None
    try:
        con = sqlite3.connect('file:' + files[-1].replace(os.sep, '/') + '?mode=ro', uri=True, timeout=5)
        rows = {}
        for qid, pj in con.execute('select id, payload_json from queued_items where thread_id=?', (thread_id,)):
            d = json.loads(pj)
            parts = ((d.get('UserInput') or {}).get('content')) or []
            rows[qid] = ''.join(x.get('text', '') for x in parts if isinstance(x, dict))
        con.close()
        return rows
    except Exception:
        return None


def emit_progress(obj):
    """Interim status that survives an interrupted caller: one JSON line on stderr, and the --out file (marked
    final:false, overwritten by the real result). stdout stays a single JSON document."""
    line = json.dumps(dict(obj, final=False), ensure_ascii=False)
    sys.stderr.write(line + '\n')
    sys.stderr.flush()
    if OUT_FILE:
        try:
            with open(OUT_FILE, 'w', encoding='utf-8', newline='\n') as f:
                f.write(line + '\n')
        except OSError:
            pass


def queue_message(c, thread_id, text):
    client_id = str(uuid.uuid4())
    params = dict(threadId=thread_id, clientUserMessageId=client_id, input=[{'type': 'text', 'text': text}])
    reply = c.call('thread/queue/add', params)
    row = reply.get('queuedSubmission') or {}
    res = dict(returncode=0, sentPromptChars=len(text), clientUserMessageId=client_id)
    if row.get('clientUserMessageId') != client_id or not row.get('id'):
        return dict(res, enqueueCheck='unavailable', enqueueNote='Submission identity could not be verified. Inspect queue-list before retrying.')
    stored = ''.join(p.get('text', '') for p in row.get('input', []) if p.get('type') == 'text')
    res.update(queuedId=row['id'], storedPromptChars=len(stored), enqueueCheck='ok' if stored == text else 'MISMATCH')
    if stored != text:
        res.update(promptTruncated=len(stored) < len(text) and text.startswith(stored),
                   advice='Inspect this submission before queue-delete or retry.')
    return res


def reject_inherited_options(a, mode):
    keys = ('sandbox', 'model', 'effort', 'cwd', 'approve_commands', 'approve_edits')
    explicit = ['--' + k.replace('_', '-') for k in keys if getattr(a, k, None)]
    if explicit:
        raise RpcError('%s inherits the active settings and cannot honor %s. No message sent.' % (mode, ', '.join(explicit)))


def steer_now(c, a, turn_id):
    reject_inherited_options(a, 'steer')
    try:
        result = c.call('turn/steer', {'threadId': a.thread, 'expectedTurnId': turn_id,
                                       'input': [{'type': 'text', 'text': a.prompt}]})
    except RpcRejected as exc:
        if is_writer_conflict(exc) or exc.message.lower().startswith('thread not found'):
            raise owner_send_error(a, turn_id, 'steer', exc) from exc
        raise DirectSendError(a, turn_id, 'steer', 'rejected', exc, outcome='steer_rejected', retrySafe=False,
                              advice='Read the current turn before choosing whether to send again.') from exc
    except RpcError as exc:
        result = None
        reason = str(exc)
    else:
        reason = 'Steer receipt did not confirm the expected turn.'
    if not isinstance(result, dict) or result.get('turnId') != turn_id:
        raise DirectSendError(a, turn_id, 'steer', 'unknown', reason, outcome='delivery_unknown', retrySafe=False,
                              advice='Inspect the target turn before retrying or queueing to avoid duplicate input.')
    out(dict(threadId=a.thread, turnId=turn_id, mode='steered', delivery='accepted',
             **getattr(a, 'via_info', {})))


def direct_outcome(c, thread_id, turn):
    """Outcome fields for a turn we ran ourselves (turn/completed carries items, so counts are real)."""
    full = turn if turn.get('items') else (full_turn_by_id(c, thread_id, turn.get('id')) or turn)
    oc = outcome.classify(full, time.time(), None)
    return {k: oc[k] for k in ('outcome', 'retrySafe', 'advice', 'commandsRun', 'errorKind', 'httpStatus',
                               'errorSummary', 'scene') if k in oc}


def norm_text(s):
    return (s or '').replace('\r\n', '\n').replace('\r', '\n').strip()


def user_text(turn):
    users = [i for i in (turn.get('items') or []) if i.get('type') == 'userMessage']
    if not users:
        return None
    return '\n'.join(p.get('text') or '' for p in (users[0].get('content') or []) if p.get('type') == 'text')


def checked(c, thread_id, turn, sent):
    """delivery_check for a direct turn; turn/completed carries no userMessage, so look the turn up."""
    d = delivery_check(turn, sent)
    if d.get('promptCheck') == 'unavailable':
        hit = [t for t in (recent_turns(c, thread_id, limit=3, view='full') or []) if t.get('id') == turn.get('id')]
        if hit:
            d = delivery_check(hit[0], sent)
    return d


def delivery_check(turn, sent):
    """Compare the userMessage text Codex actually received with what was sent."""
    if sent is None:
        return {}
    got = user_text(turn)
    if got is None:
        return {'promptCheck': 'unavailable'}
    ok = norm_text(got) == norm_text(sent)
    res = {'promptCheck': 'ok' if ok else 'MISMATCH', 'promptTruncated': not ok,
           'sentPromptChars': len(norm_text(sent)), 'deliveredPromptChars': len(norm_text(got))}
    if not ok:
        res['deliveredPromptTail'] = norm_text(got)[-120:]
        res['advice'] = ('Prompt truncated: Codex received %d of %d characters. Tell the user, then re-send with --via-file '
                         '(full text in a file, one-line message) or split it into several messages.'
                         % (len(norm_text(got)), len(norm_text(sent))))
        res['promptWarning'] = res['advice']
    return res


VIA_FILE_DIR_ENV = 'CODEX_VIA_FILE_DIR'
END_MARKER_TAIL = '\n[END OF PROMPT FILE]\n'


def stage_via_file(a, text):
    """--via-file: write the full prompt to a UTF-8 file and replace the message with a short fixed instruction.
    Returns (short_message, info). The directory must be readable by Codex (WSL projects: a /mnt/... path under
    the shared folder); pass --via-dir DIR or set CODEX_VIA_FILE_DIR."""
    import hashlib as _h
    d = getattr(a, 'via_dir', None) or os.environ.get(VIA_FILE_DIR_ENV) or os.path.join(os.getcwd(), 'codex-prompts')
    os.makedirs(d, exist_ok=True)
    digest = _h.sha1(text.encode('utf-8')).hexdigest()[:10]
    name = 'prompt-%s-%s.md' % (time.strftime('%Y%m%d-%H%M%S'), digest)
    path = os.path.abspath(os.path.join(d, name))
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    shown = getattr(a, 'via_path_as', None) or path
    chars = len(text)
    msg = ('Task instructions are in the UTF-8 file %s (%d characters, sha1 prefix %s, ends with the marker line '
           '"[END OF PROMPT FILE]"). Read the whole file first (verify the marker is the last line), then carry '
           'it out exactly as written. If you cannot read the file or the marker is missing, reply with that '
           'problem and do not guess.' % (shown, chars + len('\n[END OF PROMPT FILE]\n'), digest))
    with open(path, 'a', encoding='utf-8', newline='\n') as f:
        f.write('\n[END OF PROMPT FILE]\n')
    with open(path, 'rb') as f:
        back = f.read().decode('utf-8')
    ok_back = back == text + END_MARKER_TAIL
    return msg, {'viaFileWriteCheck': 'ok' if ok_back else 'MISMATCH', 'viaFile': path, 'viaFileAs': shown, 'viaFileChars': chars, 'viaFileSha1Prefix': digest,
                 'viaFileNote': 'the message Codex receives is a one-line instruction; the full prompt is in the file'}


def resolve_prompt(a):
    """Prompt from --prompt-file (UTF-8), from stdin when the argument is '-', or from the argument."""
    pf = getattr(a, 'prompt_file', None)
    if pf:
        if getattr(a, 'prompt', None) not in (None, ''):
            sys.exit('give either PROMPT or --prompt-file, not both')
        with open(pf, encoding='utf-8-sig') as f:
            text = f.read()
    elif getattr(a, 'prompt', None) == '-':
        text = sys.stdin.buffer.read().decode('utf-8-sig')
    else:
        text = getattr(a, 'prompt', None)
    if not text or not text.strip():
        sys.exit('empty prompt: pass PROMPT, --prompt-file FILE, or - for stdin')
    a.full_prompt = text
    a.via_info = {}
    if getattr(a, 'via_file', False):
        text, a.via_info = stage_via_file(a, text)
    elif len(text) > LONG_PROMPT_WARN:
        a.via_info = {'longPromptNote': 'prompt is %d chars; if it is cut off or must survive an interrupted caller, '
                                        'use --via-file' % len(text)}
    return text


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    out_help = 'write the JSON result to this UTF-8 file and print only its path and size'
    ap.add_argument('--owner', default=os.environ.get('CODEX_CONTROL_OWNER'), help='shared app-server endpoint: daemon or ws://127.0.0.1:PORT')
    ap.add_argument('--out', default=None, help=out_help)
    ap.add_argument('--items', action='store_true', default=False, help='include the full item type/id list')
    ap.add_argument('--stall-seconds', type=int, default=None,
                    help='idle seconds before an unfinished turn with no running item is called stalled (default 900, env CODEX_STALL_SECONDS)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add(name, *flags, **kw):
        sp = sub.add_parser(name)
        sp.add_argument('--owner', default=argparse.SUPPRESS)
        sp.add_argument('--out', default=argparse.SUPPRESS, help=out_help)
        sp.add_argument('--items', action='store_true', default=argparse.SUPPRESS)
        sp.add_argument('--stall-seconds', type=int, default=argparse.SUPPRESS)
        for f in flags:
            if isinstance(f, tuple):
                sp.add_argument(*f[0], **f[1])
            else:
                sp.add_argument(f)
        return sp

    appr = [(('--approve-commands',), {'action': 'store_true'}), (('--approve-edits',), {'action': 'store_true'})]
    model = [(('--model',), {}), (('--effort',), {}), (('--cwd',), {})]
    tmo = [(('--timeout',), {'type': int, 'default': 1800})]

    add('models')
    add('threads', (('--limit',), {'type': int, 'default': 20}), (('--search',), {}), (('--cwd',), {}), (('--archived',), {'action': 'store_true'}))
    add('read', 'thread', (('--turns',), {'action': 'store_true'}), (('--summary',), {'action': 'store_true'}),
        (('--last',), {'type': int}))
    add('wait', 'thread', (('--timeout',), {'type': int, 'default': 1800}), (('--interval',), {'type': int, 'default': 10}),
        (('--after',), {'metavar': 'TURN_ID'}))
    prm = [(('prompt',), {'nargs': '?'}), (('--prompt-file',), {'metavar': 'FILE'}),
           (('--via-file',), {'action': 'store_true'}), (('--via-dir',), {'metavar': 'DIR'}),
           (('--via-path-as',), {'metavar': 'PATH', 'help': 'path Codex should read (e.g. the /mnt/... form)'})]
    add('new', *prm, (('--sandbox',), {'default': 'read-only'}), (('--approval',), {'default': 'never'}),
        (('--ephemeral',), {'action': 'store_true'}), (('--name',), {}), *model, *appr, *tmo)
    add('send', 'thread', *prm, (('--sandbox',), {}),
        (('--mode',), {'choices': ['auto', 'direct', 'queue', 'steer', 'now'], 'default': 'auto'}),
        (('--wait',), {'dest': 'wait', 'action': 'store_true', 'default': True}),
        (('--no-wait',), {'dest': 'wait', 'action': 'store_false'}),
        (('--interval',), {'type': int, 'default': 10}), (('--queue-grace',), {'type': int, 'default': 180}), *model, *appr, *tmo)
    add('state', 'thread')
    add('queue-list', 'thread', (('--full',), {'action': 'store_true'}))
    add('queue-delete', 'thread', 'queued_id')
    add('queue-front', 'thread', 'queued_id')
    add('queue', 'thread', *prm, (('--front',), {'action': 'store_true'}), (('--queue-grace',), {'type': int, 'default': 180}), (('--wait',), {'dest': 'wait', 'action': 'store_true', 'default': False}),
        (('--interval',), {'type': int, 'default': 10}), *tmo)
    add('steer', 'thread', 'turn_id', *prm)
    add('interrupt', 'thread', 'turn_id')
    rv = add('review', 'thread', (('--uncommitted',), {'action': 'store_true'}), (('--base',), {}), (('--commit',), {}), *tmo)
    add('rename', 'thread', 'name')
    add('archive', 'thread')
    add('unarchive', 'thread')
    add('delete', 'thread', (('--yes',), {'action': 'store_true'}))
    add('fork', 'thread', (('--cwd',), {}))
    add('compact', 'thread')
    add('shell', 'thread', 'command', (('--timeout-ms',), {'type': int}))
    add('config')
    add('mcp')
    add('skills', (('--cwd',), {}))
    add('rpc', 'method', (('params',), {'nargs': '?', 'default': '{}'}))

    args = ap.parse_args()
    global OUT_FILE, SHOW_ITEMS, STALL_OVERRIDE
    SHOW_ITEMS = bool(args.items)
    STALL_OVERRIDE = args.stall_seconds
    OUT_FILE = os.path.abspath(args.out) if args.out else None
    if args.cmd in ('new', 'send', 'queue', 'steer'):
        args.prompt = resolve_prompt(args)
    try:
        opts = dict(approval_handler=make_handler(args), experimental=True)
        endpoint = args.owner
        c = None
        if not endpoint and (getattr(args, 'mode', '') in ('auto', 'direct', 'now', 'steer') or args.cmd in ('steer', 'interrupt')):
            try:
                c = CodexRpc(endpoint='daemon', **opts)
            except (RpcError, OSError):
                pass  # No mutation has been attempted during the connection probe.
        with c or CodexRpc(endpoint=endpoint, **opts) as client:
            run(client, args)
    except DirectSendError as exc:
        out(exc.details)
        sys.exit(3)
    except TurnTimeout as exc:
        out(dict(error=str(exc), **exc.details))
        sys.exit(2)
    except (RpcError, OSError) as exc:
        out({'error': str(exc)})
        sys.exit(1)


def writer_lock_held(thread_id):
    """True when another process holds the thread (its writer lock file cannot be opened), False when no one does
    (no lock file), None when it cannot be determined. The lock file disappears when the owner exits."""
    p = os.path.join(CODEX_HOME, 'thread-writer-locks', '%s.lock' % thread_id)
    if not os.path.isfile(p):
        return False
    try:
        with open(p, 'rb') as f:
            f.read(1)
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def control_blocked(c, thread_id, action):
    """Result dict when interrupt/steer cannot reach the thread from this process, else None."""
    held = writer_lock_held(thread_id)
    if held is False:
        # nobody holds it: a failed call below will say thread_not_loaded; let the caller try
        return None
    v = outcome.owner_verdict(held, desktop_alive(), action)
    return dict(threadId=thread_id, action=action, latestTurn=latest_turn(c, thread_id), writerLockHeld=held, **v)


def control_call(c, thread_id, action, method, params):
    """interrupt/steer with a clear verdict instead of a bare `thread not found`."""
    blocked = None if c.shared else control_blocked(c, thread_id, action)
    if blocked:
        out(blocked)
        sys.exit(3)
    try:
        out(c.call(method, params))
    except RpcError as e:
        if 'thread not found' in str(e).lower():
            v = outcome.owner_verdict(writer_lock_held(thread_id), desktop_alive(), action)
            out(dict(threadId=thread_id, action=action, latestTurn=latest_turn(c, thread_id), rpcError=str(e)[:200], **v))
            sys.exit(3)
        raise


def run(c, a):
    cmd = a.cmd
    if cmd == 'models':
        r = c.call('model/list', {})
        out([{'id': m.get('id'), 'hidden': m.get('hidden'),
              'efforts': [e.get('reasoningEffort') for e in m.get('supportedReasoningEfforts', [])]}
             for m in r.get('data', [])])
    elif cmd == 'threads':
        p = {'limit': a.limit, 'sortKey': 'updated_at', 'sortDirection': 'desc'}
        if a.search:
            p['searchTerm'] = a.search
        if a.archived:
            p['archived'] = True
        if a.cwd:
            p['cwd'] = os.path.abspath(a.cwd)
        r = c.call('thread/list', p)
        out([{'id': t['id'], 'name': t.get('name'), 'preview': t.get('preview'), 'cwd': t.get('cwd'),
              'model': t.get('model'), 'updatedAt': t.get('updatedAt'), 'status': (t.get('status') or {}).get('type'),
              'originator': t.get('originator')} for t in r.get('data', [])])
    elif cmd == 'read':
        want_turns = a.turns or a.summary or a.last is not None
        r = c.call('thread/read', {'threadId': a.thread, 'includeTurns': want_turns}, timeout=180)
        th = r.get('thread') or {}
        if not want_turns:
            out(r)
            return
        turns = th.get('turns') or []
        if a.last is not None:
            turns = turns[-a.last:] if a.last > 0 else []
        meta = {k: th.get(k) for k in ('id', 'name', 'cwd', 'model', 'updatedAt', 'originator', 'path')}
        meta['totalTurns'] = len(th.get('turns') or [])
        if a.summary or a.last is not None:
            out({'thread': meta, 'turns': [summarize_turn_full(t) for t in turns]})
        else:
            th = dict(th, turns=turns)
            out({'thread': th})
    elif cmd == 'wait':
        if a.after:
            base = None if a.after.upper() == 'NONE' else a.after
            out(dict(threadId=a.thread, **wait_for_new_turn(c, a.thread, base, a.timeout, a.interval)))
        else:
            out(wait_for_idle(c, a.thread, a.timeout, a.interval))
    elif cmd == 'new':
        p = {'cwd': os.path.abspath(a.cwd or os.getcwd()), 'sandbox': a.sandbox, 'approvalPolicy': a.approval,
             'ephemeral': a.ephemeral}
        if a.model:
            p['model'] = a.model
        tid = c.call('thread/start', p)['thread']['id']
        if a.name:
            c.call('thread/name/set', {'threadId': tid, 'name': a.name})
        tp = {k: v for k, v in turn_params(a).items() if k != 'cwd'}
        turn = c.run_turn(tid, a.prompt, timeout=a.timeout, **tp)
        out(dict(threadId=tid, **{**summarize_turn(turn), **direct_outcome(c, tid, turn), **checked(c, tid, turn, a.prompt)}))
    elif cmd == 'state':
        state, log, lt = combined_state(c, a.thread)
        out({'threadId': a.thread, 'state': state, 'logState': log, 'latestTurn': lt})
    elif cmd == 'queue-list':
        out({'threadId': a.thread, 'queue': queue_items(c, a.thread, full_text=a.full),
             'note': QUEUE_ORDER_NOTE + ' `text` is a 300-character preview unless --full is given; textChars is the real length.'})
    elif cmd == 'queue-delete':
        c.call('thread/queue/delete', {'threadId': a.thread, 'queuedSubmissionId': a.queued_id})
        out({'threadId': a.thread, 'deleted': a.queued_id, 'queue': queue_items(c, a.thread)})
    elif cmd == 'queue-front':
        order = move_to_front(c, a.thread, a.queued_id)
        out({'threadId': a.thread, 'order': order, 'note': QUEUE_ORDER_NOTE})
    elif cmd == 'queue':
        finish_queued(c, a, None, (latest_turn(c, a.thread) or {}).get('turnId'))
    elif cmd == 'send':
        state, _log, lt0 = combined_state(c, a.thread)
        baseline = (lt0 or {}).get('turnId')
        mode = a.mode
        if mode == 'auto':
            mode = ('steer' if c.shared else 'queue') if state == 'busy' else 'direct'
        elif mode in ('now', 'direct') and lt0 and lt0.get('status') == 'inProgress' and not lt0.get('completedAt'):
            mode = 'steer'
        if mode == 'queue':
            finish_queued(c, a, state, baseline)
            return
        if mode == 'steer':
            if not lt0 or lt0.get('status') not in ('inProgress', 'interrupted') or lt0.get('completedAt'):
                raise RpcError('No running turn identified. Inspect the thread before retrying.')
            steer_now(c, a, lt0['turnId'])
            return
        rp = {'threadId': a.thread}
        if a.sandbox:
            rp['sandbox'] = a.sandbox
        try:
            c.call('thread/resume', rp)
        except RpcError as e:
            if is_writer_conflict(e):
                if a.mode == 'auto':
                    finish_queued(c, a, state, baseline, fallbackReason=str(e)[:300])
                    return
                raise owner_send_error(a, None, 'resume', e) from e
            raise
        turn = c.run_turn(a.thread, a.prompt, timeout=a.timeout, **turn_params(a))
        out(dict(threadId=a.thread, mode='direct', observedState=state, **{**summarize_turn(turn),
                 **direct_outcome(c, a.thread, turn), **checked(c, a.thread, turn, a.prompt)}))
    elif cmd == 'steer':
        steer_now(c, a, a.turn_id)
    elif cmd == 'interrupt':
        control_call(c, a.thread, 'interrupt', 'turn/interrupt', {'threadId': a.thread, 'turnId': a.turn_id})
    elif cmd == 'review':
        if a.uncommitted:
            target = {'type': 'uncommittedChanges'}
        elif a.base:
            target = {'type': 'baseBranch', 'branch': a.base}
        elif a.commit:
            target = {'type': 'commit', 'sha': a.commit}
        else:
            sys.exit('review needs --uncommitted, --base BRANCH or --commit SHA')
        c.call('thread/resume', {'threadId': a.thread})
        turn = c.start_and_wait('review/start', {'threadId': a.thread, 'target': target, 'delivery': 'inline'}, a.timeout)
        thread_id = turn['threadId']
        def review_text(t):
            items = t.get('items') or []
            return next((i['review'] for i in reversed(items) if i.get('type') == 'exitedReviewMode' and i.get('review')), '') or '\n'.join(
                i['text'] for i in items if i.get('type') == 'agentMessage' and i.get('phase') == 'final_answer' and i.get('text'))
        text = review_text(turn)
        if not text:
            text = review_text(full_turn_by_id(c, thread_id, turn['id']) or {})
        out(dict(threadId=thread_id, turnId=turn['id'], status=turn['status'], finalText=text,
                 reviewAvailable=bool(text), error=turn.get('error')))
        if turn['status'] != 'completed' or not text:
            sys.exit(1)
    elif cmd == 'rename':
        out(c.call('thread/name/set', {'threadId': a.thread, 'name': a.name}))
    elif cmd == 'archive':
        out(c.call('thread/archive', {'threadId': a.thread}))
    elif cmd == 'unarchive':
        out(c.call('thread/unarchive', {'threadId': a.thread}))
    elif cmd == 'delete':
        if not a.yes:
            sys.exit('delete is permanent; re-run with --yes after the user confirms')
        out(c.call('thread/delete', {'threadId': a.thread}))
    elif cmd == 'fork':
        p = {'threadId': a.thread}
        if a.cwd:
            p['cwd'] = os.path.abspath(a.cwd)
        out(c.call('thread/fork', p))
    elif cmd == 'compact':
        out(c.call('thread/compact/start', {'threadId': a.thread}))
    elif cmd == 'shell':
        p = {'threadId': a.thread, 'command': a.command}
        if a.timeout_ms:
            p['timeoutMs'] = a.timeout_ms
        out(c.call('thread/shellCommand', p))
    elif cmd == 'config':
        out(c.call('config/read', {}))
    elif cmd == 'mcp':
        out(c.call('mcpServerStatus/list', {}))
    elif cmd == 'skills':
        p = {'cwds': [os.path.abspath(a.cwd)]} if a.cwd else {}
        out(c.call('skills/list', p))
    elif cmd == 'rpc':
        out(c.call(a.method, json.loads(a.params)))


if __name__ == '__main__':
    main()
