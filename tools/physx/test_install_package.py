from pathlib import Path
import tempfile,hashlib,json,struct,contextlib,io,os,sys
script=Path(__file__).with_name('install_package.py').read_text()
for fail in (False,True):
 with tempfile.TemporaryDirectory() as temp:
  home=Path(temp);root=home/'Steam/compatibilitytools.d/ZludaProton-Experiment';prefix=home/'Steam/steamapps/compatdata/35140/pfx';here=home/'staging';payload=here/'package';payload.mkdir(parents=True)
  commits={'upstream':'a'*40,'bridge':'b'*40};files={}
  for rel,machine,commit in [('zluda/nvcuda.dll',0x8664,'a'*40),('zluda/32/nvcuda.dll',0x14c,'b'*40),('zluda/zluda64_server.exe',0x8664,'b'*40),('zluda/nvapi64.dll',0x8664,'a'*40),('zluda/32/nvapi.dll',0x14c,'a'*40)]:
   b=bytearray(256);b[:2]=b'MZ';struct.pack_into('<I',b,60,128);b[128:132]=b'PE\0\0';struct.pack_into('<H',b,132,machine);b.extend(commit.encode());p=payload/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b);files[rel]=hashlib.sha256(b).hexdigest()
  p=payload/'user_settings.py';p.write_text('user_settings={}\n');files[p.name]=hashlib.sha256(p.read_bytes()).hexdigest()
  (payload/'manifest.json').write_text(json.dumps(dict(commits,files=files)))
  rels=list(files)+['proton','zluda-libs/libamd_comgr.so.3','zluda-libs/libamdhip64.so.7','files/lib/wine/x86_64-unix/amdhip64_7.dll.so','files/share/default_pfx/drive_c/windows/syswow64/nvcuda.dll','files/share/default_pfx/drive_c/windows/system32/nvcuda.dll','files/lib/wine/nvapi/i386-windows/nvapi.dll','files/lib/wine/nvapi/x86_64-windows/nvapi64.dll']
  targets=[root/r for r in rels]+[root.parent/'ZludaProton'/r for r in ['proton','zluda/nvcuda.dll','zluda/32/nvcuda.dll','zluda/zluda64_server.exe']]+[prefix/'drive_c/windows'/a/n for a,n in [('syswow64','nvcuda.dll'),('system32','nvcuda.dll'),('syswow64','nvapi.dll'),('system32','nvapi64.dll')]]
  for p in targets:p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'original')
  before={p:p.read_bytes() for p in targets}
  code=script.replace("ROOT=Path('/home/deck/.local/share/Steam/compatibilitytools.d/ZludaProton-Experiment')",'ROOT=Path('+repr(str(root))+')').replace("HERE=Path(__file__).resolve().parent",'HERE=Path('+repr(str(here))+')').replace('e765f0913bc94de361b8e471e22c5085b2e6d967510cb80c2084b031e3f4781c',hashlib.sha256(b'original').hexdigest())
  (home/'proc').mkdir();code=code.replace("Path('/proc')",'Path('+repr(str(home/'proc'))+')')
  real=os.replace;count=[0]
  def inject(a,b):
   count[0]+=1
   if fail and count[0]==4:raise OSError('injected replacement failure')
   return real(a,b)
  os.replace=inject
  try:
   with contextlib.redirect_stdout(io.StringIO()):exec(compile(code,'install.py','exec'),{'__file__':str(here/'install.py')})
   assert not fail
   assert (root/'zluda/nvcuda.dll').read_bytes()==(payload/'zluda/nvcuda.dll').read_bytes()
   saved_args=sys.argv[:];sys.argv=['install_package.py','--restore']
   try:
    with contextlib.redirect_stdout(io.StringIO()):exec(compile(code,'install.py','exec'),{'__file__':str(here/'install.py')})
   except SystemExit as e:assert e.code==0
   finally:sys.argv=saved_args
   assert all(p.read_bytes()==b for p,b in before.items())
  except OSError as e:
   assert fail and str(e)=='injected replacement failure'
   assert all(p.read_bytes()==b for p,b in before.items())
  finally:os.replace=real
print('PASS: installation and injected mid-install rollback')
