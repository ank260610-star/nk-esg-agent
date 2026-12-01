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


def test_bundle_checkout_uses_only_local_objects_and_exact_commit(tmp_path):
    import subprocess
    repository = tmp_path/'original'; repository.mkdir()
    def git(*args):
        return subprocess.check_output(['git','-C',str(repository),*map(str,args)],stderr=subprocess.DEVNULL,text=True).strip()
    git('init','--initial-branch=codex')
    (repository/'tracked.txt').write_text('reviewed source')
    git('add','tracked.txt')
    git('-c','user.name=Offline Test','-c','user.email=test@example.invalid','commit','-m','synthetic')
    reference = git('rev-parse','HEAD')
    (repository/'local.env').write_text('SYNTHETIC_UNTRACKED=not bundled')
    bundle = tmp_path/'source.bundle'; git('bundle','create',bundle,'codex')
    commands = []
    def run(command):
        commands.append(command)
        subprocess.run(list(map(str,command)),check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    source = tmp_path/'checkout'
    assert installer.checkout_source(source,reference,bundle,run) == reference
    assert (source/'tracked.txt').read_text() == 'reviewed source'
    assert not (source/'local.env').exists()
    assert all('https://' not in str(arg) for cmd in commands for arg in cmd)
    with pytest.raises(ValueError,match='revision'):
        installer.checkout_source(tmp_path/'bad-checkout',reference[:8],bundle,run)


def test_transferred_cloudflared_is_checked_without_network(tmp_path,monkeypatch):
    source = tmp_path/'transferred-binary'; source.write_bytes(b'synthetic-not-executed')
    release = tmp_path/'release'; release.mkdir()
    monkeypatch.setattr(installer,'download',lambda *_: pytest.fail('unexpected network'))
    binary = installer.install_cloudflared(release,source,hashlib.sha256(source.read_bytes()).hexdigest())
    assert binary.read_bytes() == source.read_bytes()
    assert binary.stat().st_mode & 0o777 == 0o700


def test_transferred_artifact_mismatch_retains_source_and_removes_partial_copy(tmp_path):
    source = tmp_path/'original';source.write_bytes(b'corrupted transport')
    destination = tmp_path/'copy'
    with pytest.raises(ValueError,match='checksum'):
        installer.checked_copy(source,destination,'0'*64)
    assert source.exists() and not destination.exists()
    with pytest.raises(ValueError,match='SHA256'):
        installer.checked_copy(source,destination,None)


def test_transferred_node_extracts_without_network_or_system_mutation(tmp_path,monkeypatch):
    import io,tarfile
    source = tmp_path/'node-v22.0.0-linux-x64.tar.xz'
    with tarfile.open(source,'w:xz') as archive:
        content = b'synthetic node binary, never executed'
        member = tarfile.TarInfo('node-v22.0.0-linux-x64/bin/node');member.size=len(content)
        archive.addfile(member,io.BytesIO(content))
    release = tmp_path/'release';release.mkdir()
    monkeypatch.setattr(installer,'download',lambda *_: pytest.fail('unexpected network'))
    path = installer.install_node(release,lambda *_: pytest.fail('unexpected system probe'),source,hashlib.sha256(source.read_bytes()).hexdigest())
    assert (Path(path)/'node').read_bytes() == content


def test_transfer_launcher_verifies_all_files_and_keeps_arguments_literal(tmp_path):
    launcher = script('run_model_transfer')
    files = {}
    for role in ('installer','bundle','node','cloudflared'):
        path = tmp_path/(role+'.data');path.write_bytes(role.encode())
        files[role] = {'name':path.name,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    manifest = {'source_ref':'a'*40,'files':files}
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    command = launcher.installer_command(tmp_path,public=True)
    assert command[-1] == '--public' and '--source-bundle' in command
    assert command[command.index('--source-ref')+1] == 'a'*40
    (tmp_path/'node.data').write_bytes(b'corrupted during transfer')
    with pytest.raises(ValueError,match='verification'):
        launcher.installer_command(tmp_path)
    files['node']['name'] = '../outside'
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError,match='name'):
        launcher.installer_command(tmp_path)


def test_path_directives_are_unquoted_absolute_paths():
    text = installer.service_text(['/bin/python','-I'], '/home/user/release', '/home/user/10%/runtime.log', '/bin')
    assert '\nWorkingDirectory=/home/user/release\n' in text
    assert 'WorkingDirectory="' not in text
    assert 'StandardOutput=append:/home/user/10%%/runtime.log' in text
    assert 'StandardError=append:/home/user/10%%/runtime.log' in text
    assert installer.systemd_path('/home/user/a$b') == '/home/user/a$b'
    for invalid in ('relative','"/home/user/release"','/home/user/line\nExecStart=bad','/home/user/path\\unsafe'):
        with pytest.raises(ValueError):
            installer.systemd_path(invalid)
