import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from talkapp import harness_lan, lan_pairing, harness_collaboration, harness_events
from talkapp.pairing_qr import validate_invitation


class HarnessLanTests(unittest.TestCase):
    def test_offline_delivery_waits_for_owned_child_and_resumes_after_restart(self):
        from types import SimpleNamespace
        from threading import Event
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            scope, peer, mid = 'b' * 32, 'paired', 'msg_' + 'a' * 32
            job = (peer, str(root), scope, 'ses_original', mid)
            phone = root / 'lan-phone.json'
            phone.write_text(json.dumps({'token_hash': peer}))
            rows = [dict(type='user', id=mid), dict(type='assistant', content=[
                dict(type='tool', name='subagent', state={'metadata': {'sessionID': 'ses_child', 'status': 'running'}}),
                dict(type='text', text='正在咨询')]), dict(type='idle', outcome='succeeded')]
            def request(method, path):
                self.assertEqual(method, 'get')
                self.assertTrue(path.startswith('/api/session/ses_original'))
                if '/message?' in path:
                    return rows[::-1]
                if path.endswith('/permission'):
                    return []
                return dict(id='ses_original', location={'directory': str(root)})
            def tick():
                host = SimpleNamespace(root=root, directory=str(root), peer_file=phone, stop=Event(), request=request)
                host.task_result = harness_lan.HarnessHost.task_result.__get__(host)
                harness_lan.HarnessHost.deliver_pending(host)
            harness_events.track(root, job)
            tick()
            self.assertEqual(harness_events.waiting_scopes(root, peer, str(root)), [])
            answer = '最终回复🙂' * 2800
            rows.extend([dict(type='synthetic', metadata={'source': 'subagent', 'childID': 'ses_child'}),
                         dict(type='assistant', content=[dict(type='text', text=answer)]),
                         dict(type='idle', outcome='succeeded'), dict(type='user', id='other'),
                         dict(type='assistant', content=[dict(type='text', text='电脑私聊')])])
            tick()
            tick()
            harness_events.complete(root, job, '重复回执')
            self.assertEqual(harness_events.waiting_scopes(root, peer, str(root)), [scope])
            self.assertEqual(harness_events.collect(root, 'other', str(root), scope, 0), [])
            cursor, received = 0, []
            with sqlite3.connect(':memory:') as db:
                while batch := harness_events.collect(root, peer, str(root), scope, cursor):
                    self.assertEqual(batch, harness_events.collect(root, peer, str(root), scope, cursor))
                    received.extend(row[3].split('\n', 1)[1] for row in harness_events.receive(db, scope, batch))
                    cursor = harness_events.phone_inbox(db, scope=scope)
            self.assertEqual(''.join(received), '已完成\n电脑会话：ses_original\n\n' + answer)
            self.assertFalse(harness_events.pending(root, peer, str(root)))

    def test_unrelated_synthetic_turn_cannot_leak_into_phone_answer(self):
        _, parts, _, interrupted = harness_lan.task_turn([
            dict(type='synthetic', metadata={'source': 'subagent', 'childID': 'ses_other'}),
            dict(type='assistant', content=[dict(type='text', text='private')])])
        self.assertTrue(interrupted)
        self.assertFalse(parts)

    def test_newer_phone_bundle_downloads_once_and_never_runs(self):
        import base64, hashlib
        from talkapp.harness_setup import VERSION
        address = lan_pairing.local_address()
        if not address:
            self.skipTest('No private IPv4 interface')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            phone = root / 'phone'
            phone.mkdir()
            host = harness_lan.HarnessHost(root, address, root, port=0, request=lambda *_: {})
            try:
                harness_lan.pair(phone, host.invitation())
                version = VERSION + 1
                def offer():
                    return harness_lan.call(phone, 'configure', manifest=harness_lan.MANIFEST, bundle_version=version)
                self.assertEqual(offer()['download_version'], version)
                data = b'PK\x03\x04' + bytes(60000)
                payload = dict(version=version, data=base64.b64encode(data).decode())
                with self.assertRaises(ValueError):
                    harness_lan.call(phone, 'bundle_update', **payload, sha256='0' * 64)
                self.assertTrue(harness_lan.call(phone, 'bundle_update', **payload, sha256=hashlib.sha256(data).hexdigest()))
                self.assertEqual(offer()['available_version'], version)
                self.assertEqual((root / f'talkapp-harness-v{version}.zip').read_bytes(), data)
            finally:
                host.close()
                host.worker.join(4)

    def test_phone_commands_separate_questions_from_actions(self):
        for text in ('让电脑端跑一下测试', '请让电脑端的 Harness 帮忙编译，不要上传', '交给电脑：检查这个问题'):
            self.assertEqual(harness_collaboration.command(text), harness_collaboration.NAME)
        for text in ('电脑任务进度', '查一下电脑端任务结果', 'Harness 做完了吗？'):
            self.assertEqual(harness_collaboration.command(text), harness_collaboration.STATUS_NAME)
        for text in ('不要让电脑端运行', '让电脑端干活是什么意思？', '比如“让电脑端写代码”', '让电脑端运行可以吗', '继续'):
            self.assertIsNone(harness_collaboration.command(text))

    def test_delegation_does_not_report_previous_result_while_queued(self):
        address = lan_pairing.local_address()
        if not address:
            self.skipTest('No private IPv4 interface')
        sent, accepted = [], []
        def request(method, path, body=None):
            if path == '/api/session/ses_test':
                return {'id': 'ses_test', 'location': {'directory': str(root)}, 'model': {'id': 'astra'}}
            if path.endswith('/inbox'):
                return [{'id': 'msg_' + 'a' * 32}]
            if path.endswith('/prompt'):
                self.assertEqual(path, '/api/session/ses_test/prompt')
                self.assertEqual(body['delivery'], 'queue')
                sent.append(body['text'])
                return {'id': body['id']}
            if '/message?' in path:
                key = 'new' if ready[0] else 'old'
                return [{'type': 'assistant', 'content': [{'type': 'text', 'text': 'desktop only'}]},
                        {'type': 'user', 'id': 'desktop'}, {'type': 'idle', 'outcome': 'succeeded'},
                        {'type': 'assistant', 'model': {'id': 'sol'}, 'content': [{'type': 'text', 'text': key + ' result'}]},
                        {'type': 'user', 'id': 'msg_' + 'a' * 32 if ready[0] else key}]
            if path.endswith('/permission'):
                return []
            return {'outcome': 'succeeded'}
        ready = [False]
        from threading import Event
        cancel = Event()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            phone = root / 'phone'
            phone.mkdir()
            host = harness_lan.HarnessHost(root, address, root, port=0, request=request)
            try:
                target = (phone, 'b' * 32)
                harness_lan.pair(phone, host.invitation())
                self.assertIn('接管手机委派', harness_collaboration.check(*target)['answer'])
                harness_lan.bind_session(root, root, 'ses_test', request)
                with patch.object(cancel, 'wait', return_value=True):
                    result = harness_collaboration.delegate(*target, {'task': '编译，不上传'}, cancel,
                        observed=(1, [['user', '项目背景']]), request_id='a' * 32, accepted=accepted.append)
                self.assertTrue(accepted)
                self.assertIn('已提交', result['status'])
                self.assertNotIn('old result', str(harness_collaboration.check(*target)))
                self.assertIn('不提交新任务', harness_collaboration.delegate(*target, {'task': '重复'}, cancel)['status'])
                ready[0] = True
                result = harness_collaboration.check(*target)
                self.assertEqual(result['status'], '已完成')
                self.assertIn('new result', result['answer'])
                self.assertIn('实际回复模型：sol', result['answer'])
                self.assertNotIn('desktop only', result['answer'])
                self.assertEqual(len(sent), 1)
                self.assertIn('编译，不上传', sent[0])
                self.assertIn('项目背景', sent[0])
                host.deliver_pending()
                scopes = []
                self.assertTrue(harness_lan.configure(phone, inbox=True, pending_scopes=scopes))
                self.assertEqual(scopes, [target[1]])
                batch = harness_lan.call(phone, 'inbox', scope=target[1], after=0)
                self.assertEqual(len(batch), 1)
                self.assertIn('new result', batch[0]['text'])
                self.assertNotIn('desktop only', batch[0]['text'])
            finally:
                host.close()
                host.worker.join(4)

    def test_reverse_delivery_survives_restart_and_replay_without_model_calls(self):
        address = lan_pairing.local_address()
        if not address:
            self.skipTest('No private IPv4 interface')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            phone = root / 'phone'
            phone.mkdir()
            a, b = 'a' * 32, 'b' * 32
            host = harness_lan.HarnessHost(root, address, root, port=0, request=lambda *_: {})
            port = host.port
            try:
                harness_lan.pair(phone, host.invitation())
                self.assertTrue(harness_lan.configure(phone, inbox=True))
                self.assertTrue(harness_collaboration.observe(phone, a, 1, [['user', 'debug']]))
                with self.assertRaises(ValueError):
                    harness_events.enqueue(root, root, b, 'debug', 'wrong scope')
                mid = harness_events.enqueue(root, root, a, 'completed', '作业完成了')
            finally:
                host.close()
                host.worker.join(4)

            def unexpected_request(*_):
                self.fail('Delivery called OpenCode')

            host = harness_lan.HarnessHost(root, address, root, port=port, request=unexpected_request)
            try:
                self.assertEqual(harness_lan.call(phone, 'inbox', scope=b, after=0), [])
                batch = harness_lan.call(phone, 'inbox', scope=a, after=0)
                self.assertEqual([event['id'] for event in batch], [mid])
                self.assertEqual(harness_lan.call(phone, 'inbox', scope=a, after=0), batch)
                db = sqlite3.connect(':memory:')
                try:
                    self.assertEqual(len(harness_events.receive(db, a, batch)), 1)
                    self.assertEqual(harness_events.receive(db, a, batch), [])
                    after = harness_events.phone_inbox(db, scope=a)
                finally:
                    db.close()
                self.assertEqual(harness_lan.call(phone, 'inbox', scope=a, after=after), [])
                self.assertEqual(harness_lan.call(phone, 'inbox', scope=a, after=0), [])
            finally:
                host.close()
                host.worker.join(4)

    def test_snapshot_keeps_error_without_reply_and_prioritizes_it_over_long_text(self):
        error = '等待模型接口响应超时，请稍后重试'
        failed = {'role': 'assistant', 'state': 'failed', 'text': '', 'error': error,
                  'image': 'data:image/jpeg;base64,AAAA'}
        self.assertEqual(harness_collaboration.snapshot([failed]), [['assistant', '【TalkApp 报错】' + error]])
        path = [{'role': 'user', 'state': 'complete', 'text': '问题' * 1000}] * 25
        path += [dict(failed, text='部分回答' * 1000)]
        rows = harness_collaboration.snapshot(path)
        self.assertTrue(rows[-1][1].startswith('部分回答'))
        self.assertTrue(rows[-1][1].endswith('【TalkApp 报错】' + error))
        self.assertLessEqual(len(rows[-1][1].encode('utf-8')), 1600)
        self.assertLessEqual(sum(len(text.encode('utf-8')) for _, text in rows), 5600)
        self.assertEqual(harness_collaboration.snapshot([dict(failed, state='generating')]), [])

    def test_configure_accepts_unwrapped_opencode_info(self):
        address = lan_pairing.local_address()
        if not address:
            self.skipTest('No private IPv4 interface')
        with tempfile.TemporaryDirectory() as tmp, \
                patch('talkapp.opencode_tasks.executable', return_value='opencode'), \
                patch('talkapp.opencode_tasks.api', return_value={'version': '2.4.2'}) as api:
            root = Path(tmp)
            phone = root / 'phone'
            phone.mkdir()
            host = harness_lan.HarnessHost(root, address, root, port=0)
            try:
                harness_lan.pair(phone, host.invitation())
                harness_lan.configure(phone)
                rows = harness_collaboration.snapshot([{'role': 'assistant', 'state': 'failed', 'text': '', 'error': '模型响应接收超时'}])
                self.assertIs(harness_collaboration.observe(phone, 'a' * 32, 1, rows), True)
                saved = lan_pairing._load(root / f"chat-{'a' * 32}.json")
                self.assertEqual(saved['observed'], [['assistant', '【TalkApp 报错】模型响应接收超时']])
                api.assert_called_once_with('opencode', 'get', '/api/info', None, timeout=8)
            finally:
                host.close()
                host.worker.join(4)

    def test_phone_conversation_scopes_are_separate(self):
        self.assertEqual(harness_collaboration.scope('phone', 1), harness_collaboration.scope('phone', 1))
        self.assertNotEqual(harness_collaboration.scope('phone', 1), harness_collaboration.scope('phone', 2))
        self.assertNotEqual(harness_collaboration.scope('phone', 1), harness_collaboration.scope('other', 1))

    def test_authenticated_chat_reuses_session_and_does_not_repeat_ambiguous_send(self):
        address = lan_pairing.local_address()
        if not address:
            self.skipTest('No private IPv4 interface')
        calls = []

        def request(method, path, body=None):
            calls.append((method, path, body))
            if path == '/api/session':
                return {'id': 'ses_test'}
            if path.endswith('/prompt'):
                if body['text'] == 'ambiguous':
                    raise OSError('lost response')
                return {}
            if path.endswith('/permission'):
                return [{'id': 'perm_test', 'sessionID': 'ses_test', 'permission': 'test'}]
            if path.endswith('/reply'):
                return {}
            return [{'type': 'user', 'text': 'test'}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('host', 'phone', 'unknown'):
                (root / name).mkdir()
            host = harness_lan.HarnessHost(root / 'host', address, root, port=0, request=request)
            try:
                phone = root / 'phone'
                code = host.invitation()
                with self.assertRaises(ValueError):
                    validate_invitation(code, lan_pairing.PREFIX)
                harness_lan.pair(phone, validate_invitation(code, harness_lan.PREFIX))
                with self.assertRaises(ValueError):
                    harness_lan.pair(root / 'unknown', code)
                scope = 'c' * 32
                with self.assertRaises(ValueError):
                    harness_lan.call(phone, 'read', scope=scope)
                self.assertFalse(harness_lan.call(phone, 'configure', manifest={'protocol': 99})['configured'])
                harness_lan.configure(phone)
                harness_lan.configure(phone)
                self.assertEqual(calls, [('get', '/api/info', None)])
                self.assertIs(harness_lan.call(phone, 'observe', scope=scope, revision=2,
                                               rows=[['user', '背景']]), True)
                harness_lan.call(phone, 'observe', scope=scope, revision=1, rows=[['user', '过时背景']])
                self.assertEqual(lan_pairing._load(root / 'host' / f'chat-{scope}.json')['observed'], [['user', '背景']])
                self.assertEqual(calls, [('get', '/api/info', None)])
                self.assertIs(harness_lan.call(phone, 'send', id='a' * 32, text='test'), True)
                self.assertIs(harness_lan.call(phone, 'send', id='a' * 32, text='test'), True)
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        harness_lan.call(phone, 'send', id='b' * 32, text='ambiguous')
                self.assertEqual(harness_lan.call(phone, 'read')['lines'], [['我', 'test']])
                with self.assertRaises(ValueError):
                    harness_lan.call(phone, 'decision', request_id='other', decision='once')
                self.assertIs(harness_lan.call(phone, 'decision', request_id='perm_test', decision='reject'), True)
                self.assertEqual([path for method, path, _ in calls if method == 'post'],
                                 ['/api/session', '/api/session/ses_test/prompt', '/api/session/ses_test/prompt',
                                  '/api/session/ses_test/permission/perm_test/reply'])
                host.forget()
                with self.assertRaises(ValueError):
                    harness_lan.call(phone, 'read')
            finally:
                host.close()
                host.worker.join(4)
