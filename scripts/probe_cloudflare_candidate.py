"""Offline compatibility probe; only disposable synthetic data, never cloud deployment.

Requires the project's dev dependencies. Successful assertions mean the probe ran,
not that Cloudflare deployment is ready; assessment remains blocked by known gaps.
"""
from __future__ import annotations

import argparse
import io
import json
import platform
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))

from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas
from esg_app.config import Settings
from esg_app.main import create_app


# Terminate a disposable process while a real application background thread waits.
# No SDK is configured or imported by the injected worker.
INTERRUPTED_WORKER = '''
import json, os, sys, threading
from fastapi.testclient import TestClient
from esg_app.config import Settings
from esg_app.main import create_app
app = create_app(Settings(database_path=sys.argv[1]))
entered = threading.Event()
def synthetic_worker(*args):
    entered.set()
    threading.Event().wait(30)
app.state.agent_starter = synthetic_worker
r = TestClient(app).post('/tasks/' + sys.argv[2] + '/agent-runs',
    headers={'X-User':'alice'}, json={'mode':'question','expected_revision':0})
assert r.status_code == 200, r.text
assert entered.wait(5), 'Background worker did not start'
print(json.dumps({'run_id':r.json()['data']['run_id']}), flush=True)
os._exit(0)
'''


def probe(directory: Path) -> dict:
    # Never accept an existing data directory or inspect a user's database.
    directory.mkdir(parents=True, exist_ok=False)
    retained = directory / 'retained'
    retained.mkdir()
    database = retained / 'business.sqlite3'
    app = create_app(Settings(database_path=str(database)))
    client = TestClient(app)
    raw = io.BytesIO()
    pdf = canvas.Canvas(raw)
    pdf.drawString(40, 700, 'SYNTHETIC CLOUDFLARE PROBE: 2024 emissions 100 tCO2e')
    pdf.save()
    response = client.post('/reports/upload',
        headers={'X-User':'alice', 'Idempotency-Key':str(uuid4())},
        data={'company_name':'Synthetic probe only', 'report_year':'2024', 'years':'2024'},
        files={'file':('probe.pdf', raw.getvalue(), 'application/pdf')})
    assert response.status_code == 200, 'Synthetic upload failed'
    item = response.json()['data']
    tid, rid = item['task_id'], item['report_id']
    response = client.post(f'/tasks/{tid}/exports',
        headers={'X-User':'alice', 'Idempotency-Key':str(uuid4())},
        json={'expected_revision':0})
    assert response.status_code == 200, 'Synthetic export failed'
    urls = [item['task_url'], f'/api/reports/{rid}/pdf'] + [
        a['download_url'] for a in response.json()['data']['artifacts']]
    assert len(urls) == 5
    app.state.tasks.close()

    worker = subprocess.run([sys.executable, '-c', INTERRUPTED_WORKER, str(database), tid],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
    assert worker.returncode == 0, 'Disposable worker interruption probe failed'
    run_id = json.loads(worker.stdout)['run_id']
    restored = create_app(Settings(database_path=str(database)))
    client = TestClient(restored)
    kept = [client.get(url, headers={'X-User':'alice'}).status_code for url in urls]
    assert kept == [200] * 5, 'Same-directory restart did not retain resources'
    status = restored.state.runs.get(run_id).status.value
    blocked = client.post(f'/tasks/{tid}/agent-runs', headers={'X-User':'alice'},
        json={'mode':'question', 'expected_revision':0})
    assert status == 'running' and blocked.status_code == 409
    assert blocked.json()['error']['code'] == 'RUN_BUSY'
    restored.state.tasks.close()

    # New, empty filesystem models replacement; it does not delete the retained case.
    replacement = directory / 'replacement'
    replacement.mkdir()
    empty = create_app(Settings(database_path=str(replacement / 'business.sqlite3')))
    lost = [TestClient(empty).get(url, headers={'X-User':'alice'}).status_code for url in urls]
    assert lost == [404] * 5, 'Empty-directory control did not expose persistence gap'
    empty.state.tasks.close()

    origin = 'https://cf-probe.example.invalid'
    secret = uuid4().hex + uuid4().hex
    public = create_app(Settings(database_path=str(database), public_mode=True,
        public_origin=origin, proxy_secret=secret))
    client = TestClient(public, base_url=origin)
    trusted = {'X-ESG-Proxy-Secret':secret, 'X-ESG-User':'alice'}
    anonymous = client.get(item['task_url'], headers={'X-User':'alice'}).status_code
    authorized = client.get(item['task_url'], headers=trusted).status_code
    foreign = client.get(item['task_url'], headers=dict(trusted, **{'X-ESG-User':'bob'})).status_code
    model = client.post(f'/tasks/{tid}/agent-runs', headers=dict(trusted, Origin=origin),
        json={'mode':'question', 'expected_revision':0}).status_code
    assert (anonymous, authorized, foreign, model) == (401, 200, 404, 403)
    public.state.tasks.close()
    return {
        'assessment_status':'blocked', 'probe_assertions_passed':True,
        'runtime':{'python':platform.python_version(), 'system':platform.system(), 'machine':platform.machine()},
        'retained_directory_http':kept, 'replacement_directory_http':lost,
        'interrupted_background_thread':{'persisted_status':status, 'new_run_http':409, 'error':'RUN_BUSY'},
        'public_gate':{'forged_identity':anonymous, 'trusted_identity':authorized,
                       'other_owner':foreign, 'model_disabled':model},
        'remaining':['Durable database and file storage', 'Interrupted-run reconciliation and SDK recovery',
                     'Worker/DO authenticated routing', 'Cloudflare deployment and lifecycle smoke test'],
        'real_model_calls':0, 'cloud_resources_created':False,
        'scope':'Local isolated application probe; no container or Cloudflare lifecycle claim',
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix='esg-cf-probe-') as temporary:
        result = probe(Path(temporary) / 'case')
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        # Avoid silently overwriting an earlier evidence record.
        with args.output.open('x', encoding='utf-8') as target:
            target.write(encoded)
    print(encoded, end='')
