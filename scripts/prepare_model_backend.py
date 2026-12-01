"""Prepare an authenticated 5-CNY model runtime on Linux without sudo.

Run with user Python >=3.12 and uv installed. No model calls are made by setup.
The existing zero-model release is left running. Secrets are terminal prompts.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

REPOSITORY = 'https://github.com/ank260610-star/nk-esg-agent.git'
MARKER = '# Managed by nk-esg authenticated model installer'


def download(url, destination, max_bytes=100_000_000):
    request = urllib.request.Request(url, headers={'User-Agent':'nk-esg-deployer','Accept':'application/vnd.github+json' if 'api.github.com/' in url else '*/*'})
    with urllib.request.urlopen(request, timeout=30) as response, Path(destination).open('wb') as output:
        count = 0
        while chunk := response.read(262144):
            count += len(chunk)
            if count > max_bytes:
                raise ValueError('Download exceeds the permitted size')
            output.write(chunk)


def atomic_json(path, value):
    descriptor, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def systemd_quote(value):
    if any(c in str(value) for c in '\r\n\x00'):
        raise ValueError('Invalid service argument')
    return '"' + str(value).replace('\\','\\\\').replace('"','\\"').replace('%','%%').replace('$','$$') + '"'


def systemd_path(value):
    # Path directives are parsed as a single literal path, not an ExecStart word.
    value = str(value)
    if (not Path(value).is_absolute() or value != value.strip()
            or any(ord(c) < 32 or c in '\\"' for c in value)):
        raise ValueError('Invalid literal systemd path')
    return value.replace('%','%%')


def service_text(command, working_directory, log, path):
    return MARKER + '\n[Unit]\nDescription=Private ESG runtime\nAfter=network-online.target\n\n[Service]\nType=simple\nUMask=0077\n' + (
        'ExecStart=' + ' '.join(map(systemd_quote, command)) + '\n'
        'WorkingDirectory=' + systemd_path(working_directory) + '\n'
        'Environment=' + systemd_quote('PATH=' + path) + '\n'
        'Restart=on-failure\nRestartSec=10\nTimeoutStopSec=30\n'
        'StandardOutput=append:' + systemd_path(log) + '\nStandardError=append:' + systemd_path(log) + '\n'
        '\n[Install]\nWantedBy=default.target\n')


def checked_copy(source, destination, digest):
    if not re.fullmatch(r'[a-f0-9]{64}',digest or ''):
        raise ValueError('A SHA256 checksum is required for a supplied binary/archive')
    if source.is_symlink() or not source.is_file():
        raise ValueError('Supplied artifact must be a regular file')
    shutil.copyfile(source,destination)
    if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
        destination.unlink()
        raise ValueError('Supplied artifact checksum mismatch')


def install_node(release, run, archive_source=None, archive_digest=None):
    if archive_source:
        filename = archive_source.name
        if not re.fullmatch(r'node-v22\.[0-9]+\.[0-9]+-linux-x64\.tar\.xz',filename):
            raise ValueError('Expected an official Node22 Linux x64 archive filename')
        archive = release/filename
        checked_copy(archive_source,archive,archive_digest)
        target = release/'node'
        target.mkdir(mode=0o700)
        with tarfile.open(archive) as source:
            source.extractall(target,filter='data')
        return str(target/filename.removesuffix('.tar.xz')/'bin')
    node = shutil.which('node')
    if node:
        try:
            if int(run([node,'--version']).lstrip('v').split('.')[0]) >= 22 and shutil.which('npm'):
                return str(Path(node).parent)
        except (ValueError, IndexError):
            pass
    checksums = release/'node-sha256.txt'
    download('https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt', checksums, 100_000)
    candidates = re.findall(r'^([a-f0-9]{64})\s+(node-v22\.[0-9]+\.[0-9]+-linux-x64\.tar\.xz)$', checksums.read_text(), re.M)
    if len(candidates) != 1:
        raise ValueError('Cannot identify the official Node 22 Linux binary')
    digest, filename = candidates[0]
    archive = release/filename
    download('https://nodejs.org/dist/latest-v22.x/' + filename, archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        raise ValueError('Node checksum mismatch')
    target = release/'node'
    target.mkdir(mode=0o700)
    with tarfile.open(archive) as source:
        source.extractall(target, filter='data')
    return str(target/filename.removesuffix('.tar.xz')/'bin')


def install_cloudflared(release, binary_source=None, binary_digest=None):
    if binary_source:
        binary = release/'cloudflared'
        checked_copy(binary_source,binary,binary_digest)
        binary.chmod(0o700)
        return binary
    metadata = release/'cloudflared-release.json'
    download('https://api.github.com/repos/cloudflare/cloudflared/releases/latest', metadata, 2_000_000)
    asset = next(a for a in json.loads(metadata.read_text())['assets'] if a['name'] == 'cloudflared-linux-amd64')
    digest = asset.get('digest','')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise ValueError('Official cloudflared release has no SHA256 digest; stopped')
    url = asset['browser_download_url']
    if not url.startswith('https://github.com/cloudflare/cloudflared/releases/download/'):
        raise ValueError('Unexpected cloudflared download URL')
    binary = release/'cloudflared'
    download(url, binary)
    if hashlib.sha256(binary.read_bytes()).hexdigest() != digest.split(':')[1]:
        raise ValueError('Cloudflared checksum mismatch')
    binary.chmod(0o700)
    return binary


def task_owners(database):
    if database.is_symlink() or not database.is_file() or database.stat().st_uid != os.getuid():
        raise ValueError('Existing owned business database is required')
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as connection:
        owners = set()
        for (raw,) in connection.execute('SELECT results FROM tasks'):
            results = json.loads(raw)
            scopes = [results, results.get('task') or {}]
            declared = [scope[k] for scope in scopes for k in ('owner','user_id') if scope.get(k)]
            if declared and all(isinstance(o,str) and o == declared[0] for o in declared):
                owners.add(declared[0])
        active = connection.execute('SELECT COUNT(*) FROM agent_run_claims').fetchone()[0]
    if active:
        raise ValueError('Existing agent run claims found; reconcile before sharing this database')
    return owners


def checkout_source(source, reference, bundle, run):
    if bundle:
        if bundle.is_symlink() or not bundle.is_file():
            raise ValueError('Source bundle must be an existing regular file')
        run(['git','clone','--no-checkout',bundle.absolute(),source])
    else:
        run(['git','clone','--filter=blob:none','--no-checkout','--branch','codex',REPOSITORY,source])
    run(['git','-C',source,'checkout','--detach',reference])
    actual = subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    if actual != reference:
        raise ValueError('Source revision mismatch')
    return actual


def prepare(args):
    if sys.platform != 'linux' or platform.machine() not in ('x86_64','amd64'):
        raise ValueError('This installer supports the authorized Linux x86_64 server only')
    if not re.fullmatch(r'[a-f0-9]{40}', args.source_ref):
        raise ValueError('Pass a full reviewed source commit with --source-ref')
    if sys.version_info < (3,12) or not args.uv.is_file():
        raise ValueError('Use the prepared user Python >=3.12 and installed uv')
    if not sys.stdin.isatty():
        raise ValueError('Run inside an interactive SSH terminal for hidden secret entry')
    os.umask(0o077)
    root = args.root.absolute()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError('Deployment root must be owned and mode 700')
    config_path = root/'runtime.json'
    if config_path.exists() or config_path.is_symlink():
        raise ValueError('Runtime already configured; use its existing service/config, never reset the budget with a new install')
    database = args.database.absolute()
    if args.actor not in task_owners(database):
        raise ValueError('Requested actor does not own any existing task; do not migrate ownership implicitly')
    units = Path.home()/'.config/systemd/user'
    for name in ('nk-esg-model.service','nk-esg-tunnel.service'):
        unit = units/name
        if unit.exists() or unit.is_symlink():
            raise ValueError('A service unit already exists; do not overwrite an existing deployment')
    release = Path(tempfile.mkdtemp(prefix='release-',dir=root))
    log = release/'install.log'
    log.touch(mode=0o600)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('ESG_','DSH_')) and k not in ('DEEPSEEK_API_KEY','PYTHONPATH','PYTHONHOME')}
    env.update(GIT_TERMINAL_PROMPT='0',UV_CACHE_DIR=str(root/'uv-cache'))
    def run(command, cwd=None):
        print('Preparing: ' + Path(command[0]).name + ' ' + ' '.join(str(v) for v in command[1:3]),flush=True)
        with log.open('a') as output:
            result = subprocess.run(list(map(str,command)),cwd=cwd,env=env,stdout=output,stderr=output,timeout=900)
        if result.returncode:
            raise ValueError('Preparation command failed; inspect private log: ' + str(log))
        # Read-only version probes are the only commands whose stdout is needed.
        if len(command) == 2 and command[1] == '--version':
            return subprocess.check_output(command,env=env,text=True,timeout=15).strip()
        return ''
    print('Preparing separate model release: ' + str(release),flush=True)
    source = release/'source'
    actual = checkout_source(source,args.source_ref,args.source_bundle,run)
    spec = importlib.util.spec_from_file_location('bootstrap',source/'scripts/prepare_user_backend.py')
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)
    port = bootstrap.available_port(0)
    python = release/'venv/bin/python'
    print('Installing Python/SDK/plugin dependencies; log: ' + str(log),flush=True)
    run([args.uv,'--no-config','venv','--python',sys.executable,release/'venv'])
    run([args.uv,'--no-config','pip','install','--python',python,str(source)+'[harness]'])
    node_bin = install_node(release,run,args.node_archive,args.node_sha256)
    env['PATH'] = node_bin + os.pathsep + env.get('PATH','/usr/bin:/bin')
    npm = shutil.which('npm',path=env['PATH'])
    run([npm,'ci','--ignore-scripts'],cwd=source/'harness-plugin')
    run([npm,'run','build'],cwd=source/'harness-plugin')
    run([npm,'install','--prefix',release/'toolchain','--ignore-scripts','pnpm@10.29.2'])
    env['PATH'] = str(release/'toolchain/node_modules/.bin') + os.pathsep + env['PATH']
    sdk_home, workspace = release/'sdk-home', release/'workspace'
    run([python,source/'scripts/prepare_harness.py','--home',sdk_home,'--workspace',workspace])
    run([python,source/'scripts/probe_harness_runtime.py','--home',sdk_home,'--workspace',workspace,'--patch',sdk_home/'esg-tools.patch.yml'])
    tunnel_binary = install_cloudflared(release,args.cloudflared_binary,args.cloudflared_sha256) if args.public else None
    if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}',args.username):
        raise ValueError('Invalid login username')
    key = getpass.getpass('DeepSeek API Key (hidden; never sent to chat): ').strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError('API key must be nonempty without whitespace')
    password = getpass.getpass('Website password (at least 16 characters, hidden): ')
    if len(password) < 16 or password != getpass.getpass('Repeat website password: '):
        raise ValueError('Password too short or confirmation differs')
    salt = secrets.token_bytes(16)
    config = dict(actor=args.actor, username=args.username,api_key=key,
        password_salt=salt.hex(),password_hash=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,600_000).hex(),
        cap_micro=5_000_000,database=str(database),budget=str(root/'model-budget.sqlite3'),
        sdk_home=str(sdk_home),workspace=str(workspace),patch=str(sdk_home/'esg-tools.patch.yml'),
        port=port,origins=['http://127.0.0.1:18002'],source_commit=actual)
    # Online SQLite backup preserves a coherent rollback point while the old UI stays available.
    with sqlite3.connect(database.as_uri() + '?mode=ro',uri=True) as existing, sqlite3.connect(root/'before-model.sqlite3') as backup:
        existing.backup(backup)
    atomic_json(config_path,config)
    command = [str(python),'-I','-m','esg_app.authenticated_runtime','--config',str(config_path)]
    units.mkdir(parents=True,exist_ok=True)
    runtime_unit = units/'nk-esg-model.service'
    runtime_unit.write_text(service_text(command,release,root/'runtime.log',env['PATH']))
    if tunnel_binary:
        tunnel_command = [str(python),str(source/'scripts/run_private_tunnel.py'),'--config',str(config_path),'--binary',str(tunnel_binary)]
        (units/'nk-esg-tunnel.service').write_text(service_text(tunnel_command,release,root/'tunnel.log',env['PATH']))
    atomic_json(root/'deployment.json',dict(source_commit=actual,port=port,python=str(python),config=str(config_path),model_called=False,
        database=str(database),cap_cny=5,public_requested=args.public,foreground_command=shlex.join(command)))
    print('Prepared: SDK initialized, no real model request; cap 5 CNY shared across SDK and extraction.',flush=True)
    manager = subprocess.run(['systemctl','--user','show-environment'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15) if shutil.which('systemctl') else None
    if manager and manager.returncode == 0:
        run(['systemctl','--user','daemon-reload'])
        run(['systemctl','--user','enable','--now','nk-esg-model.service'])
        # Do not expose a broken or unauthenticated process.
        import time
        for attempt in range(20):
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=2) as response:
                    if json.load(response).get('authenticated_runtime') is True:
                        break
            except (OSError,ValueError):
                pass
            time.sleep(1)
        else:
            raise ValueError('Runtime health failed; public tunnel was not started; inspect ' + str(root/'runtime.log'))
        if tunnel_binary:
            run(['systemctl','--user','enable','--now','nk-esg-tunnel.service'])
        try:
            linger = subprocess.check_output(['loginctl','show-user',str(os.getuid()),'-p','Linger','--value'],text=True,stderr=subprocess.DEVNULL,timeout=10).strip()
        except (OSError,subprocess.SubprocessError):
            linger = 'unknown'
        print('User service started. Linger=' + linger + '; only yes supports running after logout/reboot.',flush=True)
    else:
        print('User systemd unavailable. Run in a retained SSH session: ' + shlex.join(command),flush=True)
        if tunnel_binary:
            print('After health succeeds, run in another retained SSH session: ' + shlex.join(tunnel_command),flush=True)
    print('Local SSH access: ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18002:127.0.0.1:' + str(port) + ' yinzhixue@10.10.14.217')
    print('Browser: http://127.0.0.1:18002/ ; login username: ' + args.username)
    if tunnel_binary:
        print('Temporary public HTTPS URL will be written to ' + str(root/'public-url.txt') + '; login is still required.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-ref',required=True)
    parser.add_argument('--source-bundle',type=Path,help='Use a transferred full Git bundle without contacting GitHub')
    parser.add_argument('--node-archive',type=Path,help='Transferred official Node22 Linux x64 tar.xz')
    parser.add_argument('--node-sha256',help='Official SHA256 for the supplied Node archive')
    parser.add_argument('--cloudflared-binary',type=Path,help='Transferred official cloudflared Linux amd64 binary')
    parser.add_argument('--cloudflared-sha256',help='Official SHA256 for the supplied cloudflared binary')
    parser.add_argument('--root',type=Path,default=Path.home()/'.local/share/nk-esg-agent/model-deploy')
    parser.add_argument('--database',type=Path,default=Path.home()/'.local/share/nk-esg-agent/test-deploy/data/business.sqlite3')
    parser.add_argument('--uv',type=Path,default=Path.home()/'.local/bin/uv')
    parser.add_argument('--actor',default='local_user')
    parser.add_argument('--username',default='reviewer')
    parser.add_argument('--public',action='store_true',help='Start a protected temporary Cloudflare Quick Tunnel')
    args = parser.parse_args()
    try:
        prepare(args)
    except (ValueError,OSError,subprocess.SubprocessError,StopIteration) as error:
        # Never echo config, key, password or subprocess output.
        print('Preparation stopped: ' + (str(error) if isinstance(error,ValueError) else type(error).__name__),file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
