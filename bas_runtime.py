"""Per-process relay status. Never writes protocol data to stdout."""
import atexit
import hashlib
import json
import os
import threading
import time
from pathlib import Path

HERE=Path(__file__).resolve().parent
RUNTIME=HERE/'runtime'
FILES=('bas_mcp_relay.py','bas_cdp.py','bas_editor.py','bas_agent.py','bas_native.py','bas_environment.py','bas_runtime.py','bas_dsl.py','bas_catalog.json','bas_project_identity.py','bas_resources.py')

def revision():
    digest=hashlib.sha256()
    for name in FILES:
        digest.update(name.encode())
        try: digest.update((HERE/name).read_bytes())
        except OSError: pass
    return digest.hexdigest()[:16]

def _created(pid):
    """Process creation time as a Unix timestamp, or None when it cannot be read."""
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(QUERY, False, int(pid))
    if not handle:
        return None
    try:
        creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                                        ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return ticks / 10000000.0 - 11644473600.0   # FILETIME epoch -> Unix
    finally:
        kernel32.CloseHandle(handle)


def _alive(pid, started=None):
    """True when the process that wrote this file is the one still running.

    A pid alone proves nothing: Windows reuses them, so a leftover status file
    from a dead relay can match a browser or a shell. The start time is the
    identity here, and it is compared with a small tolerance because the file is
    written a moment after the process starts.
    """
    if pid == os.getpid():
        return True
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    if started is None:
        return _created(pid) is not None
    created = _created(pid)
    if created is None:
        return False
    return abs(created - float(started)) <= 120.0


def cleanup():
    """Delete status files left by relays that are gone.

    Every launch writes one file; without this the folder grows forever, which
    matters most for a fresh install where nobody looks inside runtime/.
    """
    removed = 0
    for path in RUNTIME.glob('relay-*'):
        if path.suffix not in ('.json', '.tmp'):
            continue
        keep = False
        if path.suffix == '.json':
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                keep = _alive(int(data.get('pid')), data.get('started'))
            except (OSError, ValueError, TypeError):
                keep = False
        if keep:
            continue
        try:
            path.unlink(); removed += 1
        except OSError:
            pass
    return removed

class Status:
    def __init__(self):
        self.started=time.time(); self.loaded=revision(); self.busy=False
        self.last_tool=None; self.last_error=None; self.calls=0; self.active=True
        self.events=[]; self.lock=threading.Lock(); self.io_lock=threading.Lock()
        RUNTIME.mkdir(exist_ok=True)
        cleanup()
        self.path=RUNTIME/('relay-%d.json'%os.getpid())
        self.event('started','Relay запущен')
        self.thread=threading.Thread(target=self._heartbeat,daemon=True); self.thread.start()
        atexit.register(self.close)
    def event(self,kind,message):
        with self.lock:
            self.events.append({'time':time.time(),'kind':kind,'message':str(message)[:1000]})
            self.events=self.events[-40:]
        self.write()
    def write(self):
        with self.lock:
            data={'pid':os.getpid(),'started':self.started,'seen':time.time(),'revision':self.loaded,
                  'active':self.active,'busy':self.busy,'last_tool':self.last_tool,'last_error':self.last_error,
                  'calls':self.calls,'events':list(self.events)}
        try:
            with self.io_lock:
                tmp=self.path.with_suffix('.tmp')
                tmp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8'); os.replace(tmp,self.path)
        except OSError: pass
    def _heartbeat(self):
        while self.active:
            time.sleep(3); self.write()
    def begin(self,name):
        self.busy=True; self.last_tool=name; self.calls+=1
        self.event('call',name)
    def finish(self,result):
        self.busy=False
        if isinstance(result,dict) and result.get('isError'):
            self.last_error=' '.join(v.get('text','') for v in result.get('content',[]))[:1000]
            self.event('error',self.last_error)
        else:
            self.last_error=None; self.event('ok',self.last_tool or 'ok')
    def close(self):
        self.active=False; self.write()
        try: self.path.unlink()
        except OSError: pass
