"""Project input resources, using BAS's native resource tools, not runtime RCreate."""
import copy
import hashlib
import json
import re
import xml.etree.ElementTree as ET

MAX_XML_BYTES=1024*1024
MAX_RESOURCES=5000
MAX_TEXT=32768
MAX_OPTIONS=1000
INTEGER_MIN=-(2**31)
INTEGER_MAX=2**31-1
TYPES=('FixedString','FixedInteger','RandomString','RandomInteger','Select','LinesFromFile','FilesFromDirectory')
COMMON={'name','type','description','section','visible','enabled','advanced'}
SPECIFIC={
 'FixedString':{'default','required'}, 'FixedInteger':{'default','minimum','maximum'},
 'RandomString':{'default'},'RandomInteger':{'minimum','maximum','default_minimum','default_maximum'},
 'Select':{'options','selected','selection_mode'},
 'LinesFromFile':{'default','read_lines','mix','max_success','max_fail','max_simultaneous','interval_ms'},
 'FilesFromDirectory':{'default','wildcard','mix','max_success','max_fail','max_simultaneous','interval_ms'},
}

def text(value,label):
    if not isinstance(value,str) or len(value)>MAX_TEXT: raise ValueError(label+' must be a string of at most %d characters'%MAX_TEXT)
    if re.search('[\x00-\x08\x0b\x0c\x0e-\x1f]',value): raise ValueError(label+' contains invalid XML characters')
    return value

def name(value):
    if not isinstance(value,str) or not 1<=len(value)<=128 or not value.isidentifier():
        raise ValueError('Resource name must be a Unicode identifier, 1–128 characters (letters, digits and underscore; no leading digit)')
    return value

def integer(value,label,minimum=INTEGER_MIN,maximum=INTEGER_MAX):
    if isinstance(value,bool) or not isinstance(value,int) or not minimum<=value<=maximum:
        raise ValueError('%s must be an integer in [%d, %d]'%(label,minimum,maximum))
    return value

def boolean(value,label):
    if not isinstance(value,bool): raise ValueError(label+' must be a JSON boolean')
    return '1' if value else '0'

def put(node,key,value):
    child=node.find(key)
    if child is None: child=ET.SubElement(node,key)
    child.text=str(value)

def localized(node,key,value):
    child=node.find(key)
    if child is None: child=ET.SubElement(node,key)
    if isinstance(value,str): value={'ru':value,'en':value}
    if not isinstance(value,dict) or not value or len(value)>20: raise ValueError(key+' must be text or a language-to-text object')
    child.text=None
    for language,label in value.items():
        if not re.fullmatch('[a-z]{2}(?:[-_][A-Za-z0-9]{2,8})?',language): raise ValueError('Invalid language: '+str(language))
        child.set(language,text(label,key))

def build(definition,existing=None):
    if not isinstance(definition,dict): raise ValueError('resource must be an object')
    resource_name=name(definition.get('name'))
    kind=definition.get('type') or (existing.findtext('Type') if existing is not None else None)
    if kind not in TYPES: raise ValueError('Unsupported resource type: '+str(kind))
    unknown=set(definition)-COMMON-SPECIFIC[kind]
    if unknown: raise ValueError('Unsupported fields for %s: %s'%(kind,', '.join(sorted(unknown))))
    if existing is not None and existing.findtext('Type')!=kind:
        raise ValueError('Changing a resource type is not supported by update; recreate explicitly after checking usages')
    node=copy.deepcopy(existing) if existing is not None else ET.Element('Model')
    put(node,'Name',resource_name);put(node,'Type',kind)
    if existing is None:
        localized(node,'Description',definition.get('description',resource_name))
        localized(node,'SectionName',definition.get('section',''))
        for key,value in [('VisibilityConditionValue',''),('VisibilityConditionVariable',''),('IsAdvanced','0'),('Visible','1'),('Enabled','1'),('AllowedTypes',kind)]:put(node,key,value)
    else:
        for key,tag in [('description','Description'),('section','SectionName')]:
            if key in definition:localized(node,tag,definition[key])
    for key,tag in [('visible','Visible'),('enabled','Enabled'),('advanced','IsAdvanced')]:
        if key in definition:put(node,tag,boolean(definition[key],key))
    def previous(key,fallback):
        value=node.findtext(key)
        return fallback if value is None or value=='' else value
    if kind in ('FixedString','RandomString'):
        if 'default' in definition or existing is None:put(node,'Value',text(definition.get('default',''),'default'))
        if kind=='FixedString' and ('required' in definition or existing is None):put(node,'NotEmpty',boolean(definition.get('required',False),'required'))
    elif kind=='FixedInteger':
        low=integer(definition.get('minimum',int(previous('MinValue',0))),'minimum')
        high=integer(definition.get('maximum',int(previous('MaxValue',INTEGER_MAX))),'maximum')
        if low>high: raise ValueError('minimum exceeds maximum')
        default=integer(definition.get('default',int(previous('Value',low))),'default',low,high)
        for key,value in [('MinValue',low),('MaxValue',high),('Value',default)]:put(node,key,value)
    elif kind=='RandomInteger':
        low=integer(definition.get('minimum',int(previous('MinDesignValue',0))),'minimum')
        high=integer(definition.get('maximum',int(previous('MaxDesignValue',INTEGER_MAX))),'maximum')
        if low>high:raise ValueError('minimum exceeds maximum')
        a=integer(definition.get('default_minimum',int(previous('MinUserValue',low))),'default_minimum',low,high)
        b=integer(definition.get('default_maximum',int(previous('MaxUserValue',high))),'default_maximum',low,high)
        if a>b:raise ValueError('default_minimum exceeds default_maximum')
        for key,value in [('MinDesignValue',low),('MaxDesignValue',high),('MinUserValue',a),('MaxUserValue',b)]:put(node,key,value)
    elif kind=='Select':
        options=definition.get('options',previous('Values','').splitlines())
        if not isinstance(options,list) or not 1<=len(options)<=MAX_OPTIONS:raise ValueError('options must be a nonempty list of at most %d items'%MAX_OPTIONS)
        for option in options:
            text(option,'option')
            if not option or '\n' in option or '\r' in option:raise ValueError('Options must be nonempty single-line strings')
        if len(set(options))!=len(options):raise ValueError('Duplicate options')
        modes={'combo':0,'radio':1,'check':2,'drag_and_drop':3}
        mode=definition.get('selection_mode',next((k for k,v in modes.items() if str(v)==previous('SelectType','0')),'combo'))
        if mode not in modes:raise ValueError('Invalid selection_mode')
        selected=definition.get('selected',[int(v) for v in previous('Selected','0').split(',') if v!=''])
        if not isinstance(selected,list) or len(selected)>len(options):raise ValueError('selected must contain zero-based option indexes')
        selected=[integer(v,'selected index',0,len(options)-1) for v in selected]
        if len(set(selected))!=len(selected) or mode in ('combo','radio') and len(selected)>1:raise ValueError('Invalid selected indexes for selection_mode')
        put(node,'Values','\r\n'.join(options));put(node,'Selected',','.join(str(v) for v in selected));put(node,'SelectType',modes[mode])
    else:
        path_tag='Filename' if kind=='LinesFromFile' else 'FilesFromDirectory'
        if 'default' in definition or existing is None:put(node,path_tag,text(definition.get('default',''),'default'))
        if kind=='LinesFromFile' and ('read_lines' in definition or existing is None):put(node,'Read',boolean(definition.get('read_lines',True),'read_lines'))
        if kind=='FilesFromDirectory' and ('wildcard' in definition or existing is None):put(node,'Wildcard',text(definition.get('wildcard','*'),'wildcard'))
        if existing is None:
            for key,value in [('Clean',0),('Mix',0),('MaxSuccess',0),('MaxFail',0),('MaxSimultaneous',1),('Interval',0),('ReloadInterval',0),('RenewInterval',-1),('Greedy',0)]:put(node,key,value)
        if 'mix' in definition:put(node,'Mix',boolean(definition['mix'],'mix'))
        for key,tag in [('max_success','MaxSuccess'),('max_fail','MaxFail'),('max_simultaneous','MaxSimultaneous'),('interval_ms','Interval')]:
            if key in definition:put(node,tag,integer(definition[key],key,0))
    return node

class ResourceModels(dict):
    """BAS serializes each Model followed by its sibling Defaults element."""
    def __init__(self):
        super().__init__()
        self.defaults={}

def parse(xml):
    if not isinstance(xml,str) or len(xml.encode('utf-8'))>MAX_XML_BYTES:raise ValueError('Resource XML is missing or too large')
    if re.search(r'<!\s*(DOCTYPE|ENTITY)',xml,re.I):raise ValueError('DTD/entities are not permitted')
    root=ET.fromstring(xml)
    if root.tag=='BrowserAutomationStudioProject':root=root.find('ModelList')
    if root is None or root.tag!='ModelList':raise ValueError('Expected ModelList resource definitions')
    models=[];result=ResourceModels();last_name=None
    for child in root:
        if child.tag=='Model':
            models.append(child);last_name=child.findtext('Name')
        elif child.tag=='Defaults' and last_name and last_name not in result.defaults:
            if any(d.tag!='Default' for d in child):raise ValueError('Invalid resource Defaults')
            result.defaults[last_name]=copy.deepcopy(child)
            last_name=None
        else:raise ValueError('Invalid ModelList')
    if len(models)>MAX_RESOURCES:raise ValueError('Too many resources')
    names=[m.findtext('Name') for m in models]
    if any(not n for n in names) or len(set(names))!=len(names):raise ValueError('Missing or duplicate resource names in BAS response')
    for model in models:
        tags=[c.tag for c in model]
        if len(tags)!=len(set(tags)):raise ValueError('Duplicate fields in resource '+str(model.findtext('Name')))
    result.update((m.findtext('Name'),m) for m in models)
    return result

def fingerprint(node):
    def data(n):return [n.tag,sorted(n.attrib.items()),n.text or '',[data(c) for c in n]]
    return hashlib.sha256(json.dumps(data(node),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def revision(models):
    defaults=getattr(models,'defaults',{})
    return hashlib.sha256(json.dumps(sorted((k,fingerprint(v),fingerprint(defaults[k]) if k in defaults else None) for k,v in models.items())).encode()).hexdigest()

def unpack(value):
    if isinstance(value,str):
        if value=='RELAY_TIMEOUT':raise RuntimeError('BAS resource request timed out; do not repeat a write without checking its result')
        value=json.loads(value)
    if isinstance(value,dict) and 'data' in value:value=value['data']
    if isinstance(value,str):value=json.loads(value)
    if not isinstance(value,dict):raise RuntimeError('Invalid BAS resource response')
    if value.get('is_error') or value.get('success') is False:raise RuntimeError(value.get('error_text') or value.get('error') or str(value))
    return value

class Resources:
    def __init__(self,transport,lock):self.transport=transport;self.lock=lock
    def snapshot(self):
        value=unpack(self.transport('project_get_resources',{},timeout_ms=15000))
        return parse(value.get('resources_xml'))
    def list(self,include_values=False):
        with self.lock:
            models=self.snapshot()
            result=[]
            for key,model in models.items():
                item={'name':key,'type':model.findtext('Type'),'description':dict(model.find('Description').attrib) if model.find('Description') is not None else {},
                      'section':dict(model.find('SectionName').attrib) if model.find('SectionName') is not None else {},
                      'visible':model.findtext('Visible')=='1','enabled':model.findtext('Enabled')=='1'}
                if include_values:item['model_xml']=ET.tostring(model,encoding='unicode')
                result.append(item)
            return {'success':True,'resources':result,'revision':revision(models)}
    def write(self,definition,update=False,expected_revision=None):
        # Single instance serialization. This is not a native BAS compare-and-swap.
        with self.lock:
            if not isinstance(definition,dict):raise ValueError('resource must be an object')
            key=name(definition.get('name'))
            if not update:build(definition)
            before=self.snapshot();current=revision(before)
            if expected_revision is not None and expected_revision!=current:raise ValueError('Resources changed since the supplied revision; read them again')
            if update and key not in before:raise ValueError('Resource does not exist: '+key)
            if not update and key in before:raise ValueError('Resource already exists: '+key+'; use update explicitly')
            model=build(definition,before.get(key) if update else None)
            payload={'model_xml':ET.tostring(model,encoding='unicode')}
            if update:payload['name']=key
            if revision(self.snapshot())!=current:raise ValueError('Resources changed before the write; retry from a fresh snapshot')
            # Do not retry mutations, including native timeouts or uncertain replies.
            try:unpack(self.transport('project_change_resource' if update else 'project_add_resource',payload,timeout_ms=20000))
            except Exception as exc:raise RuntimeError('Resource write not confirmed; read resources before retrying. '+str(exc)) from exc
            try:
                after=self.snapshot();actual=after.get(key)
                if actual is None or actual.findtext('Type')!=model.findtext('Type'):raise ValueError('Resource missing or wrong type after write')
                for expected in model:
                    found=actual.find(expected.tag)
                    if found is None or any(found.get(k)!=v for k,v in expected.attrib.items()) or (expected.text or '').replace('\r\n','\n')!=(found.text or '').replace('\r\n','\n'):
                        raise ValueError('BAS changed or dropped field '+expected.tag)
                if set(after)!=(set(before)|{key}):raise ValueError('Resource list changed unexpectedly')
                if any(fingerprint(after[k])!=fingerprint(v) for k,v in before.items() if k!=key):raise ValueError('Other resources changed')
                if any(k not in after.defaults or fingerprint(after.defaults[k])!=fingerprint(v) for k,v in before.defaults.items()):raise ValueError('Resource defaults changed')
            except Exception as exc:raise RuntimeError('Write may have applied, but verification failed. Inspect resources before retrying: '+str(exc)) from exc
            return {'success':True,'name':key,'type':model.findtext('Type'),'operation':'update' if update else 'create','verified':True,'revision':revision(after),
                    'saved_to_project_file':False,'note':'Resource definition changed in open BAS. This is not a runtime resource and does not insert scenario actions. Save the project separately.'}

def render(definition):
    model=build(definition)
    return {'success':True,'name':model.findtext('Name'),'type':model.findtext('Type'),'model_xml':ET.tostring(model,encoding='unicode'),'project_modified':False}

def definition_schema():
    p={'name':{'type':'string','minLength':1,'maxLength':128,
               'description':'Unicode identifier, including Cyrillic; validated by the server. No spaces, resource braces, or leading digit.'},'type':{'type':'string','enum':list(TYPES)},
       'description':{'oneOf':[{'type':'string'},{'type':'object','additionalProperties':{'type':'string'}}]},
       'section':{'oneOf':[{'type':'string'},{'type':'object','additionalProperties':{'type':'string'}}]},
       'default':{'type':['string','integer']},'minimum':{'type':'integer'},'maximum':{'type':'integer'},
       'default_minimum':{'type':'integer'},'default_maximum':{'type':'integer'},
       'options':{'type':'array','minItems':1,'maxItems':MAX_OPTIONS,'items':{'type':'string'}},
       'selected':{'type':'array','items':{'type':'integer','minimum':0}},
       'selection_mode':{'type':'string','enum':['combo','radio','check','drag_and_drop']},'wildcard':{'type':'string'}}
    for k in ('required','visible','enabled','advanced','read_lines','mix'):p[k]={'type':'boolean'}
    for k in ('max_success','max_fail','max_simultaneous','interval_ms'):p[k]={'type':'integer','minimum':0}
    return {'type':'object','properties':p,'required':['name','type'],'additionalProperties':False}

def tools():
    schema=definition_schema()
    return [
      {'name':'bas_resources_schema','description':'Схема входных ресурсов проекта и поддерживаемые типы. Локально, без чтения проекта.','inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
      {'name':'bas_resources_list','description':'Читать определения входных ресурсов ОТКРЫТОГО проекта. include_values=true включает полный XML и значения по умолчанию. Не потребляет элементы ресурсов.','inputSchema':{'type':'object','properties':{'include_values':{'type':'boolean','default':False}},'additionalProperties':False}},
      {'name':'bas_resource_render','description':'Подготовить XML входного ресурса для окна перед запуском. Только локальная генерация, проект не читается и не меняется.','inputSchema':{'type':'object','properties':{'resource':schema},'required':['resource'],'additionalProperties':False}},
      {'name':'bas_resource_create','description':'Добавить определение входного ресурса в открытый проект BAS. Не вставляет runtime CreateResource. Не перезаписывает существующее имя и не сохраняет основной файл.','inputSchema':{'type':'object','properties':{'resource':schema,'expected_revision':{'type':'string'}},'required':['resource'],'additionalProperties':False}},
      {'name':'bas_resource_update','description':'Изменить поля существующего входного ресурса без переименования/смены типа. Не переданные поля сохраняются. После ошибки записи перечитать список, не повторять вслепую.','inputSchema':{'type':'object','properties':{'name':{'type':'string'},'changes':{'type':'object','properties':schema['properties'],'additionalProperties':False},'expected_revision':{'type':'string'}},'required':['name','changes'],'additionalProperties':False}},
    ]
