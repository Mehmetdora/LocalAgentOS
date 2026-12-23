"""Validated runtime tunables and deterministic workflow decisions."""
from __future__ import annotations

import hashlib
import json
import re
import posixpath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

WorkerRole = Literal['coder', 'researcher', 'tester', 'reviewer']
Action = Literal['plan', 'delegate', 'finish', 'command', 'search', 'read_file', 'write_file', 'list_files']


class OrchestrationPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_steps: int = Field(24, ge=2, le=150)
    max_attempts: int = Field(3, ge=1, le=8)
    max_run_hours: float = Field(8, ge=.1, le=48)
    max_total_tokens: int = Field(60000, ge=1000, le=2000000)
    max_inference_calls: int = Field(36, ge=2, le=300)
    max_plan_steps: int = Field(5, ge=1, le=15)
    max_plans: int = Field(3, ge=1, le=20)
    max_tools_per_assignment: int = Field(8, ge=1, le=40)
    max_repeat_actions: int = Field(2, ge=1, le=8)
    max_same_delegation: int = Field(2, ge=1, le=8)
    max_consecutive_tool_failures: int = Field(3, ge=1, le=10)
    max_stagnant_steps: int = Field(5, ge=2, le=20)
    history_steps: int = Field(10, ge=1, le=40)
    history_chars: int = Field(14000, ge=1000, le=100000)
    tool_result_chars: int = Field(4500, ge=500, le=30000)
    approval_timeout_minutes: int = Field(60, ge=1, le=1440)
    retry_base_seconds: float = Field(1.0, ge=.1, le=30)
    retry_max_seconds: float = Field(12.0, ge=.5, le=120)
    scheduler_poll_seconds: float = Field(.7, ge=.2, le=5)
    telemetry_interval_seconds: int = Field(3, ge=1, le=60)
    command_timeout_seconds: int = Field(120, ge=5, le=1800)
    search_timeout_seconds: int = Field(25, ge=5, le=120)
    max_command_output_bytes: int = Field(100000, ge=4096, le=1000000)
    max_file_read_bytes: int = Field(500000, ge=10000, le=5000000)
    max_file_write_chars: int = Field(200000, ge=1000, le=1000000)
    max_list_files: int = Field(200, ge=10, le=2000)
    max_search_results: int = Field(10, ge=1, le=30)
    sandbox_cpus: float = Field(2.0, ge=.25, le=16)
    sandbox_memory_mb: int = Field(2048, ge=128, le=8192)
    sandbox_pids: int = Field(128, ge=32, le=1024)
    sandbox_tmp_mb: int = Field(256, ge=16, le=2048)
    prefer_plans: bool = True
    strict_role_tools: bool = False
    require_verified_tests: bool = True

    @model_validator(mode='after')
    def coherent(self):
        if self.retry_base_seconds > self.retry_max_seconds:
            raise ValueError('İlk tekrar beklemesi maksimum tekrar beklemesinden büyük olamaz.')
        return self


class OllamaPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    num_ctx: int = Field(8192, ge=1024, le=131072)
    num_predict: int = Field(2048, ge=128, le=32768)
    request_timeout_seconds: int = Field(900, ge=30, le=3600)
    keep_alive: int = Field(300, ge=-1, le=3600)
    unload_on_switch: bool = True
    unload_on_idle: bool = False
    temperature: float = Field(.2, ge=0, le=2)
    top_p: float = Field(.9, gt=0, le=1)
    top_k: int = Field(40, ge=0, le=200)
    repeat_penalty: float = Field(1.1, ge=.5, le=2)
    seed: int | None = Field(None, ge=0, le=2147483647)
    supervisor_num_predict: int = Field(1400, ge=128, le=8192)
    simple_num_predict: int = Field(512, ge=128, le=4096)
    evaluation_num_predict: int = Field(512, ge=128, le=4096)
    stream_update_seconds: float = Field(.6, ge=.2, le=5)
    connect_timeout_seconds: int = Field(10, ge=1, le=60)
    switch_timeout_seconds: int = Field(90, ge=5, le=300)
    supervisor_thinking: Literal['auto','on','off'] = 'auto'
    worker_thinking: Literal['auto','on','off'] = 'off'
    memory_fallback: bool = True
    min_fallback_context: int = Field(2048, ge=1024, le=32768)
    max_context_reductions: int = Field(2, ge=0, le=5)


class PlanStep(BaseModel):
    role: WorkerRole
    objective: str = Field(min_length=1, max_length=2000)
    acceptance: str = Field(default='', max_length=1000)


class Decision(BaseModel):
    action: Action
    summary: str = Field(description='Progress or final answer in the user language.', max_length=30000)
    next_role: WorkerRole | None = None
    objective: str = Field(default='', max_length=2000)
    acceptance: str = Field(default='', max_length=1000)
    plan: list[PlanStep] = Field(default_factory=list, max_length=15)
    outcome: Literal['success', 'partial', 'blocked'] = 'success'
    argv: list[str] = Field(default_factory=list, max_length=50)
    query: str = Field(default='', max_length=500)
    path: str = Field(default='', max_length=1000)
    content: str = Field(default='', max_length=1000000)

    @model_validator(mode='after')
    def action_fields(self):
        if self.action == 'delegate' and (not self.next_role or not self.objective.strip()):
            raise ValueError('delegate requires a worker role and objective')
        if self.action == 'plan' and not self.plan:
            raise ValueError('plan requires at least one step')
        if self.action == 'command' and (not self.argv or any(not v or len(v)>2000 or '\0' in v for v in self.argv)):
            raise ValueError('command requires valid argv')
        if self.action=='command':
            from .operator import validate_argv
            validate_argv(self.argv)
        if self.action == 'search' and not self.query.strip():
            raise ValueError('search requires query')
        if self.action in ('read_file','write_file') and not self.path.strip():
            raise ValueError('file action requires a relative path')
        if self.action == 'finish' and not self.summary.strip():
            raise ValueError('finish requires a summary')
        return self


ROLE_ACTIONS = {
    'supervisor': {'plan','delegate','finish','list_files','read_file'},
    'coder': {'finish','list_files','read_file','write_file','command'},
    'researcher': {'finish','list_files','read_file','write_file','search'},
    'tester': {'finish','list_files','read_file','write_file','command'},
    'reviewer': {'finish','list_files','read_file','search'},
}


def allowed_actions(role, strict=False):
    if strict or role=='reviewer':
        return ROLE_ACTIONS[role]
    actions={'finish','command','search','read_file','write_file','list_files'}
    return actions|{'plan','delegate'} if role=='supervisor' else actions


def decision_schema(role, strict=False, excluded=(), stage=None):
    schema=Decision.model_json_schema()
    properties=schema['properties']
    actions=sorted(allowed_actions(role,strict)-set(excluded))
    properties['action']['enum']=actions
    if role!='supervisor':
        for key in ('plan','next_role','objective','acceptance'):
            properties.pop(key,None)
        schema.pop('$defs',None)
    # Each alternative has its own required fields. This prevents an LLM from
    # saying it wrote a file while omitting its destination from the JSON.
    arguments={'finish':['outcome'],'plan':['plan'],'delegate':['next_role','objective','acceptance'],
               'command':['argv'],'search':['query'],'read_file':['path'],'write_file':['path','content'],'list_files':['path']}
    variants=[]
    for action in actions:
        fields=['action','summary',*arguments[action]]
        variant={key:properties[key] for key in fields}
        variant['action']={'type':'string','enum':[action]}
        variants.append({'type':'object','properties':variant,'required':fields,'additionalProperties':False})
    if stage in ('plan','finish'):
        variant=next(v for v in variants if v['properties']['action']['enum']==[stage])
        if stage=='plan':
            variant['properties']['plan']={'type':'array','minItems':1,'maxItems':15,'items':{'type':'object','properties':{'role':{'type':'string','enum':['coder','researcher','tester','reviewer']},'objective':{'type':'string'},'acceptance':{'type':'string'}},'required':['role','objective','acceptance'],'additionalProperties':False}}
        return variant
    if role=='supervisor':
        # Some small models misinterpret mixed supervisor action alternatives.
        # Keep the tested flat schema during adaptive repair; role/arguments
        # remain independently validated in Python.
        schema['additionalProperties']=False
        return schema
    schema['anyOf']=variants
    schema['additionalProperties']=False
    return schema


def normalize(text):
    return re.sub(r'\W+', ' ', text.casefold()).strip()


def signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def normalized_path(path):
    return posixpath.normpath(path or '.')


def action_signature(role, decision, revision):
    if decision.action == 'delegate':
        return signature(['delegate',decision.next_role,normalize(decision.objective),revision])
    if decision.action == 'plan':
        return signature(['plan',[(s.role,normalize(s.objective)) for s in decision.plan],revision])
    if decision.action == 'finish':
        return None
    # Mutations reset repeat counters only when a file really changed; a repeated
    # write to the same content is still identical even after the first write.
    if decision.action == 'write_file':
        return signature([role,'write_file',normalized_path(decision.path),signature(decision.content)])
    fields = [role,decision.action,normalized_path(decision.path),decision.argv,normalize(decision.query),revision]
    return signature(fields)


def failed_tool(result):
    if not isinstance(result, dict):
        return False
    return bool(result.get('error')) or result.get('exit_code',0) != 0 or result.get('status') in ('denied','expired','interrupted','failed','cancelled','blocked')


def reviewer_can_handle(objective):
    text=objective.strip().casefold()
    mutation=r'(?:create|write|modify|implement|delete|move|copy|rename|fix|oluştur|yaz|geliştir|değiştir|sil|taşı|kopyala|düzelt)'
    if re.search(r'^(?:please\s+)?'+mutation+r'\b',text) or re.search(r'\b(?:and|then|ve|sonra|ardından)\s+'+mutation+r'\b',text):return False
    if re.search(r'\b'+mutation+r'\b',text) and not re.search(r'\b(?:review|verify|inspect|denetle|incele|doğrula|kontrol)\b',text):return False
    return True
