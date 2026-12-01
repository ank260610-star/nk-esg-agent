"""User deployment lifecycle: real loopback HTTP, no sudo, SDK or external service."""
import importlib.util
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from test_report_upload import pdf_bytes

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='User deployment requires POSIX permissions and bin/python')

spec = importlib.util.spec_from_file_location('user_backend', 'scripts/prepare_user_backend.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_private_root_rejects_shared_permissions_and_symlinks(tmp_path):
    shared = tmp_path / 'shared'
    shared.mkdir(mode=0o755)
    marker = shared / 'existing.txt'
    marker.write_text('preserve')
    with pytest.raises(ValueError, match='mode 700'):
        module.private_directory(shared)
    link = tmp_path / 'link'
    link.symlink_to(shared, target_is_directory=True)
    with pytest.raises(ValueError, match='symbolic'):
        module.private_directory(link)
    assert marker.read_text() == 'preserve'
    assert shared.stat().st_mode & 0o777 == 0o755


def test_occupied_port_stops_before_creating_release(tmp_path):
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        args = SimpleNamespace(python=Path(sys.executable), uv=Path(sys.executable),
                               root=tmp_path/'unused', port=occupied.getsockname()[1])
        with pytest.raises(ValueError, match='occupied'):
            module.prepare(args)
    assert not args.root.exists()


def test_auto_port_avoids_an_existing_listener_without_stopping_it():
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        original = occupied.getsockname()[1]
        selected = module.available_port(original, auto=True)
        assert selected >= 1024 and selected != original
        with socket.create_connection(('127.0.0.1', original), timeout=1):
            connection, _ = occupied.accept()
            connection.close()
        assert module.available_port(0) >= 1024


def test_auto_port_does_not_hide_permission_errors(monkeypatch):
    calls = []
    class DeniedSocket:
        def __enter__(self):
            calls.append(1)
            return self
        def __exit__(self, *_): pass
        def setsockopt(self, *_): pass
        def bind(self, *_): raise OSError(errno.EACCES, 'synthetic denial')
    monkeypatch.setattr(module.socket, 'socket', lambda: DeniedSocket())
    with pytest.raises(ValueError, match='EACCES'):
        module.available_port(18769, auto=True)
    assert len(calls) == 1


def test_forward_command_uses_the_selected_port_and_rejects_embedded_credentials():
    command = module.forward_command('alice@server.example', 54321)
    assert '127.0.0.1:18001:127.0.0.1:54321' in command
    assert 'ExitOnForwardFailure=yes' in command
    with pytest.raises(ValueError):
        module.forward_command('alice:password@server.example', 54321)


def test_launcher_strips_model_configuration_and_persists_upload_across_restart(tmp_path, monkeypatch):
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    data = tmp_path / 'data'
    data.mkdir()
    launcher = module.write_launcher(tmp_path, Path(sys.executable), data, port)
    monkeypatch.setenv('ESG_PUBLIC_MODE', '1')
    monkeypatch.setenv('ESG_HARNESS_ENABLED', '1')
    monkeypatch.setenv('ESG_EXTRACTION_MODEL', 'must-not-be-used')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'synthetic-never-sent')
    monkeypatch.setenv('DSH_API_KEY', 'synthetic-never-sent')
    env = module.clean_environment()
    assert not any(k.startswith('ESG_') or k in ('DEEPSEEK_API_KEY', 'DSH_API_KEY') for k in env)
    origin = f'http://127.0.0.1:{port}'

    def start():
        proc = subprocess.Popen([sys.executable, str(launcher)], cwd=tmp_path,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail('Backend failed to start: ' + proc.stderr.read().decode())
            try:
                with urlopen(origin + '/health', timeout=.5) as response:
                    assert json.load(response)['status'] == 'ok'
                return proc
            except OSError:
                time.sleep(.05)
        proc.terminate()
        proc.wait(timeout=5)
        pytest.fail('Backend health timed out')

    def stop(proc):
        proc.terminate()
        proc.wait(timeout=5)
        proc.stderr.close()

    proc = start()
    try:
        with urlopen(origin + '/') as response:
            assert 'upload-dialog' in response.read().decode()
        boundary = 'esg-' + uuid4().hex
        body = bytearray()
        for key, value in [('company_name','Synthetic user deployment'), ('report_year','2024'), ('years','2024')]:
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="probe.pdf"\r\nContent-Type: application/pdf\r\n\r\n'.encode())
        body.extend(pdf_bytes())
        body.extend(f'\r\n--{boundary}--\r\n'.encode())
        request = Request(origin + '/reports/upload', data=bytes(body), method='POST',
            headers={'X-User':'alice', 'Idempotency-Key':str(uuid4()),
                     'Content-Type':f'multipart/form-data; boundary={boundary}'})
        with urlopen(request) as response:
            item = json.load(response)['data']
        request = Request(origin + item['task_url'], headers={'X-User':'alice'})
        with urlopen(request) as response:
            html = response.read().decode()
        assert '运行宿主未配置' in html
        assert 'synthetic-never-sent' not in html
    finally:
        stop(proc)
    proc = start()
    try:
        with urlopen(Request(origin + item['task_url'], headers={'X-User':'alice'})) as response:
            assert 'Synthetic user deployment' in response.read().decode()
        with urlopen(Request(origin + '/api/reports/' + item['report_id'] + '/pdf', headers={'X-User':'alice'})) as response:
            assert response.read().startswith(b'%PDF')
    finally:
        stop(proc)
