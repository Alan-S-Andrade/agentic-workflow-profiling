"""Observe live executables, mapped ELF objects and normalized dispatch targets.

Bindings show observed pointer targets, not proof that a function was called.
Exec events are separately collected from guest sched tracepoints.
"""
import hashlib
import json
import os
import resource
from pathlib import Path
import signal
import struct
import subprocess
import sys
import time

from elf_attribution import read_elf

ROOT=Path('/results-replay')
STOP=False


def stop(*_):
    global STOP
    STOP=True


def role(pid,argv):
    joined=' '.join(argv)
    if pid==1:return 'guest_init'
    if '/results-replay/' in joined:return 'replay_instrumentation'
    if any(s in joined for s in ('/terminal-replay/adapter.py','/enterprise-replay/adapter.py','/harvey-replay/adapter.py','/vm-services/adapter.py')):
        return 'replay_adapter'
    if 'uvicorn' in joined:return 'session_service'
    if '/app/adapter' in joined:return 'session_runtime'
    return 'workload_process'


def mappings(pid):
    result=[]
    for line in Path(f'/proc/{pid}/maps').read_text().splitlines():
        parts=line.split(None,5);start,end=(int(x,16) for x in parts[0].split('-'))
        result.append(dict(start=start,end=end,permissions=parts[1],offset=int(parts[2],16),
                           inode=int(parts[4]),path=parts[5] if len(parts)>5 else '[anonymous]'))
    return result


def main():
    if 'results_replay_tool_observation=1' not in Path('/proc/cmdline').read_text().split():
        raise RuntimeError('runtime observer is guest-only')
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    endpoint=sys.argv[1];cache={};emitted=set();map_versions={};bindings={};path_shas={};cycle=0
    sample_at=time.monotonic()+30;profile={'cycles':0,'dispatch_reads':0,'dispatch_changes':0,'errors':0,'observer_seconds':0.,
                                        'dispatch_budget_per_process_per_cycle':512,'poll_interval_seconds':2,
                                        'meaning':'mapped/present and binding target observations; no function-call counts'}
    with (ROOT/'runtime-observations.jsonl').open('w',buffering=1) as log:
        def emit(kind,**data):
            log.write(json.dumps(dict(kind=kind,time_ns=time.monotonic_ns(),**data),separators=(',',':'))+'\n')
        while not STOP:
            began=time.monotonic();cycle+=1
            for proc in sorted(Path('/proc').iterdir()):
                if not proc.name.isdigit() or int(proc.name)==os.getpid():continue
                pid=int(proc.name)
                try:
                    argv=[s.decode(errors='replace') for s in (proc/'cmdline').read_bytes().split(b'\0') if s]
                    if not argv or role(pid,argv) in ('replay_instrumentation','guest_init'):continue
                    identity=(pid,(proc/'stat').read_text().rsplit(') ',1)[1].split()[19])
                    maps=mappings(pid);signature=hashlib.sha256(json.dumps(maps,sort_keys=True).encode()).hexdigest()
                    if map_versions.get(identity)!=signature:
                        emit('maps',pid=pid,start_ticks=identity[1],argv=argv,role=role(pid,argv),maps=maps)
                        map_versions[identity]=signature
                    objects={}
                    for mapping in maps:
                        path=mapping['path'].removesuffix(' (deleted)')
                        if not path.startswith('/'):continue
                        objects.setdefault(path,[]).append(mapping)
                    ordered=sorted(objects)
                    if ordered:
                        rotate=cycle%len(ordered);ordered=ordered[rotate:]+ordered[:rotate]
                    budget=512
                    with (proc/'mem').open('rb',buffering=0) as mem, (proc/'pagemap').open('rb',buffering=0) as pagemap:
                        for path in ordered:
                            group=objects[path];source=Path(path)
                            if not source.exists() or source.stat().st_ino!=group[0]['inode']:
                                source=proc/'map_files'/f'{group[0]["start"]:x}-{group[0]["end"]:x}'
                            try:
                                st=source.stat();key=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
                                if key not in cache:
                                    with source.open('rb') as stream:
                                        if stream.read(4)!=b'\x7fELF':cache[key]=None;continue
                                        stream.seek(0);sha=hashlib.sha256()
                                        while data:=stream.read(1024**2):sha.update(data)
                                    layout=read_elf(source,full=False);cache[key]=(sha.hexdigest(),layout)
                                item=cache[key]
                                if item is None:continue
                                sha,layout=item
                                path_shas[identity,path]=sha
                                object_key=(identity,sha,path)
                                if object_key not in emitted:
                                    emit('elf_object',pid=pid,start_ticks=identity[1],sha256=sha,path=path,build_id=layout['build_id'],soname=layout['soname'],
                                         compiler_comments=layout['compiler_comments'],needed=layout['needed'],
                                         segments=layout['segments'],sections=layout['sections'],
                                         dispatch_slot_count=len(layout['dispatch_slots']))
                                    emitted.add(object_key)
                                bias=None
                                for mapping in group:
                                    for seg in layout['segments']:
                                        if seg['offset']//4096*4096<=mapping['offset']<seg['offset']+max(seg['filesz'],1):
                                            bias=mapping['start']-(seg['vaddr']-seg['offset']+mapping['offset']);break
                                    if bias is not None:break
                                if bias is None or layout['bits']!=64 or not layout['little_endian']:continue
                                for slot in layout['dispatch_slots']:
                                    if budget<=0:break
                                    budget-=1;profile['dispatch_reads']+=1
                                    address=bias+slot['vaddr']
                                    try:
                                        entry=os.pread(pagemap.fileno(),8,address//4096*8)
                                        if len(entry)!=8 or not int.from_bytes(entry,sys.byteorder)&(1<<63):continue
                                        data=os.pread(mem.fileno(),8,address)
                                        if len(data)!=8:continue
                                        target=struct.unpack('<Q',data)[0]
                                    except OSError:continue
                                    dest=next((m for m in maps if m['start']<=target<m['end']),None)
                                    if dest is None:continue
                                    target_path=dest['path'].removesuffix(' (deleted)')
                                    target_sha=path_shas.get((identity,target_path))
                                    normalized=(target_path,dest['offset']+target-dest['start'],target_sha)
                                    record_key=(identity,sha,slot['vaddr'])
                                    if bindings.get(record_key)==normalized:continue
                                    bindings[record_key]=normalized;profile['dispatch_changes']+=1
                                    emit('dispatch_binding',pid=pid,start_ticks=identity[1],source_path=path,
                                         source_sha256=sha,slot_kind=slot['kind'],slot_symbol=slot.get('symbol'),
                                         slot_vaddr=slot['vaddr'],slot_file_offset=slot.get('file_offset'),
                                         target_path=normalized[0],target_file_offset=normalized[1],
                                         target_sha256=target_sha,
                                         target_executable='x' in dest['permissions'],target_address=target,
                                         target_meaning='observed pointer target; may still be a lazy PLT resolver')
                            except Exception as exc:
                                profile['errors']+=1
                                emit('object_observation_error',pid=pid,path=path,error=str(exc))
                                continue
                    # Capture genuine tool working sets while they are alive.
                except (OSError,ValueError,IndexError):
                    profile['errors']+=1
            if time.monotonic()>=sample_at and not STOP:
                completed=subprocess.run([sys.executable,str(ROOT/'page-snapshot.py'),endpoint,f'periodic-{cycle}'],
                                         stdout=sys.stderr,stderr=sys.stderr)
                emit('periodic_page_capture',returncode=completed.returncode,cycle=cycle)
                sample_at=time.monotonic()+30
            profile['cycles']=cycle;profile['observer_seconds']+=time.monotonic()-began
            until=time.monotonic()+2
            while not STOP and time.monotonic()<until:time.sleep(.1)
    usage=resource.getrusage(resource.RUSAGE_SELF);children=resource.getrusage(resource.RUSAGE_CHILDREN)
    profile.update(observer_cpu_seconds=usage.ru_utime+usage.ru_stime,
                   sampler_child_cpu_seconds=children.ru_utime+children.ru_stime,
                   file_hashing_effect='ELF identity hashing reads complete mapped files and may warm guest filesystem cache; mapping presence and exec events remain separately labeled')
    (ROOT/'runtime-observer-summary.json').write_text(json.dumps(profile,indent=2)+'\n')


if __name__=='__main__':main()
