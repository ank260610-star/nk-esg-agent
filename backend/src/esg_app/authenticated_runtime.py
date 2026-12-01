"""Explicit single-account model runtime, protected even on shared loopback hosts.

The existing zero-model public beta remains unchanged. This entry point requires
a private operator configuration, an explicit budget, and a separate SDK profile.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from urllib.parse import urlencode, urlsplit

from fastapi.responses import JSONResponse
from .config import Settings
from .main import create_app
from .model_budget import ModelBudget
from .parse_repository import bound_reports
from .public_gate import owned
from .run_jobs import RunStatus

CAP_MICRO = 5_000_000


def read_private_config(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('Runtime config must be an owned regular file with mode 600')
    config = json.loads(path.read_text())
    if config.get('cap_micro') != CAP_MICRO:
        raise ValueError('This runtime is authorized for a total cap of 5 CNY')
    if not re.fullmatch(r'[A-Za-z0-9@_.+-]{1,128}', config.get('actor', '')):
        raise ValueError('Invalid actor')
    if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', config.get('username', '')):
        raise ValueError('Invalid login username')
    if not re.fullmatch(r'[0-9a-f]{32}', config.get('password_salt', '')) or not re.fullmatch(r'[0-9a-f]{64}', config.get('password_hash', '')):
        raise ValueError('Password verifier is missing')
    if not config.get('api_key', '').strip():
        raise ValueError('Model key is missing')
    for name in ('database', 'budget', 'sdk_home', 'workspace', 'patch'):
        if not Path(config.get(name, '')).is_absolute():
            raise ValueError('Runtime paths must be explicit and absolute')
    if Path(config['database']).resolve() == Path(config['budget']).resolve():
        raise ValueError('Business data and budget ledger must be separate')
    for origin in config.get('origins', []):
        u = urlsplit(origin)
        if (u.path or u.query or u.fragment or u.username or u.password or not u.netloc
                or (u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('127.0.0.1', 'localhost')))):
            raise ValueError('Only HTTPS or loopback HTTP origins are accepted')
    if not config.get('origins'):
        raise ValueError('At least one browser origin is required')
    if type(config.get('port')) is not int or not 1024 <= config['port'] <= 65535:
        raise ValueError('Invalid runtime port')
    return config


def password_matches(header, config):
    try:
        scheme, encoded = header.split(' ', 1)
        if scheme.lower() != 'basic':
            return False
        username, password = base64.b64decode(encoded, validate=True).decode('utf-8').split(':', 1)
        digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(config['password_salt']), 600_000).hex()
        return hmac.compare_digest(username, config['username']) and hmac.compare_digest(digest, config['password_hash'])
    except (ValueError, UnicodeError, TypeError):
        return False


def install_auth(app, config):
    upload_slot = threading.BoundedSemaphore(1)
    actor = config['actor']
    direct_host = f"127.0.0.1:{config['port']}"
    with app.state.tasks.transaction() as db:
        db.execute('CREATE TABLE IF NOT EXISTS runtime_web_requests (at REAL)')

    def failure(status, code):
        response = JSONResponse(status_code=status, content={'ok':False, 'error':{'code':code}, 'data':None})
        if status == 401:
            response.headers['WWW-Authenticate'] = 'Basic realm="ESG private runtime", charset="UTF-8"'
        return response

    def own_task(tid):
        task = app.state.tasks.get(tid)
        return task is not None and owned(task.results, actor)

    @app.middleware('http')
    async def authenticate(request, call_next):
        async def respond():
            path = request.url.path
            if path == '/health':
                return JSONResponse({'status':'ok', 'authenticated_runtime':True, 'model_cap_cny':5})
            if path == '/agent/tool':
                # Internal SDK is confined to a direct loopback origin + task token.
                # Tunnel/proxy requests never gain this exception, even with a token.
                if (request.client is None or request.client.host not in ('127.0.0.1', '::1')
                        or request.headers.get('host') != direct_host
                        or any(h in request.headers for h in ('cf-ray','cf-connecting-ip','forwarded','x-forwarded-for','x-forwarded-host'))):
                    return failure(403, 'INTERNAL_TOOL_ONLY')
                tid = app.state.tasks.task_for_agent_token(request.headers.get('x-agent-token'))
                if not tid or not own_task(tid):
                    return failure(401, 'INVALID_TASK_TOKEN')
                return await call_next(request)
            if path.startswith('/agent') or path.startswith('/api/tasks/'):
                return failure(403, 'INTERNAL_TOOL_ONLY')
            try:
                registered = read_private_config(config['_config_path']) if '_config_path' in config else config
                origins = frozenset(registered['origins'])
                hosts = {urlsplit(origin).netloc for origin in origins}
            except (OSError, ValueError, TypeError):
                return failure(503, 'PRIVATE_CONFIG_UNAVAILABLE')
            if request.headers.get('host') not in hosts:
                return failure(400, 'UNREGISTERED_HOST')
            now = time.time()
            with app.state.tasks.transaction() as db:
                db.execute('DELETE FROM runtime_web_requests WHERE at < ?', (now - 60,))
                if db.execute('SELECT COUNT(*) FROM runtime_web_requests').fetchone()[0] >= 120:
                    return failure(429, 'RATE_LIMITED')
                db.execute('INSERT INTO runtime_web_requests VALUES (?)', (now,))
            if not password_matches(request.headers.get('authorization', ''), config):
                return failure(401, 'LOGIN_REQUIRED')
            if request.method not in ('GET','HEAD','OPTIONS'):
                origin = request.headers.get('origin')
                if origin not in origins or urlsplit(origin).netloc != request.headers.get('host'):
                    return failure(403, 'ORIGIN_REQUIRED')
            # Derive scheme only from the operator's validated origin registry,
            # never from client proxy headers. The core upload check then sees
            # the browser's HTTPS origin rather than the tunnel's HTTP hop.
            request.scope['scheme'] = urlsplit(next(o for o in origins if urlsplit(o).netloc == request.headers['host'])).scheme
            from .report_upload import MAX_UPLOAD_BODY
            limit = MAX_UPLOAD_BODY if path == '/reports/upload' else 1_048_576
            try:
                length = int(request.headers.get('content-length', '0'))
            except ValueError:
                return failure(400, 'INVALID_LENGTH')
            if not 0 <= length <= limit:
                return failure(413, 'REQUEST_TOO_LARGE')
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    return failure(413, 'REQUEST_TOO_LARGE')
                body.extend(chunk)
            request._body = bytes(body)
            # Existing handlers receive only the gateway's fixed, authenticated actor.
            request.scope['headers'] = [(k,v) for k,v in request.scope['headers'] if k not in
                (b'x-user',b'cookie',b'authorization',b'x-agent-token',b'x-esg-user',b'x-esg-proxy-secret')]
            request.scope['headers'].append((b'x-user', actor.encode()))
            request.state.authenticated_user = actor
            if path == '/':
                ids = request.query_params.getlist('task_id')
                if len(ids) > 1:
                    return failure(400, 'DUPLICATE_TASK')
                if ids and not own_task(ids[0]):
                    return failure(404, 'NOT_FOUND')
                if not ids:
                    with app.state.tasks.transaction() as db:
                        tid = next((tid for tid, raw in db.execute('SELECT task_id,results FROM tasks') if owned(json.loads(raw), actor)), None)
                    if tid:
                        request.scope['query_string'] = urlencode({'task_id':tid}).encode()
            match = re.match(r'^/tasks/([^/]+)', path)
            if match and not own_task(match[1]):
                return failure(404, 'NOT_FOUND')
            match = re.fullmatch(r'/api/reports/([^/]+)/pdf', path)
            if match:
                with app.state.tasks.transaction() as db:
                    visible = any(owned(json.loads(raw), actor) and match[1] in bound_reports(json.loads(raw))
                                  for (raw,) in db.execute('SELECT results FROM tasks'))
                if not visible:
                    return failure(404, 'NOT_FOUND')
            match = re.fullmatch(r'/api/artifacts/([^/]+)', path)
            if match:
                artifact = app.state.artifacts.get_meta(match[1])
                if not artifact or not own_task(artifact['task_id']):
                    return failure(404, 'NOT_FOUND')
            return await call_next(request)
        upload = request.url.path == '/reports/upload' and request.method == 'POST'
        acquired = not upload or upload_slot.acquire(blocking=False)
        try:
            response = await respond() if acquired else failure(429, 'UPLOAD_BUSY')
        finally:
            if upload and acquired:
                upload_slot.release()
        if 'set-cookie' in response.headers:
            del response.headers['set-cookie']
        response.headers.update({'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff',
            'Referrer-Policy':'same-origin', 'X-Frame-Options':'SAMEORIGIN',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'"})
        return response


def create_runtime(config):
    # API key remains in this host process; the existing budget gateway gives the
    # SDK a separate temporary credential. Never include config in page context.
    os.environ.update(DEEPSEEK_API_KEY=config['api_key'], ESG_BUDGET_PATH=config['budget'],
                      ESG_BUDGET_CAP_MICRO=str(CAP_MICRO), ESG_BUDGET_CHECKPOINT_MICRO=str(CAP_MICRO))
    settings = Settings(database_path=config['database'], harness_enabled=True,
        dsh_home=config['sdk_home'], workspace=config['workspace'], harness_patch=config['patch'],
        model='deepseek-flash', extraction_model='deepseek-flash',
        agent_api_base_url=f"http://127.0.0.1:{config['port']}")
    from .harness_runner import build_sdk_kwargs
    build_sdk_kwargs(settings)
    app = create_app(settings)
    budget = ModelBudget(config['budget'], cap_micro=CAP_MICRO, checkpoint_micro=CAP_MICRO)
    # Caller holds the exclusive process lock. Lost workers cannot be resumed or
    # charged again automatically; retain reservations and require reconciliation.
    with app.state.tasks.transaction() as db:
        old = [tid for (tid,) in db.execute('SELECT task_id FROM agent_run_claims')]
    for tid in old:
        for run in app.state.runs.list_for_task(tid):
            if run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
                budget.pause()
                run.status = RunStatus.WAITING_BUDGET
                run.error = 'Runtime interrupted; reconcile usage, reservations and the original session before resuming.'
                app.state.runs.save(run)
    app.state.authenticated_runtime = True
    install_auth(app, config)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = read_private_config(args.config)
    config['_config_path'] = str(args.config.resolve())
    lock = Path(config['budget']).parent / 'model-runtime.lock'
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        import uvicorn
        uvicorn.run(create_runtime(config), host='127.0.0.1', port=config['port'],
                    proxy_headers=False, access_log=False)
    finally:
        os.close(descriptor)


if __name__ == '__main__':
    main()
