"""Read project identity without confusing the runtime XML with an open document."""
import configparser
import json
import ntpath
import re
from pathlib import Path
import bas_environment as env

TITLE=re.compile(r'^(.*?)\s+-\s+Browser\s*Automation\s*Studio\b.*$',re.I)

def read_window(pid):
    pid=int(pid)
    script='[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); Get-Process -Id %d -ErrorAction Stop | Select-Object Id,MainWindowTitle | ConvertTo-Json -Compress'%pid
    result=env.hidden_run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=10)
    if result.returncode: raise RuntimeError('Cannot read the BAS window title: '+result.stderr[:200])
    return json.loads(result.stdout)

def saved_hint(settings_file):
    try:
        parser=configparser.ConfigParser(interpolation=None,strict=False)
        parser.read_string(Path(settings_file).read_text(encoding='utf-8-sig'))
        values={section.get('CurrentFileName','').strip().strip('"') for section in parser.values() if section.get('CurrentFileName','').strip()}
        return values.pop() if len(values)==1 else None
    except (OSError,ValueError,configparser.Error): return None

def resolve(title,hint=None,pid=None):
    match=TITLE.match(title or '')
    if not match or not match.group(1).strip():
        return {'success':False,'is_error':True,'error_text':'BAS does not expose an open project name in its live window title. No file path was assumed.',
                'name':None,'path':None,'window_title':title,'process_id':pid}
    raw=match.group(1).strip(); dirty=raw.endswith('*')
    value=raw.rstrip('*').strip()
    name=ntpath.basename(value)
    direct=ntpath.isabs(value)
    hint_matches=bool(hint and ntpath.isabs(hint) and ntpath.basename(hint).casefold()==name.casefold())
    return {'success':True,'name':name,'display_name':ntpath.splitext(name)[0],
            'path':value.replace('\\','/') if direct else None,
            'path_verified':direct,'name_source':'live BAS window title',
            'path_source':'live BAS window title' if direct else None,
            'saved_path_hint':hint.replace('\\','/') if hint_matches else None,
            'saved_path_hint_source':'BAS settings.ini / CurrentFileName' if hint_matches else None,
            'path_status':'confirmed' if direct else 'hint_only' if hint_matches else 'unknown',
            'unsaved_changes':dirty,'window_title':title,'process_id':pid,
            'note':'name identifies the live project. path=null means BAS did not expose a confirmed absolute path. saved_path_hint is not a confirmed path. Runtime project.xml and its size/date do not identify the open project.'}

def project_info():
    install=env.require_install()
    if len(install['pids'])!=1: raise RuntimeError('Open exactly one BAS studio for project identification')
    pid=install['pids'][0]
    first=read_window(pid)
    hint=saved_hint(Path(install['dir'])/'settings.ini')
    second=read_window(pid)
    if first.get('MainWindowTitle')!=second.get('MainWindowTitle'):
        raise RuntimeError('BAS changed project while reading its identity; retry')
    value=resolve(second.get('MainWindowTitle',''),hint,pid)
    value['bas_version']=install['version']
    return value
