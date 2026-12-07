"""Local rules for archive collection and external AI content."""
import json
import re

from archive import local_pii


ACTIONS = {"keep":"허용", "mask":"부분 마스킹", "replace":"유형명 치환", "remove":"값 제거", "block":"자료 전체 제외"}
LEVELS = {"off":"끔", "standard":"표준 보호", "strong":"강한 보호", "custom":"사용자 지정"}
# Patterns with a named group keep the field label and redact only the value.
RULES = {
    "email": ("이메일", r"(?<![\w.+-])[A-Z0-9._%+-]{1,64}@[A-Z0-9.-]{1,190}\.[A-Z]{2,24}", "mask"),
    "phone": ("전화번호", r"(?<!\d)(?:(?:\+82[- .]?(?:0)?|0)(?:1[016789]|2|[3-6][1-5]|70)[- .]?\d{3,4}[- .]?\d{4}|(?:\+1[- .]?)?\(?\d{3}\)?[- .]\d{3}[- .]\d{4})(?!\d)", "mask"),
    "rrn": ("주민등록번호", r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)", "replace"),
    "token": ("API 키·토큰", r"(?:sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|\b\d{6,12}:[A-Za-z0-9_-]{30,})", "remove"),
    "password": ("비밀번호", r"""(?:비밀번호|패스워드|비번|password|passwd|pwd)["']?(?:\s*[:=]\s*|[ \t]+)(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s"'&,;}]+)""", "remove"),
    "private_key": ("SSH·개인키", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)", "block"),
    "license": ("프로그램 등록키", r"(?:등록키|라이선스\s*키|제품\s*키|license[ _-]?key|product[ _-]?key)\s*[:=]\s*(?P<value>[A-Z0-9][A-Z0-9._-]{3,})", "replace"),
    "serial": ("장비 시리얼", r"(?:시리얼|일련번호|serial(?:[ _-]?(?:number|no))?|s/n)\s*[:=]\s*(?P<value>[A-Z0-9][A-Z0-9._-]{2,})", "mask"),
    "person": ("사람 이름", r"(?:이름|성명|담당자|full name|name)\s*[:=]\s*(?P<value>[가-힣]{2,5}|[A-Z][A-Z'-]*(?: [A-Z][A-Z'-]*){0,3})", "replace"),
    "address": ("주소", r"(?:주소|address)\s*[:=]\s*(?P<value>[^\r\n;]{1,240})", "replace"),
}
TOKEN_FIELD = re.compile(r"""(?:api[ _-]?key|access[ _-]?token|client[ _-]?secret|bearer)["']?(?:\s*[:=]\s*|\s+)["']?(?P<value>[a-z0-9_.:/+=-]{6,})""", re.I)
# ASCII characters commonly found within one credential (exclude assignment/quote delimiters).
SECRET_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-!@#$%+/*")
SECRET_SUFFIX = r"(?:은|는|이|가|을|를)?(?:\s+is)?[\s:=\"']*$"
PASSWORD_HINT = re.compile(r"(?:비밀번호|패스워드|비번|암호|password|passwd|pwd)"+SECRET_SUFFIX,re.I)
TOKEN_HINT = re.compile(r"(?:api[ _-]?(?:key|키)|연동키|토큰|access[ _-]?token|client[ _-]?secret|bearer)"+SECRET_SUFFIX,re.I)
KNOWN_TOKEN = re.compile(RULES["token"][1],re.I)


def preset(level):
    rules = {}
    for key, (_, _, action) in RULES.items():
        enabled = level != "off" and (level=="strong" or key not in ("serial","person","address"))
        store = action if level=="strong" else "replace" if level=="standard" and key=="rrn" else "keep"
        rules[key] = dict(enabled=enabled,store=store,ai=action)
    return {"level":level,"engine":"rules","rules":rules,"custom":[]}


class Excluded(ValueError):
    pass


def read_policy(db):
    return db.execute("SELECT privacy_policy FROM installation").fetchone()["privacy_policy"] or preset("off")


def template_pattern(template):
    if not 1<=len(template)<=100 or not any(c in "#@*" for c in template):
        raise ValueError("사용자 규칙은 100자 이내이며 #, @, * 중 한 자리 이상이 필요합니다.")
    symbols={"#":"[0-9]","@":"[A-Za-z]","*":"[A-Za-z0-9]"}
    return "".join(symbols.get(c,re.escape(c)) for c in template)


def from_form(form):
    level=form.get("level")
    if level not in LEVELS:
        raise ValueError("보호 수준을 확인하세요.")
    policy=preset(level)
    policy["engine"]=form.get("engine","rules")
    if policy["engine"] not in ("rules","local"):
        raise ValueError("탐지 방식을 확인하세요.")
    def options(prefix):
        store=form.get(prefix+"_store")
        ai=form.get(prefix+"_ai")
        if store not in ACTIONS or ai not in ACTIONS:
            raise ValueError("종류별 보호 방식을 확인하세요.")
        return dict(enabled=form.get(prefix+"_enabled")=="on",store=store,ai=ai)
    if level=="custom":
        policy["rules"]={key:options(key) for key in RULES}
    for prefix in dict.fromkeys(form.getlist("custom_row")):
        if not re.fullmatch(r"custom_[0-9]{1,4}",prefix):
            raise ValueError("사용자 규칙 번호를 확인하세요.")
        if form.get(prefix+"_delete")=="on":
            continue
        label=form.get(prefix+"_label","").strip()
        pattern=form.get(prefix+"_pattern","").strip()
        if not label and not pattern:
            continue
        if not 1<=len(label)<=40 or len(policy["custom"])>=32:
            raise ValueError("사용자 규칙은 이름 40자 이내, 최대 32개입니다.")
        template_pattern(pattern)
        policy["custom"].append(dict(label=label,pattern=pattern,**options(prefix)))
    return policy


def model_status(policy, installed):
    if not installed:
        return False, "미설치"
    if policy.get("level", "off") == "off":
        return False, "설치됨 · 보호 수준 꺼짐"
    if policy.get("engine") != "local":
        return False, "설치됨 · 기본 규칙만 사용"
    rows = [policy["rules"][key] for key in local_pii.MODEL_TYPES if policy["rules"][key]["enabled"]]
    if not rows:
        return False, "설치됨 · 모델 지원 유형 꺼짐"
    stages = [label for key,label in (("store","수집"),("ai","AI 분석"))
              if any(row[key] != "keep" for row in rows)]
    if not stages:
        return False, "설치됨 · 모델 지원 유형 모두 허용 (모델 미사용)"
    return True, "설치됨 · " + " 및 ".join(stages) + " 시 사용"


class Filter:
    def __init__(self,policy,stage):
        self.rules=[]
        self.model_rules={}
        self.aliases={}
        self.matched=set()
        if policy["level"]=="off":
            return
        for key,(label,pattern,_) in RULES.items():
            row=policy["rules"][key]
            if row["enabled"] and row[stage]!="keep":
                self.rules.append((key,label,re.compile(pattern,re.I),row[stage]))
                if policy.get("engine")=="local" and key in local_pii.MODEL_TYPES:
                    self.model_rules[key]=(label,row[stage])
                if key=="token":
                    self.rules.append((key,label,TOKEN_FIELD,row[stage]))
        for row in policy["custom"]:
            if row["enabled"] and row[stage]!="keep":
                self.rules.append(("custom",row["label"],re.compile(template_pattern(row["pattern"])),row[stage]))

    def secret_match(self,text,start,end,field):
        # Recover a credential prefix/suffix split across token labels in the same word.
        while start and text[start-1] in SECRET_CHARS:
            start-=1
        while end<len(text) and text[end] in SECRET_CHARS:
            end+=1
        key=field if field in ("password","token") else None
        if not key:
            context=text[max(0,start-50):start].rstrip()
            if PASSWORD_HINT.search(context):
                key="password"
            elif TOKEN_HINT.search(context) or KNOWN_TOKEN.match(text,start):
                key="token"
        if not key:
            candidates=[k for k in ("password","token") if k in self.model_rules]
            key=max(candidates,key=lambda k:list(ACTIONS).index(self.model_rules[k][1]),default=None)
        return key,start,end

    def text(self,text,field=None,*,contextual=True):
        if not self.rules or not isinstance(text,str) or not text:
            return text
        hits=[]
        for key,label,pattern,action in self.rules:
            spans=[(0,len(text))] if field==key else (
                m.span("value" if "value" in pattern.groupindex else 0) for m in pattern.finditer(text))
            for start,end in spans:
                self.matched.add(label)
                if action=="block":
                    raise Excluded("민감정보 보호 설정으로 자료를 제외했습니다.")
                hits.append((start,end,action,label))
        if contextual and self.model_rules:
            for key,start,end in local_pii.spans(text):
                if key=="secret":
                    key,start,end=self.secret_match(text,start,end,field)
                if key in self.model_rules:
                    label,action=self.model_rules[key]
                    self.matched.add(label)
                    if action=="block":
                        raise Excluded("민감정보 보호 설정으로 자료를 제외했습니다.")
                    hits.append((start,end,action,label))
        parts=[]
        pos=0
        groups=[]
        for start,end,action,label in sorted(hits):
            if groups and start<groups[-1][1]:
                left,right,old,old_label=groups[-1]
                if list(ACTIONS).index(old)>list(ACTIONS).index(action):
                    action,label=old,old_label
                groups[-1]=(left,max(right,end),action,label)
            else:
                groups.append((start,end,action,label))
        for start,end,action,label in groups:
            value=text[start:end]
            parts.append(text[pos:start])
            if action=="replace":
                if label=="사람 이름":
                    aliases=self.aliases
                    number=aliases.setdefault(value,len(aliases)+1)
                    parts.append(f"[사람 {number}]")
                else:
                    parts.append(f"[{label}]")
            elif action=="mask":
                parts.append("••••"+(value[-2:] if len(value)>4 else ""))
            pos=end
        return "".join(parts)+text[pos:]

    def tree(self,value,field=None):
        if isinstance(value,dict):
            fields={"first_name":"person","last_name":"person","sender":"person","author":"person","from":"person","actor":"person",
                    "phone_number":"phone","email":"email","password":"password","api_key":"token",
                    "access_token":"token","address":"address","latitude":"address","longitude":"address",
                    "serial":"serial","license_key":"license"}
            return {self.text(k,contextual=False):self.tree(v,fields.get(k.lower())) for k,v in value.items()}
        if isinstance(value,list):
            return [self.tree(v,field) for v in value]
        if isinstance(value,(int,float)) and field and any(rule[0]==field for rule in self.rules):
            return self.text(str(value),field)
        return self.text(value,field)

    def payload(self,payload):
        if not self.rules:
            return payload
        safe=dict(payload)
        if "input" in safe:
            safe["input"]=self.tree(safe["input"])
        if "messages" in safe:
            messages=[]
            for message in safe["messages"]:
                content=message["content"]
                if isinstance(content,list):
                    raise Excluded("현재 보호 설정에서는 이미지 원본의 AI 전송을 보류합니다.")
                if message["role"]!="system":
                    try:
                        data=json.loads(content)
                    except (TypeError,ValueError):
                        content=self.text(content)
                    else:
                        if isinstance(data,dict) and isinstance(data.get("sources"),list):
                            sources=[]
                            for source in data["sources"]:
                                try:
                                    sources.append(self.tree(source))
                                except Excluded:
                                    continue
                            if data["sources"] and not sources:
                                raise Excluded("보호 설정으로 AI에 제공할 근거가 없습니다.")
                            rest={k:v for k,v in data.items() if k!="sources"}
                            if len(sources)!=len(data["sources"]):
                                rest["privacy_excluded_sources"]=True
                            data={**self.tree(rest),"sources":sources}
                        else:
                            data=self.tree(data)
                        content=json.dumps(data,ensure_ascii=False)
                messages.append({**message,"content":content})
            safe["messages"]=messages
        return safe
