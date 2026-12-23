import asyncio
import shutil
from pathlib import Path

import httpx
import pytest

from core import store
from core import api as control
from core.settings import snapshot
from core.worker import Decision, Worker


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    original = store.ROOT
    (tmp_path / 'database').mkdir()
    (tmp_path / 'workspaces').mkdir()
    shutil.copy(original / 'database/schema.sql', tmp_path / 'database/schema.sql')
    monkeypatch.setattr(store, 'ROOT', tmp_path)
    monkeypatch.setattr(store, 'DB', tmp_path / 'database/agents.db')
    store.init()
    return tmp_path


def test_workflow_approval_and_handoff(isolated_store, monkeypatch):
    async def test():
        worker = Worker()
        monkeypatch.setattr(control,'worker',worker)
        decisions = iter([
            Decision(action='delegate', summary='Plan', next_role='coder', objective='Create and test file'),
            Decision(action='write_file', summary='Write', path='hello.py', content='print("ok")'),
            Decision(action='command', summary='Run test', argv=['python', 'hello.py']),
            Decision(action='finish', summary='Worker done'),
            Decision(action='finish', summary='Final verified report'),
        ])

        async def inference(run, task):
            store.execute('UPDATE tasks SET prompt_tokens=10,output_tokens=5 WHERE id=?', (task['id'],))
            return next(decisions)

        executed = []
        async def command(run, task, request):
            executed.append(request)
            return {'exit_code': 0, 'output': 'ok'}

        monkeypatch.setattr(worker, 'infer', inference)
        monkeypatch.setattr(worker, 'command', command)
        transport = httpx.ASGITransport(app=control.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://localhost') as client:
            response = await client.post('/api/runs', json={'objective':'Test approved agent workflow','strategy':'multi'})
            assert response.status_code == 201, response.text
            run_id = response.json()['id']
            task = asyncio.create_task(worker.loop())
            try:
                for _ in range(60):
                    pending = store.one("SELECT * FROM approvals WHERE status='pending'")
                    if pending:
                        break
                    await asyncio.sleep(.05)
                assert pending and executed == []
                assert (await client.post('/api/approvals/'+pending['id'],json={'approved':True},headers={'Origin':'https://evil.example'})).status_code == 403
                res = await client.post('/api/approvals/'+pending['id'],json={'approved':True})
                assert res.status_code == 200
                for _ in range(100):
                    if store.get_run(run_id)['status'] in store.TERMINAL: break
                    await asyncio.sleep(.05)
                result = (await client.get('/api/runs/'+run_id)).json()
                assert result['status']=='completed'
                assert result['result']=='Final verified report'
                assert result['prompt_tokens']==50 and result['output_tokens']==25
                assert len(executed)==1 and executed[0]['argv']==['python','hello.py']
                assert result['approvals'][0]['status']=='completed'
                assert any(event['event_type']=='agent.handoff' for event in result['events'])
                files=(await client.get('/api/runs/'+run_id+'/files/list')).json()
                assert {'hello.py','report.md'}=={f['path'] for f in files}
                assert (await client.get('/api/runs/'+run_id+'/files/read',params={'path':'../../outside'})).status_code==403
                assert (await client.post('/api/approvals/'+pending['id'],json={'approved':True})).status_code==409
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
    asyncio.run(test())


def test_cancel_and_scheduled_queue(isolated_store):
    run=store.create_run('Scheduled test','Scheduled',snapshot(),'2099-01-01T00:00:00+00:00')
    assert store.get_run(run['id'])['status']=='pending'
    store.finish_run(run['id'],'cancelled',error='Test')
    result=store.detail(run['id'])
    assert result['status']=='cancelled'
    assert result['tasks'][0]['status']=='cancelled'


def test_approval_yields_other_run_and_plan(isolated_store,monkeypatch):
    async def test():
        worker=Worker()
        settings=snapshot()
        first=store.create_run('First','First',settings)
        second=store.create_run('Second','Second',settings)
        async def infer(run,task):
            if run['id']==second['id']:
                return Decision(action='finish',summary='Second finished')
            if task['role']=='supervisor' and not run['completed_count']:
                return Decision(action='plan',summary='Plan',plan=[{'role':'coder','objective':'Run a command','acceptance':'Actual exit code'},{'role':'reviewer','objective':'Review the result','acceptance':'Evidence checked'}])
            if task['role']=='coder' and not store.one("SELECT id FROM approvals WHERE run_id=?",(run['id'],)):
                return Decision(action='command',summary='Request command',argv=['python','-c','print(1)'])
            if task['role']!='supervisor':
                return Decision(action='finish',summary='Worker finished')
            return Decision(action='finish',summary='First finished')
        monkeypatch.setattr(worker,'infer',infer)
        async def command(*args): return {'exit_code':0,'output':'ok'}
        monkeypatch.setattr(worker,'command',command)
        loop=asyncio.create_task(worker.loop())
        try:
            for _ in range(100):
                if store.get_run(second['id'])['status']=='completed':break
                await asyncio.sleep(.05)
            assert store.get_run(second['id'])['status']=='completed'
            approval=store.one("SELECT * FROM approvals WHERE run_id=? AND status='pending'",(first['id'],))
            assert approval
            assert store.get_run(first['id'])['status']=='pending'
            store.execute("UPDATE approvals SET status='approved' WHERE id=?",(approval['id'],))
            for _ in range(100):
                if store.get_run(first['id'])['status']=='completed':break
                await asyncio.sleep(.05)
            d=store.detail(first['id']);assert d['status']=='completed'
            assert [t['role'] for t in d['tasks']]==['supervisor','coder','coder','reviewer','supervisor']
            assert d['plan']['status']=='completed'
            assert all(step['status']=='success' for step in d['plan']['steps'])
        finally:
            loop.cancel();await asyncio.gather(loop,return_exceptions=True)
    asyncio.run(test())


def test_repeat_guard_and_persistent_attempt_budget(isolated_store,monkeypatch):
    async def test():
        worker=Worker();settings=snapshot();settings['execution']['max_attempts']=2;settings['execution']['max_repeat_actions']=1;settings['execution']['retry_base_seconds']=.1
        run=store.create_run('Loop','Loop',settings)
        async def infer(run,task):
            return Decision(action='list_files',summary='List repeatedly')
        monkeypatch.setattr(worker,'infer',infer)
        loop=asyncio.create_task(worker.loop())
        try:
            for _ in range(100):
                if store.get_run(run['id'])['status'] in store.TERMINAL:break
                await asyncio.sleep(.05)
            r=store.detail(run['id']);assert r['status']=='failed';assert r['outcome']=='partial'
            assert sum(t['attempts'] for t in r['tasks'])==3
            assert len([e for e in r['events'] if e['event_type']=='file.list_files'])==1
            assert 'Tekrarlanan' in r['error']
        finally:
            loop.cancel();await asyncio.gather(loop,return_exceptions=True)
        # Restart does not reset counted attempts.
        second=store.create_run('Interrupted','Interrupted',settings)
        store.execute("UPDATE tasks SET attempts=2,status='running' WHERE run_id=?",(second['id'],))
        store.init()
        try: await worker.run(second['id'])
        except Exception: pass
        assert store.one('SELECT attempts FROM tasks WHERE run_id=?',(second['id'],))['attempts']==2
    asyncio.run(test())
