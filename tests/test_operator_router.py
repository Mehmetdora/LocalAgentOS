import asyncio
from pathlib import Path
import shutil
import sqlite3

import pytest
from core import store, operator
from core.access import AccessPolicy,Grant,save_policy,scope_for
from core.router import classify,DirectRequest
from core.settings import snapshot
from core.policy import Decision,action_signature
from core.worker import Worker,YieldRun


@pytest.fixture
def isolated(tmp_path,monkeypatch):
    source=store.ROOT
    root=tmp_path/'app';(root/'database').mkdir(parents=True);(root/'workspaces').mkdir();(root/'config').mkdir()
    shutil.copy(source/'database/schema.sql',root/'database/schema.sql')
    monkeypatch.setattr(store,'ROOT',root);monkeypatch.setattr(store,'DB',root/'database/agents.db')
    # Treat a temporary test directory as the account home for live grant validation.
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:tmp_path))
    store.init()
    desktop=tmp_path/'Desktop';desktop.mkdir();project=tmp_path/'project';project.mkdir()
    save_policy(AccessPolicy(host_grants=[Grant(root=str(desktop),operations=['create_directory','list_directory','path_exists','copy_file','move_file'],auto_approve=['create_directory','list_directory','path_exists','copy_file'])],project_grants=[Grant(root=str(project),operations=['write_file','read_file','list_directory','command'],auto_approve=['write_file','read_file','list_directory'])]))
    return desktop,project


def direct_run(action,path,mode='host',destination=''):
    request=DirectRequest(action=action,path=str(path),destination=str(destination))
    route,scope=classify('Explicit operation',mode,'direct',direct=request)
    return store.create_run('Explicit operation','Test',snapshot(),route=route,scope=scope)


def test_direct_host_create_verified_zero_model(isolated):
    desktop,_=isolated;run=direct_run('create_directory',desktop/'new')
    asyncio.run(Worker().run(run['id']))
    actual=store.detail(run['id']);assert (desktop/'new').is_dir()
    assert actual['status']=='completed' and actual['outcome']=='success' and actual['model_calls']==0
    assert actual['tasks'][0]['role']=='operator' and actual['tasks'][0]['attempts']==0 and not actual['approvals']
    assert actual['tasks'][0]['result']['tool_result']['verified']


def test_unauthorized_traversal_and_symlink_blocked(isolated):
    desktop,project=isolated
    for path in (project/'unauthorized',desktop/'..'/'project'/'escape'):
        run=direct_run('create_directory',path);asyncio.run(Worker().run(run['id']));assert store.get_run(run['id'])['status']=='failed';assert not path.exists();assert not store.detail(run['id'])['approvals']
    (desktop/'link').symlink_to(project,target_is_directory=True)
    run=direct_run('create_directory',desktop/'link'/'escape');asyncio.run(Worker().run(run['id']));assert store.get_run(run['id'])['status']=='failed' and not (project/'escape').exists()


def test_copy_move_and_permission_revocation(isolated):
    desktop,_=isolated;source=desktop/'source.txt';source.write_text('evidence')
    run=direct_run('copy_file',source,destination=desktop/'copy.txt');asyncio.run(Worker().run(run['id']));assert (desktop/'copy.txt').read_text()=='evidence'
    run=direct_run('move_file',desktop/'copy.txt',destination=desktop/'renamed.txt')
    async def test():
        worker=Worker()
        with pytest.raises(YieldRun):await worker.run(run['id'])
        a=store.detail(run['id'])['approvals'][0];assert a['status']=='pending'
        store.execute("UPDATE approvals SET status='approved' WHERE id=?",(a['id'],));store.execute("UPDATE tasks SET status='pending' WHERE run_id=?",(run['id'],))
        await worker.run(run['id'])
        assert (desktop/'renamed.txt').read_text()=='evidence' and not (desktop/'copy.txt').exists()
    asyncio.run(test())
    # A grant revoked after run submission cannot continue executing.
    run=direct_run('create_directory',desktop/'revoked');save_policy(AccessPolicy());asyncio.run(Worker().run(run['id']));assert store.get_run(run['id'])['status']=='failed';assert not (desktop/'revoked').exists()


def test_argv_repeat_and_role_validation(isolated):
    with pytest.raises(ValueError):operator.validate_argv(['ls -la'])
    with pytest.raises(ValueError):operator.validate_argv(['pwd; ls'])
    assert operator.validate_argv(['sh','-c','pwd; ls'])
    a=Decision(action='list_files',summary='list',path='');b=Decision(action='list_files',summary='list',path='.')
    assert action_signature('supervisor',a,0)==action_signature('supervisor',b,0)
    r=store.create_run('Review','Review',snapshot());t=store.detail(r['id'])['tasks'][0]
    with pytest.raises(ValueError):Worker().guard(r,{**t,'role':'reviewer'},Decision(action='write_file',summary='wrong',path='x'))
    with pytest.raises(ValueError):Worker().guard(r,t,Decision(action='plan',summary='wrong role',plan=[{'role':'reviewer','objective':'Create directory','acceptance':'exists'}]))


def test_failed_tool_and_terminal_state(isolated):
    r=store.create_run('Run','Run',snapshot());t=store.detail(r['id'])['tasks'][0]
    plan={'status':'running','index':0,'steps':[{'role':'reviewer','status':'running'},{'role':'coder','status':'pending'}]}
    store.execute('UPDATE runs SET plan_json=? WHERE id=?',(store.encode(plan),r['id']))
    decision=Decision(action='command',summary='wrong',argv=['missing'])
    with store.connect() as db:Worker().advance(db,store.get_run(r['id']),t,decision,{'decision':decision.model_dump(),'tool_result':{'exit_code':127,'output':'not found','argv':['missing']}})
    actual=store.detail(r['id']);assert actual['tasks'][0]['status']=='failed';assert actual['tasks'][0]['result']['tool_status']=='failed'
    store.finish_run(r['id'],'failed',error='test')
    reopened=store.detail(r['id']);assert reopened['plan']['status']=='failed';assert [s['status'] for s in reopened['plan']['steps']]==['blocked','skipped'];assert all(t['status'] not in ('running','pending') for t in reopened['tasks'])
    store.init();assert all(t['status'] not in ('running','pending') for t in store.detail(r['id'])['tasks'])


def test_router_general_modes(isolated):
    assert classify('Bilgisayarın RAM kullanımını göster')[0]['strategy']=='direct'
    assert classify('5 çarpı 5 ne yapar')[0]['strategy']=='direct'
    assert classify('Python scripti yaz')[0]['strategy']=='single'
    assert classify('Spring Boot uygulaması geliştir ve test et')[0]['strategy']=='multi'
    assert classify('Create directory','host')[0]['operation'] is None
    _,project=isolated;route,scope=classify('Python scripti yaz','project','single',str(project));assert scope['root']==str(project) and route['role']=='coder'


def test_project_virtual_workspace_and_write_verification(isolated):
    _,project=isolated
    from core.access import agent_path
    route,scope=classify('Python scripti yaz','project','single',str(project))
    run=store.create_run('Python scripti yaz','Project',snapshot(),route=route,scope=scope)
    assert agent_path(run,'/workspace/hello.py')=='hello.py'
    task=store.detail(run['id'])['tasks'][0]
    decision=Decision(action='write_file',summary='Create source',path='/workspace/hello.py',content='print("hello")')
    worker=Worker();worker.guard(run,task,decision);assert decision.path=='hello.py'
    result=asyncio.run(worker.tool(run,task,decision));assert result['verified'] and (project/'hello.py').read_text()=='print("hello")'


def test_explicit_plan_schema_required_fields():
    from core.policy import decision_schema
    schema=decision_schema('supervisor',True,stage='plan')
    assert schema['properties']['action']['enum']==['plan'] and 'plan' in schema['required']
    assert 'acceptance' in schema['properties']['plan']['items']['required']
    coder=decision_schema('coder',True)
    write=next(v for v in coder['anyOf'] if v['properties']['action']['enum']==['write_file'])
    assert {'path','content'}<=set(write['required'])
    route,_=classify('Coder ile reviewer görevi; hiçbir araç kullanma','sandbox','multi')
    assert 'command' in route['disabled_tools'] and 'write_file' in route['disabled_tools']
