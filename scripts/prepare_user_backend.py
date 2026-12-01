"""Prepare and run an isolated, loopback-only, zero-model test backend without sudo."""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
from pathlib import Path
import shlex
import socket
import stat
import subprocess
import sys
import tempfile

REPOSITORY = 'https://github.com/ank260610-star/nk-esg-agent.git'
SOURCE_COMMIT = '0d51884184f5d5dbfc11db7cb54a38be2a09f165'


def clean_environment():
    return {k: v for k, v in os.environ.items()
            if not k.startswith('ESG_') and k not in ('DEEPSEEK_API_KEY', 'DSH_API_KEY', 'PYTHONPATH', 'PYTHONHOME')}


def private_directory(path):
    path = Path(path).absolute()
    if path.is_symlink():
        raise ValueError('Deployment directory must not be a symbolic link')
    if not path.exists():
        path.mkdir(mode=0o700, parents=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Deployment directory must belong to this user and have mode 700')
    return path


def available_port(port, *, auto=False):
    if port != 0 and not 1024 <= port <= 65535:
        raise ValueError('Use 0 for automatic selection, or an unprivileged port from 1024 to 65535')
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(('127.0.0.1', port))
        except OSError as error:
            if auto and port != 0 and error.errno == errno.EADDRINUSE:
                return available_port(0)
            reason = errno.errorcode.get(error.errno, str(error.errno))
            if error.errno == errno.EADDRINUSE:
                raise ValueError(f'Port is occupied [{reason}]; use --auto-port or another --port, do not stop unrelated services') from None
            raise ValueError(f'Loopback port cannot be bound [{reason}]; check account/network policy rather than retrying ports') from None
        return listener.getsockname()[1]


def forward_command(target, port):
    if target and not re.fullmatch(r'[A-Za-z0-9_.-]+@[A-Za-z0-9_.:-]+', target):
        raise ValueError('SSH target must be user@host without passwords or options')
    return shlex.join(['ssh', '-N', '-o', 'ExitOnForwardFailure=yes', '-L',
                      f'127.0.0.1:18001:127.0.0.1:{port}', target or 'USER@SERVER'])


def run(args, *, cwd=None, log=None):
    environment = clean_environment()
    environment['GIT_TERMINAL_PROMPT'] = '0'
    result = subprocess.run([str(x) for x in args], cwd=cwd, env=environment,
                            capture_output=True, text=True, timeout=600)
    if log:
        with Path(log).open('a', encoding='utf-8') as target:
            target.write(result.stdout + result.stderr)
    if result.returncode:
        raise ValueError(f'{Path(args[0]).name} command failed; inspect the private install.log if one was created')
    return result.stdout.strip()


def write_launcher(release, python, data, port):
    path = release / 'start.py'
    configuration = dict(python=str(python), database=str(data / 'business.sqlite3'), port=port)
    path.write_text('''import os, socket
CONFIG = ''' + repr(configuration) + '''
with socket.socket() as probe:
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    probe.bind(('127.0.0.1', CONFIG['port']))
env = {k:v for k,v in os.environ.items() if not k.startswith('ESG_') and k not in
       ('DEEPSEEK_API_KEY','DSH_API_KEY','PYTHONPATH','PYTHONHOME')}
env.update(ESG_DATABASE_PATH=CONFIG['database'], ESG_PUBLIC_MODE='0',
           ESG_HARNESS_ENABLED='0', ESG_EXTRACTION_MODEL='',
           ESG_API_BASE_URL='http://127.0.0.1:' + str(CONFIG['port']))
os.execve(CONFIG['python'], [CONFIG['python'], '-I', '-m', 'uvicorn',
    'esg_app.main:create_app', '--factory', '--host', '127.0.0.1',
    '--port', str(CONFIG['port']), '--workers', '1', '--no-proxy-headers', '--no-access-log'], env)
''', encoding='utf-8')
    return path


def prepare(args):
    python, uv = args.python.absolute(), args.uv.absolute()
    if not python.is_file() or not uv.is_file():
        raise ValueError('User Python and uv must already be installed; pass --python and --uv if needed')
    run([python, '-I', '-c', 'import sys,ssl,sqlite3; assert sys.version_info >= (3,11)'])
    port = available_port(args.port, auto=getattr(args, 'auto_port', False))
    forwarding = forward_command(getattr(args, 'ssh_target', None), port)
    print(f'Selected loopback port: {port}', flush=True)
    root = private_directory(args.root)
    data = private_directory(root / 'data')
    releases = private_directory(root / 'releases')
    release = Path(tempfile.mkdtemp(prefix='release-', dir=releases))
    log = release / 'install.log'
    log.touch(mode=0o600)
    print(f'Preparing isolated release: {release}', flush=True)
    if args.source_dir:
        repository = args.source_dir.absolute()
    else:
        repository = release / 'checkout'
        run(['git', 'clone', '--branch', 'main', '--single-branch', REPOSITORY, repository], log=log)
    commit = run(['git', '-C', repository, 'rev-parse', SOURCE_COMMIT + '^{commit}'], log=log)
    source = release / 'source'
    source.mkdir(mode=0o700)
    archive = release / 'source.tar'
    run(['git', '-C', repository, 'archive', '--format=tar', '--output', archive, commit], log=log)
    # Archive comes only from the pinned project commit, without working-tree secrets.
    run(['tar', '-xf', archive, '-C', source], log=log)
    environment = release / 'venv'
    print('Creating a separate project environment...', flush=True)
    uv_args = [uv, '--no-config', '--cache-dir', root / 'cache']
    if args.offline:
        uv_args.append('--offline')
    venv_args = uv_args + ['venv', '--python', python, environment]
    run(venv_args, cwd=release, log=log)
    target_python = environment / 'bin/python'
    print(f'Installing dependencies; private log: {log}', flush=True)
    install = uv_args + ['pip', 'install', '--python', target_python, source]
    run(install, cwd=release, log=log)
    run([target_python, '-I', '-c', 'import esg_app.main,uvicorn,ssl,sqlite3'], cwd=release, log=log)
    launcher = write_launcher(release, target_python, data, port)
    manifest = dict(source_commit=commit, launcher=str(launcher), python=str(target_python),
                    database=str(data / 'business.sqlite3'), port=port, ssh_forward_command=forwarding,
                    exposure='loopback-only; SSH forwarding required', model_budget=0,
                    status='prepared_not_started')
    (release / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    print('Restart this release with: ' + shlex.join([str(target_python), str(launcher)]), flush=True)
    print('After application startup completes, run this in a separate local terminal:\n' + forwarding, flush=True)
    print('Browser: http://127.0.0.1:18001/ ; health: http://127.0.0.1:18001/health', flush=True)
    print('No public deployment or real model call has been enabled.', flush=True)
    if not args.prepare_only:
        os.chdir(release)
        os.execve(str(target_python), [str(target_python), str(launcher)], clean_environment())
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', type=Path, default=Path.home()/'.venvs/nk-esg-agent/bin/python')
    parser.add_argument('--uv', type=Path, default=Path.home()/'.local/bin/uv')
    parser.add_argument('--root', type=Path, default=Path.home()/'.local/share/nk-esg-agent/test-deploy')
    parser.add_argument('--port', type=int, default=18769)
    parser.add_argument('--auto-port', action='store_true', help='Select a free port if the requested port is occupied')
    parser.add_argument('--ssh-target', help='Print a ready-to-copy SSH forwarding command for user@host')
    parser.add_argument('--source-dir', type=Path, help='Use an existing checkout read-only; still archive the pinned commit')
    parser.add_argument('--offline', action='store_true', help='Use only cached dependencies')
    parser.add_argument('--prepare-only', action='store_true')
    options = parser.parse_args()
    previous_umask = os.umask(0o077)
    try:
        prepare(options)
    except KeyboardInterrupt:
        parser.exit(130, 'Preparation cancelled; partial release files retained. No service was started.\n')
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f'Preparation stopped: {error}\n')
    finally:
        os.umask(previous_umask)
