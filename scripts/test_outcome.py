"""Unit tests for outcome.classify: run with `python -I test_outcome.py`. Cases mirror real turns seen in thread 01a1fe8e."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import outcome as o

NOW = 1_800_000_000


def cmds(n, status='completed', code=0):
    return [{'type': 'commandExecution', 'command': 'cmd%d' % i, 'status': status, 'exitCode': code} for i in range(n)]


def rec(kind, payload, ts):
    from datetime import datetime, timezone
    return {'type': kind, 'payload': payload,
            'timestamp': datetime.fromtimestamp(ts, timezone.utc).isoformat().replace('+00:00', 'Z')}


def done_cmds(n, done_ago=60):
    """Finished commands; the last one completed `done_ago` seconds before NOW."""
    return [{'type': 'commandExecution', 'command': 'cmd%d' % i, 'status': 'completed', 'exitCode': 0,
             'startedAtMs': int((NOW - done_ago - 5) * 1000), 'completedAtMs': int((NOW - done_ago) * 1000)}
            for i in range(n)]


def turn(status, items, err=None, completed=True, started=NOW - 600):
    return {'id': 't1', 'status': status, 'error': err, 'items': items, 'startedAt': started,
            'completedAt': (NOW - 5) if completed else None}


USER = [{'type': 'userMessage', 'content': [{'type': 'text', 'text': 'hi'}]}]
E502 = {'message': 'unexpected status 502 Bad Gateway: CC Switch local proxy failed', 'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': 502}}}
EPOL = {'message': 'The request was rejected by a content policy.', 'codexErrorInfo': 'cyberPolicy'}
EFLAG = {'message': 'This content was flagged for possible cybersecurity risk. If this seems wrong, try rephrasing', 'codexErrorInfo': None}


class T(unittest.TestCase):
    def test_completed(self):
        r = o.classify(turn('completed', USER + cmds(3)), NOW)
        self.assertEqual((r['outcome'], r['retrySafe']), ('completed', False))

    def test_502_not_started(self):
        r = o.classify(turn('failed', USER, E502), NOW)
        self.assertEqual((r['outcome'], r['retrySafe'], r['httpStatus'], r['commandsRun']), ('failed_not_started', True, 502, 0))

    def test_502_midway(self):
        r = o.classify(turn('failed', USER + cmds(30), E502), NOW)
        self.assertEqual((r['outcome'], r['retrySafe'], r['commandsRun']), ('failed_midway', False, 30))
        self.assertEqual(len(r['scene']['lastCommands']), 5)

    def test_policy_after_work(self):
        r = o.classify(turn('failed', USER + cmds(49), EPOL), NOW)
        self.assertEqual((r['outcome'], r['retrySafe'], r['commandsRun']), ('blocked_policy', False, 49))

    def test_policy_by_text_only(self):
        r = o.classify(turn('failed', USER + cmds(5), EFLAG), NOW)
        self.assertEqual(r['outcome'], 'blocked_policy')

    def test_policy_before_any_command_still_blocked(self):
        r = o.classify(turn('failed', USER, EPOL), NOW)
        self.assertEqual((r['outcome'], r['retrySafe']), ('blocked_policy', False))

    def test_interrupted_active_is_running(self):
        r = o.classify(turn('interrupted', USER + cmds(3), completed=False), NOW, thread_updated_at=NOW - 20)
        self.assertEqual(r['outcome'], 'running')
        self.assertEqual(r['runningForSec'], 600)

    def test_interrupted_silent_is_stalled(self):
        # finished items only, quiet well past the 15 min threshold
        r = o.classify(turn('interrupted', USER + done_cmds(3, done_ago=1500), completed=False), NOW, thread_updated_at=NOW - 1500)
        self.assertEqual((r['outcome'], r['idleSec']), ('stalled', 1500))
        self.assertIn('scene', r)

    def test_stall_boundary(self):
        items = USER + done_cmds(2, done_ago=2000)
        lim = o.STALL_SECONDS
        self.assertEqual(o.classify(turn('interrupted', items, completed=False), NOW, NOW - (lim - 1))['outcome'], 'running')
        self.assertEqual(o.classify(turn('interrupted', items, completed=False), NOW, NOW - lim)['outcome'], 'stalled')

    def test_default_threshold_is_15_minutes(self):
        self.assertEqual(o.STALL_SECONDS, 900)

    def test_threshold_is_adjustable(self):
        items = USER + done_cmds(2, done_ago=2000)
        t = turn('interrupted', items, completed=False)
        self.assertEqual(o.classify(t, NOW, NOW - 400, stall_seconds=300)['outcome'], 'stalled')
        self.assertEqual(o.classify(t, NOW, NOW - 400, stall_seconds=3600)['outcome'], 'running')

    def test_long_single_command_30min_is_running(self):
        """One command running for 30 min, thread.updatedAt not advancing: must be running, never stalled."""
        run = [{'type': 'commandExecution', 'command': 'long-sim.exe --all', 'status': 'inProgress',
                'startedAtMs': int((NOW - 1800) * 1000)}]
        r = o.classify(turn('interrupted', USER + run, completed=False, started=NOW - 2000), NOW, thread_updated_at=NOW - 1800)
        self.assertEqual(r['outcome'], 'running')
        self.assertEqual(r['runningItem']['runningForSec'], 1800)
        self.assertIn('long-sim.exe', r['runningItem']['summary'])
        self.assertEqual(r['idleSec'], 1800)

    def test_in_progress_turn_with_running_command_even_with_owner_gone_flag_unset(self):
        run = [{'type': 'commandExecution', 'command': 'x', 'status': 'inProgress', 'startedAtMs': int((NOW - 4000) * 1000)}]
        r = o.classify(turn('inProgress', USER + run, completed=False), NOW, NOW - 4000)
        self.assertEqual(r['outcome'], 'running')

    def test_items_not_loaded_prefers_running(self):
        t = turn('interrupted', [], completed=False)
        t['itemsView'] = 'notLoaded'
        r = o.classify(t, NOW, thread_updated_at=NOW - 5000)
        self.assertEqual(r['outcome'], 'running')
        self.assertEqual(r['idleSec'], 5000)

    def test_last_item_finished_long_ago_is_stalled(self):
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=3000), completed=False), NOW, NOW - 3000)
        self.assertEqual(r['outcome'], 'stalled')

    def test_recent_item_but_old_thread_clock_is_running(self):
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=30), completed=False), NOW, NOW - 3000)
        self.assertEqual(r['outcome'], 'running')

    def test_owner_gone_is_stalled_early(self):
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=200), completed=False), NOW, NOW - 200, owner_alive=False)
        self.assertEqual((r['outcome'], r.get('ownerGone')), ('stalled', True))

    def test_inflight_call_from_rollout_keeps_running(self):
        """thread/turns/list shows no inProgress item, but the rollout has a call with no output for 30 min."""
        recs = [rec('event_msg', {'type': 'task_started'}, NOW - 2000),
                rec('response_item', {'type': 'function_call', 'call_id': 'a', 'name': 'exec_command',
                                      'arguments': '{"cmd":"mem-check --full"}'}, NOW - 1800)]
        fl = o.inflight_from_records(recs, NOW)
        self.assertEqual(len(fl), 1)
        self.assertEqual((fl[0]['runningForSec'], fl[0]['type']), (1800, 'commandExecution'))
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=1900), completed=False), NOW, NOW - 1800, inflight=fl)
        self.assertEqual(r['outcome'], 'running')
        self.assertEqual(r['runningItem']['runningForSec'], 1800)
        self.assertIn('mem-check', r['runningItem']['summary'])

    def test_same_turn_without_inflight_would_be_stalled(self):
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=1900), completed=False), NOW, NOW - 1800, inflight=[])
        self.assertEqual(r['outcome'], 'stalled')

    def test_inflight_matched_by_output_is_not_inflight(self):
        recs = [rec('event_msg', {'type': 'task_started'}, NOW - 100),
                rec('response_item', {'type': 'function_call', 'call_id': 'a', 'name': 'exec_command', 'arguments': 'x'}, NOW - 90),
                rec('response_item', {'type': 'function_call_output', 'call_id': 'a'}, NOW - 80)]
        self.assertEqual(o.inflight_from_records(recs, NOW), [])

    def test_inflight_only_counts_newest_turn(self):
        recs = [rec('event_msg', {'type': 'task_started'}, NOW - 5000),
                rec('response_item', {'type': 'function_call', 'call_id': 'old', 'name': 'exec_command', 'arguments': 'x'}, NOW - 4900),
                rec('event_msg', {'type': 'task_started'}, NOW - 100)]
        self.assertEqual(o.inflight_from_records(recs, NOW), [])

    def test_inflight_leftover_older_than_max_is_ignored(self):
        recs = [rec('event_msg', {'type': 'task_started'}, NOW - 90000),
                rec('response_item', {'type': 'function_call', 'call_id': 'a', 'name': 'exec_command', 'arguments': 'x'}, NOW - 80000)]
        self.assertEqual(o.inflight_from_records(recs, NOW), [])
        self.assertEqual(len(o.inflight_from_records(recs, NOW, max_seconds=100000)), 1)

    def test_owner_gone_beats_inflight(self):
        fl = [{'type': 'commandExecution', 'summary': 'x', 'runningForSec': 600}]
        r = o.classify(turn('interrupted', USER, completed=False), NOW, NOW - 600, owner_alive=False, inflight=fl)
        self.assertEqual(r['outcome'], 'stalled')

    def test_owner_verdict_desktop(self):
        v = o.owner_verdict(True, True, 'interrupt')
        self.assertEqual((v['outcome'], v['canControlFromHere']), ('owner_is_desktop', False))
        self.assertIn('Stop', v['advice'])
        self.assertIn('only runs after the current turn ends', v['advice'])

    def test_owner_verdict_other_process_when_desktop_not_running(self):
        self.assertEqual(o.owner_verdict(True, False, 'steer')['outcome'], 'owner_is_other_process')

    def test_owner_verdict_desktop_when_running_state_unknown(self):
        self.assertEqual(o.owner_verdict(True, None, 'steer')['outcome'], 'owner_is_desktop')

    def test_owner_verdict_not_loaded(self):
        v = o.owner_verdict(False, True, 'interrupt')
        self.assertEqual(v['outcome'], 'thread_not_loaded')
        self.assertFalse(v['ownerInferred'])

    def test_owner_verdict_unknown(self):
        self.assertEqual(o.owner_verdict(None, None, 'interrupt')['outcome'], 'owner_unknown')

    def test_owner_gone_does_not_override_fresh_activity(self):
        r = o.classify(turn('interrupted', USER + done_cmds(2, done_ago=10), completed=False), NOW, NOW - 10, owner_alive=False)
        self.assertEqual(r['outcome'], 'running')

    def test_interrupted_finished(self):
        r = o.classify(turn('interrupted', USER + cmds(2), completed=True), NOW)
        self.assertEqual(r['outcome'], 'interrupted')

    def test_inprogress_running(self):
        r = o.classify(turn('inProgress', USER, completed=False), NOW, NOW - 3)
        self.assertEqual(r['outcome'], 'running')

    def test_no_thread_updated_does_not_claim_stalled(self):
        r = o.classify(turn('interrupted', USER, completed=False), NOW, None)
        self.assertEqual(r['outcome'], 'running')

    def test_note_for_delivered_then_failed(self):
        r = o.classify(turn('failed', USER + cmds(4), E502), NOW)
        self.assertIn('WAS delivered', o.delivered_failed_note(r))
        self.assertIsNone(o.delivered_failed_note(o.classify(turn('completed', USER), NOW)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
