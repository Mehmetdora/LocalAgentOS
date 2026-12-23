"""Single-flight Ollama model residency for the local GPU."""
from __future__ import annotations

import httpx
from . import store


class ModelManager:
    def __init__(self):
        self.last_model = None
        self.options = None
        self.capabilities = {}
        self.state = {'model':None,'mode':'idle','switches':0,'warm_requests':0,'cold_requests':0}

    async def prepare(self, run, task, model):
        options = run['settings']['ollama']
        self.options = options
        timeout = httpx.Timeout(options['switch_timeout_seconds'], connect=options['connect_timeout_seconds'])
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            if model not in self.capabilities:
                try:
                    details=await client.post(options['base_url']+'/api/show',json={'model':model})
                    details.raise_for_status()
                    self.capabilities[model]=set(details.json().get('capabilities') or [])
                except httpx.HTTPError:
                    self.capabilities[model]=set()
            response = await client.get(options['base_url']+'/api/ps')
            response.raise_for_status()
            loaded = {entry.get('name') or entry.get('model') for entry in response.json().get('models',[])}
            aliases = {model,model if ':' in model else model+':latest'}
            warm = bool(loaded & aliases)
            managed = {self.last_model,*run['settings']['roles'].values()}
            managed |= {name+':latest' for name in managed if name and ':' not in name}
            if options['unload_on_switch']:
                for previous in sorted((loaded & managed)-aliases-{None}):
                    self.state.update(mode='switching',model=previous)
                    store.event(run['id'],'model.switch',{'from':previous,'to':model},task['id'])
                    unload = await client.post(options['base_url']+'/api/generate',json={'model':previous,'stream':False,'keep_alive':0})
                    unload.raise_for_status()
                    self.state['switches']+=1
            self.state['warm_requests' if warm else 'cold_requests']+=1
            self.state.update(mode='warm' if warm else 'loading',model=model,keep_alive=options['keep_alive'])
            store.event(run['id'],'model.residency',{'model':model,'already_loaded':warm,'keep_alive_seconds':options['keep_alive'],'loaded_before':sorted(m for m in loaded if m)},task['id'])
            self.last_model = model
            return self.capabilities.get(model,set())

    async def idle(self, force=False):
        options = self.options
        if not self.last_model or not options or not (force or options['unload_on_idle']):
            return
        model = self.last_model
        try:
            async with httpx.AsyncClient(timeout=options['switch_timeout_seconds'],trust_env=False) as client:
                response = await client.post(options['base_url']+'/api/generate',json={'model':model,'stream':False,'keep_alive':0})
                response.raise_for_status()
        except httpx.HTTPError as exc:
            self.state.update(mode='unload_error',error=str(exc))
            return
        self.last_model = None
        self.state.update(mode='idle',model=None)
