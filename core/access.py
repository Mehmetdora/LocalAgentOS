"""Explicit directory grants and symlink-resistant, descriptor-relative paths."""
from __future__ import annotations

import os
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from . import store

Operation = Literal['create_directory','list_directory','path_exists','copy_file','move_file','read_file','write_file','command']
Mode = Literal['auto','sandbox','project','host']
HOST_OPS = {'create_directory','list_directory','path_exists','copy_file','move_file'}
PROJECT_OPS = HOST_OPS | {'read_file','write_file','command'}
READ_OPS = {'list_directory','path_exists','read_file'}
SAFE_AUTO = {'create_directory','list_directory','path_exists','copy_file','read_file','write_file'}


class Grant(BaseModel):
    model_config = ConfigDict(extra='forbid')
    root: str = Field(min_length=1,max_length=1000)
    operations: list[Operation] = Field(default_factory=list,max_length=8)
    auto_approve: list[Operation] = Field(default_factory=list,max_length=8)

    @model_validator(mode='after')
    def allowed(self):
        if len(set(self.operations))!=len(self.operations) or not set(self.auto_approve)<=set(self.operations)&SAFE_AUTO:
            raise ValueError('Otomatik izinler yalnızca önceden seçilmiş güvenli işlemler olabilir.')
        return self


class AccessPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    host_grants: list[Grant] = Field(default_factory=list,max_length=30)
    project_grants: list[Grant] = Field(default_factory=list,max_length=30)
    auto_sandbox_read_commands: bool = True
    auto_sandbox_commands: list[list[str]] = Field(default_factory=list,max_length=30)

    @model_validator(mode='after')
    def allowed(self):
        if any(not set(g.operations)<=HOST_OPS for g in self.host_grants):
            raise ValueError('Host modunda genel terminal veya dosya düzenleme yetkisi verilemez.')
        from .operator import validate_argv
        for argv in self.auto_sandbox_commands:
            validate_argv(argv)
            if Path(argv[0]).name in ('sh','bash','dash','zsh','fish','sudo','docker','su','env'):
                raise ValueError('Bileşik shell, yetki veya ortam sarmalayıcıları otomatik komut listesine eklenemez.')
        for grants in (self.host_grants,self.project_grants):
            if len({g.root for g in grants})!=len(grants):
                raise ValueError('Aynı dizin için birden fazla izin tanımlanamaz.')
        return self


def desktop_path():
    try:
        value=subprocess.check_output(['xdg-user-dir','DESKTOP'],text=True,timeout=3).strip()
        if value and Path(value).is_absolute() and Path(value)!=Path.home(): return Path(value)
    except (OSError,subprocess.SubprocessError): pass
    return Path.home()/'Desktop'


def config_path():
    return store.ROOT/'config/access.yaml'


def load_policy():
    path=config_path()
    return AccessPolicy.model_validate(yaml.safe_load(path.read_text()) or {}) if path.exists() else AccessPolicy()


def absolute_root(value):
    path=Path(value).expanduser()
    home=Path.home().resolve()
    if not path.is_absolute() or '..' in path.parts or path==home or not path.is_relative_to(home):
        raise ValueError('İzin dizini ev dizininin altında açıkça seçilmiş bir alt dizin olmalı.')
    if any(part.startswith('.') for part in path.relative_to(home).parts):
        raise ValueError('Gizli sistem ve kimlik bilgisi dizinleri yetkilendirilemez.')
    with open_dir(path): pass
    if path.resolve()!=path:
        raise ValueError('Sembolik bağlantı üzerinden dizin yetkisi verilemez.')
    return path


def save_policy(policy):
    for grants in (policy.host_grants,policy.project_grants):
        for grant in grants:
            grant.root=str(absolute_root(grant.root))
            if grant.root==str(store.ROOT) or (Path(grant.root).is_relative_to(store.ROOT) and not Path(grant.root).is_relative_to(store.ROOT/'workspaces')):
                raise ValueError('Local AI yönetim dosyaları çalışma yetkilerine eklenemez.')
    if any(store.ROOT.is_relative_to(Path(g.root)) for g in policy.project_grants):
        raise ValueError('Proje kökü Local AI kontrol dizinini kapsayamaz.')
    path=config_path();path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp');temporary.write_text(yaml.safe_dump(policy.model_dump(),sort_keys=False,allow_unicode=True));os.replace(temporary,path)
    return policy


def normalized_relative(value):
    if '\0' in value or '\\' in value:
        raise ValueError('Geçersiz dosya yolu.')
    p=PurePosixPath(value or '.')
    if p.is_absolute() or '..' in p.parts:
        raise PermissionError('Çalışma alanı dışına erişilemez.')
    return str(p)


@contextmanager
def open_dir(path):
    """Open every directory component without following symlinks, then use dir_fd."""
    path=Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise PermissionError('Geçersiz kök dizin.')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open('/',flags)
    try:
        for part in path.parts[1:]:
            next_fd=os.open(part,flags,dir_fd=fd);os.close(fd);fd=next_fd
        yield fd
    finally:
        os.close(fd)


def check_private(path, mode):
    # Even a Desktop grant cannot reach the control plane itself. Workspaces are
    # deliberately usable for isolated tests and explicitly selected projects.
    if mode!='sandbox':
        if path.is_relative_to(store.ROOT) and not path.is_relative_to(store.ROOT/'workspaces'):
            raise PermissionError('Local AI yönetim dosyalarına araç erişimi engellendi.')
        relative=path.relative_to(Path.home()) if path.is_relative_to(Path.home()) else path
        if any(part in {'.ssh','.gnupg','.aws','.codex','.config','.git','.env','.local'} for part in relative.parts):
            raise PermissionError('Korunan sistem veya kimlik bilgisi yoluna erişilemez.')


def agent_path(run,value):
    # /workspace is the fixed virtual name presented to agents and Docker.
    mode=(run.get('scope') or {}).get('mode','sandbox')
    if mode in ('sandbox','project') and (value=='/workspace' or value.startswith('/workspace/')):
        return normalized_relative(value[len('/workspace'):].lstrip('/'))
    return value


def resolve_target(run, value, operation):
    mode=(run.get('scope') or {}).get('mode','sandbox')
    root=Path(run['workspace']) if mode=='sandbox' else None
    if mode=='sandbox':
        candidate=Path(value)
        if candidate.is_absolute():
            if not candidate.is_relative_to(root):raise PermissionError('Çalışma alanı dışına erişilemez.')
            candidate=candidate.relative_to(root)
        relative=normalized_relative(str(candidate))
        return root/relative,root,True
    scope=run['scope'];path=Path(value).expanduser()
    if not path.is_absolute():
        if mode!='project': raise PermissionError('Host işlemi açık bir izinli mutlak yol gerektirir.')
        path=Path(scope['root'])/normalized_relative(value)
    if '..' in path.parts or '\0' in str(path) or '\\' in str(path):raise PermissionError('Geçersiz yol; üst dizine geçiş yasak.')
    check_private(path,mode)
    frozen=scope.get('grants',[])
    live=load_policy().host_grants if mode=='host' else load_policy().project_grants
    candidates=[]
    for g in frozen:
        root=Path(g['root'])
        if mode=='project' and str(root)!=scope.get('root'): continue
        current=next((item for item in live if item.root==str(root)),None)
        if path.is_relative_to(root) and operation in g['operations'] and current and operation in current.operations:
            candidates.append((root,operation in g['auto_approve'] and operation in current.auto_approve))
    if not candidates: raise PermissionError(f'{operation} işlemi için izinli dizin bulunamadı: {path}. Erişim ayarlarından izin verin.')
    root,auto=max(candidates,key=lambda item:len(item[0].parts))
    return path,root,auto


@contextmanager
def parent_handle(path, root, allow_root=False):
    if path==root:
        if not allow_root: raise PermissionError('İzin kökünün kendisi değiştirilemez.')
        with open_dir(root) as fd: yield fd,'.'
        return
    if not path.is_relative_to(root): raise PermissionError('İzin sınırı dışında.')
    with open_dir(path.parent) as fd:
        yield fd,path.name


def safe_stat(fd,name):
    info=os.stat(name,dir_fd=fd,follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode): raise PermissionError('Sembolik bağlantı üzerinden işlem yapılamaz.')
    return info


def validate_target(path,root,allow_missing=False,allow_root=False):
    with parent_handle(path,root,allow_root=allow_root) as (fd,name):
        try: return safe_stat(fd,name)
        except FileNotFoundError:
            if not allow_missing: raise
            return None


def scope_for(mode, project_root=None):
    policy=load_policy()
    if mode=='host':return {'mode':'host','grants':[g.model_dump() for g in policy.host_grants]}
    if mode=='project':
        if not project_root:raise ValueError('Project Mode için izinli bir proje seçin.')
        grant=next((g for g in policy.project_grants if g.root==project_root),None)
        if not grant:raise PermissionError('Proje dizini yetkilendirilmemiş.')
        absolute_root(project_root)
        return {'mode':'project','root':project_root,'grants':[grant.model_dump()]}
    return {'mode':'sandbox','grants':[]}
