"""Windows BAS discovery and local configuration, shared by setup and relay."""
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / 'relay-settings.json'
_cache = (0, [])
_cache_lock = threading.Lock()

def hidden_run(args, **kwargs):
    if os.name == 'nt':
        kwargs.setdefault('creationflags', subprocess.CREATE_NO_WINDOW)
    return subprocess.run(args, **kwargs)

def settings():
    if not SETTINGS.exists(): return {}
    with SETTINGS.open(encoding='utf-8') as stream:
        value = json.load(stream)
    if not isinstance(value, dict): raise ValueError('relay-settings.json must be an object')
    return value

def save_settings(value):
    target = SETTINGS.with_suffix('.tmp')
    target.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(target, SETTINGS)

def processes(refresh=False):
    global _cache
    with _cache_lock:
        if not refresh and time.monotonic() - _cache[0] < 3: return _cache[1]
        if os.name != 'nt': return []
        script = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { $_.Name -in @('BrowserAutomationStudio.exe','HelperGui.exe','python.exe','pythonw.exe') } | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
        result = hidden_run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15)
        if result.returncode:
            # Restricted WMI must not prevent discovery of the current user's BAS.
            script = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); Get-Process -Name BrowserAutomationStudio,HelperGui,python,pythonw -ErrorAction SilentlyContinue | Select-Object @{n='ProcessId';e={$_.Id}},@{n='Name';e={$_.ProcessName+'.exe'}},@{n='ExecutablePath';e={$_.Path}} | ConvertTo-Json -Compress; exit 0"
            result = hidden_run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15)
            if result.returncode: raise RuntimeError('Cannot enumerate BAS processes: ' + result.stderr[:200])
        data = json.loads(result.stdout) if result.stdout.strip() else []
        if isinstance(data, dict): data = [data]
        _cache = (time.monotonic(), data)
        return data

def version_key(value):
    return tuple(int(n) for n in re.findall(r'\d+', str(value)))

def executable_version(path):
    if os.name != 'nt': return None
    import ctypes
    from ctypes import wintypes
    library=ctypes.windll.version
    size_fn=library.GetFileVersionInfoSizeW
    size_fn.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(wintypes.DWORD)];size_fn.restype=wintypes.DWORD
    ignored=wintypes.DWORD();size=size_fn(str(path),ctypes.byref(ignored))
    if not size: return None
    buffer=ctypes.create_string_buffer(size)
    read=library.GetFileVersionInfoW
    read.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p];read.restype=wintypes.BOOL
    if not read(str(path),0,size,buffer): return None
    query=library.VerQueryValueW
    query.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(wintypes.UINT)];query.restype=wintypes.BOOL
    pointer=ctypes.c_void_p();length=wintypes.UINT()
    if not query(buffer,'\\',ctypes.byref(pointer),ctypes.byref(length)) or length.value<16: return None
    fixed=ctypes.cast(pointer,ctypes.POINTER(wintypes.DWORD))
    ms,ls=fixed[2],fixed[3]
    return '%d.%d.%d'%(ms>>16,ms&65535,ls>>16)

def inspect_install(folder):
    root = Path(folder)
    exe = root / 'BrowserAutomationStudio.exe'
    workers = sorted(root.glob('Worker.*'), key=lambda p: version_key(p.name), reverse=True)
    helper = next((p/'HelperGui.exe' for p in workers if (p/'HelperGui.exe').is_file()), None)
    if not exe.is_file() or helper is None: return None
    toolbox = root/'html/toolbox/index_prepared.html'
    if not toolbox.is_file():
        # A fresh BAS installation prepares the Toolbox when record mode opens.
        toolbox = root/'html/toolbox/index.html'
    files = {
        'scenario': (root/'html/scenario/helper/index.js', ['BeginSingleUndoEdit','AbortSingleUndoEdit','BulkAddActionsPart','ProjectGet','ProjectGetEditorState']),
        'toolbox': (toolbox, ['BrowserAutomationStudio_SaveControls','BrowserAutomationStudio_EditStart','BrowserAutomationStudio_Append']),
    }
    missing=[]
    for label,(path,symbols) in files.items():
        try: text=path.read_text(encoding='utf-8',errors='replace')
        except OSError: text=''
        missing.extend(label+': '+symbol for symbol in symbols if symbol not in text)
    return {'dir':str(root.resolve()),'studio':str(exe.resolve()),'helper':str(helper.resolve()),
            'version':root.name if re.fullmatch(r'\d+(?:\.\d+)+',root.name) else executable_version(exe) or 'unknown',
            'compatible':not missing,'missing_api':missing}

def discover(bas_root=None, process_list=None):
    ps = processes() if process_list is None else process_list
    config = settings()
    override = bas_root if bas_root is not None else config.get('bas_root')
    roots=[]
    running=[p for p in ps if p.get('Name','').lower()=='browserautomationstudio.exe' and p.get('ExecutablePath')]
    if override:
        roots.append(Path(override))
    else:
        roots.extend(Path(p['ExecutablePath']).parent for p in running)
        roots.extend([Path(os.environ.get('APPDATA',''))/'BrowserAutomationStudio/apps',
                      Path(os.environ.get('LOCALAPPDATA',''))/'BrowserAutomationStudio/apps',
                      Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'BrowserAutomationStudio',
                      Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'BrowserAutomationStudio'])
    candidates={}
    for root in roots:
        # Known layouts only: portable root, apps, version, and apps/version.
        folders=[root]
        if root.is_dir():
            folders.extend(p for p in root.iterdir() if p.is_dir() and re.fullmatch(r'\d+(?:\.\d+)+',p.name))
        apps=root/'apps'
        if apps.is_dir(): folders.extend(p for p in apps.iterdir() if p.is_dir() and re.fullmatch(r'\d+(?:\.\d+)+',p.name))
        for folder in folders:
            found=inspect_install(folder)
            if found: candidates[os.path.normcase(found['dir'])]=found
    for candidate in candidates.values():
        matches=[p for p in running if os.path.normcase(str(Path(p['ExecutablePath']).parent.resolve()))==os.path.normcase(candidate['dir'])]
        candidate['running']=bool(matches)
        candidate['pids']=[int(p['ProcessId']) for p in matches]
    ordered=sorted(candidates.values(),key=lambda v:(v['running'],v['compatible'],version_key(v['version'])),reverse=True)
    if len(running)>1 and not override:
        return {'selected':None,'candidates':ordered,'error':'Открыто несколько студий BAS. Выберите путь установки на странице.'}
    selected=ordered[0] if ordered else None
    return {'selected':selected,'candidates':ordered,'error':None if selected else 'BAS не найден. Откройте BAS или укажите папку установки.'}

def require_install():
    info=discover()
    if not info['selected']: raise RuntimeError(info['error'])
    if not info['selected']['compatible']:
        raise RuntimeError('BAS API incompatible: '+', '.join(info['selected']['missing_api']))
    running=[p for p in processes() if p.get('Name','').lower()=='browserautomationstudio.exe']
    if len(running)>1:
        raise RuntimeError('Открыто несколько студий BAS. Для управления оставьте одну студию.')
    return info['selected']

def python_command():
    path=Path(sys.executable)
    console=path.with_name('python.exe')
    return str(console if path.name.lower()=='pythonw.exe' and console.is_file() else path)
