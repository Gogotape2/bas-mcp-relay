"""Compile action forms using the running BAS toolbox, without executing them."""
import base64
import json
import re

NATIVE_JS = r"""
(async function(request){
  if (typeof _MainView === 'undefined' || typeof BrowserAutomationStudio_SaveControls !== 'function')
    throw new Error('BAS toolbox is not ready');
  var oldState=_GobalModel.get('state'), oldEdit=_GobalModel.get('isedit');
  var oldDat=window.CurrentDat, saved=null;
  var append=window.BrowserAutomationStudio_Append, invalid=window.Invalid;
  var previewDisabled=PreviewModel.isDisabled;
  var oldSelector=JSON.parse(JSON.stringify(_SelectorModel.toJSON()));
  PreviewModel.isDisabled=true;
  try { saved=BrowserAutomationStudio_SaveControls(); } catch(ignore) {}
  function unpack(code) {
    var match=/\/\*Dat:([^*]+)\*\//.exec(code);
    if(!match) throw new Error('BAS did not return action metadata');
    return JSON.parse(b64_to_utf8(match[1]));
  }
  try {
    // Render DOM-element forms independently of the recorder's last target/image.
    _SelectorModel.set({is_image:false,css:'',css1:'',css2:'',css3:'',
      current:'css',match:'',xpath:'',version:'1.0',is_ai_generated:false});
    // Reset first: Backbone does not re-render an unchanged state.
    _GobalModel.set('state','main');
    _GobalModel.set('state',request.selector);
    var readyBy=Date.now()+8000;
    while($('[data-is-code-editor=true]').toArray().some(function(el){return !window[el.id] || !window[el.id].Editor})) {
      if(Date.now()>readyBy) throw new Error('Code editor initialization timed out');
      await new Promise(function(resolve){setTimeout(resolve,25)});
    }
    var dat=unpack(BrowserAutomationStudio_SaveControls());
    if(dat.s !== request.selector) throw new Error('Action form did not open');
    var fields=dat.d.map(function(d){
      var result=JSON.parse(JSON.stringify(d));
      if(d.type==='select') result.options=$('#'+d.id+' option').map(function(){return {value:$(this).val(),label:$(this).text()}}).get();
      return result;
    });
    if(dat.p) fields.push({id:'css',type:'text',data:'',required:true,
      storage:'p.css',description:'CSS selector of the target element. BAS variables/resources are supported.'});
    if(request.schemaOnly) return {selector:request.selector,fields:fields,dat:dat};
    if(Object.prototype.hasOwnProperty.call(request.params,'css')) {
      if(!dat.p) throw new Error('Action '+request.selector+' has no element selector; use its ordinary fields from bas_get_action_schema');
      var css=request.params.css;
      if(typeof css!=='string' || !css.trim() || css.length>32768 || /[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(css))
        throw new Error('css must be a nonempty string of at most 32768 characters');
      dat.p.css=css; dat.p.css1=css; dat.p.css2=''; dat.p.css3='';
      dat.p.current='css'; dat.p.is_image=false; dat.p.version='1.0';
      dat.p.match=''; dat.p.xpath=''; delete dat.p.pid; delete dat.p.ig; delete dat.p.gd;
    } else if(dat.p) throw new Error('Element action '+request.selector+' requires params.css; the current recorder target is not used');
    Object.keys(request.params).forEach(function(key){
      if(key==='css') return;
      var field=dat.d.find(function(d){return d.id===key});
      if(!field) throw new Error('Unknown or inactive parameter '+key+' for '+request.selector);
      var value=request.params[key];
      if(value && typeof value==='object' && !Array.isArray(value)) {
        if(value.type && value.type!==field.type) throw new Error('Wrong control type for '+key+': expected '+field.type);
        if(!Object.prototype.hasOwnProperty.call(value,'data')) throw new Error('Missing data for '+key);
        if(value.class) {
          if(field.type!=='constr') throw new Error('class only applies to constructor fields');
          field.class=value.class;
        }
        value=value.data;
      }
      if(field.type==='check') {
        if(typeof value!=='boolean') throw new Error(key+' must be a boolean');
      } else {
        if(typeof value!=='string' && typeof value!=='number') throw new Error(key+' must be a string or number');
        value=String(value);
        if(field.type==='constr' && value.indexOf('expr:')===0) {
          field.class='expression'; value=value.slice(5);
        }
        if(field.type==='var') value=value.replace(/^\[\[|\]\]$/g,'').toUpperCase();
        if(field.type==='select') {
          var options=fields.find(function(d){return d.id===key}).options || [];
          if(options.length && !options.some(function(o){return o.value===value})) throw new Error('Invalid selection for '+key);
        }
      }
      field.data=value; field.is_def=false;
    });
    BrowserAutomationStudio_EditStart(utf8_to_b64(JSON.stringify(dat)));
    // EditStart can keep the same state, so Backbone does not re-render this input.
    if(dat.p) {
      $('#selector-input').removeAttr('disabled').val(dat.p.css);
      $('#selector').text('css');
    }
    var captured=null, errors=[];
    window.BrowserAutomationStudio_Append=function(){
      if(captured) throw new Error('Action generated multiple appends');
      captured=Array.prototype.slice.call(arguments);
    };
    window.Invalid=function(message){errors.push(String(message))};
    PreviewModel.isDisabled=true;
    _MainView.accept();
    if(errors.length) throw new Error(errors.join('; '));
    if(!captured || typeof captured[1]!=='string') throw new Error('Native generator returned no code (unsupported form or invalid parameters)');
    var actual=unpack(captured[1]);
    if(dat.p && (!actual.p || actual.p.css!==dat.p.css || actual.p.css1!==dat.p.css1 || actual.p.current!=='css' || actual.p.is_image!==false))
      throw new Error('Native generator changed or dropped element CSS selector');
    Object.keys(request.params).forEach(function(key){
      if(key==='css') return;
      var expected=dat.d.find(function(d){return d.id===key});
      var found=actual.d.find(function(d){return d.id===key});
      if(!found || found.type!==expected.type || JSON.stringify(found.data)!==JSON.stringify(expected.data) || found.class!==expected.class)
        throw new Error('Native generator changed or dropped parameter '+key+': expected '+JSON.stringify(expected)+'; actual '+JSON.stringify(found));
    });
    return {selector:request.selector,dat:actual,code:captured[1],fields:fields};
  } finally {
    window.BrowserAutomationStudio_Append=append;
    window.Invalid=invalid;
    try {
      _GobalModel.set('state','main');
      if(saved && oldState!=='main') {
        var match=/Dat:([^*]+)/.exec(saved);
        if(match) BrowserAutomationStudio_EditStart(match[1]);
        else _GobalModel.set('state',oldState);
      } else _GobalModel.set('state',oldState);
    } finally {
      _GobalModel.set('isedit',oldEdit);
      window.CurrentDat=oldDat;
      _SelectorModel.clear({silent:true});
      _SelectorModel.set(oldSelector,{silent:true});
      PreviewModel.isDisabled=previewDisabled;
    }
  }
})(REQUEST)
"""

def expression(selector, params=None, schema_only=False):
    if params is not None and not isinstance(params,dict):
        raise ValueError('params must be an object')
    return NATIVE_JS.replace('REQUEST',json.dumps({'selector':selector,'params':params or {},'schemaOnly':schema_only},ensure_ascii=True))

def make_row(aid, parentid, rendered, color='white'):
    return {'id':aid,'parentid':parentid,'name':rendered['selector'],
            'code':rendered['code'],'color':color,'internal_label_id':'',
            'is_favorite':False,'donotexecuteduringrecord':False,'is_selected':False,
            'is_fold':False,'fd':None}

def decode_dat(code):
    return json.loads(base64.b64decode(re.search(r'/\*Dat:([^*]+)\*/',code).group(1)))
