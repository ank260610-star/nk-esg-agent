"""Deployment safety checks; no network, services or model calls."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3

import pytest

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name,ROOT/'scripts'/f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


installer = script('prepare_model_backend')


def test_service_command_handles_spaces_specifiers_and_dollars_without_secrets(tmp_path):
    text = installer.service_text(['/path with space/python','-I','-m','esg_app.authenticated_runtime','--config','/private/10%/a$1.json'],tmp_path,tmp_path/'runtime.log','/bin:/tool chain/bin')
    assert '"/path with space/python"' in text
    assert '10%%/a$$1.json' in text
    assert 'Restart=on-failure' in text and 'UMask=0077' in text
    assert 'API_KEY' not in text and 'password' not in text
    with pytest.raises(ValueError):
        installer.systemd_quote('/path\nExecStart=evil')


def test_atomic_config_is_private_and_preserves_literal_secret(tmp_path):
    path = tmp_path/'config.json'
    installer.atomic_json(path,{'api_key':'synthetic$(never execute)`literal`','cap_micro':5_000_000})
    assert json.loads(path.read_text())['api_key'] == 'synthetic$(never execute)`literal`'
    assert path.stat().st_mode & 0o077 == 0


def test_database_owner_conflicts_and_active_claims_are_not_migrated(tmp_path):
    db = tmp_path/'business.sqlite3'
    with sqlite3.connect(db) as connection:
        connection.executescript('CREATE TABLE tasks(results TEXT); CREATE TABLE agent_run_claims(task_id TEXT,run_id TEXT);')
        connection.executemany('INSERT INTO tasks VALUES(?)',[(json.dumps(v),) for v in [
            {'task':{'user_id':'local_user'}}, {'owner':'alice','task':{'owner':'bob'}}, {}]])
    assert installer.task_owners(db) == {'local_user'}
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO agent_run_claims VALUES('t','r')")
    with pytest.raises(ValueError,match='claims'):
        installer.task_owners(db)


def test_cloudflared_checksum_failure_does_not_execute_binary(tmp_path,monkeypatch):
    def download(url,destination,*_):
        if 'api.github.com' in url:
            destination.write_text(json.dumps({'assets':[{'name':'cloudflared-linux-amd64',
                'digest':'sha256:'+'a'*64,'browser_download_url':'https://github.com/cloudflare/cloudflared/releases/download/v1/cloudflared-linux-amd64'}]}))
        else:
            destination.write_bytes(b'synthetic binary - never executed')
    monkeypatch.setattr(installer,'download',download)
    with pytest.raises(ValueError,match='checksum'):
        installer.install_cloudflared(tmp_path)


@pytest.mark.skipif(os.name != 'posix',reason='POSIX tunnel')
def test_tunnel_origin_registration_preserves_key_and_replaces_only_temporary_origin(tmp_path):
    from test_authenticated_runtime import configuration
    tunnel = script('run_private_tunnel')
    path = tmp_path/'runtime.json'
    config = configuration(tmp_path)
    config['origins'].append('https://stable.example.org')
    installer.atomic_json(path,config)
    tunnel.register_origin(path,'https://new-private.trycloudflare.com')
    updated = json.loads(path.read_text())
    assert updated['api_key'] == config['api_key'] and updated['password_hash'] == config['password_hash']
    assert updated['origins'] == ['http://127.0.0.1:18002','https://stable.example.org','https://new-private.trycloudflare.com']
    assert (tmp_path/'public-url.txt').read_text().strip() == 'https://new-private.trycloudflare.com'
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError,match='hostname'):
        tunnel.register_origin(path,'https://evil.test')
