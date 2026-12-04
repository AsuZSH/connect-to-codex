"""Classify a Codex turn into an actionable outcome. Pure functions over thread/turns/list data (unit-testable).

outcome values:
  completed            finished normally
  failed_not_started   failed and no command/file change ran (typically upstream 5xx): safe to re-send as is
  failed_midway        failed after work began: partial changes may exist, do not blindly re-send
  blocked_policy       content-policy block (codexErrorInfo cyberPolicy / cyber flag): do not re-send as is
  interrupted          interrupted and finished (has completedAt) or stopped by a person
  running              in progress (or interrupted without completedAt but still showing activity)
  stalled              interrupted/in progress with no completedAt and no activity for STALL_SECONDS
  timeout              (set by the callers) waiting ended before the turn finished
"""
import json
import os
import time

# A turn is only `stalled` with evidence it stopped. Long single commands (minutes to an hour) are normal and keep
# thread.updatedAt still, so the idle threshold is generous (15 min) and adjustable: CODEX_STALL_SECONDS or --stall-seconds.
STALL_SECONDS = int(os.environ.get('CODEX_STALL_SECONDS') or 900)
OWNER_GONE_MIN_IDLE = 120
WORK_TYPES = ('commandExecution', 'fileChange', 'mcpToolCall', 'dynamicToolCall', 'webSearch')
ACTIVE_TYPES = ('commandExecution', 'fileChange', 'mcpToolCall', 'dynamicToolCall', 'collabAgentToolCall')


def active_items(items):
    """Items that are executing right now (status inProgress)."""
    return [i for i in items or [] if i.get('type') in ACTIVE_TYPES and i.get('status') == 'inProgress']


def describe_item(i, now):
    started = i.get('startedAtMs')
    label = i.get('command') or ('%s/%s' % (i.get('server') or '', i.get('tool')) if i.get('tool') else '') or i.get('type')
    return {'type': i.get('type'), 'summary': str(label)[:160],
            'runningForSec': int(now - started / 1000) if started else None}


INFLIGHT_MAX_SECONDS = int(os.environ.get('CODEX_INFLIGHT_MAX_SECONDS') or 21600)


def _ts(s):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except Exception:
        return None


def inflight_from_records(records, now=None, max_seconds=None):
    """Tool calls of the newest turn that have no output yet, from rollout records (dicts with type/payload/timestamp).
    thread/turns/list only lists items once they finish, so this is the evidence that a command is still executing.
    Calls older than max_seconds (default 6 h, CODEX_INFLIGHT_MAX_SECONDS) are ignored as leftovers of a dead turn."""
    now = now or time.time()
    limit = max_seconds or INFLIGHT_MAX_SECONDS
    start = 0
    for n, d in enumerate(records):
        pl = d.get('payload') or {}
        if d.get('type') == 'event_msg' and pl.get('type') == 'task_started':
            start = n
    calls, outs = {}, set()
    for d in records[start:]:
        pl = d.get('payload') or {}
        t = pl.get('type')
        if d.get('type') != 'response_item':
            continue
        if t in ('function_call', 'custom_tool_call', 'local_shell_call'):
            calls[pl.get('call_id') or pl.get('id')] = (d.get('timestamp'), pl.get('name') or t,
                                                        str(pl.get('arguments') or pl.get('input') or pl.get('action') or ''))
        elif t in ('function_call_output', 'custom_tool_call_output', 'local_shell_call_output'):
            outs.add(pl.get('call_id') or pl.get('id'))
    res = []
    for cid, (ts, name, args) in calls.items():
        if cid in outs:
            continue
        t0 = _ts(ts)
        age = int(now - t0) if t0 else None
        if age is not None and age > limit:
            continue
        res.append({'type': 'commandExecution' if 'exec' in name or 'shell' in name else 'toolCall', 'name': name,
                    'summary': args.replace('\n', ' ')[:160], 'runningForSec': age, 'source': 'rollout'})
    return res


def _info(err):
    """Normalise error.codexErrorInfo to (kind, http_status)."""
    info = (err or {}).get('codexErrorInfo')
    if isinstance(info, str):
        return info, None
    if isinstance(info, dict) and info:
        kind = next(iter(info))
        v = info[kind]
        status = v.get('httpStatusCode') if isinstance(v, dict) else None
        return kind, status
    return None, None


def one_line(err, limit=160):
    msg = ((err or {}).get('message') or '').strip().replace('\n', ' ')
    return msg if len(msg) <= limit else msg[:limit] + '...'


def counts(items):
    c = {}
    for i in items or []:
        c[i.get('type')] = c.get(i.get('type'), 0) + 1
    return c


def work_done(items):
    return sum(1 for i in items or [] if i.get('type') in WORK_TYPES)


def scene(turn, last_cmds=5, text_chars=400):
    """Field summary of where a turn stopped: last commands with exit codes and the last agent message."""
    items = turn.get('items') or []
    cmds = [{'command': (i.get('command') or '')[:160], 'exitCode': i.get('exitCode'), 'status': i.get('status')}
            for i in items if i.get('type') == 'commandExecution']
    msgs = [i.get('text') or '' for i in items if i.get('type') == 'agentMessage' and i.get('text')]
    last = msgs[-1] if msgs else ''
    return {'lastCommands': cmds[-last_cmds:], 'lastAgentMessage': last[:text_chars] + ('...' if len(last) > text_chars else '')}


def classify(turn, now=None, thread_updated_at=None, owner_alive=None, stall_seconds=None, inflight=None):
    """Return the outcome dict for one turn (items must be loaded for command counts).
    owner_alive: False when the process that owns the thread (desktop app) is known to be gone, else None.
    inflight: tool calls without output yet (see inflight_from_records); counts as a running item."""
    now = now or time.time()
    limit = stall_seconds or STALL_SECONDS
    st = turn.get('status')
    err = turn.get('error')
    items = turn.get('items') or []
    n_work = work_done(items)
    n_cmd = sum(1 for i in items if i.get('type') == 'commandExecution')
    kind, http = _info(err)
    msg_low = ((err or {}).get('message') or '').lower()
    started = turn.get('startedAt')
    res = {'turnId': turn.get('id'), 'turnStatus': st, 'itemCounts': counts(items), 'commandsRun': n_cmd,
           'errorKind': kind, 'httpStatus': http, 'errorSummary': one_line(err) if err else None,
           'runningForSec': int(now - started) if started and not turn.get('completedAt') else None}

    if st == 'completed':
        res.update(outcome='completed', retrySafe=False, advice='Finished normally.')
    elif st == 'failed':
        if kind == 'cyberPolicy' or 'content policy' in msg_low or 'flagged for possible cybersecurity' in msg_low:
            res.update(outcome='blocked_policy', retrySafe=False,
                       advice=('Blocked by the content policy after %d command(s). Do not re-send unchanged: rephrase, '
                               'split into smaller tasks, or hand it to the user.' % n_cmd))
        elif n_work == 0 and (not items or turn.get('itemsView', 'full') != 'full'
                              or any(i.get('type') not in ('userMessage', 'agentMessage', 'reasoning', 'plan') for i in items)):
            res.update(outcome='failed_work_unknown', retrySafe=False,
                       advice='Execution history is incomplete or includes unclassified actions. Inspect before retrying.')
        elif n_work == 0:
            res.update(outcome='failed_not_started', retrySafe=True,
                       advice=('Failed before any command ran%s. Safe to re-send unchanged after a short delay '
                               '(retry a few times at most).' % (' (HTTP %s)' % http if http else '')))
        else:
            res.update(outcome='failed_midway', retrySafe=False,
                       advice=('Failed after %d command(s): partial changes may exist. Read lastCommands/lastAgentMessage, '
                               'then send a continuation: "Continue; do not redo the parts already done."' % n_cmd))
        res['scene'] = scene(turn)
    elif st in ('interrupted', 'inProgress') and not turn.get('completedAt'):
        idle = max(0, int(now - thread_updated_at)) if thread_updated_at else None
        res['idleSec'] = idle
        loaded = bool(items) and turn.get('itemsView') != 'notLoaded'
        act = active_items(items)
        gone = owner_alive is False and idle is not None and idle >= OWNER_GONE_MIN_IDLE
        if gone:
            res.update(outcome='stalled', retrySafe=False, ownerGone=True,
                       advice=('The desktop app that owns this thread is no longer running and the turn never finished '
                               '(idle %ds). Ask the user before re-sending.' % idle))
            res['scene'] = scene(turn)
        elif act or inflight:
            ri = describe_item(act[-1], now) if act else inflight[-1]
            res['runningItem'] = ri
            res.update(outcome='running', retrySafe=False,
                       advice=('Not stalled: a %s has been running for %s s (%s). Long commands are normal; keep waiting.'
                               % (ri['type'], ri['runningForSec'], ri['summary'][:80])))
        elif not loaded:
            res.update(outcome='running', retrySafe=False,
                       advice='Item status unavailable, so not judged stalled. Keep waiting (idleSec shows the silence).')
        else:
            last = items[-1]
            done_ms = last.get('completedAtMs')
            quiet = int(now - done_ms / 1000) if done_ms else idle
            if idle is not None and idle >= limit and quiet is not None and quiet >= limit:
                res.update(outcome='stalled', retrySafe=False,
                           advice=('No item in progress, and no activity for %ds (threshold %ds): the turn stopped without '
                                   'finishing (stopped in the desktop app, or the app closed). Ask the user before '
                                   're-sending; do not keep waiting.' % (idle, limit)))
                res['scene'] = scene(turn)
            else:
                res.update(outcome='running', retrySafe=False,
                           advice='Still active, or between steps (idle %ss of %ss). Keep waiting.' % (idle, limit))
    elif st == 'interrupted':
        res.update(outcome='interrupted', retrySafe=False, advice='Interrupted. Read the scene, then decide.')
        res['scene'] = scene(turn)
    else:
        res.update(outcome='unknown', retrySafe=False, advice='Unrecognised turn status %r.' % st)
    return res


def owner_verdict(lock_held, desktop_running, action):
    """What an interrupt/steer attempt can honestly report. lock_held: True/False/None from the thread writer lock.
    A standalone app-server can only control threads it loaded itself; another process that holds the thread
    (usually the desktop app, whose app-server is a private stdio child) cannot be reached from outside."""
    if lock_held:
        who = 'owner_is_other_process' if desktop_running is False else 'owner_is_desktop'
    else:
        who = 'thread_not_loaded' if lock_held is False else 'owner_unknown'
    if action == 'interrupt':
        advice = ('Use interrupt on the owning server. If the desktop chat shows the turn running, '
                  'ask the user to press Stop there. A queued message only runs after the current turn ends.')
    else:
        advice = ('Connect to the owning server with --owner. For a private desktop chat, use the '
                  'host-provided send_message_to_thread when available and authorized. Otherwise ask the '
                  'user to send the follow-up in that chat. Use queue only if later delivery is acceptable.')
    return dict(outcome=who, ownerInferred=bool(lock_held), retrySafe=False, canControlFromHere=False,
                advice=advice)


def delivered_failed_note(res):
    """Extra explanation for a queued message that was delivered but whose turn then failed."""
    if res.get('outcome') in ('failed_midway', 'blocked_policy', 'interrupted', 'stalled'):
        return 'Your message WAS delivered and Codex started executing it, but the turn ended as %s.' % res['outcome']
    if res.get('outcome') == 'failed_not_started':
        return 'Your message was delivered but the turn failed before running anything; nothing was changed.'
    return None
