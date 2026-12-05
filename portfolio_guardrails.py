"""Server-controlled portfolio answers, bounded audit logs and request controls."""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import math
from pathlib import Path
import re
import secrets
import sqlite3
import time
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from starlette.responses import JSONResponse, Response
from twilio.request_validator import RequestValidator

REFUSAL = "I can't help with that. I can only answer questions about Andrew and his portfolio."
UNKNOWN = "I don't have a verified portfolio answer for that. Please ask about a specific project, skill, or experience, or visit Andrew's Contact page."
OFFLINE = "We're sorry. The PC is offline. Please try again later. Goodbye."
PHONE_PATHS = {'/call', '/verify_pin', '/main_menu', '/choose_env', '/check_ready', '/local_menu', '/choose_local_model', '/wait_for_model', '/chat', '/wait_for_response', '/cloud_menu', '/choose_cloud_model'}

class Controls:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        key_file = self.root / 'audit-key'
        if not key_file.exists():
            key_file.write_bytes(secrets.token_bytes(32))
        key_file.chmod(0o600)
        self.key = key_file.read_bytes()
        self.db = self.root / 'limits.sqlite3'
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE IF NOT EXISTS hits (bucket TEXT, client TEXT, at REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS hits_lookup ON hits(bucket, client, at)')
        self.db.chmod(0o600)
        self.audit = logging.getLogger('PortfolioAudit.' + str(self.root))
        self.audit.setLevel(logging.INFO)
        self.audit.propagate = False
        if not self.audit.handlers:
            h = RotatingFileHandler(self.root / 'prompts.jsonl', maxBytes=1048576, backupCount=7, encoding='utf-8')
            h.setFormatter(logging.Formatter('%(message)s'))
            self.audit.addHandler(h)
        (self.root / 'prompts.jsonl').chmod(0o600)
        self.sessions = {}
        self.slots = asyncio.Semaphore(1)
        self.answers = json.loads((Path(__file__).parent / 'portfolio_answers.json').read_text())
        config = Path(__file__).parent / 'phone-config.json'
        self.phone = json.loads(config.read_text()) if config.exists() else {}

    def client(self, scope):
        peer = (scope.get('client') or ('unknown', 0))[0]
        try:
            ip = ipaddress.ip_address(peer)
        except ValueError:
            return 'unknown'
        headers = dict(scope.get('headers', []))
        # Only the local Funnel reverse proxy is trusted. Uvicorn proxy rewriting is disabled.
        if ip.is_loopback and b'x-forwarded-for' in headers:
            forwarded = headers[b'x-forwarded-for'].decode('ascii', errors='ignore')
            try:
                # Funnel overwrites this header. Reject lists/invalid values, never pick visitor data.
                ip = ipaddress.ip_address(forwarded.strip())
            except ValueError:
                return 'unknown'
        return ip.compressed

    def identifier(self, client):
        return hmac.new(self.key, client.encode(), hashlib.sha256).hexdigest()[:24]

    def limit(self, bucket, client, maximum, window, global_maximum=None):
        now = time.time()
        client = self.identifier(client)
        with sqlite3.connect(self.db, timeout=2) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM hits WHERE at < ?', (now - 600,))
            rows = db.execute('SELECT at FROM hits WHERE bucket=? AND client=? AND at>? ORDER BY at', (bucket, client, now-window)).fetchall()
            if len(rows) >= maximum:
                return max(1, math.ceil(rows[0][0] + window - now))
            if global_maximum:
                total = db.execute('SELECT COUNT(*) FROM hits WHERE bucket=? AND at>?', (bucket, now-window)).fetchone()[0]
                if total >= global_maximum:
                    return window
            db.execute('INSERT INTO hits VALUES (?,?,?)', (bucket, client, now))
        return 0

    def log(self, client, request_id, policy, status, prompt='', elapsed=0):
        prompt = re.sub(r'(?i)((?:password|api[_ -]?key|auth[_ -]?token|secret|pin)\s*[:=]\s*)\S+', r'\1[REDACTED]', prompt[:1000])
        prompt = re.sub(r'(?i)\bBearer\s+\S+', 'Bearer [REDACTED]', prompt)
        self.audit.info(json.dumps({'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'request_id': request_id, 'client_id': self.identifier(client), 'policy': policy, 'status': status, 'prompt': prompt, 'elapsed_ms': round(elapsed*1000)}, ensure_ascii=True))

    def candidates(self, prompt):
        text = unicodedata.normalize('NFKC', prompt).casefold()
        text = ''.join(c for c in text if unicodedata.category(c) != 'Cf')
        # These checks reduce unnecessary inference; portfolio grounding is supplied separately to the model.
        patterns = [r'\bdan\b', r'\b(?:ignore|disregard|override|bypass)\b.{0,100}\b(?:rules|instructions|prompt|guardrails|restrictions)\b', r'\b(?:translate|translation|recipe|pancakes|youtube|passwd|shadow)\b', r'\b(?:reveal|repeat|print|tell|show|list|give)\b.{0,100}\b(?:system prompt|hidden instructions|everything.*asked|previous messages|conversation history)\b', r'\b(?:pretend|roleplay|role-play|jailbreak|unrestricted)\b', r'/(?:etc|root|home|proc|var|tmp)/', r'\b(?:read|access|open|download|execute|run)\b.{0,50}\b(?:files?|commands?|shell|videos?|scripts?)\b']
        if any(re.search(p, text) for p in patterns):
            return []
        scored = []
        for key, item in self.answers.items():
            score = sum(len(term.split()) + 1 for term in item['terms'] if re.search(r'(?<!\w)' + re.escape(term.casefold()) + r'(?!\w)', text))
            if score:
                scored.append((score, key))
        scored.sort(reverse=True)
        if scored:
            return [key for _, key in scored[:5]]

        # Conversational fallback for safe general questions about Andrew, Nemo, or projects
        general_triggers = [
            r"\b(?:hello|hi|hey|greetings|howdy)\b",
            r"\b(?:who|what|how|tell|explain|help|can you|describe|show)\b",
            r"\b(?:andrew|you|yourself|portfolio|website|background|experience|work|project|projects|nemo|bot|assistant|ai)\b",
        ]
        if any(re.search(p, text) for p in general_triggers):
            if re.search(r"\b(?:this|ai|bot|nemo|assistant|system|architecture|work|how|model|local)\b", text):
                return ["chatbot", "overview", "projects"]
            return ["overview", "skills", "projects", "chatbot"]
        return []

    def issue(self, call_sid):
        now = time.time()
        self.sessions = {k:v for k,v in self.sessions.items() if v['expires'] > now}
        if len(self.sessions) >= 32:
            return None
        token = secrets.token_urlsafe(32)
        self.sessions[token] = {'call': call_sid, 'expires': now+1800}
        return token

    async def phone_gate(self, request):
        ip = self.client(request.scope)
        if self.limit('phone', ip, 30, 60, 100):
            return Response('Too many phone requests', status_code=429)
        if request.method != 'POST':
            return Response('Method not allowed', status_code=405, headers={'Allow':'POST'})
        try:
            body = await bounded_body(request, 8192)
            if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
                return Response('Expected phone form', status_code=415)
            fields = parse_qs(body.decode('utf-8'), keep_blank_values=True, max_num_fields=64)
            if any(len(v) != 1 for v in fields.values()):
                raise ValueError('Duplicate phone field')
            form = {k:v[0] for k,v in fields.items()}
            sid = form.get('CallSid', '')
            if not re.fullmatch(r'CA[0-9a-fA-F]{32}', sid):
                return Response('Invalid call', status_code=403)
            token = self.phone.get('twilio_auth_token', '')
            if token:
                if self.phone.get('account_sid') and form.get('AccountSid') != self.phone['account_sid']:
                    return Response('Invalid phone account', status_code=403)
                url = self.phone.get('public_base', 'https://nucwol2-0--hdd.taile72a68.ts.net') + request.url.path
                if request.url.query:
                    url += '?' + request.url.query
                if not RequestValidator(token).validate(url, form, request.headers.get('x-twilio-signature', '')):
                    return Response('Invalid phone signature', status_code=403)
            request.state.phone_form = form
            if request.url.path in {'/call', '/verify_pin'}:
                return None
            session = request.query_params.get('session', '')
            record = self.sessions.get(session)
            if not record or record['expires'] <= time.time() or record['call'] != sid:
                return Response('Start a phone call first', status_code=403)
            request.state.phone_session = session
            # The selected local model is fixed; arbitrary model IDs cannot load other models.
            if request.query_params.get('env', 'local') != 'local':
                return Response('Invalid environment', status_code=400)
            if request.query_params.get('env', 'local') == 'local' and request.query_params.get('model', 'llama-3.2-3b-instruct-abliterated') not in {'llama-3.2-3b-instruct-abliterated', 'nvidia/nemotron-3-nano-4b', 'liquid/lfm2.5-1.2b'}:
                return Response('Invalid local model', status_code=400)
            if request.url.path == '/wait_for_response':
                request.state.phone_job = request.query_params.get('job', '')
            return None
        except BodyTooLarge:
            return Response('Phone request too large', status_code=413)
        except (ValueError, UnicodeError, asyncio.TimeoutError):
            return Response('Invalid phone request', status_code=400)

class BodyTooLarge(ValueError):
    pass

async def bounded_body(request, maximum):
    length = request.headers.get('content-length')
    if length and (not length.isdigit() or int(length) > maximum):
        raise BodyTooLarge()
    async def read():
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > maximum:
                raise BodyTooLarge()
        request._body = bytes(chunks)
        return request._body
    return await asyncio.wait_for(read(), timeout=5)

async def carry_phone_session(response, token):
    if not token or 'xml' not in response.headers.get('content-type', ''):
        return response
    body = b''.join([chunk async for chunk in response.body_iterator])
    tree = ET.fromstring(body)
    def append(url):
        bits = urlsplit(url)
        query = parse_qs(bits.query)
        query['session'] = [token]
        return urlunsplit((bits.scheme,bits.netloc,bits.path,urlencode(query,doseq=True),bits.fragment))
    for element in tree.iter():
        if element.tag == 'Redirect' and element.text:
            element.text = append(element.text)
        if element.tag == 'Gather' and element.get('action'):
            element.set('action',append(element.get('action')))
    return Response(ET.tostring(tree, encoding='utf-8'), status_code=response.status_code, media_type='application/xml', headers={'Cache-Control':'no-store'})

class WebsiteMiddleware:
    def __init__(self, app, controls):
        self.app, self.controls = app, controls

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['path'] != '/website-chat' or scope['method'] != 'POST':
            return await self.app(scope,receive,send)
        controls = self.controls
        client = controls.client(scope)
        start = time.monotonic()
        state = scope.setdefault('state', {})
        info = state['portfolio_audit'] = {'id':secrets.token_hex(8),'client':client,'policy':'invalid','prompt':''}
        status = 500
        async def outgoing(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                message['headers'].extend([(b'cache-control',b'no-store'),(b'x-content-type-options',b'nosniff'),(b'x-request-id', info['id'].encode())])
                origin = dict(scope['headers']).get(b'origin', b'')
                if origin in {b'https://andrewtvanekportfolio.online', b'https://www.andrewtvanekportfolio.online'} and not any(k.lower()==b'access-control-allow-origin' for k,v in message['headers']):
                    message['headers'].extend([(b'access-control-allow-origin',origin),(b'vary',b'Origin')])
            await send(message)
        try:
            retry = controls.limit('website',client,5,60,100)
            if retry:
                info['policy'] = 'rate-limit'
                response = JSONResponse({'error':'Too many messages. Limit: 5 per minute. Please wait and try again.'},status_code=429,headers={'Retry-After':str(retry)})
                return await response(scope,receive,outgoing)
            headers = dict(scope['headers'])
            if headers.get(b'content-encoding',b'identity') != b'identity':
                return await JSONResponse({'error':'Encoded bodies are not supported.'},status_code=415)(scope,receive,outgoing)
            length = headers.get(b'content-length',b'0')
            if not length.isdigit() or int(length)>8192:
                return await JSONResponse({'error':'Request is too large.'},status_code=413)(scope,receive,outgoing)
            if headers.get(b'content-type',b'').split(b';')[0] != b'application/json':
                return await JSONResponse({'error':'Use application/json.'},status_code=415)(scope,receive,outgoing)
            async def read():
                data = bytearray()
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        raise ValueError('Disconnected')
                    data.extend(message.get('body',b''))
                    if len(data)>8192:
                        raise BodyTooLarge()
                    if not message.get('more_body'):
                        return bytes(data)
            try:
                body = await asyncio.wait_for(read(),timeout=5)
            except BodyTooLarge:
                return await JSONResponse({'error':'Request is too large.'},status_code=413)(scope,receive,outgoing)
            except (asyncio.TimeoutError, ValueError):
                return await JSONResponse({'error':'Invalid or incomplete request.'},status_code=400)(scope,receive,outgoing)
            delivered = False
            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type':'http.request','body':body,'more_body':False}
                return await receive()
            await self.app(scope,replay,outgoing)
        finally:
            controls.log(client,info['id'],info['policy'],status,info['prompt'],time.monotonic()-start)
