"""Unit tests for the queue/wait logic in codex_ctl (no Codex process needed): python -I test_queue_wait.py"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import codex_ctl as cc


class FakeC:
    """Stands in for CodexRpc: thread/turns/list returns the configured turns."""
    def __init__(self, turns=None):
        self.turns = turns or []

    def call(self, method, params=None, timeout=60):
        if method == 'thread/turns/list':
            return {'data': list(self.turns)}
        if method == 'thread/read':
            return {'thread': {'updatedAt': 1}}
        raise AssertionError('unexpected call ' + method)


def user_turn(tid, text, status='completed'):
    return {'id': tid, 'status': status, 'completedAt': 5 if status == 'completed' else None, 'items': [
        {'type': 'userMessage', 'content': [{'type': 'text', 'text': text}]},
        {'type': 'agentMessage', 'text': 'OK', 'phase': 'final_answer'}]}


class QueueWait(unittest.TestCase):
    def test_idle_thread_message_never_started(self):
        c = FakeC([])
        with mock.patch.object(cc, 'queue_db_rows', return_value={'q1': 'hello'}), \
                mock.patch.object(cc, 'busy_snapshot', return_value=None):
            r = cc.wait_for_new_turn(c, 't', None, timeout=30, interval=1, sent='hello', queued_id='q1', grace=1, was_busy=False)
        self.assertEqual(r['outcome'], 'queued_not_started')
        self.assertTrue(r['stillInQueue'])
        self.assertFalse(r['timedOut'])
        self.assertIn('queue-delete', r['advice'])
        self.assertIn('NOT lost', r['advice'])

    def test_no_early_return_while_thread_busy(self):
        c = FakeC([])
        with mock.patch.object(cc, 'queue_db_rows', return_value={'q1': 'hello'}), \
                mock.patch.object(cc, 'busy_snapshot', return_value={'busyTurnId': 'x', 'busyForSec': 5}):
            r = cc.wait_for_new_turn(c, 't', None, timeout=2, interval=1, sent='hello', queued_id='q1', grace=1, was_busy=True)
        self.assertEqual(r['outcome'], 'timeout')

    def test_no_early_return_when_message_left_the_queue(self):
        c = FakeC([])
        with mock.patch.object(cc, 'queue_db_rows', return_value={}), mock.patch.object(cc, 'busy_snapshot', return_value=None):
            r = cc.wait_for_new_turn(c, 't', None, timeout=2, interval=1, sent='hello', queued_id='q1', grace=1, was_busy=False)
        self.assertEqual(r['outcome'], 'timeout')

    def test_unreadable_queue_db_does_not_claim_not_started(self):
        c = FakeC([])
        with mock.patch.object(cc, 'queue_db_rows', return_value=None), mock.patch.object(cc, 'busy_snapshot', return_value=None):
            r = cc.wait_for_new_turn(c, 't', None, timeout=2, interval=1, sent='hello', queued_id='q1', grace=1, was_busy=False)
        self.assertEqual(r['outcome'], 'timeout')

    def test_started_turn_wins_over_grace(self):
        c = FakeC([user_turn('t2', 'hello')])
        with mock.patch.object(cc, 'queue_db_rows', return_value={'q1': 'hello'}), mock.patch.object(cc, 'busy_snapshot', return_value=None):
            r = cc.wait_for_new_turn(c, 't', 't1', timeout=10, interval=1, sent='hello', queued_id='q1', grace=1, was_busy=False)
        self.assertEqual((r['turnId'], r['promptCheck']), ('t2', 'ok'))


class Truncation(unittest.TestCase):
    LONG = '段落一。\n\n' + '内容' * 1400 + '\n\n结束'

    def test_delivered_truncated_is_reported_with_advice(self):
        sent = self.LONG
        got = sent[:300]
        r = cc.delivery_check(user_turn('t', got), sent)
        self.assertEqual((r['promptCheck'], r['promptTruncated']), ('MISMATCH', True))
        self.assertEqual((r['sentPromptChars'], r['deliveredPromptChars']), (len(sent.strip()), len(got.strip())))
        self.assertIn('--via-file', r['advice'])

    def test_delivered_full_is_ok(self):
        self.assertEqual(cc.delivery_check(user_turn('t', self.LONG), self.LONG)['promptCheck'], 'ok')

    def test_missing_user_message_says_unavailable(self):
        self.assertEqual(cc.delivery_check({'items': []}, 'x')['promptCheck'], 'unavailable')

    def _queue(self, stored):
        c = mock.Mock()
        def add(method, params):
            self.assertEqual(method, 'thread/queue/add')
            return {'queuedSubmission': dict(id='new1', clientUserMessageId=params['clientUserMessageId'],
                                              input=[{'type':'text', 'text':stored}])}
        c.call.side_effect = add
        return cc.queue_message(c, 'thread', self.LONG)

    def test_enqueue_truncation_detected(self):
        r = self._queue(self.LONG[:300])
        self.assertEqual((r['enqueueCheck'], r['promptTruncated']), ('MISMATCH', True))
        self.assertEqual(r['storedPromptChars'], 300)
        self.assertIn('queue-delete', r['advice'])

    def test_enqueue_full_ok(self):
        r = self._queue(self.LONG)
        self.assertEqual((r['enqueueCheck'], r['queuedId']), ('ok', 'new1'))

    def test_enqueue_unverifiable_is_stated(self):
        c = mock.Mock()
        c.call.return_value = {'queuedSubmission': {'id':'other', 'clientUserMessageId':'other'}}
        r = cc.queue_message(c, 'thread', 'x')
        self.assertNotIn('queuedId', r)
        self.assertEqual(r['enqueueCheck'], 'unavailable')
        self.assertIn('could not be verified', r['enqueueNote'])


class ViaFile(unittest.TestCase):
    def test_stage_writes_full_text_and_short_message(self):
        import tempfile
        d = tempfile.mkdtemp()

        class A:
            via_dir = d
            via_path_as = None
        text = '长提示\n' * 1500
        msg, info = cc.stage_via_file(A, text)
        self.assertLess(len(msg), 600)
        self.assertEqual(info['viaFileWriteCheck'], 'ok')
        with open(info['viaFile'], encoding='utf-8') as fp:
            data = fp.read()
        self.assertTrue(data.startswith(text))
        self.assertTrue(data.endswith('[END OF PROMPT FILE]\n'))
        self.assertIn(info['viaFile'], msg)

    def test_via_path_as_is_what_codex_is_told(self):
        import tempfile

        class A:
            via_dir = tempfile.mkdtemp()
            via_path_as = '/mnt/e/x/prompt.md'
        msg, info = cc.stage_via_file(A, 'abc')
        self.assertIn('/mnt/e/x/prompt.md', msg)
        self.assertEqual(info['viaFileAs'], '/mnt/e/x/prompt.md')


class QueueListPreview(unittest.TestCase):
    def test_preview_flags(self):
        class C:
            def call(self, m, p=None, timeout=60):
                return {'data': [{'id': 'a', 'input': [{'type': 'text', 'text': 'x' * 2934}]},
                                 {'id': 'b', 'input': [{'type': 'text', 'text': 'short'}]}]}
        rows = cc.queue_items(C(), 't')
        self.assertEqual((len(rows[0]['text']), rows[0]['textIsPreview'], rows[0]['textChars']), (300, True, 2934))
        self.assertEqual((rows[1]['textIsPreview'], rows[1]['textChars']), (False, 5))
        full = cc.queue_items(C(), 't', full_text=True)
        self.assertEqual((len(full[0]['text']), full[0]['textIsPreview']), (2934, False))


if __name__ == '__main__':
    unittest.main(verbosity=2)
