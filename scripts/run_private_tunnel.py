"""Expose only the authenticated runtime; register each ephemeral HTTPS origin.

No credentials are put in arguments, logs, or the public URL. This is a temporary
inner-test tunnel, not a stable production hostname.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import tempfile
import time
import urllib.request

from esg_app.authenticated_runtime import read_private_config

PUBLIC_ORIGIN = re.compile(r'https://[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com')


def register_origin(path, origin):
    if not PUBLIC_ORIGIN.fullmatch(origin):
        raise ValueError('Unexpected tunnel hostname')
    config = read_private_config(path)
    config['origins'] = [o for o in config['origins'] if not PUBLIC_ORIGIN.fullmatch(o)] + [origin]
    descriptor, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor,'w') as output:
            json.dump(config,output,indent=2)
        os.chmod(temp,0o600)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    url_path = path.parent/'public-url.txt'
    if url_path.is_symlink():
        raise ValueError('Unexpected public URL symlink')
    url_path.write_text(origin + '\n')
    url_path.chmod(0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--binary',required=True,type=Path)
    args = parser.parse_args()
    config = read_private_config(args.config)
    lock = os.open(args.config.parent/'tunnel.lock',os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,0o600)
    process = None
    tunnel_config = None
    try:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        url_path = args.config.parent/'public-url.txt'
        if url_path.is_symlink():
            raise ValueError('Unexpected public URL symlink')
        url_path.unlink(missing_ok=True)
        with urllib.request.urlopen(f"http://127.0.0.1:{config['port']}/health",timeout=5) as response:
            if json.load(response).get('authenticated_runtime') is not True:
                raise ValueError('Authenticated runtime is not healthy')
        # Disable metrics listening on the shared server; no request/credential logs.
        descriptor,tunnel_config = tempfile.mkstemp(suffix='.yml',dir=args.config.parent)
        with os.fdopen(descriptor,'w') as output:
            output.write('{}\n')
        child_env = {k:v for k,v in os.environ.items() if not k.startswith(('TUNNEL_','CLOUDFLARED_','CF_','ESG_','DSH_'))
                     and k != 'DEEPSEEK_API_KEY'}
        process = subprocess.Popen([str(args.binary),'tunnel','--config',tunnel_config,'--no-autoupdate','--metrics','127.0.0.1:0',
            '--url',f"http://127.0.0.1:{config['port']}"],env=child_env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        def stop(*_):
            raise SystemExit(0)
        signal.signal(signal.SIGTERM,stop)
        signal.signal(signal.SIGINT,stop)
        selector = selectors.DefaultSelector()
        selector.register(process.stdout,selectors.EVENT_READ)
        pending = b''
        deadline = time.monotonic() + 90
        announced = False
        while process.poll() is None:
            if not announced and time.monotonic() > deadline:
                raise ValueError('Tunnel did not provide an HTTPS URL within 90 seconds')
            for key,_ in selector.select(timeout=1):
                data = os.read(key.fileobj.fileno(),8192)
                if not data:
                    continue
                pending = (pending + data)[-32768:]
                match = PUBLIC_ORIGIN.search(pending.decode(errors='replace'))
                if match and not announced:
                    origin = match.group()
                    register_origin(args.config,origin)
                    print('Protected temporary URL: ' + origin,flush=True)
                    announced = True
        if process.returncode:
            raise ValueError('Tunnel exited; public access unavailable')
    finally:
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        url_path = args.config.parent/'public-url.txt'
        if process and not url_path.is_symlink():
            url_path.unlink(missing_ok=True)
        if tunnel_config:
            Path(tunnel_config).unlink(missing_ok=True)
        os.close(lock)


if __name__ == '__main__':
    main()
