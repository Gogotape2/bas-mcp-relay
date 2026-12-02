"""Register only the selected client; preserve unrelated config and settings."""
import json
import os
import re
import shutil
import time
from pathlib import Path

HOME=Path.home()
APPDATA=Path(os.environ.get('APPDATA',str(HOME/'AppData/Roaming')))

def backup(path):
    path=Path(path)
    if not path.exists(): return None
    target=path.with_name(path.name+'.bak-'+str(time.time_ns()))
    shutil.copy2(path,target); return str(target)

def write(path,text):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    saved=backup(path); tmp=path.with_name(path.name+'.tmp')
    tmp.write_text(text,encoding='utf-8'); os.replace(tmp,path)
    return saved

def apply_codex(path,name,command,args):
    import tomlkit
    path=Path(path)
    doc=tomlkit.parse(path.read_text(encoding='utf-8-sig')) if path.exists() else tomlkit.document()
    if 'mcp_servers' not in doc: doc['mcp_servers']=tomlkit.table()
    servers=doc['mcp_servers']
    if name not in servers: servers[name]=tomlkit.table()
    entry=servers[name]
    entry.pop('url',None)
    entry['command']=command.replace('\\','/')
    entry['args']=[str(v).replace('\\','/') for v in args]
    entry['enabled']=True
    if 'startup_timeout_sec' not in entry: entry['startup_timeout_sec']=30
    if 'tool_timeout_sec' not in entry: entry['tool_timeout_sec']=120
    return write(path,tomlkit.dumps(doc))

def apply_json(path,name,command,args,route):
    path=Path(path)
    data=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    node=data
    for key in route:
        if key not in node: node[key]={}
        if not isinstance(node[key],dict): raise ValueError('Invalid config section: '+key)
        node=node[key]
    old=node.get(name,{})
    if not isinstance(old,dict): raise ValueError('Invalid MCP server config')
    entry=dict(old)
    entry.pop('url',None)
    entry.pop('type',None)
    if route==('mcp',): entry.update(type='local',command=[command]+list(args),enabled=True)
    else: entry.update(command=command,args=list(args)); entry.pop('disabled',None)
    node[name]=entry
    return write(path,json.dumps(data,ensure_ascii=False,indent=2))

AGENTS=[
 {'key':'codex','label':'Codex','path':str(HOME/'.codex/config.toml'),'route':None},
 {'key':'opencode','label':'OpenCode','path':str(HOME/'.config/opencode/opencode.json'),'route':('mcp',)},
 {'key':'zcode','label':'ZCode','path':str(HOME/'.zcode/cli/config.json'),'route':('mcp','servers')},
 {'key':'claude_code','label':'Claude Code','path':str(HOME/'.claude.json'),'route':('mcpServers',)},
 {'key':'claude_desktop','label':'Claude Desktop','path':str(APPDATA/'Claude/claude_desktop_config.json'),'route':('mcpServers',)},
 {'key':'cursor','label':'Cursor','path':str(HOME/'.cursor/mcp.json'),'route':('mcpServers',)},
 {'key':'windsurf','label':'Windsurf','path':str(HOME/'.codeium/windsurf/mcp_config.json'),'route':('mcpServers',)},
]

def client(key):
    return next(a for a in AGENTS if a['key']==key)

def registration(a,name='bas-relay'):
    path=Path(a['path'])
    if not path.exists(): return {'configured':False,'exists':False}
    try:
        if a['route'] is None:
            import tomllib
            data=tomllib.loads(path.read_text(encoding='utf-8-sig')).get('mcp_servers',{})
        else:
            data=json.loads(path.read_text(encoding='utf-8-sig'))
            for key in a['route']: data=data.get(key,{})
        entry=data.get(name)
        argv=entry.get('command',[]) if entry and a['route']==('mcp',) else entry.get('args',[]) if entry else []
        relay=next((str(v) for v in argv if str(v).replace('\\','/').lower().endswith('/bas_mcp_relay.py')),None)
        current=bool(relay and os.path.normcase(os.path.abspath(relay))==os.path.normcase(str(Path(__file__).resolve().parent/'bas_mcp_relay.py')))
        return {'configured':entry is not None,'exists':True,'enabled': bool(entry and entry.get('enabled',True) and not entry.get('disabled',False)),
                'current_install':current}
    except Exception as exc: return {'configured':False,'exists':True,'error':str(exc)}

def apply(key,command,args,name='bas-relay'):
    a=client(key)
    if a['route'] is None: saved=apply_codex(a['path'],name,command,args)
    else: saved=apply_json(a['path'],name,command,args,a['route'])
    return {'agent':a['label'],'ok':True,'backup':saved,'path':a['path']}

def disconnect(key,name='bas-relay'):
    a=client(key); path=Path(a['path'])
    if not path.exists(): return {'ok':True,'agent':a['label'],'changed':False}
    if a['route'] is None:
        import tomlkit
        data=tomlkit.parse(path.read_text(encoding='utf-8-sig')); node=data.get('mcp_servers',{})
        if name not in node: return {'ok':True,'agent':a['label'],'changed':False}
        del node[name]; text=tomlkit.dumps(data)
    else:
        data=json.loads(path.read_text(encoding='utf-8-sig')); node=data
        for item in a['route']: node=node.get(item,{})
        if name not in node: return {'ok':True,'agent':a['label'],'changed':False}
        del node[name]; text=json.dumps(data,ensure_ascii=False,indent=2)
    return {'ok':True,'agent':a['label'],'changed':True,'backup':write(path,text)}
