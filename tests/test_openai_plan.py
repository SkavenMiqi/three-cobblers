import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from talkapp import openai_plan as plan
from talkapp.client import stream_reply
from talkapp.storage import Config


class PlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, TALKAPP_DATA_DIR=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Config(api_base_url=plan.PLAN, model='sample')
        self.client = httpx.Client

    def mock_client(self, handler):
        return patch('httpx.Client', side_effect=lambda **kw: self.client(
            transport=httpx.MockTransport(handler), **kw))

    def test_login_models_refresh_stream_logout(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
        params = {}

        def browser(url):
            params.update(parse_qs(urlsplit(url).query))
            def redirect():
                with self.client(trust_env=False) as client:
                    link = params['redirect_uri'][0]
                    self.assertEqual(client.get(link, params={'state': 'incorrect'}).status_code, 400)
                    client.get(link, params=dict(state=params['state'][0], code='abc', client_id='issued'))
            threading.Thread(target=redirect, daemon=True).start()

        def server(request):
            url = str(request.url)
            if url.endswith('openid-configuration'):
                return httpx.Response(200, json=dict(jwks_uri=plan.AUTH+'/keys', revocation_endpoint=plan.AUTH+'/revoke'))
            if url.endswith('/keys'):
                return httpx.Response(200, json=dict(keys=[dict(jwk, kid='key')]))
            if url.endswith('/token'):
                form = parse_qs(request.content.decode())
                self.assertEqual(form['client_id'], ['issued'])
                if 'refresh_token' in form:
                    self.assertEqual(form['refresh_token'], ['renew'])
                    return httpx.Response(200, json=dict(access_token='second', refresh_token='rotated', expires_in=3600))
                self.assertEqual(params['redirect_uri'], form['redirect_uri'])
                self.assertEqual(params['code_challenge_method'], ['S256'])
                token = jwt.encode(dict(iss=plan.AUTH, aud='issued', nonce=params['nonce'][0],
                                        sub='account', exp=int(time.time())+300), private,
                                   algorithm='RS256', headers={'kid': 'key'})
                return httpx.Response(200, json=dict(id_token=token, access_token='first', refresh_token='renew',
                                                     expires_in=10, scope=plan.SCOPE))
            if url.endswith('/revoke'):
                self.assertIn(b'token=rotated', request.content)
                return httpx.Response(200)
            self.assertEqual(request.headers['authorization'], 'Bearer second')
            if url.endswith('/models'):
                return httpx.Response(200, json=dict(models=[dict(visibility='list', slug='sample'),
                                                            dict(visibility='hide', slug='hidden')]))
            self.assertEqual(url, plan.PLAN)
            body = json.loads(request.content)
            self.assertFalse(body['store'])
            self.assertTrue(body['stream'])
            self.assertNotIn('max_output_tokens', body)
            self.assertEqual(body['input'][0]['role'], 'developer')
            events = [dict(type='response.output_text.delta', delta='ok'),
                      dict(type='response.completed', response=dict(output=[], usage=dict(input_tokens=3, output_tokens=1)))]
            return httpx.Response(200, text=''.join('data: '+json.dumps(e)+'\n\n' for e in events))

        with self.mock_client(server), patch.object(plan, '_browser', browser):
            plan.sign_in()
            self.assertEqual(plan.models(), {'sample': 'sample'})
            self.cfg.save()
            self.assertEqual(Config.load().api_key, '')
            self.assertNotIn('rotated', (self.root / 'profiles.json').read_text('utf-8'))
            deltas, usage = [], []
            self.assertEqual(stream_reply(Config.load(), [('user', 'hi', None)], deltas.append,
                                          threading.Event(), on_usage=usage.append), 'ok')
            self.assertEqual(deltas, ['ok'])
            self.assertEqual(usage[0]['input_tokens'], 3)
            plan.sign_out()
            self.assertFalse(plan.connected())
            with self.assertRaises(ValueError):
                self.cfg.validate()

    def test_no_key_bypass_or_missing_consent(self):
        with self.assertRaises(ValueError):
            Config().validate()
        with self.mock_client(lambda r: httpx.Response(200, json={'scope':'openid'})), httpx.Client() as client:
            with self.assertRaises(plan.PlanError):
                plan._exchange(client, dict(client_id='issued'))

    def test_media_and_tools(self):
        data = plan._body('m', [dict(role='user', content=[dict(type='image_url', image_url=dict(url='image'))]),
                                dict(role='assistant', tool_calls=[dict(id='a', function=dict(name='f', arguments='{}'))]),
                                dict(role='tool', tool_call_id='a', content='ok')],
                          [dict(type='function', function=dict(name='f'))])
        self.assertEqual(data['input'][0]['content'][0]['type'], 'input_image')
        self.assertEqual(data['input'][2]['type'], 'function_call_output')
        self.assertEqual(data['tools'][0]['type'], 'namespace')
        with self.assertRaises(plan.PlanError):
            plan._body('m', [dict(role='user', content=[dict(type='input_audio')])], [])
