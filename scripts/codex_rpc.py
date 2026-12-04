#!/usr/bin/env python3
"""Minimal JSON-RPC client for a standalone `codex app-server` over stdio.

Usage as a library:
    from codex_rpc import CodexRpc
    with CodexRpc() as c:
        tid = c.call('thread/start', {'cwd': '.', 'sandbox': 'read-only', 'approvalPolicy': 'never'})['thread']['id']
        turn = c.run_turn(tid, 'Reply with exactly: pong')
"""
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time

CLIENT_INFO = {'name': 'claude-codex-control', 'title': 'Claude Codex Control', 'version': '1.0.0'}


class RpcError(RuntimeError):
    pass


class RpcRejected(RpcError):
    """An error response to this request, distinct from a transport failure."""
    def __init__(self, method, error):
        self.message = str(error.get('message', '')) if isinstance(error, dict) else str(error)
        super().__init__('%s: %s' % (method, json.dumps(error, ensure_ascii=False)))


class TurnTimeout(RpcError):
    def __init__(self, thread_id, turn_id, interrupt):
        self.details = dict(threadId=thread_id, turnId=turn_id, timedOut=True,
                            interruptRequest=interrupt, finalStatus='unknown', retrySafe=False)
        super().__init__('Turn timed out. Check its final status before retrying.')


def proxy_socket(proc):
    """Present the CLI's raw, duplex control-socket proxy as a socket for the WebSocket handshake."""
    client, bridge = socket.socketpair()

    def upload():
        try:
            while True:
                chunk = bridge.recv(65536)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[proc.stdin.write(view):]
        except (OSError, ValueError):
            pass
        finally:
            proc.stdin.close()

    def download():
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                bridge.sendall(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                bridge.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            bridge.close()

    for transfer in (upload, download):
        threading.Thread(target=transfer, daemon=True).start()
    return client


class CodexRpc:
    def __init__(self, extra_args=None, approval_handler=None, on_event=None, experimental=False, endpoint=None):
        """approval_handler(method, params) -> response dict; default declines everything."""
        self.approval_handler = approval_handler or default_decline
        self.on_event = on_event
        self._send_errors = (OSError, ValueError)
        self._id = 0
        self._q = queue.Queue()
        self.proc = None
        self.ws = None
        self.shared = bool(endpoint)
        self.events = None
        if endpoint and endpoint != 'daemon' and not endpoint.startswith('ws://'):
            raise RpcError('Use --owner daemon or ws://127.0.0.1:PORT.')
        if not endpoint or endpoint == 'daemon':
            exe = shutil.which('codex') or 'codex'
            argv = [exe]
            if os.name == 'nt' and exe.lower().endswith(('.cmd', '.bat')):
                js = os.path.join(os.path.dirname(exe), 'node_modules', '@openai', 'codex', 'bin', 'codex.js')
                if shutil.which('node') and os.path.isfile(js):
                    argv = [shutil.which('node'), js]
            cmd = argv + ['app-server'] + (['proxy'] if endpoint else ['--listen', 'stdio://']) + list(extra_args or [])
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0 if endpoint else -1)
        if endpoint:
            from urllib.parse import urlsplit
            url = 'ws://localhost/' if endpoint == 'daemon' else endpoint
            if urlsplit(url).hostname not in ('127.0.0.1', 'localhost', '::1'):
                raise RpcError('Only local owner endpoints are supported.')
            stream = None
            try:
                import websocket
                self._send_errors += (websocket.WebSocketException,)
                if endpoint == 'daemon':
                    stream = proxy_socket(self.proc)
                    stream.settimeout(5)
                self.ws = websocket.create_connection(url, socket=stream, timeout=5, suppress_origin=True,
                                                      http_no_proxy=['127.0.0.1','localhost','::1'], redirect_limit=0)
                self.ws.settimeout(None)
            except Exception as e:
                if stream:
                    stream.close()
                self.close()
                raise RpcError('Cannot connect to owner (requires websocket-client and a running owner endpoint): %s' % e) from e
        threading.Thread(target=self._pump, daemon=True).start()
        init = {'clientInfo': CLIENT_INFO}
        if experimental:
            init['capabilities'] = {'experimentalApi': True}
        try:
            self.call('initialize', init, timeout=8)
            self._send({'method': 'initialized'})
        except Exception:
            self.close()
            raise

    def _pump(self):
        try:
            if self.ws:
                while True:
                    line = self.ws.recv()
                    if not line:
                        break
                    self._q.put(line)
            else:
                for raw in self.proc.stdout:
                    if raw.strip():
                        self._q.put(raw)
        except (OSError, ValueError):
            pass
        except Exception:
            if not self.ws:
                raise
        finally:
            self._q.put(None)

    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False)
        try:
            if self.ws:
                self.ws.send(data)
            else:
                self.proc.stdin.write((data + '\n').encode('utf-8'))
                self.proc.stdin.flush()
        except self._send_errors as e:
            raise RpcError('Connection lost. Delivery is unknown.') from e

    def _next(self, timeout):
        try:
            line = self._q.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            raise RpcError('app-server exited')
        try:
            return json.loads(line)
        except ValueError:
            return {'method': '_nonjson', 'params': {'line': str(line)}}

    def _dispatch(self, msg):
        """Handle server requests (approvals) and forward notifications."""
        if 'method' in msg and 'id' in msg:
            try:
                result = self.approval_handler(msg['method'], msg.get('params') or {})
                self._send({'id': msg['id'], 'result': result})
            except Exception as e:  # never leave the server hanging
                self._send({'id': msg['id'], 'error': {'code': -32603, 'message': str(e)}})
        elif 'method' in msg:
            if self.events is not None and msg['method'] in ('turn/completed', 'item/completed'):
                self.events.append(msg)
            if self.on_event:
                self.on_event(msg)

    def call(self, method, params=None, timeout=60):
        self._id += 1
        rid = self._id
        self._send({'id': rid, 'method': method, 'params': params or {}})
        end = time.time() + timeout
        while time.time() < end:
            msg = self._next(max(0.5, end - time.time()))
            if msg is None:
                continue
            if msg.get('id') == rid and 'method' not in msg:
                if 'error' in msg:
                    raise RpcRejected(method, msg['error'])
                return msg.get('result')
            self._dispatch(msg)
        raise RpcError('timeout calling %s' % method)

    def run_turn(self, thread_id, text, timeout=1800, **turn_params):
        """Start a turn and block until turn/completed. Returns the final turn object.
        Final text is in turn['items'] (type agentMessage); deltas are not guaranteed."""
        params = dict(turn_params, threadId=thread_id, input=[{'type': 'text', 'text': text}])
        return self.start_and_wait('turn/start', params, timeout)

    def start_and_wait(self, method, params, timeout):
        # Notifications can arrive before the start response, and completion can omit items.
        end = time.monotonic() + timeout
        self.events = []
        try:
            started = self.call(method, params, timeout=min(60, timeout))
            turn = started['turn']
            thread_id = started.get('reviewThreadId') or params['threadId']
            tid = turn['id']
            items = {}
            while True:
                for event in self.events:
                    data = event['params']
                    if data.get('threadId') != thread_id:
                        continue
                    if event['method'] == 'item/completed' and data.get('turnId') == tid:
                        item = data['item']
                        items[item['id']] = item
                    if event['method'] == 'turn/completed' and data['turn']['id'] == tid:
                        turn = data['turn']
                self.events.clear()
                if turn.get('status') in ('completed', 'failed', 'interrupted'):
                    for item in turn.get('items') or []:
                        items[item['id']] = item
                    return dict(turn, items=list(items.values()), threadId=thread_id)
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                msg = self._next(remaining)
                if msg:
                    self._dispatch(msg)
            try:
                self.call('turn/interrupt', {'threadId': thread_id, 'turnId': tid}, timeout=5)
                interrupt = 'acknowledged'
            except (RpcError, OSError):
                interrupt = 'unconfirmed'
            raise TurnTimeout(thread_id, tid, interrupt)
        finally:
            self.events = None

    def close(self):
        if self.ws:
            self.ws.abort()
            self.ws.shutdown()
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=5)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def default_decline(method, params):
    if method == 'item/commandExecution/requestApproval' or method == 'item/fileChange/requestApproval':
        return {'decision': 'decline'}
    if method in ('execCommandApproval', 'applyPatchApproval'):
        return {'decision': 'denied'}
    return {}


def final_text(turn):
    """Concatenate agentMessage texts from a completed turn."""
    parts = [i.get('text', '') for i in turn.get('items', []) if i.get('type') == 'agentMessage']
    return '\n'.join(p for p in parts if p)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    with CodexRpc() as c:
        print(json.dumps(c.call('model/list', {}), ensure_ascii=False)[:500])
