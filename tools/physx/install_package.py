"""Install the verified December PhysX package into the experimental tool only."""
from pathlib import Path
import hashlib, json, os, shutil, struct, sys
ROOT=Path('/home/deck/.local/share/Steam/compatibilitytools.d/ZludaProton-Experiment')
PREFIX=ROOT.parents[1]/'steamapps/compatdata/35140/pfx'
HERE=Path(__file__).resolve().parent
PAYLOAD=HERE/'package'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def closed():
    found=[]
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():continue
        try:n=(p/'cmdline').read_bytes().split(b'\0')[0].decode(errors='replace').replace('\\','/').rsplit('/',1)[-1].lower()
        except OSError:continue
        if n in ('shippingpc-bmgame.exe','zluda64_server.exe','bmlauncher.exe'):found.append((p.name,n))
    assert not found, f'Close Batman and its launcher first: {found}'
def replace(p,data):
    p.parent.mkdir(parents=True,exist_ok=True)
    t=p.with_name(p.name+'.december-pending');assert not t.exists()
    try:
        with t.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        if p.exists():shutil.copymode(p,t)
        os.replace(t,p)
    finally:
        if t.exists():t.unlink()
closed()
if '--restore' in sys.argv:
    result=HERE/'install-result.json'
    state=json.loads(result.read_text())
    assert state['state'] in ('installed','restored'), 'No completed installation to restore'
    if state['state']=='restored':
        print('Already restored');sys.exit(0)
    for rec in state['files']:
        p=Path(rec['target'])
        assert p.resolve().is_relative_to(ROOT.resolve()) or p.resolve().is_relative_to(PREFIX.resolve())
        assert not p.is_symlink() and sha(p)==rec['after'], f'Changed since installation: {p}'
        if rec['backup']:
            saved=Path(rec['backup'])
            assert saved.resolve().is_relative_to((HERE/'rollback').resolve())
            assert sha(saved)==rec['before']
    assert all(sha(Path(p))==h for p,h in state['protected'].items())
    for rec in reversed(state['files']):
        p=Path(rec['target'])
        if rec['backup']:replace(p,Path(rec['backup']).read_bytes())
        else:p.unlink()
    for rec in state['files']:
        p=Path(rec['target'])
        assert sha(p)==rec['before'] if rec['backup'] else not p.exists()
    state['state']='restored';result.write_text(json.dumps(state,indent=2))
    print('Previous installation restored and verified');sys.exit(0)
manifest=json.loads((PAYLOAD/'manifest.json').read_text())
for rel,h in manifest['files'].items():
    p=PAYLOAD/rel;assert p.resolve().is_relative_to(PAYLOAD.resolve());assert sha(p)==h
for rel,machine,commit in [('zluda/nvcuda.dll',0x8664,manifest['upstream']),('zluda/32/nvcuda.dll',0x14c,manifest['bridge']),('zluda/zluda64_server.exe',0x8664,manifest['bridge'])]:
    b=(PAYLOAD/rel).read_bytes();off=struct.unpack_from('<I',b,60)[0]
    assert b[:2]==b'MZ' and b[off:off+4]==b'PE\0\0'
    assert struct.unpack_from('<H',b,off+4)[0]==machine
    assert commit[:7].encode() in b
mapping={ROOT/rel:PAYLOAD/rel for rel in manifest['files'] if rel.startswith('zluda/')}
for arch,name,src in [('syswow64','nvcuda.dll','zluda/32/nvcuda.dll'),('system32','nvcuda.dll','zluda/nvcuda.dll')]:
    mapping[ROOT/f'files/share/default_pfx/drive_c/windows/{arch}/{name}']=PAYLOAD/src
    mapping[PREFIX/f'drive_c/windows/{arch}/{name}']=PAYLOAD/src
for arch,windows_arch,name,src in [('syswow64','i386-windows','nvapi.dll','zluda/32/nvapi.dll'),('system32','x86_64-windows','nvapi64.dll','zluda/nvapi64.dll')]:
    mapping[ROOT/f'files/lib/wine/nvapi/{windows_arch}/{name}']=PAYLOAD/src
    mapping[PREFIX/f'drive_c/windows/{arch}/{name}']=PAYLOAD/src
mapping[ROOT/'user_settings.py']=PAYLOAD/'user_settings.py'
protected=[ROOT/'proton',ROOT/'zluda-libs/libamd_comgr.so.3',ROOT/'zluda-libs/libamdhip64.so.7',ROOT/'files/lib/wine/x86_64-unix/amdhip64_7.dll.so']
original=ROOT.parent/'ZludaProton'
protected += [original/r for r in ['proton','zluda/nvcuda.dll','zluda/32/nvcuda.dll','zluda/zluda64_server.exe']]
protected_hashes={str(p):sha(p) for p in protected}
assert sha(ROOT/'zluda-libs/libamd_comgr.so.3')=='e765f0913bc94de361b8e471e22c5085b2e6d967510cb80c2084b031e3f4781c'
for p in mapping:
    assert not p.is_symlink(), f'Review symlink target before installation: {p}'
    assert p.resolve().is_relative_to(ROOT.resolve()) or p.resolve().is_relative_to(PREFIX.resolve())
print(json.dumps({'validated':True,'targets':len(mapping),'upstream':manifest['upstream'],'bridge':manifest['bridge']}),flush=True)
if '--check' in sys.argv:sys.exit(0)
backup=HERE/'rollback';assert not backup.exists();backup.mkdir()
records=[]
for i,(target,source) in enumerate(mapping.items()):
    saved=backup/str(i)
    if target.exists():shutil.copy2(target,saved)
    records.append({'target':str(target),'source':str(source),'backup':str(saved) if saved.exists() else None,'before':sha(target) if target.exists() else None,'after':sha(source)})
state={'state':'prepared','files':records,'protected':protected_hashes}
(HERE/'install-result.json').write_text(json.dumps(state,indent=2))
changed=[]
try:
    closed()
    for rec in records:
        changed.append(rec);replace(Path(rec['target']),Path(rec['source']).read_bytes())
        assert sha(Path(rec['target']))==rec['after']
    assert all(sha(Path(p))==h for p,h in protected_hashes.items())
except BaseException:
    for rec in reversed(changed):
        p=Path(rec['target'])
        if rec['backup']:replace(p,Path(rec['backup']).read_bytes())
        elif p.exists():p.unlink()
    state['state']='rolled_back';(HERE/'install-result.json').write_text(json.dumps(state,indent=2));raise
state['state']='installed';(HERE/'install-result.json').write_text(json.dumps(state,indent=2))
print(json.dumps({'installed':True,'rollback':str(backup),'files':len(records),'game_test_pending':True}))
