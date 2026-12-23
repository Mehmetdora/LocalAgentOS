from __future__ import annotations

import asyncio
import fcntl
import json
import re
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import store
from . import operator
from .access import resolve_target
from .router import classify, DirectRequest
from .access import AccessPolicy, load_policy, save_policy, desktop_path
from typing import Literal
from .settings import SettingsUpdate, snapshot, update, update_policy, update_ollama, update_roles
from .policy import OrchestrationPolicy, OllamaPolicy
from .ollama_service import ServiceConfig, read_config, apply_config
from .worker import Worker

worker = Worker()


@asynccontextmanager
async def lifespan(app):
    lock_path = store.ROOT / 'runtime' / 'dashboard-worker.lock'
    lock_path.parent.mkdir(exist_ok=True)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Local AI worker zaten çalışıyor.') from exc
        store.init()
        await worker.start()
        try:
            yield
        finally:
            await worker.close()


app = FastAPI(title='Local AI Control Plane', lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost','127.0.0.1','[::1]','testserver'])


@app.middleware('http')
async def local_origin(request: Request, call_next):
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin = request.headers.get('origin')
        if origin and not re.fullmatch(r'https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?',origin):
            return JSONResponse({'detail':'Yalnızca yerel uygulama istekleri kabul edilir.'},403)
        if request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse({'detail':'Çapraz site isteği engellendi.'},403)
    response = await call_next(request)
    if request.url.path.startswith('/api'):
        response.headers['Cache-Control'] = 'no-store'
    return response


class RunCreate(BaseModel):
    objective: str = Field(min_length=1,max_length=24000)
    title: str = Field(default='',max_length=120)
    scheduled_at: datetime | None = None
    mode: Literal['auto','sandbox','project','host'] = 'auto'
    strategy: Literal['auto','direct','single','multi'] = 'auto'
    project_root: str | None = None
    direct: DirectRequest | None = None


class ApprovalDecision(BaseModel):
    approved: bool


class RolesUpdate(BaseModel):
    roles: dict[str,str]
    @field_validator('roles')
    @classmethod
    def validate_roles(cls, value):
        return SettingsUpdate.valid_roles(value)


class PromptUpdate(BaseModel):
    content: str = Field(min_length=1,max_length=20000)


class ModelName(BaseModel):
    name: str = Field(min_length=1,max_length=160)


async def ollama(path, payload=None, timeout=5):
    base = snapshot()['ollama']['base_url']
    async with httpx.AsyncClient(timeout=timeout,trust_env=False) as client:
        response = await (client.get(base+path) if payload is None else client.post(base+path,json=payload))
        response.raise_for_status()
        return response.json()


def get_run(run_id):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404,'Görev bulunamadı.')
    return run


@app.get('/api/status')
async def status():
    try:
        version, loaded = await asyncio.gather(ollama('/api/version'),ollama('/api/ps'))
        connection = {'online':True,'version':version['version'],'loaded':loaded['models']}
    except Exception as exc:
        connection = {'online':False,'error':str(exc),'loaded':[]}
    return {'system':worker.metrics,'ollama':connection,'active_run':worker.current_run,'active_task':worker.current_task,
            'live':worker.live,'pending_approvals':store.one("SELECT COUNT(*) count FROM approvals WHERE status='pending'")['count'],
            'queue':store.one("SELECT COUNT(*) count FROM runs WHERE status='pending'")['count'], 'workspace':str(store.ROOT),
            'orchestrator':{'paused':store.queue_paused(),'maintenance':worker.maintenance,'residency':worker.model_manager.state}}


@app.post('/api/orchestrator/{action}')
async def orchestrator_control(action: str):
    if action not in ('pause','resume','stop'):
        raise HTTPException(404,'Geçersiz orchestrator işlemi.')
    if action=='resume':
        store.set_queue_paused(False)
    else:
        store.set_queue_paused(True)
    if action=='stop':
        worker.emergency_unload=True
        for run in store.query("SELECT id FROM runs WHERE status IN ('pending','running')"):
            store.finish_run(run['id'],'cancelled',error='Orchestrator acil durdurma.',outcome='blocked')
        if not worker.current_run:
            await worker.model_manager.idle(force=True)
    return {'paused':store.queue_paused(),'active_run':worker.current_run}


@app.get('/api/runs')
async def list_runs():
    return store.list_runs()


@app.post('/api/runs',status_code=201)
async def create_run(body:RunCreate):
    objective = body.objective.strip()
    if not objective:
        raise HTTPException(422,'Görev açıklaması boş olamaz.')
    date = body.scheduled_at
    if date and date.tzinfo is None:
        raise HTTPException(422,'Zaman dilimi gerekli.')
    scheduled = date.astimezone(timezone.utc).isoformat(timespec='seconds') if date else None
    try:route,scope=classify(objective,body.mode,body.strategy,body.project_root,body.direct)
    except (ValueError,PermissionError,OSError) as exc:raise HTTPException(422,str(exc)) from exc
    return store.create_run(objective,body.title.strip() or objective.splitlines()[0][:75],snapshot(),scheduled,route,scope)


@app.get('/api/runs/{run_id}')
async def run_detail(run_id:str):
    result = store.detail(run_id)
    if result is None:
        raise HTTPException(404,'Görev bulunamadı.')
    return result


@app.post('/api/runs/{run_id}/{action}')
async def run_action(run_id:str,action:str):
    run = get_run(run_id)
    if action == 'retry':
        if run['status'] not in store.TERMINAL:
            raise HTTPException(409,'Yalnızca tamamlanmış görev yeniden çalıştırılabilir.')
        old_scope=run.get('scope') or {};old_route=run.get('route') or {}
        direct=DirectRequest.model_validate(old_route['operation']) if old_route.get('operation') else None
        try:route,scope=classify(run['objective'],old_scope.get('mode','auto'),old_route.get('strategy','auto'),old_scope.get('root'),direct)
        except (ValueError,PermissionError,OSError) as exc:raise HTTPException(422,str(exc)) from exc
        return store.create_run(run['objective'],run['title']+' (tekrar)',snapshot(),route=route,scope=scope)
    if run['status'] in store.TERMINAL:
        raise HTTPException(409,'Görev tamamlanmış.')
    if action == 'cancel':
        store.finish_run(run_id,'cancelled',error='Kullanıcı durdurdu.')
    elif action in ('pause','resume'):
        store.execute('UPDATE runs SET paused=?,updated_at=? WHERE id=?',(int(action=='pause'),store.now(),run_id))
        store.event(run_id,'run.'+action,{})
    else:
        raise HTTPException(404,'Geçersiz eylem.')
    return get_run(run_id)


@app.get('/api/events')
async def all_events():
    return store.query("SELECT e.*,r.title FROM events e JOIN runs r ON r.id=e.run_id ORDER BY e.id DESC LIMIT 500")[::-1]


@app.get('/api/overview')
async def overview():
    return {'runs': store.query('SELECT status,COUNT(*) AS count FROM runs GROUP BY status'),
            'usage':store.one('SELECT COALESCE(SUM(prompt_tokens),0) prompt_tokens,COALESCE(SUM(output_tokens),0) output_tokens,COALESCE(SUM(duration_ms),0) duration_ms,COALESCE(SUM(eval_ms),0) eval_ms FROM tasks'),
            'events':store.one('SELECT COUNT(*) AS count FROM events')['count'],
            'approvals':store.query('SELECT status,COUNT(*) AS count FROM approvals GROUP BY status')}


@app.get('/api/approvals')
async def approvals():
    return store.query('SELECT a.*,r.title,t.role FROM approvals a JOIN runs r ON r.id=a.run_id JOIN tasks t ON t.id=a.task_id ORDER BY a.rowid DESC LIMIT 200')


@app.post('/api/approvals/{approval_id}')
async def approve(approval_id:str,body:ApprovalDecision):
    approval = store.one('SELECT * FROM approvals WHERE id=?',(approval_id,))
    if not approval:
        raise HTTPException(404,'Onay isteği bulunamadı.')
    status = 'approved' if body.approved else 'denied'
    if body.approved and approval['status']=='pending':
        run=get_run(approval['run_id'])
        try:
            if approval['kind']=='operator':
                operator.preflight(run,approval['request'])
            elif approval['kind']=='command':
                operator.validate_argv(approval['request']['argv'])
                if (run.get('scope') or {}).get('mode')=='project':resolve_target(run,approval['request']['workspace'],'command')
        except (ValueError,OSError,RuntimeError) as exc:
            store.execute("UPDATE approvals SET status='failed',decided_at=?,result_json=? WHERE id=? AND status='pending'",(store.now(),store.encode({'error':str(exc),'status':'failed'}),approval_id))
            store.event(approval['run_id'],'approval.invalidated',{'approval_id':approval_id,'reason':str(exc)},approval['task_id'])
            raise HTTPException(409,str(exc)) from exc
    with store.connect() as db:
        if not db.execute("UPDATE approvals SET status=?,decided_at=? WHERE id=? AND status='pending'",(status,store.now(),approval_id)).rowcount:
            raise HTTPException(409,'Bu istek daha önce değerlendirildi.')
        store.event(approval['run_id'],'approval.'+status,{'approval_id':approval_id,'kind':approval['kind']},approval['task_id'],db)
    return {'status':status}


@app.get('/api/runs/{run_id}/export')
async def export_run(run_id: str):
    result = store.detail(run_id)
    if result is None:
        raise HTTPException(404, 'Görev bulunamadı.')
    result['events'] = store.query('SELECT * FROM events WHERE run_id=? ORDER BY id', (run_id,))
    result['samples'] = store.query('SELECT * FROM samples WHERE run_id=? ORDER BY id', (run_id,))
    return Response(json.dumps(result, ensure_ascii=False, indent=2), media_type='application/json',
                    headers={'Content-Disposition': f'attachment; filename="local-ai-{run_id}.json"'})


@app.get('/api/runs/{run_id}/files/list')
async def files(run_id:str):
    get_run(run_id)
    root = store.workspace_path(run_id)
    output = []
    for path in root.rglob('*'):
        if len(output)>=500:
            break
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root):
            output.append({'path':str(path.relative_to(root)),'size':path.stat().st_size,'modified':path.stat().st_mtime})
    return sorted(output,key=lambda f:f['path'])


@app.get('/api/runs/{run_id}/files/read')
async def read_file(run_id:str,path:str,download:bool=False):
    get_run(run_id)
    try:
        target = store.workspace_path(run_id,path)
    except ValueError as exc:
        raise HTTPException(403,str(exc)) from exc
    if not target.is_file():
        raise HTTPException(404,'Dosya bulunamadı.')
    if download:
        return FileResponse(target,filename=target.name,media_type='application/octet-stream')
    if target.stat().st_size>500000:
        raise HTTPException(413,'Önizleme sınırı aşıldı. Dosyayı indirebilirsiniz.')
    return {'path':path,'content':target.read_text(errors='replace')}


@app.get('/api/settings/access')
async def access_settings():
    return {'policy':load_policy().model_dump(),'desktop':str(desktop_path()),'home':str(Path.home())}


@app.put('/api/settings/access')
async def access_update(body: AccessPolicy):
    try:return {'policy':save_policy(body).model_dump(),'desktop':str(desktop_path()),'home':str(Path.home())}
    except (ValueError,PermissionError,OSError) as exc:raise HTTPException(422,str(exc)) from exc


@app.get('/api/settings')
async def settings():
    return snapshot()


@app.put('/api/settings/prompts/{role}')
async def update_prompt(role: str, body: PromptUpdate):
    if role not in store.ROLES:
        raise HTTPException(404, 'Ajan rolü bulunamadı.')
    path = store.ROOT / 'prompts' / f'{role}.md'
    temp = path.with_suffix('.tmp')
    temp.write_text(body.content)
    temp.replace(path)
    return {'role':role,'content':body.content}


@app.put('/api/settings')
async def save_settings(body:SettingsUpdate):
    # Per-run snapshots preserve model assignments and limits for existing work.
    return update(body)


@app.get('/api/settings/schema')
async def settings_schema():
    return {'orchestration':OrchestrationPolicy.model_json_schema(),'ollama':OllamaPolicy.model_json_schema(),'service':ServiceConfig.model_json_schema()}


@app.put('/api/settings/roles')
async def save_roles(body: RolesUpdate):
    return update_roles(body.roles)


@app.put('/api/settings/orchestration')
async def save_orchestration(body: OrchestrationPolicy):
    return update_policy(body)


@app.put('/api/settings/ollama')
async def save_ollama(body: OllamaPolicy):
    return update_ollama(body)


@app.get('/api/settings/ollama-service')
async def ollama_service_config():
    return await read_config()


@app.put('/api/settings/ollama-service')
async def apply_ollama_service(body: ServiceConfig):
    if worker.current_run or worker.maintenance:
        raise HTTPException(409,'Ollama servis ayarları için çalışan görevi güvenli şekilde duraklatın.')
    worker.maintenance=True
    try:
        result=await apply_config(body)
        worker.model_manager.last_model=None
        worker.model_manager.state.update(mode='idle',model=None)
        return result
    except RuntimeError as exc:
        raise HTTPException(502,str(exc)) from exc
    finally:
        worker.maintenance=False


def model_storage():
    candidates = [Path('/usr/share/ollama/.ollama/models'),Path.home()/'.ollama/models']
    for path in candidates:
        if (path/'manifests').exists():
            return path
    return None


def manifest_for(name):
    root = model_storage()
    if not root:
        return None
    model, _, tag = name.partition(':')
    components = model.split('/')
    if len(components)==1:
        components.insert(0,'library')
    path = root/'manifests'/'registry.ollama.ai'/Path(*components)/(tag or 'latest')
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        return None
    try:
        manifest = json.loads(path.read_text())
        blobs = [{'path':str(root/'blobs'/layer['digest'].replace(':','-')),'size':layer.get('size'),'type':layer.get('mediaType')} for layer in manifest.get('layers',[]) if layer.get('digest')]
        return {'manifest':str(path),'blobs':blobs}
    except (OSError,ValueError):
        return {'manifest':str(path),'blobs':[]}


@app.get('/api/models')
async def models():
    location = model_storage()
    try:
        tags, running = await asyncio.gather(ollama('/api/tags'),ollama('/api/ps'))
        active = {m['name']:m for m in running['models']}
        items = [{**m,'loaded':active.get(m['name']),'storage':manifest_for(m['name'])} for m in tags['models']]
        return {'models':items,'online':True,'storage':str(location) if location else None}
    except Exception as exc:
        return {'models':[],'online':False,'error':str(exc),'storage':str(location) if location else None}


@app.get('/api/models/detail')
async def model_detail(name:str):
    try:
        return await ollama('/api/show',{'model':name})
    except Exception as exc:
        raise HTTPException(502,str(exc)) from exc


@app.post('/api/models/unload')
async def unload(body:ModelName):
    if worker.current_run or worker.maintenance:
        raise HTTPException(409,'Görev çalışırken model belleği değiştirilemez.')
    worker.maintenance=True
    try:
        await ollama('/api/generate',{'model':body.name,'keep_alive':0,'stream':False},30)
        if worker.model_manager.last_model==body.name:
            worker.model_manager.last_model=None
            worker.model_manager.state.update(mode='idle',model=None)
        return {'status':'unloaded'}
    except Exception as exc:
        raise HTTPException(502,str(exc)) from exc
    finally:
        worker.maintenance=False


@app.get('/api/services')
async def services():
    out = {'docker':bool(shutil.which('docker')),'searxng':False,'context7':(store.ROOT/'integrations/context7/node_modules/.bin/context7-mcp').exists(),'opencode':bool(shutil.which('opencode')),'playwright':(store.ROOT/'browsers').exists()}
    try:
        async with httpx.AsyncClient(timeout=2,trust_env=False) as client:
            out['searxng']=(await client.get(snapshot()['research']['searxng_url']+'/')).status_code==200
    except httpx.HTTPError:
        pass
    return out


@app.post('/api/services/searxng/{action}')
async def searxng_action(action:str):
    if action not in ('start','stop'):
        raise HTTPException(404,'Geçersiz işlem.')
    args = ['docker','compose']+(['up','-d','--pull','never','searxng'] if action=='start' else ['stop','searxng'])
    proc = await asyncio.create_subprocess_exec(*args,cwd=store.ROOT,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
    try:
        output,_ = await asyncio.wait_for(proc.communicate(),40)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise HTTPException(504,'Servis komutu zaman aşımına uğradı.')
    if proc.returncode:
        raise HTTPException(502,output.decode(errors='replace')[-1500:])
    return {'output':output.decode(errors='replace')}


DIST = store.ROOT/'dashboard/dist'
if (DIST/'assets').exists():
    app.mount('/assets',StaticFiles(directory=DIST/'assets'),name='assets')


@app.get('/')
async def index():
    if not (DIST/'index.html').exists():
        return JSONResponse({'message':'Paneli oluşturmak için npm run build komutunu dashboard klasöründe çalıştırın.'})
    return FileResponse(DIST/'index.html')
