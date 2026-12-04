import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import automations
import codex_ctl as ctl
import outcome
from codex_rpc import CodexRpc, RpcError, TurnTimeout


class Repairs(unittest.TestCase):
    def test_automation_edits_only_top_level_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'automation.toml')
            old = 'prompt = """example\r\nstatus = "ACTIVE"\r\n"""\r\nstatus = "ACTIVE" # real\r\n'
            path.write_bytes(old.encode())
            automations.change_status(str(path), old, 'PAUSED')
            data = path.read_bytes().decode()
            self.assertEqual(automations.parse(data)['prompt'], automations.parse(old)['prompt'])
            self.assertEqual(automations.parse(data)['status'], 'PAUSED')
            self.assertEqual(path.with_suffix('.toml.bak').read_bytes(), old.encode())

    def test_no_retry_without_full_history(self):
        for view in ('summary', 'notLoaded'):
            result = outcome.classify(dict(status='failed', itemsView=view, items=[]))
            self.assertFalse(result['retrySafe'])

    def test_busy_now_is_acknowledged_in_same_turn(self):
        client = Mock(shared=True)
        client.call.return_value = {'turnId':'u'}
        args = SimpleNamespace(cmd='send', mode='now', thread='t', prompt='p')
        with patch.object(ctl, 'combined_state', return_value=('busy', '', {'turnId':'u','status':'inProgress'})), patch.object(ctl, 'out') as output:
            ctl.run(client, args)
        client.call.assert_called_once_with('turn/steer', {'threadId':'t','expectedTurnId':'u','input':[{'type':'text','text':'p'}]})
        self.assertEqual(output.call_args.args[0]['mode'], 'steered')

    def test_steer_rejection_is_never_replayed(self):
        client = Mock(shared=True)
        client.call.side_effect = RpcError('turn changed')
        args = SimpleNamespace(cmd='send', mode='now', thread='t', prompt='p')
        with patch.object(ctl, 'combined_state', return_value=('busy','',{'turnId':'u','status':'inProgress'})), self.assertRaises(RpcError):
            ctl.run(client, args)
        self.assertEqual(client.call.call_count, 1)

    def test_refused_resume_routes_only_auto_to_queue(self):
        error = ctl.RpcRejected('thread/resume', {'message': 'Thread already has an active writer'})
        for mode in ('now', 'direct', 'auto'):
            client = Mock(shared=False)
            client.call.side_effect = error
            args = SimpleNamespace(cmd='send', mode=mode, thread='t', sandbox=None, prompt='p')
            with self.subTest(mode=mode), patch.object(ctl, 'combined_state', return_value=('idle', '', None)), patch.object(ctl, 'finish_queued') as queue, patch.object(ctl, 'writer_lock_held', return_value=True), patch.object(ctl, 'desktop_alive', return_value=True):
                if mode == 'auto':
                    ctl.run(client, args)
                    queue.assert_called_once()
                else:
                    with self.assertRaises(ctl.DirectSendError) as caught:
                        ctl.run(client, args)
                    details = caught.exception.details
                    self.assertEqual((details['phase'], details['delivery'], details['outcome']),
                                     ('resume', 'not_sent', 'owner_is_desktop'))
                    self.assertTrue(details['ownerInferred'])
                    self.assertIn('send_message_to_thread', details['advice'])
                    queue.assert_not_called()
                client.call.assert_called_once_with('thread/resume', {'threadId': 't'})
                client.run_turn.assert_not_called()

    def test_unrelated_writer_errors_do_not_trigger_queue(self):
        for error in (ctl.RpcRejected('thread/resume', {'message': 'writer storage failure'}),
                      RpcError('already has an active writer')):
            self.assertFalse(ctl.is_writer_conflict(error))

    def test_steer_failure_distinguishes_refusal_from_missing_receipt(self):
        for response, delivery in ((ctl.RpcRejected('turn/steer', {'message':'thread not found: t'}), 'not_sent'),
                                   (RpcError('connection lost'), 'unknown'), ({'turnId':'other'}, 'unknown'),
                                   (None, 'unknown')):
            client = Mock()
            client.call.side_effect = [response]
            args = SimpleNamespace(cmd='steer', thread='t', turn_id='u', prompt='p')
            with self.subTest(response=response), patch.object(ctl, 'writer_lock_held', return_value=False), self.assertRaises(ctl.DirectSendError) as caught:
                ctl.run(client, args)
            self.assertEqual(caught.exception.details['delivery'], delivery)
            self.assertFalse(caught.exception.details['retrySafe'])
            self.assertEqual(client.call.call_count, 1)

    def test_queue_and_steer_reject_explicit_settings(self):
        for mode in ('queue','steer'):
            for k in ('sandbox','model','cwd','effort','approve_commands','approve_edits'):
                with self.subTest(mode=mode, setting=k), self.assertRaises(RpcError):
                    ctl.reject_inherited_options(SimpleNamespace(**{k:'explicit'}), mode)

    def test_front_uses_confirmed_id_and_waits(self):
        args = SimpleNamespace(thread='t', prompt='p', front=True, wait=True, timeout=1)
        with patch.object(ctl,'busy_snapshot',return_value=None), patch.object(ctl,'queue_message',return_value=dict(queuedId='mine', returncode=0, enqueueCheck='ok')), patch.object(ctl,'move_to_front') as move, patch.object(ctl,'wait_for_new_turn',return_value={'waited':True}) as wait, patch.object(ctl,'out') as output, patch.object(ctl,'emit_progress'):
            ctl.finish_queued(None, args, 'idle', 'baseline')
        move.assert_called_once_with(None,'t','mine')
        self.assertEqual(wait.call_args.kwargs['queued_id'],'mine')
        self.assertTrue(output.call_args.args[0]['frontOfQueue'])

    def test_timeout_does_not_claim_turn_stopped(self):
        for interrupt, expected in (({}, 'acknowledged'), (RpcError('rejected'), 'unconfirmed')):
            client = object.__new__(CodexRpc)
            client.call = Mock(side_effect=[{'turn':{'id':'u','status':'inProgress'}}, interrupt])
            with self.assertRaises(TurnTimeout) as caught:
                client.start_and_wait('turn/start', {'threadId':'t'}, 0)
            self.assertEqual(caught.exception.details['interruptRequest'], expected)
            self.assertEqual(caught.exception.details['finalStatus'], 'unknown')

    def test_review_keeps_early_item_and_ignores_foreign_completion(self):
        client = object.__new__(CodexRpc)
        client.on_event = None
        def start(method, params, timeout):
            client._dispatch({'method':'item/completed', 'params':{'threadId':'t','turnId':'u','item':{'id':'r','type':'exitedReviewMode','review':'finding'}}})
            client._dispatch({'method':'turn/completed', 'params':{'threadId':'other','turn':{'id':'u','status':'failed'}}})
            return {'reviewThreadId':'t','turn':{'id':'u','status':'inProgress'}}
        client.call = start
        client._next = Mock(return_value={'method':'turn/completed','params':{'threadId':'t','turn':{'id':'u','status':'completed','items':[]}}})
        result = client.start_and_wait('review/start',{'threadId':'t'},2)
        self.assertEqual(result['status'],'completed')
        self.assertEqual(result['items'][0]['review'],'finding')

if __name__ == '__main__':
    unittest.main()
