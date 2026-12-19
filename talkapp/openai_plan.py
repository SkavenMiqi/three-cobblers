"""Single-account Sign in with ChatGPT for the locally installed TalkApp."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

from .storage import data_dir

AUTH = 'https://auth.openai.com'
API = 'https://api.openai.com/v1'
PLAN = API + '/responses'
SCOPE = 'chatgpt.tokens.use.direct'
_lock = threading.RLock()
_login = threading.Lock()


class PlanError(ValueError):
    pass


def _load():
    try:
        return json.loads((data_dir() / 'chatgpt-session.json').read_text('utf-8'))
    except FileNotFoundError:
        return {}


def _save(record):
    with tempfile.NamedTemporaryFile(dir=data_dir(), mode='w', encoding='utf-8', delete=False) as f:
        try:
            json.dump(record, f)
            f.close()
            os.replace(f.name, data_dir() / 'chatgpt-session.json')
        finally:
            f.close()
            if os.path.exists(f.name):
                os.unlink(f.name)


def connected():
    return bool(_load().get('access_token'))


def _browser(url):
    if 'ANDROID_ARGUMENT' in os.environ:
        from jnius import autoclass
        intent = autoclass('android.content.Intent')
        uri = autoclass('android.net.Uri').parse(url)
        autoclass('org.kivy.android.PythonActivity').mActivity.startActivity(intent(intent.ACTION_VIEW, uri))
    else:
        import webbrowser
        if not webbrowser.open(url):
            raise PlanError('请启用系统浏览器后重试')


def _authorize(params):
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            if parts.path != '/auth/callback' or query.get('state') != [params['state']]:
                self.send_error(400)
                return
            result.update(query)
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write('请返回 TalkApp 查看授权结果。'.encode())

    with HTTPServer(('127.0.0.1', 0), Callback) as server:
        server.timeout = 1
        params['redirect_uri'] = f'http://127.0.0.1:{server.server_port}/auth/callback'
        _browser(AUTH + '/api/accounts/authorize?' + urlencode(params))
        deadline = time.monotonic() + 240
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise PlanError('登录超时，请重新登录')
    if 'error' in result or len(result.get('code', [])) != 1:
        raise PlanError('未完成 ChatGPT 授权')
    previous = params['client_id']
    issued = result.get('client_id', [previous])[0]
    if issued == 'dynamic_agent_client' or previous not in ('dynamic_agent_client', issued):
        raise PlanError('ChatGPT 注册信息不匹配')
    return issued, result['code'][0]


def _endpoint(client, key):
    discovery = client.get(AUTH + '/.well-known/openid-configuration').raise_for_status().json()
    url = discovery[key]
    if not url.startswith(AUTH + '/'):
        raise PlanError('无法验证 OpenAI 服务地址')
    return url


def _identity(client, raw, audience, nonce):
    import jwt
    keys = client.get(_endpoint(client, 'jwks_uri')).raise_for_status().json()['keys']
    kid = jwt.get_unverified_header(raw)['kid']
    key = next(k for k in keys if k['kid'] == kid and k['kty'] == 'RSA')
    claims = jwt.decode(raw, jwt.PyJWK.from_dict(key).key, algorithms=['RS256'],
                        audience=audience, issuer=AUTH, options={'require': ['exp', 'sub', 'nonce']})
    if claims['nonce'] != nonce:
        raise PlanError('登录校验失败')
    return claims['sub']


def _exchange(client, record, **grant):
    response = client.post(AUTH + '/api/accounts/oauth/token',
                           data=dict(client_id=record['client_id'], resource=API, **grant))
    if response.status_code in (400, 401, 403):
        raise PlanError('授权无效，请重新使用 ChatGPT 登录')
    tokens = response.raise_for_status().json()
    scope = tokens.get('scope', record.get('scope', ''))
    if SCOPE not in scope.split():
        raise PlanError('未授权使用 ChatGPT 套餐，请重新登录并允许使用额度')
    record.update(scope=scope, access_token=tokens['access_token'],
                  expires=time.time() + int(tokens['expires_in']),
                  refresh_token=tokens.get('refresh_token') or record.get('refresh_token'))
    return tokens


def sign_in():
    import httpx
    if not _login.acquire(False):
        raise PlanError('请完成浏览器中正在进行的登录')
    try:
        with _lock:
            record = _load()
            if not record:
                record = dict(host=uuid.uuid4().urn)
                _save(record)
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode()).digest()
        params = dict(client_id=record.get('client_id', 'dynamic_agent_client'),
                      ext_agent_host_id=record['host'], response_type='code',
                      resource=API, scope='openid profile email offline_access resource.invoke ' + SCOPE,
                      state=secrets.token_urlsafe(), nonce=secrets.token_urlsafe(),
                      code_challenge_method='S256',
                      code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip('='))
        if 'client_id' not in record:
            params['agent_name_hint'] = 'TalkApp'
        issued, code = _authorize(params)
        fresh = dict(host=record['host'], client_id=issued)
        with httpx.Client(timeout=25) as client:
            tokens = _exchange(client, fresh, grant_type='authorization_code', code=code,
                               code_verifier=verifier, redirect_uri=params['redirect_uri'])
            subject = _identity(client, tokens['id_token'], issued, params['nonce'])
        if subject != record.get('subject', subject):
            raise PlanError('登录账号不匹配，请先退出原账号')
        with _lock:
            fresh.update(subject=subject)
            _save(fresh)
    finally:
        _login.release()


def sign_out():
    import httpx
    with _login, _lock:
        record = _load()
        if not record.get('access_token'):
            return
        _save(dict(host=record['host']))
    try:
        with httpx.Client(timeout=15) as client:
            client.post(_endpoint(client, 'revocation_endpoint'), data=dict(
                token=record['refresh_token'], token_type_hint='refresh_token',
                client_id=record['client_id'])).raise_for_status()
    except Exception:
        raise PlanError('本机已退出，远端撤销未确认，请在 ChatGPT 设置中断开连接') from None


def _headers(client):
    with _lock:
        record = _load()
        if not record.get('access_token'):
            raise PlanError('请在 OpenAI 订阅中使用 ChatGPT 登录')
        if record['expires'] <= time.time() + 90:
            if not record.get('refresh_token'):
                raise PlanError('请重新登录 ChatGPT')
            _exchange(client, record, grant_type='refresh_token', refresh_token=record['refresh_token'])
            _save(record)
        return {'Authorization': 'Bearer ' + record['access_token']}


def models():
    import httpx
    with httpx.Client(timeout=20) as client:
        data = client.get(API + '/models', headers=_headers(client)).raise_for_status().json()
    catalog = {m['slug']: m.get('display_name') or m['slug'] for m in data['models']
               if m.get('visibility') == 'list'}
    if not catalog:
        raise PlanError('该账号暂无可用订阅模型')
    return catalog


def _body(model, messages, tools):
    items = []
    for message in messages:
        role, content = message['role'], message.get('content')
        if role == 'tool':
            items.append(dict(type='function_call_output', call_id=message['tool_call_id'], output=content))
            continue
        if isinstance(content, list):
            parts = []
            for part in content:
                if part['type'] == 'text':
                    parts.append(dict(type='input_text', text=part['text']))
                elif part['type'] == 'image_url':
                    parts.append(dict(type='input_image', image_url=part['image_url']['url']))
                else:
                    raise PlanError('ChatGPT 订阅目前仅支持文字和图片消息')
            content = parts
        if content:
            items.append(dict(role='developer' if role == 'system' else role, content=content))
        for call in message.get('tool_calls') or []:
            items.append(dict(type='function_call', namespace='talkapp', call_id=call['id'],
                              name=call['function']['name'], arguments=call['function']['arguments']))
    body = dict(model=model, input=items, stream=True, store=False)
    if tools:
        functions = [{'type': 'function', 'strict': False, **tool['function']} for tool in tools]
        body['tools'] = [dict(type='namespace', name='talkapp', description='TalkApp tools', tools=functions)]
    return body


def stream(config, messages, tools, cancel, on_delta, on_tools, on_usage, task):
    import httpx
    from .context import request_budget
    from .client import cached_input_tokens
    request_budget(config, messages, tools)
    body = _body(config.model, messages, tools)
    text = ''
    try:
        with httpx.Client(timeout=60) as client, client.stream(
                'POST', PLAN, headers=_headers(client), json=body) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if cancel.is_set():
                    return text
                if not line.startswith('data:') or line[5:].strip() == '[DONE]':
                    continue
                event = json.loads(line[5:])
                kind = event.get('type')
                if kind == 'response.output_text.delta':
                    text += event['delta']
                    on_delta(text)
                elif kind in ('error', 'response.failed', 'response.incomplete'):
                    raise PlanError('ChatGPT 未完成回复，请检查模型和套餐额度')
                elif kind == 'response.completed':
                    result = event['response']
                    usage = result.get('usage')
                    if usage and on_usage:
                        on_usage(dict(task=task, model=config.model, provider='api.openai.com',
                                      input_tokens=usage['input_tokens'], output_tokens=usage['output_tokens'],
                                      reported=1, cost=None, cached_input_tokens=cached_input_tokens(usage)))
                    calls = [dict(id=item['call_id'], type='function', function=dict(
                        name=item['name'], arguments=item['arguments'])) for item in result['output']
                        if item['type'] == 'function_call' and item.get('namespace', 'talkapp') == 'talkapp']
                    if not text.strip() and not calls:
                        raise PlanError('ChatGPT 没有返回正文')
                    if on_tools:
                        on_tools(calls)
                    return text
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        hint = {401: '请重新登录', 403: '请检查套餐授权', 429: '额度不足或请求过于频繁'}
        raise PlanError(f"ChatGPT {code}：{hint.get(code, '请检查模型及请求内容')}") from None
    except httpx.HTTPError:
        raise PlanError('ChatGPT 网络连接失败，请检查网络') from None
    raise PlanError('ChatGPT 连接提前结束，请重试')
