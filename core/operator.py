"""Deterministic filesystem actions with preflight and verified postconditions."""
from __future__ import annotations
import hashlib
import os
import platform
import re
import stat
import uuid
from pathlib import Path
from . import store
from .access import resolve_target, parent_handle, open_dir, safe_stat, validate_target, desktop_path, load_policy
from .telemetry import sample
from .router import DirectRequest

FILE_OPS={'create_directory','list_directory','path_exists','copy_file','move_file','read_file','write_file'}
MAX_COPY_BYTES=100*1024*1024


def preflight(run, request):
    action=request['action']
    if action not in FILE_OPS:
        if action not in ('calculate','system_info','get_resources'):raise ValueError('Bilinmeyen sistem işlemi.')
        return {**request,'requires_approval':False}
    path,root,auto=resolve_target(run,request['path'],action)
    allow_missing=action in ('create_directory','path_exists','write_file')
    # Creating nested directories is deliberately one explicit leaf at a time.
    mode=(run.get('scope') or {}).get('mode','sandbox')
    try:info=validate_target(path,root,allow_missing=allow_missing,allow_root=action in ('list_directory','path_exists'))
    except FileNotFoundError:
        if action!='path_exists' and (action!='write_file' or mode!='sandbox'):raise
        ancestor=path.parent
        while not ancestor.exists() and ancestor!=root:ancestor=ancestor.parent
        with open_dir(ancestor):pass
        info=None
    if action=='create_directory' and info and not stat.S_ISDIR(info.st_mode):raise FileExistsError('Hedef dizin yerine bir dosya içeriyor.')
    if action=='list_directory' and not stat.S_ISDIR(info.st_mode):raise NotADirectoryError(str(path))
    if action in ('copy_file','move_file','read_file') and not stat.S_ISREG(info.st_mode):raise ValueError('İşlem yalnızca normal dosyalara uygulanır.')
    if action=='write_file' and info and not stat.S_ISREG(info.st_mode):raise ValueError('Hedef normal dosya değil.')
    if action in ('copy_file','move_file'):
        dest,droot,dauto=resolve_target(run,request['destination'],action)
        if validate_target(dest,droot,allow_missing=True) is not None:raise FileExistsError('Hedef zaten var; üzerine yazılmaz.')
        if info.st_size>MAX_COPY_BYTES:raise ValueError('Dosya boyut sınırını aşıyor (100 MB).')
        request={**request,'destination':str(dest)};auto=auto and dauto
    mode=(run.get('scope') or {}).get('mode','sandbox')
    # A move or an overwrite always needs explicit approval outside the sandbox.
    return {**request,'path':str(path),'requires_approval':mode!='sandbox' and (not auto or action=='move_file' or (action=='write_file' and info is not None)), 'mode':mode}


def bytes_digest(fd):
    digest=hashlib.sha256();length=0
    while chunk:=os.read(fd,65536):
        length+=len(chunk)
        if length>MAX_COPY_BYTES:raise ValueError('Dosya boyutu sınırı aşıldı.')
        digest.update(chunk)
    return digest.hexdigest(),length


def execute(run, request):
    action=request['action']
    if action=='calculate':
        expr=request['expression'].casefold().replace('çarpı','*').replace('artı','+').replace('eksi','-').replace('bölü','/').replace('×','*')
        match=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*([+*/-])\s*(\d+(?:\.\d+)?)\s*',expr)
        if not match:raise ValueError('Yalnızca tek temel aritmetik işlem desteklenir.')
        from decimal import Decimal
        a,b=Decimal(match[1]),Decimal(match[3]);op=match[2]
        if op=='/' and not b:raise ValueError('Sıfıra bölme tanımsız.')
        result={'+':lambda:a+b,'-':lambda:a-b,'*':lambda:a*b,'/':lambda:a/b}[op]()
        return {'verified':True,'result':str(result),'summary':f'{expr} = {result}'}
    if action=='system_info':
        info={'os':platform.freedesktop_os_release().get('PRETTY_NAME',platform.system()),'machine':platform.machine(),'kernel':platform.release(),'user':__import__('getpass').getuser(),'desktop':str(desktop_path())}
        return {'verified':True,'info':info,'summary':'Sistem bilgileri alındı.'}
    if action=='get_resources':
        info=sample();return {'verified':True,'resources':info,'summary':f"RAM: {info.get('ram_percent','—')}% · GPU: {(info.get('gpu') or {}).get('utilization','—')}%"}
    # Always repeat permission/shape checks immediately before the action.
    req=preflight(run,request)
    path,root,_=resolve_target(run,req['path'],action)
    limit=run['settings']['execution']
    if action=='create_directory':
        with parent_handle(path,root) as (fd,name):
            created=False
            try:os.mkdir(name,mode=0o750,dir_fd=fd);created=True
            except FileExistsError:pass
            verified=stat.S_ISDIR(safe_stat(fd,name).st_mode)
            if not verified:raise RuntimeError('Klasör varlığı doğrulanamadı.')
        return {'verified':True,'path':str(path),'changed':created,'summary':f'Klasör {"oluşturuldu" if created else "zaten mevcut"}: {path}'}
    if action=='path_exists':
        try:
            with parent_handle(path,root,allow_root=True) as (fd,name):
                try:info=safe_stat(fd,name);exists=True
                except FileNotFoundError:info=None;exists=False
        except FileNotFoundError:info=None;exists=False
        return {'verified':True,'path':str(path),'exists':exists,'is_directory':bool(info and stat.S_ISDIR(info.st_mode)),'summary':f'{path}: {"mevcut" if exists else "bulunamadı"}'}
    if action=='list_directory':
        directories_only=bool(req.get('directories_only',False))
        depth=int(req.get('depth',1))
        if not 1<=depth<=3:raise ValueError('Dizin inceleme derinliği 1–3 arasında olmalı.')
        files=[];skipped=[];truncated=False;pending=[(path,1)]
        entry_limit=limit['max_list_files']
        scanned=0;scan_limit=max(entry_limit*10,entry_limit)
        while pending and len(files)<entry_limit and scanned<scan_limit:
            current,level=pending.pop(0)
            try:
                resolve_target(run,str(current),action)
                with open_dir(current) as fd:
                    entries=sorted(os.listdir(fd))
                    for name in entries:
                        if len(files)>=entry_limit or scanned>=scan_limit:
                            truncated=True;break
                        scanned+=1
                        try:obj=os.stat(name,dir_fd=fd,follow_symlinks=False)
                        except FileNotFoundError:continue
                        child=current/name
                        is_dir=stat.S_ISDIR(obj.st_mode)
                        kind='symlink' if stat.S_ISLNK(obj.st_mode) else 'directory' if is_dir else 'file'
                        relative=str(child.relative_to(path))
                        if not directories_only or is_dir:
                            files.append({'name':relative,'kind':kind,'bytes':obj.st_size})
                        if is_dir and level<depth:
                            pending.append((child,level+1))
            except (PermissionError,OSError,ValueError):
                if current==path:raise
                skipped.append(str(current.relative_to(path)))
        truncated=truncated or bool(pending)
        label='klasör' if directories_only else 'öğe'
        names='\n'.join(f"- {item['name']}{'/' if item['kind']=='directory' else ''}" for item in files)
        summary=f'{path}: {len(files)} {label} listelendi.'
        if names:summary+='\n'+names
        if truncated:summary+='\nListe inceleme sınırında kesildi.'
        if skipped:summary+='\nİzin veya erişim nedeniyle bazı alt dizinler atlandı.'
        return {'verified':True,'path':str(path),'files':files,'directories_only':directories_only,'depth':depth,'truncated':truncated,'skipped':skipped,'summary':summary}
    if action=='read_file':
        with parent_handle(path,root) as (fd,name):
            child=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            try:
                info=os.fstat(child)
                if not stat.S_ISREG(info.st_mode) or info.st_size>limit['max_file_read_bytes']:raise ValueError('Dosya okuma sınırına uygun değil.')
                with os.fdopen(child,'rb',closefd=False) as f: data=f.read(limit['max_file_read_bytes']+1)
                if len(data)>limit['max_file_read_bytes']:raise ValueError('Dosya okuma sınırı aşıldı.')
            finally:os.close(child)
        return {'verified':True,'path':str(path),'content':data.decode(errors='replace')[:limit['tool_result_chars']]}
    if action=='write_file':
        if req['mode']=='sandbox':
            with open_dir(root) as root_fd:
                fd=os.dup(root_fd)
                try:
                    for part in path.parent.relative_to(root).parts:
                        try:os.mkdir(part,dir_fd=fd)
                        except FileExistsError:pass
                        nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nxt
                finally:os.close(fd)
        content=req.get('content','')
        if len(content)>limit['max_file_write_chars']:raise ValueError('Dosya yazma sınırı aşıldı.')
        content=content.encode();name_tmp='.local-ai-write-'+uuid.uuid4().hex
        with parent_handle(path,root) as (fd,name):
            try:
                info=safe_stat(fd,name)
                if not stat.S_ISREG(info.st_mode):raise ValueError('Hedef dosya normal değil.')
                old=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                try:
                    same=stat.S_ISREG(os.fstat(old).st_mode) and os.fstat(old).st_size==len(content) and os.read(old,len(content)+1)==content
                finally:os.close(old)
            except FileNotFoundError:same=False
            if not same:
                child=os.open(name_tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640,dir_fd=fd)
                try:
                    with os.fdopen(child,'wb') as f:f.write(content);f.flush();os.fsync(f.fileno())
                    # Never follow a leaf symlink. Project overwrite requires approval.
                    if req['mode']=='project' and not request.get('overwrite_authorized'):
                        os.link(name_tmp,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
                    else:os.replace(name_tmp,name,src_dir_fd=fd,dst_dir_fd=fd)
                finally:
                    try:os.unlink(name_tmp,dir_fd=fd)
                    except FileNotFoundError:pass
            child=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            try:
                if not stat.S_ISREG(os.fstat(child).st_mode):raise ValueError('Hedef normal dosya değil.')
                digest,length=bytes_digest(child)
            finally:os.close(child)
            if digest!=hashlib.sha256(content).hexdigest():raise RuntimeError('Dosya içeriği doğrulanamadı.')
        return {'verified':True,'path':str(path),'bytes':length,'changed':not same}
    dest,droot,_=resolve_target(run,req['destination'],action)
    with parent_handle(path,root) as (sfd,sname),parent_handle(dest,droot) as (dfd,dname):
        src=os.open(sname,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=sfd)
        created=False
        try:
            original=os.fstat(src)
            if not stat.S_ISREG(original.st_mode) or original.st_size>MAX_COPY_BYTES:raise ValueError('Kaynak normal dosya değil veya çok büyük.')
            dest_fd=os.open(dname,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640,dir_fd=dfd);created=True
            digest=hashlib.sha256();length=0
            try:
                while chunk:=os.read(src,65536):
                    length+=len(chunk)
                    if length>MAX_COPY_BYTES:raise ValueError('Dosya boyutu sınırı aşıldı.')
                    digest.update(chunk)
                    view=memoryview(chunk)
                    while view:view=view[os.write(dest_fd,view):]
                os.fsync(dest_fd);os.lseek(dest_fd,0,os.SEEK_SET);actual,actual_length=bytes_digest(dest_fd)
                if actual!=digest.hexdigest() or length!=actual_length:raise RuntimeError('Kopya doğrulanamadı.')
            finally:os.close(dest_fd)
            latest=safe_stat(sfd,sname)
            if (latest.st_dev,latest.st_ino,latest.st_size,latest.st_mtime_ns)!=(original.st_dev,original.st_ino,original.st_size,original.st_mtime_ns):raise RuntimeError('Kaynak işlem sırasında değişti.')
            if action=='move_file':os.unlink(sname,dir_fd=sfd)
        except BaseException:
            if created:os.unlink(dname,dir_fd=dfd)
            raise
        finally:os.close(src)
    return {'verified':True,'path':str(path),'destination':str(dest),'bytes':length,'changed':True,'summary':f'{"Taşındı" if action=="move_file" else "Kopyalandı"}: {dest}'}


def validate_argv(argv):
    if not argv or not all(isinstance(v,str) and v and '\0' not in v and len(v)<=2000 for v in argv):raise ValueError('Geçersiz argv.')
    if re.search(r'\s|[;|&<>`$()]',argv[0]):raise ValueError('argv[0] yalnızca program adı olmalı. Örnek: ["ls", "-la"]. Bileşik komut için ["sh", "-c", "..."] kullan.')
    if argv[0] in ('sh','bash','/bin/sh','/bin/bash') and (len(argv)<3 or argv[1] not in ('-c','-lc')):raise ValueError('Shell komutu açık -c argümanı gerektirir.')
    if argv[0] not in ('sh','bash','/bin/sh','/bin/bash') and any(v in (';','|','&&','||','>','>>','<','&') for v in argv[1:]):raise ValueError('Shell operatörleri doğrudan argv olarak kullanılamaz.')
    return argv


def safe_read_command(argv):
    return argv in (['pwd'],['pwd','-P'],['ls'],['ls','-la'],['ls','-l'],['python','--version'],['python3','--version'])
