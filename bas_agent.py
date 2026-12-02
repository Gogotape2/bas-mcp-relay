"""Studio-only commands use the native bridge on a locally fulfilled CDP page."""
import json
from pathlib import Path
import subprocess
import time
import urllib.request
from urllib.parse import urlsplit

import bas_cdp
import bas_environment as env

ORIGIN = 'https://ai.bablosoft.com:5800'
DOCUMENT = '''<!doctype html><html><head><meta charset="utf-8"><title>BAS Relay</title></head>
<body data-bas-relay="1">BAS Relay — local studio bridge</body></html>'''


class Studio:
    def __init__(self, port):
        self.port = port
        self.connection = None

    def _page(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:%d/json/list' % self.port, timeout=2) as stream:
            pages = json.load(stream)
        origin = urlsplit(ORIGIN)
        return next((p for p in pages if p.get('type') == 'page'
                     and urlsplit(p.get('url', ''))[:2] == origin[:2]), None)

    def _find(self):
        try:
            page = self._page()
            if page:
                return page
        except (OSError, ValueError):
            pass
        install = env.require_install()
        if len(install['pids']) != 1:
            raise RuntimeError('Open exactly one BAS studio before using studio commands')
        args = [install['helper'], '--parent-process-id=%s' % install['pids'][0],
                '--bas-lang=ru', '--bas-version=' + install['version'], '--modules=',
                '--autostart', '--remote-debugging-port=%d' % self.port]
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
        subprocess.Popen(args, cwd=str(Path(install['helper']).parent), creationflags=flags)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                page = self._page()
                if page:
                    return page
            except (OSError, ValueError):
                pass
            time.sleep(.25)
        raise RuntimeError('BAS studio bridge is unavailable on CDP port %d' % self.port)

    def ensure(self):
        if self.connection is not None:
            try:
                if self.connection.evaluate("typeof SendMessageToBAS === 'function' && !!document.querySelector('[data-bas-relay]')", False, 5000):
                    return self.connection
            except (RuntimeError, OSError, TimeoutError):
                pass
            self.close()
        connection = bas_cdp.Connection(self._find()['webSocketDebuggerUrl'])
        try:
            connection.serve_document(ORIGIN, DOCUMENT)
            if connection.evaluate("typeof SendMessageToBAS === 'function' && !!document.querySelector('[data-bas-relay]')", False, 2000):
                self.connection = connection
                return connection
            result = connection.call('Page.navigate', {'url': ORIGIN + '/relay'}, timeout=15)
            if result.get('errorText'):
                raise RuntimeError('BAS bridge navigation failed: ' + result['errorText'])
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                try:
                    if connection.evaluate("typeof SendMessageToBAS === 'function' && !!document.querySelector('[data-bas-relay]')", False, 2000):
                        self.connection = connection
                        return connection
                except RuntimeError:
                    pass
                time.sleep(.1)
            raise RuntimeError('Local BAS document loaded without the native studio bridge')
        except BaseException:
            connection.close()
            raise

    def close(self):
        connection, self.connection = self.connection, None
        if connection is not None:
            connection.close()
