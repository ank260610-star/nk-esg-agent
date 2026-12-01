"""Verify a transferred public deployment kit and run its interactive installer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys


def installer_command(directory, public=False):
    manifest = json.loads((directory/'manifest.json').read_text())
    if not re.fullmatch(r'[a-f0-9]{40}',manifest.get('source_ref','')):
        raise ValueError('Invalid pinned source revision')
    files = manifest['files']
    if set(files) != {'installer','bundle','node','cloudflared'}:
        raise ValueError('Unexpected deployment manifest')
    paths = {}
    for role,item in files.items():
        name,digest = item['name'],item['sha256']
        if Path(name).name != name or name in ('.','..') or not re.fullmatch(r'[a-f0-9]{64}',digest):
            raise ValueError('Invalid deployment artifact name or checksum')
        path = directory/name
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Deployment artifact verification failed: ' + role)
        paths[role] = str(path)
    command = [sys.executable,paths['installer'],'--source-ref',manifest['source_ref'],
        '--source-bundle',paths['bundle'],'--node-archive',paths['node'],'--node-sha256',files['node']['sha256'],
        '--cloudflared-binary',paths['cloudflared'],'--cloudflared-sha256',files['cloudflared']['sha256']]
    return command + (['--public'] if public else [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,default=Path(__file__).resolve().parent)
    parser.add_argument('--public',action='store_true')
    args = parser.parse_args()
    try:
        command = installer_command(args.directory.absolute(),args.public)
    except (OSError,ValueError,KeyError,TypeError) as error:
        parser.exit(2,'Transfer verification failed: ' + type(error).__name__ + '\n')
    print('Deployment kit checksums verified; continuing interactive setup.',flush=True)
    os.execv(sys.executable,command)


if __name__ == '__main__':
    main()
