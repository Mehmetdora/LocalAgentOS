"""Read the active systemd Ollama service and apply a narrowly scoped drop-in."""
from __future__ import annotations

import asyncio
import json
import shlex
import shutil
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    context_length: int = Field(32768, ge=1024, le=131072)
    num_parallel: int = Field(1, ge=1, le=16)
    max_loaded_models: int = Field(1, ge=1, le=16)
    flash_attention: bool = True
    kv_cache_type: Literal['f16','q8_0','q4_0'] = 'q8_0'
    keep_alive_seconds: int = Field(300, ge=0, le=86400)
    max_queue: int = Field(512, ge=1, le=4096)
    load_timeout_seconds: int = Field(300, ge=30, le=3600)


KEYS = {'context_length':'OLLAMA_CONTEXT_LENGTH','num_parallel':'OLLAMA_NUM_PARALLEL',
        'max_loaded_models':'OLLAMA_MAX_LOADED_MODELS','flash_attention':'OLLAMA_FLASH_ATTENTION',
        'kv_cache_type':'OLLAMA_KV_CACHE_TYPE','keep_alive_seconds':'OLLAMA_KEEP_ALIVE',
        'max_queue':'OLLAMA_MAX_QUEUE','load_timeout_seconds':'OLLAMA_LOAD_TIMEOUT'}
DROP_IN = '/etc/systemd/system/ollama.service.d/zz-local-ai-dashboard.conf'


def environment(config):
    data=config.model_dump()
    data['flash_attention']='1' if data['flash_attention'] else '0'
    data['keep_alive_seconds']=str(data['keep_alive_seconds'])+'s'
    data['load_timeout_seconds']=str(data['load_timeout_seconds'])+'s'
    return {KEYS[k]:str(v) for k,v in data.items()}


def duration_seconds(value, default):
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        try:
            text=value.lower()
            return int(float(text[:-1])*{'s':1,'m':60,'h':3600}[text[-1]])
        except (ValueError,KeyError,IndexError):
            return default


async def read_config():
    error=None
    try:
        proc=await asyncio.create_subprocess_exec('/usr/bin/systemctl','show','ollama.service','--property=Environment','--property=ActiveState','--property=FragmentPath','--property=DropInPaths',stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        out,err=await asyncio.wait_for(proc.communicate(),5)
        if proc.returncode: raise RuntimeError(err.decode(errors='replace'))
        properties=dict(line.split('=',1) for line in out.decode().splitlines() if '=' in line)
        env=dict(item.split('=',1) for item in shlex.split(properties.get('Environment','')) if '=' in item)
        source='systemd'
    except (OSError,RuntimeError,TimeoutError,ValueError) as exc:
        error=str(exc); properties={};env={};source='file'
        for path in sorted(Path('/etc/systemd/system/ollama.service.d').glob('*.conf')):
            for line in path.read_text(errors='replace').splitlines():
                if line.startswith('Environment='):
                    for assignment in shlex.split(line.partition('=')[2]):
                        if '=' in assignment:
                            key,value=assignment.split('=',1); env[key]=value
    raw={key:env.get(key) for key in KEYS.values()}
    values=ServiceConfig().model_dump()
    for field,key in KEYS.items():
        value=env.get(key)
        if value is None: continue
        if field=='flash_attention': values[field]=value.lower() in ('1','true','yes','on')
        elif field=='kv_cache_type':
            if value in ('f16','q8_0','q4_0'):values[field]=value
        elif field.endswith('_seconds'): values[field]=max(0,duration_seconds(value,values[field]))
        else:
            try: values[field]=int(value)
            except ValueError: pass
    return {'values':values,'raw':raw,'active':properties.get('ActiveState'),'source':source,'drop_in':DROP_IN,
            'host':env.get('OLLAMA_HOST','127.0.0.1:11434'),'drop_ins':properties.get('DropInPaths',''),
            'pkexec_available':bool(shutil.which('pkexec')),'error':error}


# The authenticated child accepts only the exact eight Ollama fields and writes
# a single fixed drop-in. No shell, arbitrary path, or model-supplied text enters it.
APPLY_CODE = '''import json, os, re, subprocess, sys, tempfile
from pathlib import Path
path=Path('/etc/systemd/system/ollama.service.d/zz-local-ai-dashboard.conf')
values=json.loads(sys.argv[1])
patterns={'OLLAMA_CONTEXT_LENGTH':r'[0-9]{1,6}','OLLAMA_NUM_PARALLEL':r'[0-9]{1,2}','OLLAMA_MAX_LOADED_MODELS':r'[0-9]{1,2}','OLLAMA_FLASH_ATTENTION':r'[01]','OLLAMA_KV_CACHE_TYPE':r'f16|q8_0|q4_0','OLLAMA_KEEP_ALIVE':r'[0-9]{1,6}s','OLLAMA_MAX_QUEUE':r'[0-9]{1,5}','OLLAMA_LOAD_TIMEOUT':r'[0-9]{1,5}s'}
if set(values)!=set(patterns) or any(not re.fullmatch(patterns[k],str(values[k])) for k in values):sys.exit('Invalid Ollama settings')
path.parent.mkdir(parents=True,exist_ok=True)
old=path.read_bytes() if path.exists() else None
def write(data):
    with tempfile.NamedTemporaryFile('wb',dir=path.parent,delete=False) as f:
        f.write(data);name=f.name
    os.chmod(name,0o644);os.replace(name,path)
def restart():
    subprocess.run(['/usr/bin/systemctl','daemon-reload'],check=True,timeout=30)
    subprocess.run(['/usr/bin/systemctl','restart','ollama.service'],check=True,timeout=90)
    subprocess.run(['/usr/bin/systemctl','is-active','--quiet','ollama.service'],check=True,timeout=10)
try:
    write(('[Service]\\n'+''.join('Environment="'+k+'='+str(v)+'"\\n' for k,v in values.items())).encode())
    restart()
except BaseException:
    if old is None:path.unlink(missing_ok=True)
    else:write(old)
    try:restart()
    except BaseException:pass
    raise
print('Ollama settings applied')
'''


async def apply_config(config):
    pkexec=shutil.which('pkexec')
    if not pkexec:
        raise RuntimeError('Polkit pkexec bulunamadı.')
    proc=await asyncio.create_subprocess_exec(pkexec,'/usr/bin/python3','-c',APPLY_CODE,json.dumps(environment(config)),stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
    try:
        out,_=await asyncio.wait_for(proc.communicate(),180)
    except TimeoutError:
        if proc.returncode is None: proc.kill()
        await proc.wait()
        raise RuntimeError('Yönetici onayı veya servis işlemi zaman aşımına uğradı. Servis durumunu kontrol edin.')
    if proc.returncode:
        raise RuntimeError('Ollama sistem ayarı uygulanamadı: '+out.decode(errors='replace')[-1500:])
    return await read_config()
