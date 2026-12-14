import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from talkapp.legacy_settings import AISettingsPopup


class ProviderModelsTests(unittest.TestCase):
    def test_refresh_existing_opencode_go_profile(self):
        base = SimpleNamespace(text='https://opencode.ai/zen/go')
        popup = SimpleNamespace(
            _base=SimpleNamespace(children=[base]),
            _key=SimpleNamespace(children=[SimpleNamespace(text='test-key')]),
            _model_request=0, _fetch_btn=SimpleNamespace(), _status=SimpleNamespace(),
            _populate_models=Mock(), _active_provider='OpenCode',
        )

        def catalog(url, **kwargs):
            request = httpx.Request('GET', url)
            if url.endswith('/zen/go/models'):
                return httpx.Response(404, request=request)
            return httpx.Response(200, request=request, json={'data': [
                {'id': 'mimo-v2.6-flash', 'type': 'chat'},
                {'id': 'glm-5.4', 'type': 'chat'},
                {'id': 'gemini-decision-1', 'type': 'decision'},
            ]})

        with patch('httpx.Client') as client, \
                patch.object(threading.Thread, 'start', lambda thread: thread.run()), \
                patch('talkapp.legacy_settings.Clock.schedule_once', lambda callback: callback(0)):
            fetch = client.return_value.__enter__.return_value.get
            fetch.side_effect = catalog
            AISettingsPopup._fetch_models(popup)
        self.assertEqual(fetch.call_args.args[0], 'https://opencode.ai/inference/go/openai/v1/models')
        self.assertEqual(fetch.call_args.kwargs['headers']['Authorization'], 'Bearer test-key')
        popup._populate_models.assert_called_once_with(['glm-5.4', 'mimo-v2.6-flash'])
