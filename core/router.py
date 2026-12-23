"""Conservative, deterministic routing. Ambiguous host requests never become shell commands."""
from __future__ import annotations
import re
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .access import desktop_path, scope_for, load_policy


class DirectRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action: Literal['create_directory','list_directory','path_exists','copy_file','move_file','system_info','get_resources','calculate','run_command']
    path: str = Field(default='',max_length=1000)
    destination: str = Field(default='',max_length=1000)
    expression: str = Field(default='',max_length=100)
    argv: list[str] = Field(default_factory=list,max_length=50)
    directories_only: bool = False
    depth: int = Field(default=1,ge=1,le=3)

    @model_validator(mode='after')
    def valid(self):
        if self.action in ('create_directory','list_directory','path_exists','copy_file','move_file') and not self.path.strip():
            raise ValueError('Hedef yol gerekli.')
        if self.action in ('copy_file','move_file') and not self.destination.strip():raise ValueError('Hedef dosya yolu gerekli.')
        if self.action=='calculate' and not self.expression:raise ValueError('İşlem gerekli.')
        if self.action=='run_command':
            from .operator import validate_argv
            validate_argv(self.argv)
        return self


DESKTOP=re.compile(r'\b(?:desktop|masaüstü(?:nde|ndeki|ne|nün|ndə)?|masaüstüm(?:de|e)?)\b',re.I)
CREATE=re.compile(r'\b(?:oluştur(?:un)?|yarat|aç|create|make|mkdir)\b',re.I)
FOLDER=re.compile(r'\b(?:klasör(?:ü|ün|de)?|dizin(?:i|de)?|folder|directory)\b',re.I)
LIST=re.compile(r'\b(?:listele|list|göster|show|söyle|say|neler|nelerdir|hangi|incele|inspect|içeriği|içerik|yapısı)\b',re.I)
FOLDER_NAMES=re.compile(r'\b(?:klasörlerin|klasörleri|klasörlerinin|dizinlerin|dizinleri|alt\s*klasör\w*|subfolders?|subdirectories)\b',re.I)
EXISTS=re.compile(r'\b(?:var mı|mevcut mu|exists?|kontrol et)\b',re.I)
QUOTES=re.compile(r'''["“”']([^"“”']+)["“”']''')
MULTI=re.compile(r'\b(?:ve\s+(?:test|araştır|incele|raporla|doğrula)|and\s+(?:test|research|review|verify)|spring\s*boot|fullstack|full-stack|uygulama geliştir|application with|frontend.*backend|birden fazla|multi.agent)\b',re.I)
CODE=re.compile(r'\b(?:kod(?:u|unu|ları|larını|un)?|code|script|skript|python|java|javascript|typescript|react|bug|hata|fonksiyon|function|program|uygulama|dosya yaz)\b',re.I)
RESEARCH=re.compile(r'\b(?:araştır|research|kaynaklı|dokümantasyon|documentation)\b',re.I)


def explicit_path(text):
    quoted=QUOTES.findall(text)
    for value in quoted:
        if value.startswith(('/','~/')):return value
    match=re.search(r'(?<![\w:/])(?:~/|/(?!/))[^\s,;"\']+',text)
    return match.group(0).rstrip('.!?') if match else None


def direct_parse(text):
    prompt=text.strip().rstrip('.!?');lower=prompt.casefold();quotes=QUOTES.findall(prompt)
    # Avoid interpreting multi-operation or negated instructions as one action.
    if MULTI.search(prompt):return None
    if re.search(r'\b(?:sonra|ardından|then|after that|ve\s+(?:sil|taşı|kopyala|oluştur|yaz|test et)|and\s+(?:delete|move|copy|create|write|test)|yapma|oluşturma|silme|do not|don.t)\b',lower): return None
    if re.fullmatch(r'(?:bilgisayar(?:ımın|ımdaki|ın|ımdan|daki)?\s+|sistem(?:in)?\s+)?(?:ram|cpu|gpu|vram|donanım|kaynak)(?:\s*(?:ve|,|/|cpu|ram|gpu|vram|disk))*\s*(?:kullanımı(?:nı)?|durumu(?:nu)?|bilgisi(?:ni)?)?\s*(?:göster|söyle|nedir|show|öğren)',lower,re.I):return DirectRequest(action='get_resources')
    if re.fullmatch(r'(?:bilgisayar(?:ımın|ın)?|sistem(?:in)?|işletim sistemi)\s*(?:bilgileri(?:ni)?|bilgisi(?:ni)?)?\s*(?:göster|söyle|nedir)',lower):return DirectRequest(action='system_info')
    match=re.fullmatch(r'(\d+(?:\.\d+)?\s*(?:\+|-|\*|×|/|çarpı|artı|eksi|bölü)\s*\d+(?:\.\d+)?)\s*(?:ne yapar|kaç eder|kaç|nedir|=)?',lower)
    if match:return DirectRequest(action='calculate',expression=match.group(1))
    if CREATE.search(prompt) and (FOLDER.search(prompt) or re.search(r'\bmkdir\b',prompt,re.I)):
        # A quoted absolute path is a complete target. A quoted name and a
        # named desktop/absolute parent are resolved without inventing paths.
        absolute=explicit_path(prompt)
        names=[v for v in quotes if not v.startswith(('/','~/'))]
        if names and (DESKTOP.search(prompt) or absolute):return DirectRequest(action='create_directory',path=str(Path(absolute or desktop_path()).expanduser()/names[0]))
        if absolute:return DirectRequest(action='create_directory',path=absolute)
        if names:return DirectRequest(action='create_directory',path=names[0])
        match=re.search(r'([\w.-]+)\s+(?:adında|isimli)\s+(?:bir\s+)?(?:klasör|dizin)',prompt,re.I)
        if match:return DirectRequest(action='create_directory',path=str(desktop_path()/match.group(1)) if DESKTOP.search(prompt) else match.group(1))
        match=re.search(r'(?:desktop|masaüstü(?:nde|ne)?)\s*(?:altında|üzerinde)?\s+([\w.-]+)\s+(?:klasör(?:ü|ünü)?|dizin(?:i|ini)?)\s+(?:oluştur|yarat|aç)',prompt,re.I)
        if match:return DirectRequest(action='create_directory',path=str(desktop_path()/match.group(1)))
    if len(quotes)==2 and re.search(r'\b(?:kopyala|copy|taşı|move|yeniden adlandır|rename)\b',prompt,re.I):
        return DirectRequest(action='copy_file' if re.search(r'\b(?:kopyala|copy)\b',prompt,re.I) else 'move_file',path=quotes[0],destination=quotes[1])
    target=explicit_path(prompt)
    relative_names=[name for name in quotes if not name.startswith(('/','~/'))]
    if not target and DESKTOP.search(prompt):
        if len(relative_names)>1:return None  # multiple quoted targets need an explicit path
        target=str(desktop_path()/relative_names[0]) if relative_names else str(desktop_path())
    elif not target and len(quotes)==1:target=quotes[0]
    # A directory inspection is read-only metadata. Requests to analyze code/file contents
    # should proceed through an explicitly authorized Project Mode instead.
    folder_request=bool(re.search(r'\b(?:dosya\w*|klasör\w*|dizin\w*|desktop|masaüstü\w*|directory|files|subfolders?|subdirectories)\b',prompt,re.I))
    if target and (LIST.search(prompt) or FOLDER_NAMES.search(prompt) and re.search(r'\b(?:adlar[ıi]\w*|isimler[ıi]\w*|names?)\b',prompt,re.I)) and folder_request and not CODE.search(prompt):
        dirs_only=bool(FOLDER_NAMES.search(prompt)) and not re.search(r'\b(?:dosya\w*|files)\b',prompt,re.I)
        depth=2 if re.search(r'\b(?:incele|inspect|ağaç|yapısı|tree)\b',prompt,re.I) else 1
        if re.search(r'\b(?:recursive|özyinelemeli|tüm\s+alt\s+klasörler|bütün\s+alt\s+klasörler)\b',prompt,re.I):depth=3
        return DirectRequest(action='list_directory',path=target,directories_only=dirs_only,depth=depth)
    if target and EXISTS.search(prompt):return DirectRequest(action='path_exists',path=target)
    return None


def disabled_tools(objective):
    text=objective.casefold()
    if re.search(r'hiçbir\s+araç\s+kullanma|araç\s+kullanmadan|no\s+tools|without\s+(?:any\s+)?tools',text):return ['command','search','read_file','write_file','list_files']
    disabled=[]
    if re.search(r'(?:terminal|komut|shell)\s+(?:kullanma|çalıştırma|istem[e]?|kullanmadan)|(?:no|without)\s+(?:terminal|commands?|shell)',text):disabled.append('command')
    if re.search(r'(?:internet|web|arama)\s+(?:kullanma|yapma|istem[e]?|kullanmadan)|(?:no|without)\s+(?:internet|web|search)',text):disabled.append('search')
    return disabled


def classify(objective,mode='auto',strategy='auto',project_root=None,direct=None):
    operation=direct or direct_parse(objective) if strategy in ('auto','direct') else None
    desktop_intent=bool(re.search(r'\b(?:desktop\s+(?:altında|altındaki|üzerinde|dizini|directory|folder|klasör\w*)|masaüstü(?:nde|ne|md[eə]|m[eə])|masaüstü\s+(?:altında|dizini|klasörü))\b',objective,re.I))
    target=explicit_path(objective)
    host_intent=bool(desktop_intent or (target and not (target=='/workspace' or target.startswith('/workspace/'))) or operation and any(Path(v).expanduser().is_absolute() for v in (operation.path,operation.destination) if v))
    selected_mode=('host' if host_intent else 'sandbox') if mode=='auto' else mode
    if mode=='auto' and host_intent and operation is None:
        target=explicit_path(objective)
        if target:
            candidate=Path(target).expanduser()
            grants=[g.root for g in load_policy().project_grants if candidate.is_relative_to(Path(g.root))]
            if grants:selected_mode='project';project_root=max(grants,key=len)
    scope=scope_for(selected_mode,project_root)
    if operation:
        return {'strategy':'direct','role':'operator','reason':'Recognized structured operation','operation':operation.model_dump(),'complexity':'simple'},scope
    if strategy=='direct' or selected_mode=='host' or (selected_mode=='sandbox' and host_intent):
        return {'strategy':'direct','role':'operator','reason':'No unambiguous structured host operation. Use the explicit tool form.','operation':None,'complexity':'simple'},scope
    if strategy=='multi' or strategy=='auto' and MULTI.search(objective):
        requested=re.search(r'\b(\d{1,2}|iki|üç|dört|beş|two|three|four|five)\s+(?:adım|iş paketi|steps?|work packages?)\b',objective,re.I)
        limits={'iki':2,'üç':3,'dört':4,'beş':5,'two':2,'three':3,'four':4,'five':5}
        n=(limits.get(requested.group(1).casefold()) or int(requested.group(1)) if requested else None)
        return {'strategy':'multi','role':'supervisor','reason':'Complex or explicitly selected multi-agent workflow','complexity':'complex','disabled_tools':disabled_tools(objective),**({'plan_step_limit':n} if n and 1<=n<=15 else {})},scope
    role='coder' if CODE.search(objective) else 'researcher' if RESEARCH.search(objective) else 'supervisor'
    if re.search(r'\b(?:review|kod incele|güvenlik incele)\b',objective,re.I) and not re.search(r'\b(?:düzelt|değiştir|fix|modify|write|oluştur)\b',objective,re.I):role='reviewer'
    return {'strategy':'single','role':role,'reason':'Single-role bounded workflow','complexity':'simple','disabled_tools':disabled_tools(objective),'requires_artifact':role=='coder' and bool(re.search(r'\b(?:oluştur|yaz|geliştir|düzelt|create|write|fix)\b',objective,re.I))},scope
