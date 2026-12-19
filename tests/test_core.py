import io
import json
from http.client import RemoteDisconnected
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from talkapp.client import image_data, messages_for_api, stream_reply
from talkapp.storage import Config, History


class CoreTests(unittest.TestCase):
    def test_go_deepseek_empty_completions_are_distinguishable(self):
        config = Config(api_key='test', api_base_url='https://opencode.ai/zen/go', model='deepseek-v4.1-flash')
        for reason, delta, expected in [('length', {'reasoning_content': 'private'}, '输出上限'),
                                        ('content_filter', {}, '过滤'), ('stop', {}, '空回复'),
                                        ('stop', {'reasoning_content': 'private'}, '只有推理'),
                                        ('tool_calls', {}, '缺少工具')]:
            for stream in (True, False):
                with self.subTest(reason=reason, stream=stream):
                    payload = json.dumps({'choices': [{'finish_reason': reason, 'delta' if stream else 'message': delta}]})
                    response = io.BytesIO((f'data: {payload}\n\ndata: [DONE]\n' if stream else payload).encode())
                    response.headers = {'Content-Type': 'text/event-stream' if stream else 'application/json'}
                    with patch('urllib.request.urlopen', return_value=response), self.assertRaisesRegex(ValueError, expected) as raised:
                        stream_reply(config, [('user','帮我合并下记忆吧，现在记忆有点杂',None)],
                                     lambda _: None, threading.Event(), on_tools=lambda _: None)
                    self.assertNotIn('private', str(raised.exception))

    def test_opencode_go_403_shows_provider_reason_without_key(self):
        config = Config(api_key='test-key', api_base_url='https://opencode.ai/zen/go', model='deepseek-v4.1-flash')
        body = b'{"type":"error","error":{"type":"EntitlementError","message":"OpenCode Go subscription required for test-key."}}'
        error = HTTPError(config.api_base_url, 403, 'Forbidden', {}, io.BytesIO(body))
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaisesRegex(ValueError, 'OpenCode Go subscription required') as caught:
                stream_reply(config, [('user', 'hi', None)], lambda _: None, threading.Event())
        self.assertNotIn(config.api_key, str(caught.exception))

    def test_legacy_opencode_go_chat_uses_new_url_and_session(self):
        class Response(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}

        config = Config(api_key='test', api_base_url='https://opencode.ai/zen/go', model='mimo-v2.6-flash')
        with patch('urllib.request.urlopen', return_value=Response(b'data: [DONE]\n')) as send:
            stream_reply(config, [('user', 'hi', None)], lambda _: None, threading.Event(), session_id='ses_test')
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, 'https://opencode.ai/inference/go/openai/v1/chat/completions')
        self.assertEqual(request.get_header('X-opencode-session'), 'ses_test')
        self.assertEqual(request.get_header('User-agent'), 'TalkApp/1.0')

    def test_mimo_transcription_disables_reasoning(self):
        class Response(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}
        with patch('urllib.request.urlopen', return_value=Response(b'data: [DONE]\n')) as send:
            stream_reply(Config(api_key='test', api_base_url='https://api.xiaomimimo.com/v1'),
                         [('user', 'hi', None)], lambda _: None, threading.Event(), task='audio_parse')
        self.assertEqual(json.loads(send.call_args.args[0].data)['thinking'], {'type': 'disabled'})
    def test_provider_null_tool_calls_are_valid_text_stream(self):
        class Response(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}
        data = b'data: {"choices":[{"delta":{"content":"heard","tool_calls":null}}]}\n\ndata: {"choices":[{"delta":null,"finish_reason":"stop"}]}\n\ndata: [DONE]\n'
        with patch('urllib.request.urlopen', return_value=Response(data)):
            result = stream_reply(Config(api_key='test'), [('user', 'hi', None)], lambda _: None, threading.Event())
        self.assertEqual(result, 'heard')
    def test_history_survives_reopen_and_deletes_messages(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.db"
            history = History(path)
            chat = history.create()
            history.append(chat, "user", "你好", "data:image/jpeg;base64,AA==")
            history.append(chat, "assistant", "你好呀")
            history.close()
            history = History(path)
            self.assertEqual(history.chats()[0][1], "你好")
            self.assertEqual(len(history.messages(chat)), 2)
            history.rename(chat, "日常")
            self.assertEqual(history.chats()[0][1], "日常")
            history.delete(chat)
            self.assertEqual(history.messages(chat), [])
            history.close()

    def test_config_roundtrip_and_https_validation(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"TALKAPP_DATA_DIR": folder}):
            config = Config(api_key="test-key")
            config.save()
            self.assertEqual(Config.load(), config)
            config.api_base_url = "http://example.com"
            with self.assertRaises(ValueError):
                config.save()

    def test_multimodal_context_and_turn_limit(self):
        rows = [("user", "看看", "data:image/jpeg;base64,AA=="), ("assistant", "图片", None)]
        result = messages_for_api(rows, "助手")
        self.assertEqual(result[1]["content"][1]["type"], "image_url")
        long = [("user" if i % 2 == 0 else "assistant", "x", None) for i in range(100)]
        context = messages_for_api(long, "助手")
        self.assertEqual(len(context), 41)
        self.assertEqual(context[1]["role"], "user")

    def test_image_is_resized_and_encoded(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "image.png"
            Image.new("RGBA", (2000, 1000)).save(path)
            self.assertTrue(image_data(path).startswith("data:image/jpeg;base64,"))

    def test_stream_and_provider_prefix(self):
        class Response(io.BytesIO):
            headers = {"Content-Type": "text/event-stream"}
        response = Response(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n')
        config = Config(api_key="test", api_base_url="https://example.com/zen/go")
        values = []
        with patch("urllib.request.urlopen", return_value=response) as request:
            text = stream_reply(config, [("user", "hi", None)], values.append, threading.Event())
        self.assertEqual(text, "hello")
        self.assertEqual(values, ["hello"])
        self.assertEqual(request.call_args.args[0].full_url, "https://example.com/zen/go/chat/completions")

    def test_truncated_stream_preserves_delta_but_reports_failure(self):
        class Response(io.BytesIO):
            headers = {"Content-Type": "text/event-stream"}
        values = []
        response = Response(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n')
        with patch('urllib.request.urlopen', return_value=response):
            with self.assertRaisesRegex(ValueError, '连接提前结束'):
                stream_reply(Config(api_key='test'), [('user', 'hi', None)], values.append, threading.Event())
        self.assertEqual(values, ['partial'])

    def test_request_distinguishes_no_response_timeout_from_disconnect(self):
        for failure, message in ((TimeoutError(), '等待模型接口响应超时'),
                                 (URLError(TimeoutError()), '等待模型接口响应超时'),
                                 (RemoteDisconnected(), '模型接口在响应前断开连接')):
            with self.subTest(failure=type(failure).__name__), patch('urllib.request.urlopen', side_effect=failure):
                with self.assertRaisesRegex(ValueError, message):
                    stream_reply(Config(api_key='test'), [('user', 'hi', None)], lambda _: None, threading.Event())

    def test_stream_timeout_keeps_text_and_reports_read_stage(self):
        class Response(io.BytesIO):
            headers = {'Content-Type': 'text/event-stream'}

            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n'
                raise TimeoutError()

        values = []
        with patch('urllib.request.urlopen', return_value=Response()):
            with self.assertRaisesRegex(ValueError, '模型响应接收超时'):
                stream_reply(Config(api_key='test'), [('user', 'hi', None)], values.append, threading.Event())
        self.assertEqual(values, ['partial'])


if __name__ == "__main__":
    unittest.main()
