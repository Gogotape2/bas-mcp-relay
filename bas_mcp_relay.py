# -*- coding: utf-8 -*-
# BAS MCP relay: direct editor commands; native studio bridge for studio-only operations.
# Runtime: Python 3.11+, Windows. Dependency: websocket-client.
import json, sys, time, threading, subprocess, urllib.request, re, base64, os
from uuid import uuid4
import websocket

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bas_dsl
import bas_native
import bas_environment
import bas_project_identity
import bas_cdp
import bas_editor
import bas_agent
import bas_resources

SETTINGS = bas_environment.settings()
CDP_PORT = int(SETTINGS.get('cdp_port', 9333))
if not 1024 <= CDP_PORT <= 65535:
    raise ValueError('cdp_port must be between 1024 and 65535')
# A run reloads the Agent page, so a reply awaited inside page JS dies with its
# execution context. Completion is observed from the run log instead: it lives in
# a file, survives navigation, and is already exposed as project_read_run_log.
RUN_FINISH_MARKERS = ('Скрипт завершен', 'Script finished', 'Script completed',
                      'Скрипт остановлен', 'Script stopped')


def run_log_snapshot(data):
    """Reduce a project_read_run_log payload to what completion polling needs."""
    if not isinstance(data, dict):
        return {}
    lines = data.get('log') or []
    if not isinstance(lines, list):
        lines = []
    return {
        'file': data.get('log_file'),
        'count': len(lines),
        'errors': data.get('error_lines'),
        'finished': any(isinstance(l, str) and any(m in l for m in RUN_FINISH_MARKERS)
                        for l in lines),
    }

READ_ONLY_COMMANDS = frozenset({
    'project_debug_read_log', 'project_get', 'project_get_editor_state',
    'project_get_file_info', 'project_get_function_schema', 'project_get_resources',
    'project_get_thread_settings', 'project_get_undo_state', 'project_list_files',
    'project_read_file_bytes', 'project_read_file_text', 'project_read_run_log',
    'project_search_files',
})

TOOLS = [
    ("bas_render_action", "Собрать действие BAS без вставки: {selector, params{id:value}} -> dat+code. selector — имя действия; CSS элемента задаётся params.css (обязателен для элементных действий). 'expr:' в обычном поле = expression.",
     {"type":"object","properties":{"selector":{"type":"string"},"params":{"type":"object"}},"required":["selector"]},
     "__render_action", lambda a: dict(a)),
    ("bas_insert_actions", "Вставить действия в проект BAS. actions[{selector, params{id:value,css?:string}, id?, parentid?}], position{task_id,parent_id}. selector — имя действия, params.css — CSS элемента. Все действия компилируются до вставки.",
     {"type":"object","properties":{"actions":{"type":"array","items":{"type":"object"}},"position":{"type":"object"}},"required":["actions","position"]},
     "__insert_actions", lambda a: dict(a)),
    ("bas_project_info", "Имя ОТКРЫТОГО проекта из живого окна BAS. path=null: точный путь не подтверждён; saved_path_hint — только подсказка из настроек. Служебный project.xml не является открытым проектом.",
     {"type":"object","properties":{},"required":[]},
     "__live_project_info", lambda a: dict(a)),
    ("bas_read_file", "Читать явно заданный файл. Относительный путь может разрешаться в каталог BAS, а не открытого проекта. project.xml не доказывает имя открытого проекта. args: path, max_chars, offset",
     {"type":"object","properties":{"path":{"type":"string"},"max_chars":{"type":"integer"},"offset":{"type":"integer"}},"required":["path"]},
     "project_read_file_text", lambda a: {k:v for k,v in a.items()}),
    ("bas_read_file_bytes", "Читать файл проекта BAS байтами (base64). args: path, offset, length",
     {"type":"object","properties":{"path":{"type":"string"},"offset":{"type":"integer"},"length":{"type":"integer"}},"required":["path"]},
     "project_read_file_bytes", lambda a: dict(a)),
    ("bas_file_info", "Статистика явно заданного файла, НЕ идентификация открытого проекта. Для открытого проекта используйте bas_project_info. args: path",
     {"type":"object","properties":{"path":{"type":"string"}},"required":["path"]},
     "project_get_file_info", lambda a: dict(a)),
    ("bas_search_files", "Поиск по файлам проекта BAS. args: queries[], path, recursive, max_matches_per_file",
     {"type":"object","properties":{"queries":{"type":"array","items":{"type":"string"}},"path":{"type":"string"},"recursive":{"type":"boolean"},"max_matches_per_file":{"type":"integer"}},"required":["queries"]},
     "project_search_files", lambda a: {"path": ".", **a}),
    ("bas_list_files", "Список файлов папки проекта BAS. args: path, glob, recursive, max_results",
     {"type":"object","properties":{"path":{"type":"string"},"glob":{"type":"string"},"recursive":{"type":"boolean"},"max_results":{"type":"integer"}},"required":["path"]},
     "project_list_files", lambda a: {"path": ".", **a}),
    ("bas_run", "Запустить BAS-проект и ждать. args: timeout_ms, threads, success_number, fail_number, wait_for_resources, resource_wait_ms",
     {"type":"object","properties":{"timeout_ms":{"type":"integer"},"threads":{"type":"integer"},"success_number":{"type":"integer"},"fail_number":{"type":"integer"},"wait_for_resources":{"type":"boolean"},"resource_wait_ms":{"type":"integer"}},"required":[]},
     "project_run_and_wait", lambda a: dict(a)),
    ("bas_run_log", "Лог последнего прогона BAS",
     {"type":"object","properties":{},"required":[]},
     "project_read_run_log", lambda a: ({})),
    ("bas_backup", "Сделать бэкап проекта BAS",
     {"type":"object","properties":{},"required":[]},
     "project_backup", lambda a: ({})),
    ("bas_project_get", "Исходник проекта: source (DSL), схемы функций, версии. args: project_context",
     {"type":"object","properties":{"project_context":{"type":"object"}},"required":[]},
     "project_get", lambda a: dict(a)),

    # ---- редактирование проекта (редакторский движок BAS) ----
    ("bas_get_editor_state", "Статус редактора: выбранные действия, точка вставки (insert_id), активная функция",
     {"type":"object","properties":{},"required":[]},
     "project_get_editor_state", lambda a: ({})),
    ("bas_get_function_schema", "Схема функции по имени. args: name",
     {"type":"object","properties":{"name":{"type":"string"}},"required":["name"]},
     "project_get_function_schema", lambda a: dict(a)),
    ("bas_insert_code", "Вставить действия. args: actions[] (строки редактора: id,parentid,code,color), position{task_id,parent_id}, take[]",
     {"type":"object","properties":{"actions":{"type":"array"},"position":{"type":"object"},"take":{"type":"array"}},"required":["actions"]},
     "project_insert_code", lambda a: dict(a)),
    ("bas_insert_code_batch", "Вставить несколько групп действий за раз. args: groups[]",
     {"type":"object","properties":{"groups":{"type":"array"}},"required":["groups"]},
     "project_insert_code_batch", lambda a: dict(a)),
    ("bas_replace_code", "Заменить диапазон действий. args: start_id, end_id, actions[], take[]",
     {"type":"object","properties":{"start_id":{"type":"integer"},"end_id":{"type":"integer"},"actions":{"type":"array"},"take":{"type":"array"}},"required":["start_id","end_id","actions"]},
     "project_replace_code", lambda a: dict(a)),
    ("bas_remove_code", "Удалить диапазон действий. args: start_id, end_id",
     {"type":"object","properties":{"start_id":{"type":"integer"},"end_id":{"type":"integer"}},"required":["start_id","end_id"]},
     "project_remove_code", lambda a: dict(a)),
    ("bas_move_code", "Переместить диапазон. args: start_id, end_id, position",
     {"type":"object","properties":{"start_id":{"type":"integer"},"end_id":{"type":"integer"},"position":{"type":"object"}},"required":["start_id","end_id","position"]},
     "project_move_code", lambda a: dict(a)),
    ("bas_duplicate_code", "Копировать диапазон. args: start_id, end_id, position",
     {"type":"object","properties":{"start_id":{"type":"integer"},"end_id":{"type":"integer"},"position":{"type":"object"}},"required":["start_id","end_id"]},
     "project_duplicate_code", lambda a: dict(a)),
    ("bas_set_color", "Цвет диапазона действий. args: start_id, end_id, color",
     {"type":"object","properties":{"start_id":{"type":"integer"},"end_id":{"type":"integer"},"color":{"type":"string"}},"required":["start_id","end_id","color"]},
     "project_set_color", lambda a: dict(a)),
    ("bas_set_comments", "Комментарии. args: (формат редактора BAS)",
     {"type":"object","properties":{},"required":[]},
     "project_set_comments", lambda a: dict(a)),
    ("bas_add_function", "Добавить функцию. args: name, ...(формат редактора)",
     {"type":"object","properties":{},"required":[]},
     "project_add_function", lambda a: dict(a)),
    ("bas_rename_function", "Переименовать функцию. args: name, new_name",
     {"type":"object","properties":{},"required":[]},
     "project_rename_function", lambda a: dict(a)),
    ("bas_delete_function", "Удалить функцию. args: name",
     {"type":"object","properties":{},"required":[]},
     "project_delete_function", lambda a: dict(a)),
    ("bas_duplicate_function", "Копировать функцию. args: name, new_name",
     {"type":"object","properties":{},"required":[]},
     "project_duplicate_function", lambda a: dict(a)),
    ("bas_get_undo_state", "Стек отмены",
     {"type":"object","properties":{},"required":[]},
     "project_get_undo_state", lambda a: ({})),
    ("bas_revert", "Отменить последние изменения (undo)",
     {"type":"object","properties":{},"required":[]},
     "project_revert", lambda a: ({})),
    ("bas_restore_quick", "Повторить отменённое (redo)",
     {"type":"object","properties":{},"required":[]},
     "project_restore_quick", lambda a: ({})),
    ("bas_debug_log", "Лог отладки (запущенной сессии)",
     {"type":"object","properties":{},"required":[]},
     "project_debug_read_log", lambda a: ({})),
    ("bas_get_thread_settings", "Настройки потоков",
     {"type":"object","properties":{},"required":[]},
     "project_get_thread_settings", lambda a: ({})),
    ("bas_set_thread_settings", "Настройки потоков. args: (формат редактора)",
     {"type":"object","properties":{},"required":[]},
     "project_set_thread_settings", lambda a: dict(a)),
]

class Bridge:
    def __init__(self):
        self.ws = None
        self.lock = threading.RLock()
        self.scen_ws = None
        self.studio = bas_agent.Studio(CDP_PORT)
        self.page_reloaded = False
        self.editor_error = None

    def resource_transport(self, name, args, timeout_ms=15000):
        if name in ('project_add_resource','project_change_resource'):
            self.ensure_scen_ws()
            busy=self._cdp_eval(self.scen_ws,"!!_GobalModel.get('isscriptexecuting') || !!_ActionUpdater.model.get('isStarted')",ap=False,to=5000)
            if busy:raise RuntimeError('BAS is running or updating actions; resource edits require an idle editor')
        elif name == 'project_get_resources':
            # The first read can reach BAS while record mode is being recreated.
            timeout_ms = max(timeout_ms, 26000)
        return self.request(name, args, timeout_ms=timeout_ms)

    # ---- scenario editor page (direct CDP) ----
    def _scenario_page(self):
        install=bas_environment.require_install()
        if not install['running']:
            raise RuntimeError('Open BAS from the selected installation first')
        out = subprocess.check_output(["netstat", "-ano"], text=True, errors="ignore", timeout=30)
        ports = set()
        for line in out.splitlines():
            m = re.match(r"\s*TCP\s+127\.0\.0\.1:(\d+)\s+\S+\s+LISTENING\s+\d+", line)
            if m:
                ports.add(int(m.group(1)))
        for port in sorted(ports):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as r:
                    pages = json.loads(r.read().decode())
            except Exception as exc:
                if hasattr(exc, 'close'):
                    exc.close()
                continue
            if not isinstance(pages, list):
                continue
            for t in pages:
                if t.get("type") == "page" and "scenario/index_prepared.html" in t.get("url", ""):
                    return t
        raise RuntimeError("scenario editor page not found (открой Редактор в BAS)")

    def _cdp_eval(self, ws, expr, ap=True, to=60000):
        return ws.evaluate(expr, await_promise=ap, timeout_ms=to)

    def ensure_scen_ws(self):
        if self.scen_ws is not None:
            try:
                self._cdp_eval(self.scen_ws, "1+1", ap=False, to=8000)
                return
            except Exception:
                try: self.scen_ws.close()
                except Exception: pass
                self.scen_ws = None
        page = self._scenario_page()
        self.scen_ws = bas_cdp.Connection(page["webSocketDebuggerUrl"])

    # ---- direct editor operations (bypass studio regen: code is pre-rendered) ----
    def scenario_alive(self):
        try:
            self._scenario_page()
            return True
        except Exception:
            return False

    def wait_scenario(self, timeout_s=40):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                self.ensure_scen_ws()
                # page existing is not enough: the editor app must finish booting
                if self._cdp_eval(self.scen_ws, "typeof _TaskCollection !== 'undefined' && typeof _MainView !== 'undefined'", ap=False, to=15000):
                    return True
            except Exception:
                pass
            time.sleep(3)
        return False

    def reopen_editor(self):
        """Run kills the record-mode session (and its worker processes) - restart it."""
        try:
            result = self.request("project_restart_record_mode", {}, timeout_ms=40000)
        except Exception as exc:
            self.editor_error = str(exc)[:300]
            return False
        if failed(result):
            self.editor_error = str((result or {}).get('error') or result)[:300]
            return False
        self.editor_error = None
        if self.wait_scenario():
            return True
        self.editor_error = ('BAS accepted the restart but the editor page did not finish '
                             'booting. It may still be loading; retry in a few seconds.')
        return False
    def insert_rows(self, rows):
        self.ensure_scen_ws()
        # EJS renderer hook for module actions via _.template on the scenario page
        def ejs_render(tpl, params):
            expr = "_.template(" + json.dumps(tpl) + ")(" + json.dumps(params) + ")"
            return self._cdp_eval(self.scen_ws, expr, ap=False, to=30000)
        bas_dsl.RenderContext.ejs_render = ejs_render
        body = json.dumps(rows)
        want = [r["id"] for r in rows]
        expr = ("(function(){"
                "try{"
                "_BASHelper.BeginSingleUndoEdit();"
                "var ids=_MainView.PasteFinal(" + json.dumps(body) + ", true);"
                "_BASHelper.EndSingleUndoEdit();"
                "try{_MainView.send();}catch(se){}"
                "return JSON.stringify({ids:ids});"
                "}catch(e){try{_BASHelper.EndSingleUndoEdit();}catch(e2){}"
                "return JSON.stringify({fatal:String(e)});}"
                "})()")
        out = self._cdp_eval(self.scen_ws, expr, ap=False, to=60000)
        # post-paste render hooks can throw after the rows landed; verify presence
        check = self._cdp_eval(self.scen_ws,
            "JSON.stringify((function(){var r=[];var want=" + json.dumps(want) + ";" +
            "for(var i=0;i<want.length;i++){var t=FindTaskById(want[i]);r.push(t?1:0);}return r;})())",
            ap=False, to=30000)
        present = json.loads(check)
        landed = [want[i] for i in range(len(want)) if present[i]]
        if not landed:
            raise RuntimeError("insert failed: %s" % out)
        # push the patch to the studio so runs/backups see the change
        try:
            self._cdp_eval(self.scen_ws, "if(_MainView && _MainView.send) _MainView.send();", ap=False, to=30000)
        except Exception:
            pass
        return {"ids": landed, "note": ("paste ok, post-render hook warned: %s" % out) if "fatal" in str(out) else "ok"}

    def render_action(self, selector, params):
        cat = bas_dsl.load_catalog()
        if selector not in cat:
            raise RuntimeError("selector '%s' не найден в каталоге (%d действий). Используйте bas_list_actions." % (selector, len(cat)))
        return self.native_action(selector, params)

    def native_action(self, selector, params=None, schema_only=False):
        if selector not in bas_dsl.load_catalog():
            raise ValueError('Unknown action selector: %s' % selector)
        with self.lock:
            try:
                self.ensure_scen_ws()
            except Exception:
                if not self.reopen_editor():
                    raise RuntimeError('BAS record-mode editor could not be restored')
                self.ensure_scen_ws()
            busy = self._cdp_eval(self.scen_ws,
                "!!_GobalModel.get('isscriptexecuting') || !!_ActionUpdater.model.get('isStarted')", ap=False, to=5000)
            if busy:
                raise RuntimeError('BAS is executing or updating actions; retry when idle')
            page = self._scenario_page()
            endpoint = page['webSocketDebuggerUrl'].replace('ws://', 'http://').split('/devtools/')[0]
            with urllib.request.urlopen(endpoint + '/json/list', timeout=3) as response:
                pages = json.load(response)
            toolbox = next((p for p in pages if '/toolbox/index_prepared.html' in p.get('url', '')), None)
            if not toolbox:
                raise RuntimeError('BAS toolbox page not found')
            ws = bas_cdp.Connection(toolbox['webSocketDebuggerUrl'])
            try:
                return self._cdp_eval(ws, bas_native.expression(selector, params, schema_only), ap=True, to=15000)
            finally:
                ws.close()

    def insert_actions(self, actions, position, start_id=None):
        if not isinstance(actions, list) or not actions:
            raise ValueError('actions must be a nonempty array')
        with self.lock:
            rows = []
            nid = int(start_id or int(time.time()*1000) % 100000000)
            for action in actions:
                aid = int(action.get('id') or nid); nid = aid + 1
                rendered = self.render_action(action['selector'], action.get('params') or {})
                rows.append(bas_native.make_row(aid, int(action.get('parentid', position.get('parent_id',0))), rendered, action.get('color','white')))
            # All actions have compiled before the project is touched. No retries
            # after a mutation: transport failure must not duplicate a batch.
            request = json.dumps({'rows':rows, 'position':position})
            script = r'''(async function(p){
              var ids=p.rows.map(function(r){return r.id});
              if(new Set(ids).size!==ids.length) throw new Error('Duplicate IDs in batch');
              ids.forEach(function(id){if(FindTaskById(id)) throw new Error('Action ID already exists: '+id)});
              _BASHelper.BeginSingleUndoEdit();
              try {
                var error=_BASHelper.SetInsertPosition(p.position);
                if(error) throw new Error(error + '. Use bas_get_editor_state.insert_id (task_id:parent_id); task_id is a real action ID, not its display number.');
                var errors=[];
                var added=await _BASHelper.BulkAddActionsPart(p.rows,'white',false,errors);
                if(added.length!==ids.length) throw new Error('Incomplete paste: '+JSON.stringify(errors));
                p.rows.forEach(function(row){
                  var task=FindTaskById(row.id);
                  if(!task || task.get('code')!==row.code || Number(task.get('parentid'))!==row.parentid)
                    throw new Error('Inserted action verification failed: '+row.id);
                });
                _BASHelper.EndSingleUndoEdit();
              } catch(e) {
                _BASHelper.AbortSingleUndoEdit();
                throw e;
              }
              _MainView.send(); _MainView.render();
              return {success:true,ids:ids,undo_steps:1,generator:'BAS native'};
            })(REQUEST)'''.replace('REQUEST',request)
            return self._cdp_eval(self.scen_ws, script, ap=True, to=30000)

    def list_actions(self, group=None, filt=None):
        cat = bas_dsl.load_catalog()
        out = []
        for k, v in cat.items():
            if group and v.get("group") != group:
                continue
            if filt and filt.lower() not in k.lower() and filt.lower() not in str(v.get("description", "")).lower():
                continue
            out.append({"selector": k, "name": v.get("name"), "group": v.get("group"),
                        "description": v.get("description"),
                        "params": [p["name"] for p in v.get("props", [])]})
        return out

    def ensure_ws(self):
        self.ws = self.studio.ensure()

    def close_ws(self):
        self.ws = None
        self.studio.close()

    def close(self):
        with self.lock:
            self.close_ws()
            connection, self.scen_ws = self.scen_ws, None
            if connection is not None:
                connection.close()

    def _eval(self, expr, ap=True, to=200000):
        if self.ws is None:
            self.ensure_ws()
        return self.ws.evaluate(expr, await_promise=ap, timeout_ms=to)

    def run_log(self, timeout_ms=30000):
        """Read the run log through a dedicated connection.

        A run reloads the page, which destroys execution contexts and can leave the
        shared Agent socket unusable. Run state is a file read, so retrying is safe.
        """
        with self.lock:
            self.ensure_ws()
            return self.request('project_read_run_log', {}, timeout_ms=timeout_ms)

    def start_run(self, args):
        """Send project_run_and_wait without awaiting its page-side reply.

        The Agent page navigates during a run; a promise holding the reply is
        destroyed with the old execution context. The request is fired and
        completion is observed from the run log by wait_for_run().
        """
        payload = {'type': 'browser-tool', 'id': 'relay_' + uuid4().hex,
                   'name': 'project_run_and_wait',
                   'agent_approval': 'auto', 'input': args or {}}
        expression = ('(function(){try{window.SendMessageToBAS(%s);return true;}'
                      'catch(e){return String(e);}})()' % json.dumps(json.dumps(payload)))
        return self._eval(expression, ap=False, to=15000)

    WAIT_PROBE = r"""
(function(){
  if (window.__relayWaitInstalled) return 'already';
  window.__relayWaitInstalled = true;
  window.__relayWait = null;
  function decode(raw){
    try {
      var v = raw;
      if (typeof v === 'string' && v.length % 2 === 0 && /^[\da-f]+$/i.test(v)) {
        var b = new Uint8Array(v.length / 2);
        for (var i = 0; i < b.length; i++) b[i] = parseInt(v.slice(i*2, i*2+2), 16);
        v = new TextDecoder().decode(b);
      }
      return v;
    } catch(e){ return raw; }
  }
  var previous = window.OnMessageFromBAS;
  window.OnMessageFromBAS = function(raw){
    try {
      var v = decode(raw);
      var p = typeof v === 'string' ? JSON.parse(v) : v;
      if (p && p.type === 'agent-input-wait' && p.wait_id) window.__relayWait = p;
      if (p && p.type === 'agent-input-wait' && (p.state === 'closed' || p.state === 'cancelled'))
        window.__relayWait = null;
    } catch(e){}
    if (typeof previous === 'function') return previous.apply(this, arguments);
  };
  return 'installed';
})()
"""

    def watch_waits(self):
        """Record the pending agent-input-wait so a resource prompt can be named."""
        try:
            return self._eval(self.WAIT_PROBE, ap=False, to=8000) is not None
        except Exception:
            return False

    def pending_wait(self):
        """Describe the pending wait, or None when BAS is not asking for input."""
        try:
            raw = self._eval("JSON.stringify(window.__relayWait || null)", ap=False, to=8000)
        except Exception:
            return None
        if not raw or raw == 'null':
            return None
        try:
            value = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(value, dict) or not value.get('wait_id'):
            return None
        return {'kind': value.get('kind'), 'wait_id': value.get('wait_id'),
                'remaining_ms': value.get('remaining_ms'), 'deadline': value.get('deadline')}

    def wait_for_run(self, baseline, timeout_ms, wait_for_resources=True, resource_wait_ms=1800000):
        """Poll the run log until this run reports completion.

        COMPLETED means a log file different from the baseline appeared and carries a
        finish marker. RUNNING means the run started but never finished. Not_started
        means the deadline passed with no new log and no prompt.

        A pending resource prompt pauses the clock instead of failing: BAS will not
        start until a human fills the window, so the run deadline means nothing while
        it is open. The pause is capped by resource_wait_ms so a forgotten window
        cannot hold the caller forever; after the cap the prompt is reported.
        """
        budget = max(1.0, timeout_ms / 1000.0)
        cap = max(1.0, resource_wait_ms / 1000.0)
        deadline = time.time() + budget
        paused_at = None
        last = {}
        started = False
        asked = None
        while True:
            try:
                current = run_log_snapshot(self.run_log(timeout_ms=25000))
            except Exception as exc:
                last = {'error': str(exc)[:200]}
                current = None
            if current:
                last = current
                new_file = (current.get('file') or '') != (baseline.get('file') or '')
                if new_file or current.get('count', 0) > baseline.get('count', 0):
                    started = True
                if started and current.get('finished'):
                    return {'state': 'COMPLETED', 'log': current, 'wait': asked}
            if not started:
                wait = self.pending_wait() if wait_for_resources else None
                if wait:
                    asked = wait
                    if paused_at is None:
                        paused_at = time.time()
                    elif time.time() - paused_at > cap:
                        return {'state': 'WAITING_FOR_RESOURCES', 'log': last, 'wait': wait}
                elif asked:
                    # The prompt was answered or cancelled and no run appeared yet:
                    # give the run its normal budget again.
                    asked = None
                    paused_at = None
                    deadline = time.time() + budget
            if not asked and time.time() >= deadline:
                break
            time.sleep(1.5)
        if started:
            return {'state': 'RUNNING', 'log': last, 'wait': asked}
        if asked:
            return {'state': 'WAITING_FOR_RESOURCES', 'log': last, 'wait': asked}
        return {'state': 'NOT_STARTED', 'log': last}


    def call_tool(self, name, args, timeout_ms=120000, approval="auto"):
        with self.lock:
            direct = name in bas_editor.COMMANDS
            payload = {"type": "browser-tool", "id": "relay_" + uuid4().hex,
                       "name": name, "agent_approval": approval, "input": args or {}}
            try:
                if direct:
                    self.ensure_scen_ws()
                    reply = self._cdp_eval(self.scen_ws, bas_editor.expression(payload, timeout_ms), to=timeout_ms + 5000)
                else:
                    self.ensure_ws()
                    reply = self._eval(agent_expression(payload, timeout_ms), to=timeout_ms + 5000)
                if reply == 'RELAY_TIMEOUT':
                    raise TimeoutError(f"BAS tool '{name}' did not reply before its deadline")
                if not isinstance(reply, dict) or reply.get('id') != payload['id'] or 'data' not in reply:
                    raise RuntimeError(f"Invalid reply for BAS tool '{name}'")
                return reply
            except Exception:
                if direct:
                    connection, self.scen_ws = self.scen_ws, None
                    if connection is not None:
                        connection.close()
                else:
                    self.close_ws()
                raise

    def request(self, name, args, timeout_ms):
        """Read requests may reconnect. A write with an unknown outcome is not resent."""
        read_only = name in READ_ONLY_COMMANDS
        resource_read = name == 'project_get_resources'
        deadline = time.monotonic() + timeout_ms / 1000
        for attempt in range(2 if read_only else 1):
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            attempt_ms = min(remaining_ms, 8000) if resource_read and not attempt else remaining_ms
            try:
                data = agent_data(self.call_tool(name, args, attempt_ms))
            except TimeoutError:
                if not resource_read or attempt or time.monotonic() >= deadline:
                    raise
                continue
            except (OSError, RuntimeError, websocket.WebSocketException):
                if not read_only or attempt or time.monotonic() >= deadline:
                    raise
                continue
            if read_only and not attempt and isinstance(data, dict) and data.get('record_mode_starting'):
                if self.wait_scenario(timeout_s=min(15, max(0, deadline - time.monotonic()))):
                    continue
            return data


AGENT_CALL_JS = r"""
(function(request, timeout) {
  if (typeof window.SendMessageToBAS !== 'function') {
    throw new Error('BAS Agent is still loading');
  }
  const key = Symbol.for('bas-mcp-relay.agent-replies');
  const state = window[key] || (window[key] = {pending: new Map()});

  function attach() {
    const previous = window.OnMessageFromBAS;
    if (state.handler && previous === state.handler) return;
    state.previous = previous;
    state.handler = function(raw, ...args) {
      let message;
      try {
        let value = raw;
        if (typeof value === 'string' && value.length % 2 === 0 && /^[\da-f]+$/i.test(value)) {
          const bytes = new Uint8Array(value.length / 2);
          for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(value.slice(i * 2, i * 2 + 2), 16);
          value = new TextDecoder().decode(bytes);
        }
        message = typeof value === 'string' ? JSON.parse(value) : value;
      } catch (_) {
        // Agent also receives messages outside the Relay JSON protocol.
      }
      const finish = message && state.pending.get(message.id);
      if (finish && message.type === 'browser-tool-progress') return;
      if (finish && message.type === 'browser-tool-result') {
        finish(message);
        return;
      }
      if (typeof previous === 'function') return previous.call(this, raw, ...args);
    };
    window.OnMessageFromBAS = state.handler;
  }

  return new Promise((resolve, reject) => {
    function finish(reply, error) {
      clearTimeout(timer);
      state.pending.delete(request.id);
      if (state.pending.size === 0) {
        clearInterval(state.watch);
        if (window.OnMessageFromBAS === state.handler) window.OnMessageFromBAS = state.previous;
        delete window[key];
      }
      if (error) reject(error);
      else resolve(reply);
    }
    const timer = setTimeout(() => finish('RELAY_TIMEOUT'), timeout);
    state.pending.set(request.id, finish);
    try {
      attach();
      // Agent can replace its callback while the editor is opening or reloading.
      if (!state.watch) state.watch = setInterval(attach, 50);
      window.SendMessageToBAS(JSON.stringify(request));
    } catch (error) {
      finish(null, error);
    }
  });
})
"""

def agent_expression(payload, timeout_ms):
    return f'{AGENT_CALL_JS.strip()}({json.dumps(payload)}, {int(timeout_ms)})'


def failed(value):
    return isinstance(value, dict) and (bool(value.get('is_error')) or value.get('success') is False)


def agent_data(reply):
    data = reply['data']
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            pass
    if failed(reply) and not failed(data):
        return {'is_error': True, 'error_text': reply.get('error_text') or str(data)}
    return data


bridge = Bridge()

def tool_result(text, is_error=False):
    try:
        is_error = is_error or failed(json.loads(text))
    except (ValueError, TypeError):
        pass
    return {"content": [{"type": "text", "text": text}], "isError": is_error}

def handle(req):
    global INITED
    method = req.get("method")
    if method == "initialize":
        return {"protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bas-relay", "version": "2.2.1"}}
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        extra = [
            {"name":"bas_get_action_schema", "description":"Native BAS action fields, control types, defaults and select options. Element actions include the required params.css field (stored in dat.p); selector means the action name. Requires idle editor.",
             "inputSchema":{"type":"object","properties":{"selector":{"type":"string"}},"required":["selector"]}},
            {"name": "bas_render_action", "description": TOOLS[0][1],
             "inputSchema": {"type":"object","properties":{"selector":{"type":"string","description":"BAS action name, e.g. clickelement"},"params":{"type":"object","description":"Fields from bas_get_action_schema; element actions require css: a nonempty CSS selector string.","additionalProperties":True}},"required":["selector"]}},
            {"name": "bas_insert_actions", "description": TOOLS[1][1],
             "inputSchema": {"type":"object","properties":{"actions":{"type":"array","minItems":1,"items":{"type":"object","properties":{"selector":{"type":"string"},"params":{"type":"object","additionalProperties":True},"id":{"type":"integer","minimum":1},"parentid":{"type":"integer","minimum":0},"color":{"type":"string"}},"required":["selector"],"additionalProperties":False}},"position":{"type":"object","properties":{"task_id":{"type":"integer"},"parent_id":{"type":"integer","minimum":0}},"required":["task_id","parent_id"],"additionalProperties":False},"start_id":{"type":"integer","minimum":1}},"required":["actions","position"]}},
            {"name": "bas_list_actions", "description": "Каталог действий BAS (405): selector, группа, параметры. args: group, filter",
             "inputSchema": {"type":"object","properties":{"group":{"type":"string"},"filter":{"type":"string"}}}},
        ]
        listed = extra + bas_resources.tools() + [{"name": n, "description": d, "inputSchema": s} for n, d, s, _, _ in TOOLS[2:]]
        for item in listed:
            if item['name'] == 'bas_insert_actions':
                position = item['inputSchema']['properties']['position']
                position['description'] = 'Use the actual task_id:parent_id pair from bas_get_editor_state.insert_id; display numbers are not action IDs.'
                position['properties']['task_id']['description'] = 'Signed real BAS action ID; never assume 1 means Initialize. Zero is the empty-Main position.'
                position['properties']['parent_id']['description'] = 'Real parent container ID from the same insertion pair.'
            for key, value in item['inputSchema'].get('properties', {}).items():
                if value.get('type') == 'array' and 'items' not in value:
                    value['items'] = {'type':'object'}
        return {"tools": listed}
    if method == "tools/call":
        name = req["params"]["name"]
        args = req["params"].get("arguments") or {}
        # Some MCP clients expose untyped array entries as JSON strings.
        args = dict(args)
        for key in ("actions", "groups", "take"):
            if key in args:
                try:
                    args[key] = [json.loads(v) if isinstance(v, str) else v for v in args[key]]
                    if not all(isinstance(v, dict) for v in args[key]):
                        raise ValueError("entries must be objects")
                except (ValueError, TypeError) as exc:
                    return tool_result("Invalid %s: %s" % (key, exc), True)
        # direct editor ops (not via BAS bridge)
        if name in {v['name'] for v in bas_resources.tools()}:
            try:
                if name=='bas_resources_schema':
                    out={'success':True,'resource_schema':bas_resources.definition_schema(),'supported_fields':{k:sorted(bas_resources.COMMON|v) for k,v in bas_resources.SPECIFIC.items()},
                         'notes':['Project input definitions shown in the standard BAS resource dialog, not runtime resource creation.',
                                  'required is available for FixedString. FilesFromDirectory is an input-file source, not an output-folder string.',
                                  'LinesFromFile read_lines=false selects a file path; use FixedString for a plain folder-path setting.',
                                  'Changing resources does not save the main project file.']}
                elif name=='bas_resource_render':out=bas_resources.render(args['resource'])
                else:
                    service=bas_resources.Resources(bridge.resource_transport,bridge.lock)
                    if name=='bas_resources_list':
                        include=args.get('include_values',False)
                        if not isinstance(include,bool):raise ValueError('include_values must be a boolean')
                        out=service.list(include)
                    elif name=='bas_resource_create':out=service.write(args['resource'],expected_revision=args.get('expected_revision'))
                    else:
                        changes=args.get('changes')
                        if not isinstance(changes,dict):raise ValueError('changes must be an object')
                        if 'name' in changes and changes['name']!=args['name']:raise ValueError('Resource renaming requires updating all usages and is not supported')
                        definition=dict(changes);definition['name']=args['name']
                        out=service.write(definition,update=True,expected_revision=args.get('expected_revision'))
                return tool_result(json.dumps(out,ensure_ascii=False))
            except Exception as e:
                return tool_result(json.dumps({'success':False,'is_error':True,'error_text':str(e)},ensure_ascii=False),True)
        if name == 'bas_project_info':
            try:
                return tool_result(json.dumps(bas_project_identity.project_info(),ensure_ascii=False))
            except Exception as e:
                return tool_result(json.dumps({'success':False,'is_error':True,'name':None,'path':None,'error_text':str(e)},ensure_ascii=False),True)
        if name == 'bas_get_action_schema':
            try:
                return tool_result(json.dumps(bridge.native_action(args['selector'], schema_only=True),ensure_ascii=False))
            except Exception as e:
                return tool_result('schema error: %s' % e, True)
        if name == "bas_run":
            try:
                # A run needs the record-mode editor. Blindly firing and waiting
                # would burn the whole timeout on a session BAS never accepts.
                had_editor = bridge.scenario_alive()
                if not had_editor:
                    bridge.editor_error = None
                    had_editor = bridge.reopen_editor()
                if not had_editor:
                    # The editor can be mid-boot after a helper restart; give it one
                    # more pass before reporting a failure.
                    for _ in range(3):
                        if bridge.wait_scenario(timeout_s=25):
                            had_editor = True
                            break
                if not had_editor:
                    return tool_result(json.dumps({
                        'success': False,
                        'run_state': 'EDITOR_UNAVAILABLE',
                        'error_text': ('The record-mode editor is not running, so BAS cannot accept a run. '
                                       'Reported by BAS: %s' % (bridge.editor_error or 'no detail'))
                        + '. If a startup dialog is stuck, restart BAS.',
                        'transport': {'editor': 'direct-cdp', 'studio': 'cdp-local-document'},
                    }, ensure_ascii=False, indent=1), True)
                deadline_ms = int(args.get('timeout_ms') or 300000)
                wait_resources = args.get('wait_for_resources')
                if not isinstance(wait_resources, bool):
                    wait_resources = True
                resource_cap_ms = int(args.get('resource_wait_ms') or 1800000)
                try:
                    baseline = run_log_snapshot(bridge.run_log(timeout_ms=30000))
                except Exception:
                    baseline = {}
                # Installed before the run: a run reloads the Agent page and the probe
                # would be lost afterwards. The probe only records, it never answers.
                bridge.watch_waits()
                fired = bridge.start_run(args)
                if fired is not True:
                    return tool_result('run error: BAS did not accept the run request: %s' % fired, True)
                outcome = bridge.wait_for_run(baseline, deadline_ms, wait_resources, resource_cap_ms)
                data = {'success': outcome['state'] == 'COMPLETED',
                        'run_state': outcome['state'],
                        'run_log': outcome.get('log'),
                        'timeout_ms': deadline_ms,
                        'transport': {'editor': 'direct-cdp', 'studio': 'cdp-local-document'}}
                if outcome['state'] == 'NOT_STARTED':
                    data['error_text'] = ('The run did not produce a log entry before the deadline. '
                                          'Check that the record-mode editor is open and idle.')
                elif outcome['state'] == 'RUNNING':
                    data['error_text'] = 'The run started but did not report completion before the deadline.'
                elif outcome['state'] == 'WAITING_FOR_RESOURCES':
                    wait = outcome.get('wait') or {}
                    data['pending_wait'] = wait
                    data['error_text'] = (
                        'BAS is waiting for project resource values and has not started the project. '
                        'The window is open in BAS (kind "%s", wait_id %s); fill it there and the run '
                        'continues on its own. The Agent page has no resource form, so the values '
                        'cannot be supplied from here. To set them before a run, use '
                        'bas_resources_list and bas_resource_update.' % (wait.get('kind') or 'resources',
                                                                          wait.get('wait_id') or 'unknown'))
                if data['success'] and had_editor and not bridge.scenario_alive():
                    data['editor_reopened'] = bridge.reopen_editor()
                return tool_result(json.dumps(data, ensure_ascii=False, indent=1),
                                   outcome['state'] != 'COMPLETED')
            except Exception as exc:
                return tool_result(f'run error: {exc}', True)
        if name == "bas_render_action":
            try:
                out = json.dumps(bridge.render_action(args.get("selector"), args.get("params") or {}), ensure_ascii=False)
                return tool_result(out)
            except Exception as e:
                return tool_result("render error: %s" % e, True)
        if name == "bas_insert_actions":
            try:
                out = bridge.insert_actions(args.get('actions'),args.get('position') or {'task_id':0,'parent_id':0},args.get('start_id'))
                return tool_result(json.dumps(out,ensure_ascii=False))
            except Exception as e:
                return tool_result('insert error: %s' % e, True)
        if name == "bas_list_actions":
            try:
                out = bridge.list_actions(args.get("group"), args.get("filter"))
                return tool_result(json.dumps(out, ensure_ascii=False, indent=1))
            except Exception as e:
                return tool_result("list error: %s" % e, True)
        # undo/redo live in the editor engine; the studio route needs a record-mode session
        if name in ("bas_revert", "bas_restore_quick"):
            try:
                if not bridge.wait_scenario(timeout_s=6) and not bridge.reopen_editor():
                    raise RuntimeError('BAS record-mode editor is unavailable')
                if name == 'bas_revert':
                    expression = '_BASHelper.ProjectRevert()'
                else:
                    # ProjectRestoreQuick takes a saved baseline. The public MCP
                    # command is a one-step redo, matching BAS's Redo button.
                    expression = """(function() {
                      if (!_UndoManager.CanRedo()) return {is_error:true,error_text:'Nothing to redo'};
                      _MainView.Redo();
                      return {success:true};
                    })()"""
                data = bridge._cdp_eval(bridge.scen_ws, expression, to=15000)
                if not isinstance(data, dict):
                    raise RuntimeError('Invalid reply from BAS editor')
                return tool_result(json.dumps(data, ensure_ascii=False))
            except Exception as exc:
                return tool_result(f'undo/redo error: {exc}', True)
        for n, d, s, bas_name, argmap in TOOLS:
            if n == name:
                try:
                    data = bridge.request(bas_name, argmap(args), timeout_ms=60000)
                    return tool_result(json.dumps(data, ensure_ascii=False, indent=1))
                except Exception as exc:
                    return tool_result(f'relay error: {exc}', True)
        return tool_result("unknown tool " + name, True)
    if method == "ping":
        return {}
    return {"error": {"code": -32601, "message": "method not found: %s" % method}}

def configure_stdio():
    # MCP pipes carry UTF-8 even when Windows or the launcher selects CP1251.
    for stream, errors in ((sys.stdin, 'strict'), (sys.stdout, 'strict'),
                           (sys.stderr, 'backslashreplace')):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure is not None:
            reconfigure(encoding='utf-8', errors=errors)


def main():
    configure_stdio()
    import bas_runtime
    status = bas_runtime.Status()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                continue
            try:
                if req.get('method') == 'tools/call':
                    status.begin((req.get('params') or {}).get('name', 'unknown'))
                resp = handle(req)
            except Exception as exc:
                resp = tool_result("relay error: %s" % exc, True)
            finally:
                if req.get('method') == 'tools/call':
                    status.finish(locals().get('resp'))
            if resp is None and "id" not in req:
                continue
            if "id" in req:
                out = {"jsonrpc": "2.0", "id": req["id"]}
                if "error" in resp:
                    out["error"] = resp["error"]
                else:
                    out["result"] = resp
                sys.stdout.write(json.dumps(out) + "\n")
                sys.stdout.flush()
    finally:
        bridge.close()
        status.close()

if __name__ == "__main__":
    main()
