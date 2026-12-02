"""One CDP request dispatcher for editor, toolbox and studio connections."""
import base64
import json
import queue
import threading
from urllib.parse import urlsplit

import websocket


class Connection:
    def __init__(self, url, timeout=10):
        self.socket = websocket.create_connection(url, timeout=timeout, enable_multithread=True)
        self.socket.settimeout(0.5)
        self.lock = threading.Lock()
        self.pending = {}
        self.sequence = 0
        self.closed = False
        self.document = None
        self.origin = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _send(self, method, params, response=None):
        with self.lock:
            if self.closed:
                raise RuntimeError('CDP connection is closed')
            self.sequence += 1
            ident = self.sequence
            if response is not None:
                self.pending[ident] = response
            try:
                self.socket.send(json.dumps({'id': ident, 'method': method, 'params': params}))
            except Exception:
                self.pending.pop(ident, None)
                raise
            return ident

    def call(self, method, params=None, timeout=60):
        response = queue.Queue(maxsize=1)
        ident = self._send(method, params or {}, response)
        try:
            reply = response.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError('CDP timed out: ' + method) from exc
        finally:
            with self.lock:
                self.pending.pop(ident, None)
        if isinstance(reply, BaseException):
            raise reply
        if 'error' in reply:
            raise RuntimeError('CDP ' + method + ': ' + str(reply['error']))
        return reply.get('result', {})

    def evaluate(self, expression, await_promise=True, timeout_ms=60000):
        result = self.call('Runtime.evaluate', {
            'expression': expression, 'returnByValue': True,
            'awaitPromise': await_promise, 'timeout': timeout_ms,
        }, timeout=timeout_ms / 1000 + 5)
        if result.get('exceptionDetails'):
            raise RuntimeError('BAS JavaScript: ' + json.dumps(result['exceptionDetails'])[:1000])
        return result.get('result', {}).get('value')

    def serve_document(self, origin, document):
        # Fetch fulfills the request before network I/O, preserving its origin.
        self.origin = urlsplit(origin)
        self.document = base64.b64encode(document.encode('utf-8')).decode('ascii')
        try:
            self.call('Fetch.enable', {'patterns': [
                {'urlPattern': origin + '/*', 'requestStage': 'Request'}]}, timeout=10)
        except Exception:
            self.document = None
            self.origin = None
            raise

    def _paused(self, params):
        request = params.get('request', {})
        target = urlsplit(request.get('url', ''))
        ident = params['requestId']
        if self.document is not None and (target.scheme, target.netloc) == (self.origin.scheme, self.origin.netloc):
            self._send('Fetch.fulfillRequest', {
                'requestId': ident, 'responseCode': 200,
                'responseHeaders': [
                    {'name': 'Content-Type', 'value': 'text/html; charset=utf-8'},
                    {'name': 'Cache-Control', 'value': 'no-store'},
                ], 'body': self.document})
        else:
            self._send('Fetch.continueRequest', {'requestId': ident})

    def _read(self):
        try:
            while not self.closed:
                try:
                    raw = self.socket.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    raise RuntimeError('BAS closed the CDP connection')
                message = json.loads(raw)
                if message.get('method') == 'Fetch.requestPaused':
                    self._paused(message.get('params', {}))
                elif 'id' in message:
                    with self.lock:
                        response = self.pending.pop(message['id'], None)
                    if response is not None:
                        response.put_nowait(message)
        except Exception as exc:
            self._fail(RuntimeError('CDP connection lost: ' + str(exc)))

    def _fail(self, error):
        with self.lock:
            self.closed = True
            pending, self.pending = self.pending, {}
        for response in pending.values():
            response.put_nowait(error)

    def close(self):
        self._fail(RuntimeError('CDP connection closed'))
        try:
            self.socket.close(timeout=1)
        except (OSError, websocket.WebSocketException):
            pass
        if threading.current_thread() is not self.reader:
            self.reader.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
