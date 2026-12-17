#!/usr/bin/env python3
"""One entry point: update, CI build, verified package, Legion installation."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / 'tools/physx/upstream.json'
BRANCH = 'experiment/physx-upstream-20261216'
REPO = 'cocciasecca/ZLUDA-32-bit-PhysX'
OFFICIAL = 'vosen/ZLUDA'
WORKFLOW = 'physx_upstream.yml'

def run(*args, capture=True):
    p = subprocess.run(args, cwd=ROOT, text=True, check=True,
                       stdout=subprocess.PIPE if capture else None)
    return p.stdout.strip() if capture else ''

def gh(*args):
    return json.loads(run('gh', *args))

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def verify_bridge(folder, commit):
    expected = {'32/nvcuda.dll', 'zluda64_server.exe'}
    seen = set()
    for row in (folder / 'SHA256SUMS.txt').read_text(encoding='utf-8-sig').splitlines():
        h, name = row.split(None, 1)
        name = name.replace('\\', '/')
        if name not in expected or name in seen or digest(folder / name) != h:
            raise RuntimeError('Invalid bridge checksum manifest')
        if commit.encode() not in (folder / name).read_bytes():
            raise RuntimeError('Bridge revision mismatch')
        seen.add(name)
    if seen != expected:
        raise RuntimeError('Incomplete bridge package')

def extract_verified_zip(archive, dest):
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if not (dest / entry.filename).resolve().is_relative_to(dest.resolve()):
                raise RuntimeError('Unsafe archive path')
            if (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError('Unexpected archive symlink')
        if z.testzip() is not None:
            raise RuntimeError('Corrupt official archive')
        z.extractall(dest)

def update():
    if run('git', 'branch', '--show-current') != BRANCH:
        raise RuntimeError(f'Run from branch {BRANCH}')
    if run('git', 'status', '--porcelain', '--untracked-files=no'):
        raise RuntimeError('Commit tracked changes before automatic update')
    run('git', 'fetch', 'https://github.com/vosen/ZLUDA.git', 'master', '--tags')
    upstream = run('git', 'rev-parse', 'FETCH_HEAD')
    release = run('git', 'describe', '--tags', '--exact-match', upstream)
    info = gh('release', 'view', release, '--repo', OFFICIAL, '--json', 'assets')
    assets = [a['name'] for a in info['assets'] if a['name'].startswith('zluda-windows-') and a['name'].endswith('.zip')]
    if len(assets) != 1:
        raise RuntimeError('Official Windows runtime not published for upstream HEAD')
    # Merge retains the existing changes; conflicts stop without installing anything.
    run('git', 'merge', '--no-edit', upstream, capture=False)
    new = {'upstream': upstream, 'release': release, 'asset': assets[0]}
    if json.loads(CONFIG.read_text()) != new:
        CONFIG.write_text(json.dumps(new, indent=2) + '\n')
        run('git', 'add', str(CONFIG))
        run('git', 'commit', '-m', 'Pin official runtime to updated upstream')
    run('git', 'push', 'origin', BRANCH, capture=False)
    head = run('git', 'rev-parse', 'HEAD')
    for _ in range(12):
        runs = gh('run', 'list', '--repo', REPO, '--workflow', WORKFLOW,
                  '--branch', BRANCH, '--commit', head, '--json', 'databaseId,status,conclusion')
        if runs:
            run_id = str(runs[0]['databaseId'])
            break
        time.sleep(5)
    else:
        raise RuntimeError('CI run not found; check GitHub Actions')
    run('gh', 'run', 'watch', run_id, '--repo', REPO, '--exit-status', capture=False)
    return run_id

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install-run', help='Install a completed build without updating or rebuilding')
    parser.add_argument('--host', default='deck@192.168.10.67')
    parser.add_argument('--key', default=str(Path.home()/'.ssh/zluda_legion_ed25519'))
    parser.add_argument('--rollback', help='Restore a previous remote installation directory')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+', args.host):
        raise RuntimeError('Invalid SSH host')
    opts = ['-i', args.key, '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8']
    if args.rollback:
        if not re.fullmatch(r'/home/deck/\.cache/zluda-managed-[0-9]+-[A-Za-z0-9]+', args.rollback):
            raise RuntimeError('Invalid rollback directory')
        run('ssh', *opts, args.host, 'python3 '+shlex.quote(args.rollback+'/install.py')+' --restore', capture=False)
        return
    # Fail before downloading/building when the Legion is unavailable.
    run('ssh', *opts, args.host, "python3 -c 'print(\"Legion ready\")'", capture=False)
    run_id = args.install_run or update()
    if not run_id.isdecimal():
        raise RuntimeError('Invalid run ID')
    info = gh('run', 'view', run_id, '--repo', REPO, '--json', 'status,conclusion,headSha,headBranch,workflowName')
    if info['status'] != 'completed' or info['conclusion'] != 'success' or info['headBranch'] != BRANCH or info['workflowName'] != 'PhysX upstream validation':
        raise RuntimeError('A successful build from the operational branch is required')
    commit = info['headSha']
    with tempfile.TemporaryDirectory(prefix='zluda-managed-') as tmp:
        stage = Path(tmp); bridge = stage/'bridge'; package = stage/'package'
        run('gh', 'run', 'download', run_id, '--repo', REPO, '--name', 'physx-upstream-'+commit, '--dir', str(bridge))
        verify_bridge(bridge, commit)
        provenance = json.loads((bridge/'provenance.json').read_text(encoding='utf-8-sig'))
        if provenance['source_commit'] != commit:
            raise RuntimeError('Provenance mismatch')
        config = json.loads(CONFIG.read_text())
        if provenance['upstream'] != config['upstream']:
            raise RuntimeError('Build and configured official runtime do not match')
        tag_lines = run('git', 'ls-remote', 'https://github.com/vosen/ZLUDA.git', 'refs/tags/'+config['release'], 'refs/tags/'+config['release']+'^{}').splitlines()
        resolved = next((l.split()[0] for l in tag_lines if l.endswith('^{}')), tag_lines[0].split()[0] if tag_lines else '')
        if resolved != config['upstream']:
            raise RuntimeError('Official tag does not match the build base')
        run('gh', 'release', 'download', config['release'], '--repo', OFFICIAL, '--pattern', config['asset'], '--dir', str(stage))
        extract_verified_zip(stage/config['asset'], package)
        shutil.copy2(bridge/'32/nvcuda.dll', package/'zluda/32/nvcuda.dll')
        shutil.copy2(bridge/'zluda64_server.exe', package/'zluda/zluda64_server.exe')
        flags = {'ZLUDA64_PATH': r'Z:\home\deck\.local\share\Steam\compatibilitytools.d\ZludaProton-Experiment\zluda', 'PROTON_LOG':'1', 'ZLUDA_NATIVE_BACKEND':'0'}
        for key in ['TEXTURE_REUSE','TEXTURE_REUSE_TRANSFERS','RANGE_CACHE','TEXREF_CACHE']:
            flags['ZLUDA_PHYSX_'+key]='1'
        for key in ['SPLIT_UNBIND','TEXTURE_GLOBAL_PROBE','POOL_CAPTURE','TEXTURE_POOL']:
            flags['ZLUDA_PHYSX_'+key]='0'
        (package/'user_settings.py').write_text('# Managed PhysX settings\nuser_settings = '+repr(flags)+'\n')
        manifest = {'upstream':config['upstream'],'bridge':commit,'run':run_id,'files':{str(p.relative_to(package)):digest(p) for p in package.rglob('*') if p.is_file()}}
        (package/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
        shutil.copy2(ROOT/'tools/physx/install_package.py', stage/'install.py')
        remote = run('ssh', *opts, args.host, 'mktemp -d /home/deck/.cache/zluda-managed-'+run_id+'-XXXXXXXX')
        if not re.fullmatch(r'/home/deck/\.cache/zluda-managed-[0-9]+-[A-Za-z0-9]+', remote):
            raise RuntimeError('Unexpected remote staging path')
        run('scp', *opts, '-r', str(package), str(stage/'install.py'), args.host+':'+remote+'/', capture=False)
        command = 'python3 '+shlex.quote(remote+'/install.py')
        run('ssh', *opts, args.host, command+' --check', capture=False)
        run('ssh', *opts, args.host, command, capture=False)
        print('Installed. Select ZludaProton-Experiment in Steam and launch Batman.')
        print('Rollback: python3 tools/physx/manage.py --rollback '+remote)

if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
