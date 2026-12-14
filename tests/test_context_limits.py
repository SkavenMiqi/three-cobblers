import json
import unittest
from dataclasses import replace
from talkapp.storage import Config, History
from talkapp.context import compaction_slice, context_prompt, context_rows, estimate, fit_chat_context, fit_tool_round, interactive_config, limit_recent, node_cost, plan_context, project_summary_context, recent_chat_turns, request_budget, stable_chat_window, window_compaction, without_old_images
from talkapp.app_tools import INSTRUCTIONS, TOOLS, execute
from talkapp.client import messages_for_api
from talkapp.progress import is_continuation, request_context


class ContextLimitTests(unittest.TestCase):
    def test_request_drops_only_redundant_summarized_turns(self):
        nodes = [dict(id=n, role='user' if n % 2 else 'assistant') for n in range(1, 10)]
        self.assertEqual(recent_chat_turns(nodes, {'through_id': 4}), nodes[4:])
        self.assertEqual(recent_chat_turns(nodes, {'through_id': 2}), nodes[2:])
        self.assertEqual(recent_chat_turns(nodes, {'through_id': 1}), nodes)
        self.assertEqual(recent_chat_turns(nodes, {'through_id': 8}), nodes[4:])
        self.assertEqual(recent_chat_turns(nodes, None), nodes)

    def test_new_step_request_includes_overlapping_completed_detail_and_saved_summaries(self):
        history = History(':memory:')
        try:
            chat = history.create()
            root = history.append(chat, 'user', '学习电子')
            previous = history.append(chat, 'assistant', '已确认限流电路接法', parent=root)
            history.save_summary(chat, previous, '当前分支已量过 LED 正向电压', 'test')
            sibling = history.create()
            history.move_chat(sibling, history.project(chat)['id'])
            sibling_root = history.append(sibling, 'user', '对比电阻')
            sibling_reply = history.append(sibling, 'assistant', '已讨论额定功率', parent=sibling_root)
            history.save_summary(sibling, sibling_reply, '同项目已讨论电阻额定功率', 'test')
            unrelated = history.create()
            other_root = history.append(unrelated, 'user', '练习吉他')
            history.save_summary(unrelated, other_root, '其他项目不得混入', 'test')

            question = '下一步'
            leaf = history.append(chat, 'user', question, parent=previous)
            steps = [dict(id=n, title=f'步骤 {n}', detail='', done=n < 29, active=n == 29) for n in range(1, 36)]
            steps[26].update(title='LED 限流电路', detail='用 750 Ω 验证 LED 限流电路')
            steps[28].update(title='LED 电源变化', detail='沿用 LED 限流电路，比较不同电源电压')
            path = history.path(chat, leaf)
            config = interactive_config(Config())
            progress = request_context('学电子', steps, [], user_text=question)
            summary = context_prompt(Config(system_prompt=''), history.summary(chat, path)['text'])
            related = project_summary_context(history.project_summaries(chat))
            prompt, recent = fit_chat_context(path, config, '基础指令', priority=(progress, summary, related))
            wire = fit_tool_round(config, messages_for_api(context_rows(recent), prompt + INSTRUCTIONS, prepared=True), TOOLS)
            self.assertIn('用 750 Ω 验证 LED 限流电路', wire[0]['content'])
            self.assertIn('"number": 27', wire[0]['content'])
            self.assertIn('"done": true', wire[0]['content'])
            self.assertIn('比较不同电源电压', wire[0]['content'])
            self.assertIn('"next":', wire[0]['content'])
            self.assertNotIn('"steps_in_order"', wire[0]['content'])
            self.assertEqual(history.project_summaries(chat, query='吉他'), [])
            self.assertEqual(len(history.project_summaries(chat, query='电阻额定功率')), 1)
            self.assertIn('当前分支已量过', wire[0]['content'])
            self.assertIn('同项目已讨论', wire[0]['content'])
            self.assertNotIn('其他项目不得混入', wire[0]['content'])
            self.assertEqual(wire[-1]['content'], question)
            compact = request_context('学电子', steps, [], user_text=question, compact=True)
            prompt, _ = fit_chat_context(path, config, '基础指令', priority=(('旧' * 9000, compact), summary))
            self.assertIn('用 750 Ω 验证 LED 限流电路', prompt)
            self.assertIn('当前分支已量过', prompt)
        finally:
            history.close()

    def test_next_step_request_keeps_branch_progress_ahead_of_old_background(self):
        history = History(':memory:')
        try:
            chat = history.create()
            root = history.append(chat, 'user', '学 LED 电路')
            confirmed = history.append(chat, 'assistant', '限流电阻已验证', parent=root)
            alternate = history.append(chat, 'assistant', '另一分支做法', parent=root)
            history.save_progress_note(chat, confirmed, '测量', '用 750 Ω 实测验证')
            history.save_progress_note(chat, alternate, '测量', '另一分支结果')
            question = '明白，下一步'
            leaf = history.append(chat, 'user', question, parent=confirmed)
            history.merge_steps(chat, root, [{'title': f'待办 {i}', 'detail': ''} for i in range(15)]
                                + [{'title': '确认限流电阻', 'detail': ''}])
            steps = history.steps(chat)
            history.step_state(steps[-1]['id'], done=True)
            steps = history.steps(chat)
            self.assertNotIn('确认限流电阻', [step['title'] for step in sorted(steps, key=lambda s: (not s['active'], s['done']))[:12]])
            self.assertEqual(history.progress_notes(chat, question, leaf=leaf), [])
            continuing = is_continuation(question)
            self.assertTrue(continuing)
            self.assertTrue(is_continuation('这个我会，下一步'))
            self.assertTrue(is_continuation('这个之前才学了，下一步'))
            self.assertFalse(is_continuation('继续解释为什么限流'))
            notes = history.progress_notes(chat, question, leaf=leaf, recent=continuing)
            progress = request_context('学习 LED', steps, notes, continuing=continuing)
            config = interactive_config(Config(context_tokens=16000, max_output_tokens=2048))
            overhead = INSTRUCTIONS + json.dumps(TOOLS, ensure_ascii=False)
            last = history.path(chat, leaf)
            intervening = [{'role': 'user', 'text': '机器状态'}, {'role': 'assistant', 'text': '稳定'}]
            tail = last[:-1] + intervening + last[-1:]
            available = ((config.context_tokens - config.max_output_tokens) / 1.1
                         - estimate('基础指令' + overhead) - 512)
            older = {'role': 'user', 'text': '旧问题'}
            remaining = available - sum(node_cost(node) + 16 for node in [older, *tail])
            nodes = [older, {'role': 'assistant', 'text': '旧' * (int(remaining) // 2 - 30)}, *tail]
            _, baseline = fit_chat_context(nodes, config, '基础指令', overhead=overhead)
            prompt, recent = fit_chat_context(nodes, config, '基础指令', ('过时记录' * 1800,),
                                              overhead=overhead, preserve_window=True, priority=progress)
            wire = fit_tool_round(config, messages_for_api(context_rows(recent), prompt + INSTRUCTIONS, prepared=True), TOOLS)
            self.assertLess(len(recent), len(baseline))
            self.assertEqual(wire[-1]['content'], question)
            self.assertIn('限流电阻已验证', [msg['content'] for msg in wire])
            self.assertIn('确认限流电阻', wire[0]['content'])
            self.assertIn('750 Ω', wire[0]['content'])
            self.assertNotIn('另一分支结果', wire[0]['content'])
            self.assertNotIn('过时记录', wire[0]['content'])
        finally:
            history.close()

    def test_text_window_moves_in_batches_and_summary_waits_for_next_boundary(self):
        config = interactive_config(Config(max_output_tokens=2048))
        history = []
        saved = None
        first_ids = []
        compactions = []
        for turn in range(1, 31):
            history.append(dict(id=2 * turn - 1, role='user', text='问题' * 100))
            window = stable_chat_window(history, config, overhead=INSTRUCTIONS)
            first_ids.append(window[0]['id'])
            old = window_compaction(history, window, saved)
            if old:
                batch, through = compaction_slice(old, config, recent_first=True)
                self.assertTrue(batch)
                self.assertEqual(through, old[-1]['id'])
                saved = {'through_id': through}
                compactions.append(turn)
            history.append(dict(id=2 * turn, role='assistant', text='回答' * 100))
        self.assertTrue(compactions)
        self.assertEqual(compactions, [i + 1 for i in range(1, len(first_ids)) if first_ids[i] != first_ids[i - 1]])
        self.assertTrue(all(b - a > 1 for a, b in zip(compactions, compactions[1:])))
        self.assertTrue(all(b - a > 2 for a, b in zip(first_ids, first_ids[1:]) if a != b))

    def test_current_chat_recall_is_pinned_to_reply_branch(self):
        history = History(':memory:')
        try:
            chat = history.create()
            root = history.append(chat, 'user', '开始项目')
            correct = history.append(chat, 'assistant', '调光成功，使用 D9', parent=root)
            followup = history.append(chat, 'user', '继续', parent=correct)
            reply = history.append(chat, 'assistant', '', parent=followup, state='generating')
            history.append(chat, 'assistant', '调光失败，使用 D6', parent=root)
            sources = execute(history, chat, 'search_current_chat', {'query': '调光'}, leaf=reply)['sources']
            self.assertEqual([row['message_id'] for row in sources], [correct])
        finally:
            history.close()

    def test_progress_followup_keeps_recent_confirmation_without_resending_photos(self):
        config = interactive_config(Config(max_output_tokens=8000))
        images = ['data:image/png;base64,AAAA'] * 3
        path = [dict(id=1, role='user', text='准备用旋钮调光', state='complete'),
                dict(id=2, role='assistant', text='烧录后观察 LED', state='complete'),
                dict(id=3, role='user', text='成功了', image=images, state='complete'),
                dict(id=4, role='assistant', text='旋转电位器时亮度改变，调光成功。', state='complete'),
                dict(id=5, role='user', text='确认进度吧，然后开始下一条', state='complete')]
        plan = plan_context(without_old_images(path), config)
        _, recent = fit_chat_context(plan.recent, config, '基础指令', ('旧背景' * 1350,),
                                     overhead=INSTRUCTIONS + json.dumps(TOOLS, ensure_ascii=False))
        self.assertIn(4, [node['id'] for node in recent])
        self.assertFalse(next(node for node in recent if node['id'] == 3).get('image'))
        self.assertEqual(path[2]['image'], images)

    def test_background_is_skipped_without_dropping_current_photo(self):
        config = interactive_config(Config(context_tokens=16000, max_output_tokens=8000))
        photo = {'role': 'user', 'text': '看这张图', 'image': 'data:image/png;base64,AAAA'}
        nodes = [{'role': 'user', 'text': '旧' * 6000}, photo]
        prompt, recent = fit_chat_context(nodes, config, '基础指令', ('不相关' * 4000, '\n相关摘要'),
                                          overhead=INSTRUCTIONS + json.dumps(TOOLS, ensure_ascii=False))
        self.assertEqual(prompt, '基础指令\n相关摘要')
        self.assertEqual(recent, [photo])
        self.assertEqual(len(nodes), 2)

    def test_short_photo_question_fits_with_large_saved_output_reserve(self):
        config = Config(context_tokens=16000, model_context_limit=16000, max_output_tokens=8000)
        photo = {'role': 'user', 'text': '这张照片里是什么？', 'image': 'data:image/png;base64,AAAA'}
        prompt = '背景' * 1125
        wire_config = interactive_config(replace(config, max_output_tokens=512))
        recent = limit_recent([photo], wire_config, prefix=prompt + INSTRUCTIONS + json.dumps(TOOLS, ensure_ascii=False))
        messages = messages_for_api(context_rows(recent), prompt + INSTRUCTIONS, prepared=True)
        wire = fit_tool_round(wire_config, messages, TOOLS)
        self.assertEqual(wire[-1]['content'][0]['text'], photo['text'])
        self.assertEqual(wire[-1]['content'][1]['type'], 'image_url')
        self.assertEqual(wire_config.context_tokens, 16000)
        self.assertEqual(config.max_output_tokens, 8000)

    def test_tool_round_trims_old_turns_and_result_without_losing_protocol(self):
        config = Config(context_tokens=4000, max_output_tokens=512)
        messages = [{'role': 'system', 'content': '指令'}, {'role': 'user', 'content': '旧' * 1300},
                    {'role': 'assistant', 'content': '旧回复'}, {'role': 'user', 'content': '当前问题'},
                    {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'c1'}]},
                    {'role': 'tool', 'tool_call_id': 'c1', 'content': '结果' * 4000}]
        wire = fit_tool_round(config, messages, None)
        self.assertEqual(wire[1]['content'], messages[1]['content'])
        self.assertEqual(wire[3]['content'], '当前问题')
        self.assertEqual(wire[-1]['tool_call_id'], 'c1')
        self.assertLess(len(wire[-1]['content']), len(messages[-1]['content']))
        request_budget(config, wire)

    def test_chat_budget_honors_saved_settings_and_model_window(self):
        self.assertEqual(interactive_config(Config()).context_tokens, 16000)
        config = Config(context_tokens=64000, model_context_limit=64000, max_output_tokens=30000)
        wire = interactive_config(config)
        self.assertEqual((wire.context_tokens, wire.max_output_tokens), (64000, 30000))
        photo = {'role': 'user', 'text': '可以从14开始往后做', 'image': ['data:image/png;base64,AAAA'] * 4}
        prompt = '背景' * 1000
        overhead = INSTRUCTIONS + json.dumps(TOOLS, ensure_ascii=False)
        _, recent = fit_chat_context([photo], wire, prompt, overhead=overhead)
        messages = messages_for_api(context_rows(recent), prompt + INSTRUCTIONS, prepared=True)
        outgoing = fit_tool_round(wire, messages, TOOLS)
        self.assertEqual(sum(p['type'] == 'image_url' for p in outgoing[-1]['content']), 4)
        self.assertEqual(interactive_config(replace(config, model_context_limit=48000)).context_tokens, 48000)

    def test_tool_follow_up_can_reduce_output_reserve_without_changing_settings(self):
        from talkapp.context import prepare_tool_round
        config = Config(context_tokens=4000, max_output_tokens=2200)
        messages = [{'role': 'system', 'content': '背景' * 350}, {'role': 'user', 'content': '当前问题'},
                    {'role': 'assistant', 'content': '检索说明' * 33, 'tool_calls': [{'id': 'web'}]},
                    {'role': 'tool', 'tool_call_id': 'web', 'content': '结果' * 10}]
        request_budget(config, messages[:2])
        with self.assertRaisesRegex(ValueError, '超出上下文预算'):
            fit_tool_round(config, messages, None)
        used_config, wire = prepare_tool_round(config, messages, None)
        self.assertEqual(used_config.max_output_tokens, 512)
        self.assertEqual(config.max_output_tokens, 2200)
        self.assertEqual(wire, messages)
        request_budget(used_config, wire)

    def test_large_history_compaction_keeps_each_batch_bounded(self):
        config = Config(api_key='test', context_tokens=400000, model_context_limit=400000)
        path = [{'id': i, 'role': 'user' if i % 2 else 'assistant', 'state': 'complete', 'text': '甲' * 4000}
                for i in range(1, 18)] + [{'id': 18, 'role': 'user', 'text': '继续'}]
        self.assertFalse(plan_context(path, config).compress)
        batch, _ = compaction_slice(path, config)
        self.assertEqual(len(batch), 1)

    def test_one_compaction_request_per_turn_with_no_skipped_checkpoint(self):
        config = Config(api_key='test', context_tokens=16000)
        nodes = [{'id': i, 'role': 'user', 'text': '甲' * 1200} for i in range(1, 9)]
        batch, through = compaction_slice(nodes, config)
        self.assertEqual(through, 1)
        self.assertEqual(len(batch), 1)
        self.assertEqual(compaction_slice(nodes[through:], config)[1], 2)

    def test_200k_compaction_retains_recent_and_reuses_saved_summary(self):
        config = Config(api_key='test', context_tokens=400000, model_context_limit=400000)
        path = [{'id': i, 'role': 'user' if i % 2 else 'assistant', 'state': 'complete', 'text': '旧' * 10000}
                for i in range(1, 12)]
        self.assertFalse(plan_context(path[:9], config).compress)
        plan = plan_context(path, config)
        self.assertTrue(plan.compress)
        self.assertEqual(plan.recent[-1]['id'], 11)
        self.assertFalse(plan_context(path, config, {'through_id': plan.compress[-1]['id'], 'text': '摘要'}).compress)
        self.assertTrue(plan_context(path[:5], config, force=True).compress)

    def test_tool_traffic_and_output_reserved_each_round(self):
        config = Config(api_key='test', context_tokens=4000, max_output_tokens=1000)
        messages = [{'role': 'user', 'content': '你好'}]
        self.assertLess(request_budget(config, messages), 100)
        messages.append({'role': 'tool', 'content': '结果' * 1000})
        with self.assertRaises(ValueError):
            request_budget(config, messages)

    def test_hard_limit_wins_over_soft_budget(self):
        config = Config(api_key='test', context_tokens=272000, model_context_limit=4000, max_output_tokens=1000)
        with self.assertRaises(ValueError):
            request_budget(config, [{'role': 'user', 'content': '长' * 2000}])

    def test_400k_budget_accepts_request_above_200k_and_reserves_output(self):
        config = Config(api_key='test', context_tokens=400000, model_context_limit=400000)
        config.validate()
        self.assertGreater(request_budget(config, [{'role': 'user', 'content': '长' * 110000}]), 200000)
        with self.assertRaises(ValueError):
            request_budget(config, [{'role': 'user', 'content': '长' * 185000}])

    def test_draft_is_per_chat_and_deleted_with_chat(self):
        history = History(':memory:')
        try:
            first, second = history.create(), history.create()
            history.save_draft(first, '还没发送的消息')
            self.assertEqual(history.draft(second), '')
            self.assertEqual(history.draft(first), '还没发送的消息')
            history.delete(first)
            self.assertEqual(history.draft(first), '')
        finally:
            history.close()
