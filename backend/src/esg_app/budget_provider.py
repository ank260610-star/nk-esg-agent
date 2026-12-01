"""Loopback-only SDK gateway and extractor admission share one conservative CNY ledger."""
import hmac
import json
import os
import secrets
import threading
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, build_opener, HTTPRedirectHandler
from .model_budget import ModelBudget, BudgetBlocked

# Official CNY peak/cache-miss rates, checked 2026-11-28. Never assume cache discounts.
FLASH_MODELS = {'deepseek-flash','deepseek-v4-flash','deepseek-v4-flash-vision-exp'}
MAX_REQUEST_BYTES = 2_000_000
INPUT_FRAMING_ALLOWANCE = 65_536
MAX_OUTPUT = 49_152
PRICE_EXPIRY = date(2026, 12, 5)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def upstream(payload, key, timeout):
    req=Request('https://api.deepseek.com/chat/completions',data=json.dumps(payload).encode(),
                headers={'Content-Type':'application/json','Authorization':'Bearer '+key},method='POST')
    with build_opener(NoRedirect()).open(req,timeout=timeout)as response:
        body=response.read(16*1024*1024+1)
        if len(body)>16*1024*1024:raise BudgetBlocked('Response too large; reservation retained')
        return body,response.headers.get('Content-Type','application/json')


def upstream_messages(payload, key, timeout):
    req=Request('https://api.deepseek.com/anthropic/v1/messages',data=json.dumps(payload).encode(),
                headers={'Content-Type':'application/json','x-api-key':key,'anthropic-version':'2023-06-01'},method='POST')
    with build_opener(NoRedirect()).open(req,timeout=timeout)as response:
        body=response.read(16*1024*1024+1)
        if len(body)>16*1024*1024:raise BudgetBlocked('Response too large; reservation retained')
        return body,response.headers.get('Content-Type','application/json')


def configured_budget():
    path=os.environ.get('ESG_BUDGET_PATH','')
    if not path:raise BudgetBlocked('Explicit shared budget database required; no model request sent')
    return ModelBudget(path,cap_micro=int(os.environ.get('ESG_BUDGET_CAP_MICRO','0')),
                       checkpoint_micro=int(os.environ.get('ESG_BUDGET_CHECKPOINT_MICRO','5000000')))


def stream_usage(body, protocol):
    """Only a normally terminated stream can supply final billable usage."""
    usage = None
    started = final_usage = ended = False
    for line in body.splitlines():
        if line.startswith(b'event:') and line[6:].strip() == b'error':
            raise ValueError('Provider stream error')
        if not line.startswith(b'data:'):
            continue
        data = line[5:].strip()
        if ended:
            raise ValueError('Data after stream termination')
        if protocol == 'openai' and data == b'[DONE]':
            ended = True
            continue
        event = json.loads(data)
        if not isinstance(event, dict) or event.get('type') == 'error' or 'error' in event:
            raise ValueError('Invalid provider stream event')
        if protocol == 'anthropic':
            kind = event.get('type')
            if kind == 'message_start':
                if started:
                    raise ValueError('Repeated message start')
                started = True
                initial = event['message']['usage']
                # Initial output_tokens is provisional, never a final output count.
                usage = {k: v for k, v in initial.items() if k != 'output_tokens'}
            elif kind == 'message_delta':
                if not started:
                    raise ValueError('Usage before message start')
                delta = event.get('usage')
                if delta is not None:
                    usage['output_tokens'] = delta['output_tokens']
                    final_usage = True
            elif kind == 'message_stop':
                if not started or not final_usage:
                    raise ValueError('Missing final message usage')
                ended = True
        elif event.get('usage') is not None:
            # Do not replace an invalid final usage object with earlier valid usage.
            usage = event['usage']
    if not ended:
        raise ValueError('Provider stream did not terminate normally')
    return usage


def completion(payload,key,timeout,role, *, budget=None, transport=upstream, protocol="openai"):
    if protocol not in ('openai', 'anthropic'):raise BudgetBlocked('Unsupported provider protocol')
    if date.today()>PRICE_EXPIRY:raise BudgetBlocked('Price policy expired; recheck official pricing')
    if payload.get('model')not in FLASH_MODELS:raise BudgetBlocked('Model has no verified CNY policy')
    output=payload.get('max_tokens')
    if type(output)is not int or not 0<output<=MAX_OUTPUT:raise BudgetBlocked('Explicit bounded max_tokens required')
    # Refuse multimodal, non-function hosted tools and alternate API formats in this policy.
    allowed_tool_types = (None, 'custom') if protocol == 'anthropic' else ('function',)
    if any(t.get('type') not in allowed_tool_types for t in payload.get('tools',[])):raise BudgetBlocked('Unpriced hosted tool')
    for message in payload.get('messages',[]):
        content = message.get('content')
        if content is not None and not isinstance(content,str):
            if protocol != 'anthropic' or not isinstance(content,list) or any(b.get('type') not in ('text','tool_use','tool_result','thinking','redacted_thinking') for b in content):
                raise BudgetBlocked('Multimodal pricing unsupported')
            if any(isinstance(b.get('content'),list) and any(x.get('type') != 'text' for x in b['content']) for b in content):
                raise BudgetBlocked('Multimodal tool result unsupported')
    payload_bytes = len(json.dumps(payload,ensure_ascii=False).encode())
    if payload_bytes>MAX_REQUEST_BYTES:raise BudgetBlocked('Payload exceeds audited prompt limit')
    # Text-only UTF-8 bytes conservatively bound tokens, including tools/system text.
    # Retain protocol framing headroom; model context capacity is not actual input.
    input_bound = payload_bytes + INPUT_FRAMING_ALLOWANCE
    budget=budget or configured_budget()
    rid=budget.reserve(role,input_bound*2+output*8)
    # Unknown billing retains the reservation and blocks both roles until reconciliation.
    try:
        body,ctype=transport(payload,key,timeout)
        usage=None
        if 'event-stream'in ctype:
            usage = stream_usage(body, protocol)
        else:usage=json.loads(body).get('usage')
    except Exception:
        budget.pause()
        # The host must preserve the session even when the SDK stops without retrying.
        raise BudgetBlocked('Provider response unverified; budget paused for reconciliation') from None
    if isinstance(usage,dict):
        if protocol == 'anthropic':
            values=[usage.get('input_tokens'), usage.get('cache_creation_input_tokens',0), usage.get('cache_read_input_tokens',0)]
            inp=sum(values) if all(type(v)is int and v>=0 for v in values) else None
            out=usage.get('output_tokens')
        else:inp,out=usage.get('prompt_tokens'),usage.get('completion_tokens')
        if type(inp)is int and type(out)is int and 0<=inp<=input_bound and 0<=out<=output:
            budget.settle(rid,inp*2+out*8)
        else:
            budget.pause()
            raise BudgetBlocked('Usage outside reserved bounds; request held for reconciliation')
    else:
        budget.pause()
        raise BudgetBlocked('Usage unavailable; request held for reconciliation')
    return body,ctype


@contextmanager
def sdk_gateway(key, *, transport=upstream, cancel_check=None):
    budget=configured_budget();token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            messages = self.path in ('/messages','/v1/messages','/anthropic/v1/messages')
            authenticated = hmac.compare_digest(self.headers.get('Authorization',''), 'Bearer '+token) or hmac.compare_digest(self.headers.get('x-api-key',''),token)
            if not (messages or self.path in ('/chat/completions','/v1/chat/completions')) or not authenticated:
                self.send_error(403);return
            try:
                if cancel_check and cancel_check():
                    self.send_error(409, 'Run cancellation requested');return
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=MAX_REQUEST_BYTES:raise BudgetBlocked('Invalid request size')
                payload=json.loads(self.rfile.read(length))
                if payload.get('stream') and not messages:
                    payload['stream_options']={'include_usage':True}
                forward = upstream_messages if messages and transport is upstream else transport
                body,ctype=completion(payload,key,600,'sdk',budget=budget,transport=forward,protocol='anthropic' if messages else 'openai')
                self.send_response(200);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            except Exception as exc:
                if isinstance(exc,BudgetBlocked):
                    if self.server.budget_blocked is None:
                        self.server.budget_blocked = exc
                body=json.dumps({'error':{'message':'Budget/provider request rejected; inspect shared ledger before retry','type':'budget_guard'}}).encode()
                self.send_response(429);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    server.budget_blocked=None
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}',token
    finally:
        server.shutdown();server.server_close();thread.join(2)
        if server.budget_blocked is not None:
            raise server.budget_blocked
