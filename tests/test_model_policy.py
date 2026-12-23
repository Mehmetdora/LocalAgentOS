import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from core import store
from core.model_manager import ModelManager
from core.ollama_service import ServiceConfig, environment, APPLY_CODE
from core.policy import OllamaPolicy, OrchestrationPolicy, Decision, action_signature, decision_schema


def test_same_model_kept_and_switch_unloads_previous(monkeypatch):
    async def test():
        calls=[]
        loaded=['mimo-v2.6:9b']
        async def handle(request):
            calls.append((request.method,request.url.path,json.loads(request.content) if request.content else None))
            if request.url.path=='/api/show':return httpx.Response(200,json={'capabilities':['completion','thinking']})
            if request.url.path=='/api/ps':
                return httpx.Response(200,json={'models':[{'name':name} for name in loaded]})
            if request.url.path=='/api/generate':
                data=json.loads(request.content);loaded.remove(data['model']);return httpx.Response(200,json={'done':True})
            raise AssertionError(request.url)
        original=httpx.AsyncClient
        monkeypatch.setattr('core.model_manager.httpx.AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handle),**kwargs))
        monkeypatch.setattr(store,'event',lambda *args,**kwargs:None)
        manager=ModelManager()
        options={**OllamaPolicy().model_dump(),'base_url':'http://localhost:11434'}
        run={'id':'r','settings':{'roles':{'coder':'qwen:7b','supervisor':'mimo-v2.6:9b'},'ollama':options}}
        await manager.prepare(run,{'id':'a'},'mimo-v2.6:9b')
        assert manager.state['warm_requests']==1
        assert not any(path=='/api/generate' for method,path,payload in calls)
        await manager.prepare(run,{'id':'b'},'qwen:7b')
        assert calls[-1][2]=={'model':'mimo-v2.6:9b','stream':False,'keep_alive':0}
        assert manager.state['switches']==1
        assert manager.state['cold_requests']==1
    asyncio.run(test())


def test_policy_validates_bounds_and_signatures():
    with pytest.raises(ValidationError):OrchestrationPolicy(max_steps=0)
    with pytest.raises(ValidationError):OrchestrationPolicy(retry_base_seconds=20,retry_max_seconds=10)
    with pytest.raises(ValidationError):OllamaPolicy(temperature=3)
    with pytest.raises(ValidationError):Decision(action='command',summary='Empty')
    one=Decision(action='command',summary='first',argv=['python','test.py'])
    two=Decision(action='command',summary='rephrased',argv=['python','test.py'])
    assert action_signature('tester',one,0)==action_signature('tester',two,0)
    assert action_signature('tester',one,0)!=action_signature('tester',two,1)


def test_system_config_exact_allowlist():
    config=ServiceConfig(context_length=8192,keep_alive_seconds=300)
    values=environment(config)
    assert values['OLLAMA_CONTEXT_LENGTH']=='8192'
    assert values['OLLAMA_KEEP_ALIVE']=='300s'
    assert len(values)==8 and 'OLLAMA_HOST' not in values
    with pytest.raises(ValidationError):ServiceConfig(kv_cache_type='evil')
    with pytest.raises(ValidationError):ServiceConfig(unknown='/etc/shadow')
    compile(APPLY_CODE,'admin-helper','exec')


def test_worker_schema_cannot_delegate():
    worker=decision_schema('coder',True)
    assert 'plan' not in worker['properties']['action']['enum']
    assert 'delegate' not in worker['properties']['action']['enum']
    assert 'plan' not in worker['properties']
    assert 'search' not in worker['properties']['action']['enum']
    assert 'plan' in decision_schema('supervisor',True)['properties']['action']['enum']
