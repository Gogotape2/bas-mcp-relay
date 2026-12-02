# -*- coding: utf-8 -*-
# BAS DSL converter: selector + params -> editor row (Dat marker + rendered code).
# Catalog: dumped from the live editor (_A). Module code templates: EJS from modules/*/, rendered by _.template in the scenario page.
# Builtin actions: hardcoded DSL templates (verified against real projects).
import json, os, re, base64, glob, time

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(HERE, "bas_catalog.json")
MODULES = None  # autodetect below

def _find_modules_dir():
    cands = [
        os.path.join(os.environ.get("APPDATA", ""), "BrowserAutomationStudio", "apps"),
        r"C:\Program Files\BrowserAutomationStudio\apps",
        r"C:\Program Files (x86)\BrowserAutomationStudio\apps",
        r"D:\BrowserAutomationStudio\apps",
    ]
    for base in cands:
        if not os.path.isdir(base):
            continue
        for v in sorted(os.listdir(base), reverse=True):
            m = os.path.join(base, v, "modules")
            if os.path.isdir(m) and glob.glob(os.path.join(m, "*", "manifest.json")):
                return m
    return None

MODULES = _find_modules_dir()

# ---- builtin DSL templates (action selector -> python format with {param}) ----
# Only patterns verified against real BAS project sources. Others -> clear error.
BUILTIN_TEMPLATES = {
    "log":      'log({LogText})',
    "sleep":    'sleep({sleepfrom})!',
    "if":       '_if({IfExpression}, function(){',
    "fail":     'fail({FailMessage})',
    "die":      'die({FailMessage})',
    "success":  'success({SuccessMessage})',
    "break":    'break!',
    "continue": 'continue!',
    "setvariable": '{SetVariableName} = {SetVariableValue}',
    "executefunction": '{FunctionName}()!',
}

def load_catalog():
    with open(CATALOG, encoding="utf-8") as f:
        return json.load(f)

def build_module_index():
    """_A key -> (module_dir, code_template_text, manifest_action)"""
    idx = {}
    if not MODULES:
        return idx
    for mf in glob.glob(os.path.join(MODULES, "*", "manifest.json")):
        try:
            d = json.load(open(mf, encoding="utf-8"))
        except Exception:
            continue
        moddir = os.path.dirname(mf)
        for a in d.get("actions", []):
            code = a.get("code") or []
            tpl_file = code[0].get("file") if code else None
            tpl = None
            if tpl_file:
                p = os.path.join(moddir, tpl_file)
                if os.path.exists(p):
                    tpl = open(p, encoding="utf-8", errors="ignore").read()
            idx[a["name"]] = {"dir": moddir, "template": tpl, "manifest": a}
    return idx

def make_dat(selector, params):
    """params: {prop_id: value}. Values: plain string -> constr; 'expr:...' -> expression."""
    d = []
    for pid, val in params.items():
        if isinstance(val, str) and val.startswith("expr:"):
            d.append({"id": pid, "type": "expression", "data": val[5:]})
        else:
            entry = {"id": pid, "type": "constr", "data": val}
            if re.match(r"^-?\d+(\.\d+)?$", str(val)):
                entry["class"] = "int"
            d.append(entry)
    return {"s": selector, "v": 1, "f": [], "uw": "0", "ut": "0", "uto": "0", "um": "0", "d": d}

def dat_marker(dat):
    return "/*Dat:" + base64.b64encode(json.dumps(dat, separators=(",", ":")).encode()).decode() + "*/"

def make_row(aid, parentid, selector, params, color="white", extra_code=None):
    cat = load_catalog()
    if selector not in cat:
        raise KeyError("selector '%s' not in catalog" % selector)
    props = [p["name"] for p in cat[selector].get("props", [])]
    unknown = [k for k in params if k not in props]
    if unknown:
        raise KeyError("unknown params for '%s': %s (available: %s)" % (selector, unknown, props))
    dat = make_dat(selector, params)

    def prep(v):
        if isinstance(v, str) and v.startswith("expr:"):
            return v[5:]
        s = str(v)
        return s if re.match(r"^-?\d+(\.\d+)?$", s) else json.dumps(s, ensure_ascii=False)

    quoted = {k: prep(v) for k, v in params.items()}
    rendered = render_code(selector, quoted)
    if rendered is None and extra_code is not None:
        rendered = extra_code
    code = dat_marker(dat)
    if rendered:
        code += "\n" + rendered
    return {"id": aid, "parentid": parentid, "name": selector, "code": code, "color": color,
            "internal_label_id": "", "is_favorite": False, "donotexecuteduringrecord": False,
            "is_selected": False, "is_fold": False, "fd": None}

# ---- code rendering ----
class RenderContext:
    """Hook set by the relay: fn(ejs_template_text, params_dict) -> rendered string (JS _.template)."""
    ejs_render = None

def _py_fmt_template(tpl, params):
    """Builtin templates use {Param} placeholders; braces in JS code are doubled {{."""
    out = tpl
    for k, v in params.items():
        out = out.replace("{" + k + "}", v)
    return out

def render_code(selector, params):
    cat = load_catalog()
    if selector not in cat:
        raise KeyError("selector '%s' not in catalog" % selector)
    if selector == "custom":
        value = params.get("Code", '""')
        try:
            decoded = json.loads(value)
            return decoded if isinstance(decoded, str) else value
        except (ValueError, TypeError):
            return value
    if selector in BUILTIN_TEMPLATES:
        tpl = BUILTIN_TEMPLATES[selector]
        if selector == "javascript":
            return None  # needs dedicated handling, see bas_javascript below
        try:
            return _py_fmt_template(tpl, {k: str(v) for k, v in params.items()})
        except KeyError as e:
            raise KeyError("missing param %s for %s" % (e, selector))
    idx = render_code.module_index
    if idx is None:
        idx = render_code.module_index = build_module_index()
    info = idx.get(selector)
    if not info or not info["template"]:
        raise KeyError("no code template for '%s'" % selector)
    if RenderContext.ejs_render is None:
        raise RuntimeError("EJS renderer not attached (scenario page unavailable)")
    return RenderContext.ejs_render(info["template"], params)

render_code.module_index = None
