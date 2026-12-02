"""Project commands that BAS handles in the editor itself."""
import json

COMMANDS = frozenset({
    'project_get', 'project_backup', 'project_get_editor_state',
    'project_get_function_schema', 'project_insert_code', 'project_insert_code_batch',
    'project_replace_code', 'project_remove_code', 'project_move_code',
    'project_duplicate_code', 'project_set_color', 'project_set_comments',
    'project_add_function', 'project_rename_function', 'project_delete_function',
    'project_duplicate_function', 'project_get_undo_state', 'project_revert',
    'project_restore_quick', 'project_debug_read_log',
    'project_get_thread_settings', 'project_set_thread_settings',
})

DISPATCH = r"""
(function(request, timeout) {
  if (typeof _BASHelper !== 'object' || typeof _BASHelper.OnMessageFromHelperHex !== 'function')
    throw new Error('BAS editor command handler is unavailable');
  const helper = _BASHelper, key = Symbol.for('bas-relay.editor-replies');
  const state = helper[key] || (helper[key] = {pending: new Map()});
  if (!state.router) {
    state.previous = helper.SendMessage;
    state.router = function(type, id, data) {
      const finish = state.pending.get(id);
      if (finish && type === 'browser-tool-progress') return;
      if (finish && type === 'browser-tool-result') {
        finish({id, type, data}); return;
      }
      return state.previous.apply(this, arguments);
    };
    helper.SendMessage = state.router;
  }
  return new Promise((resolve, reject) => {
    let done = false;
    function finish(reply, error) {
      if (done) return;
      done = true;
      clearTimeout(timer);
      state.pending.delete(request.id);
      if (!state.pending.size) {
        if (helper.SendMessage === state.router) helper.SendMessage = state.previous;
        delete helper[key];
      }
      if (error) reject(error); else resolve(reply);
    }
    const timer = setTimeout(() => finish(null, Error('BAS editor request timed out; inspect state before retrying')), timeout);
    state.pending.set(request.id, finish);
    try {
      const bytes = new TextEncoder().encode(JSON.stringify(request));
      const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
      Promise.resolve(helper.OnMessageFromHelperHex(hex)).catch(error => finish(null, error));
    } catch (error) { finish(null, error); }
  });
})
"""


def expression(payload, timeout_ms):
    if payload.get('name') not in COMMANDS:
        raise ValueError('This command requires the studio bridge')
    return DISPATCH.strip() + '(' + json.dumps(payload, ensure_ascii=True) + ', ' + str(int(timeout_ms)) + ')'
