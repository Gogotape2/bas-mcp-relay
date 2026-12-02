"""Local setup/control service. Client stdio servers stay owned by their clients."""
import collections
import importlib.util
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import bas_environment as env
import bas_clients as clients
import bas_runtime

HERE=Path(__file__).resolve().parent
RELAY=HERE/'bas_mcp_relay.py'
TOKEN=secrets.token_urlsafe(32)
EVENTS=collections.deque(maxlen=200)
EVENT_LOCK=threading.Lock()
JOBS={}
JOB_LOCK=threading.Lock()

def event(kind,message):
    with EVENT_LOCK: EVENTS.append({'time':time.time(),'kind':kind,'message':str(message)[:3000]})

def deps():
    return {name:importlib.util.find_spec(module) is not None for name,module in [('websocket-client','websocket'),('tomlkit','tomlkit')]}

def install_deps():
    result=env.hidden_run([env.python_command(),'-m','pip','install','-r',str(HERE/'requirements.txt')],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=180)
    importlib.invalidate_caches()
    if result.returncode: raise RuntimeError((result.stderr or result.stdout)[-2000:])
    event('ok','Зависимости установлены')
    return {'ok':True,'output':result.stdout[-2000:]}

class ManagedMCP:
    def __init__(self):
        self.p=None; self.lock=threading.RLock(); self.seq=0
        self.last_check=None; self.checked_at=None; self.started=None; self.responses=None; self.loaded_revision=None
    def _read(self,process,responses):
        try:
            for line in process.stdout:
                try: responses.put(json.loads(line))
                except ValueError: event('error','Некорректный JSON от MCP: '+line[:200])
        finally: responses.put({'_eof':True})
    def _stderr(self,process):
        for line in process.stderr:
            if line.strip(): event('stderr',line.strip())
    def alive(self): return self.p is not None and self.p.poll() is None
    def request(self,method,params=None,timeout=20):
        with self.lock:
            if not self.alive(): raise RuntimeError('Проверочный MCP не запущен')
            self.seq+=1; ident=self.seq
            self.p.stdin.write(json.dumps({'jsonrpc':'2.0','id':ident,'method':method,'params':params or {}})+'\n'); self.p.stdin.flush()
            deadline=time.monotonic()+timeout
            while True:
                try: result=self.responses.get(timeout=max(0.01,deadline-time.monotonic()))
                except queue.Empty:
                    self.stop(); raise RuntimeError('Тайм-аут MCP. Проверочный процесс остановлен.')
                if result.get('_eof'): raise RuntimeError('Процесс MCP завершился')
                if result.get('id')!=ident: continue
                if 'error' in result: raise RuntimeError(str(result['error']))
                value=result.get('result',{})
                if value.get('isError'):
                    raise RuntimeError('\n'.join(c.get('text','') for c in value.get('content',[])))
                return value
    def start(self):
        with self.lock:
            if self.alive():
                if self.loaded_revision==bas_runtime.revision(): return {'ok':True,'pid':self.p.pid,'already_running':True}
                self.stop()
            missing=[name for name,ok in deps().items() if not ok]
            if missing: raise RuntimeError('Не установлены зависимости: '+', '.join(missing))
            process_env=os.environ.copy(); process_env['PYTHONIOENCODING']='utf-8'
            flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
            self.p=subprocess.Popen([env.python_command(),'-u',str(RELAY)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',bufsize=1,cwd=str(HERE),env=process_env,creationflags=flags)
            self.responses=queue.Queue(); self.started=time.time()
            self.loaded_revision=bas_runtime.revision()
            threading.Thread(target=self._read,args=(self.p,self.responses),daemon=True).start()
            threading.Thread(target=self._stderr,args=(self.p,),daemon=True).start()
            self.request('initialize',{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'bas-control','version':'2.0'}})
            self.p.stdin.write(json.dumps({'jsonrpc':'2.0','method':'notifications/initialized'})+'\n'); self.p.stdin.flush()
            tools=self.request('tools/list')['tools']
            if not any(t['name']=='bas_get_action_schema' for t in tools):
                self.stop(); raise RuntimeError('Загружена старая версия Relay')
            event('ok','Проверочный MCP запущен, PID '+str(self.p.pid))
            return {'ok':True,'pid':self.p.pid,'tools':len(tools)}
    def stop(self):
        with self.lock:
            p=self.p
            if p:
                if p.poll() is None:
                    p.terminate()
                    try: p.wait(timeout=5)
                    except subprocess.TimeoutExpired: p.kill(); p.wait(timeout=5)
                for stream in (p.stdin,p.stdout,p.stderr):
                    try: stream.close()
                    except (OSError,ValueError): pass
            self.p=None; self.last_check=None; self.checked_at=None
            event('info','Проверочный MCP остановлен')
            return {'ok':True}
    def probe(self):
        self.start()
        value=self.request('tools/call',{'name':'bas_get_action_schema','arguments':{'selector':'httpclientget'}},timeout=90)
        data=json.loads(value['content'][0]['text'])
        if not any(v.get('id')=='Check' and v.get('type')=='check' for v in data.get('fields',[])):
            raise RuntimeError('BAS вернул несовместимую схему HTTP-клиента')
        self.last_check=True; self.checked_at=time.time()
        event('ok','Связь с BAS и нативный генератор проверены')
        return {'ok':True,'fields':len(data['fields'])}
    def state(self):
        return {'running':self.alive(),'pid':self.p.pid if self.alive() else None,'started':self.started,
                'verified':self.last_check,'verified_at':self.checked_at}

MCP=ManagedMCP()

def agent_port():
    port=int(env.settings().get('cdp_port',9333))
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d/json/list'%port,timeout=0.6) as stream:
            pages=json.load(stream)
        return {'port':port,'ready':isinstance(pages,list) and any('ai.bablosoft.com' in p.get('url','') for p in pages)}
    except Exception as exc:
        if hasattr(exc,'close'): exc.close()
        return {'port':port,'ready':False}

def relay_processes(ps):
    expected=str(RELAY).replace('\\','/').lower()
    result=[]
    for process in ps:
        if expected not in (process.get('CommandLine') or '').replace('\\','/').lower(): continue
        pid=int(process['ProcessId']); record={}
        try: record=json.loads((bas_runtime.RUNTIME/('relay-%d.json'%pid)).read_text(encoding='utf-8'))
        except (OSError,ValueError): pass
        fresh=bool(record.get('active') and time.time()-record.get('seen',0)<12)
        result.append({'pid':pid,'managed':MCP.alive() and pid==MCP.p.pid,'telemetry':fresh,
            'busy':record.get('busy') if fresh else None,'last_tool':record.get('last_tool') if fresh else None,
            'last_error':record.get('last_error') if fresh else None,'calls':record.get('calls',0),
            'outdated':record.get('revision')!=bas_runtime.revision() if fresh else None,
            'events':record.get('events',[])[-8:] if fresh else []})
    return result

def detect():
    ps=env.processes(); info=env.discover(process_list=ps)
    selected=info['selected']; dependencies=deps()
    with JOB_LOCK: jobs=list(JOBS.values())[-10:]
    with EVENT_LOCK: logs=list(EVENTS)
    return {'service':'bas-mcp-control','directory':str(HERE),'python':env.python_command(),
      'python_version':sys.version.split()[0],'revision':bas_runtime.revision(),'bas':info,
      'dependencies':dependencies,'managed':MCP.state(),'agent':agent_port(),
      'processes':relay_processes(ps),'settings':env.settings(),
      'agents':[{**{k:v for k,v in a.items() if k!='route'},**clients.registration(a)} for a in clients.AGENTS],
      'jobs':jobs,'events':logs}

def launch_bas():
    install=env.require_install()
    if install['running']: return {'ok':True,'already_running':True}
    flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
    p=subprocess.Popen([install['studio']],cwd=install['dir'],creationflags=flags)
    event('info','BAS запущен. Откройте проект в студии.')
    return {'ok':True,'pid':p.pid}

def apply_selected(body):
    keys=body.get('agents',[])
    if not keys: raise ValueError('Выберите хотя бы один клиент')
    if not all(key in {a['key'] for a in clients.AGENTS} for key in keys): raise ValueError('Неизвестный клиент')
    results=[]
    for key in keys:
        value=clients.apply(key,env.python_command(),[str(RELAY)])
        results.append(value); event('ok','Подключение обновлено: '+value['agent']+'; перезапустите MCP в клиенте')
    return {'ok':True,'results':results,'restart_required':True}

def stop_client(pid):
    pid=int(pid)
    process=next((v for v in relay_processes(env.processes(refresh=True)) if v['pid']==pid),None)
    if not process: raise ValueError('Этот PID не принадлежит данному Relay')
    if process['managed']: return MCP.stop()
    if not process['telemetry']: raise ValueError('Старая версия без статуса занятости. Перезапустите MCP из самого клиента.')
    if process['busy']: raise ValueError('Relay выполняет действие. Дождитесь окончания.')
    result=env.hidden_run(['taskkill.exe','/PID',str(pid),'/F'],capture_output=True,timeout=10)
    if result.returncode: raise RuntimeError('Не удалось остановить Relay')
    event('info','Остановлен Relay PID %d. Возобновите подключение в клиенте.'%pid)
    return {'ok':True,'restart_required':True}

def operation(name,body):
    if name=='start': return MCP.start()
    if name=='stop': return MCP.stop()
    if name=='restart': MCP.stop(); return MCP.start()
    if name=='test':
        try: return MCP.probe()
        except Exception:
            MCP.last_check=False; MCP.checked_at=time.time(); raise
    if name=='launch': return launch_bas()
    if name=='deps': return install_deps()
    if name=='apply': return apply_selected(body)
    if name=='disconnect':
        value=clients.disconnect(body['agent']); event('info','Регистрация отключена: '+value['agent']); return value
    if name=='stop-client': return stop_client(body['pid'])
    if name=='settings':
        value=env.settings(); root=str(body.get('bas_root','')).strip()
        port=int(body.get('cdp_port',9333))
        if not 1024<=port<=65535: raise ValueError('Порт: число от 1024 до 65535')
        if root and not env.discover(root)['selected']: raise ValueError('В этой папке BAS не найден')
        value.update(bas_root=root,cdp_port=port)
        MCP.stop(); env.save_settings(value)
        event('ok','Настройки сохранены. Работающим клиентам нужен перезапуск MCP.')
        return {'ok':True,'restart_required':True}
    if name=='setup':
        if not all(deps().values()): install_deps()
        install=env.require_install()
        result=apply_selected(body)
        MCP.start()
        if install['running']:
            try: result['probe']=MCP.probe()
            except Exception as exc:
                result['probe']={'ok':False,'error':str(exc)}
                event('error','Подключения записаны, но проверка BAS не прошла: '+str(exc))
        else:
            result['next']='Откройте BAS и проект, затем нажмите «Проверить BAS».'
        return result
    raise ValueError('Неизвестная операция')

def enqueue(name,body):
    with JOB_LOCK:
        if any(v['status']=='running' for v in JOBS.values()): raise ValueError('Другая операция ещё выполняется')
        ident=secrets.token_hex(8)
        JOBS[ident]={'id':ident,'name':name,'status':'running','started':time.time()}
        if len(JOBS)>20:
            for key in list(JOBS)[:-20]: del JOBS[key]
    def work():
        event('info','Операция: '+name)
        try: result=operation(name,body); status='done'
        except Exception as exc: result={'ok':False,'error':str(exc)}; status='failed'; event('error',str(exc))
        with JOB_LOCK: JOBS[ident].update(status=status,result=result,finished=time.time())
    threading.Thread(target=work,daemon=True).start()
    return {'job_id':ident}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send(self,status,body,ctype='application/json; charset=utf-8'):
        data=body if isinstance(body,bytes) else json.dumps(body,ensure_ascii=False).encode('utf-8')
        self.send_response(status); self.send_header('Content-Type',ctype)
        self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY')
        self.end_headers(); self.wfile.write(data)
    def valid_host(self): return self.headers.get('Host') in ('127.0.0.1:%d'%self.server.server_port,'localhost:%d'%self.server.server_port)
    def do_GET(self):
        if not self.valid_host(): self.send(403,{'error':'Invalid Host'}); return
        try:
            if self.path=='/': self.send(200,(HERE/'setup.html').read_text(encoding='utf-8').replace('__TOKEN__',TOKEN).encode('utf-8'),'text/html; charset=utf-8')
            elif self.path=='/api/health': self.send(200,{'service':'bas-mcp-control','directory':str(HERE)})
            elif self.path=='/api/state': self.send(200,detect())
            else: self.send(404,{'error':'Not found'})
        except Exception as exc: self.send(500,{'error':str(exc)})
    def do_POST(self):
        if not self.valid_host() or self.headers.get('X-Relay-Token')!=TOKEN:
            self.send(403,{'error':'Invalid request token'}); return
        origin=self.headers.get('Origin')
        if origin and origin not in ('http://127.0.0.1:%d'%self.server.server_port,'http://localhost:%d'%self.server.server_port):
            self.send(403,{'error':'Invalid origin'}); return
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<=n<=65536: raise ValueError('Request too large')
            body=json.loads(self.rfile.read(n)) if n else {}
            if not isinstance(body,dict): raise ValueError('JSON object required')
            if not self.path.startswith('/api/action/'): self.send(404,{'error':'Not found'}); return
            name=self.path.rsplit('/',1)[1]
            if name not in {'start','stop','restart','test','launch','deps','apply','disconnect','stop-client','settings','setup'}: raise ValueError('Unknown action')
            self.send(202,enqueue(name,body))
        except (ValueError,KeyError) as exc: self.send(400,{'error':str(exc)})
        except Exception as exc: self.send(500,{'error':str(exc)})

def main():
    import argparse
    parser=argparse.ArgumentParser(); parser.add_argument('--port',type=int,default=8765); parser.add_argument('--no-browser',action='store_true')
    args=parser.parse_args()
    url='http://127.0.0.1:%d'%args.port
    try: server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    except OSError:
        try:
            with urllib.request.urlopen(url+'/api/health',timeout=2) as stream: existing=json.load(stream)
            if existing.get('service')!='bas-mcp-control' or Path(existing.get('directory','')).resolve()!=HERE: raise RuntimeError('Port is occupied by another service')
        except Exception as exc: raise RuntimeError('Порт занят: '+str(exc))
        if not args.no_browser: webbrowser.open(url)
        return
    event('info','Панель управления запущена')
    if not args.no_browser: threading.Timer(0.5,lambda:webbrowser.open(url)).start()
    print('BAS MCP control: '+url,flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close(); MCP.stop()

if __name__=='__main__': main()
