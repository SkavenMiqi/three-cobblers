import unittest
from talkapp.storage import History
from talkapp.memory import parse_facts


class LongMemoryTests(unittest.TestCase):
    def setUp(self):
        self.h = History(':memory:')

    def tearDown(self):
        self.h.close()

    def turn(self, text, project_id=None):
        chat = self.h.create(project_id=project_id)
        user = self.h.append(chat, 'user', text)
        self.h.append(chat, 'assistant', '好的')
        job = next(item for item in self.h.memory_jobs() if item['source_id'] == user)
        return chat, user, job

    def fact(self, text, operation='set', category='user', key='residence'):
        return {'category': category, 'key': key, 'text': text, 'operation': operation}

    def test_cross_session_correction_forgetting_and_source_deletion(self):
        first, _, job = self.turn('我住北京')
        self.h.apply_memory(job, [self.fact('用户住北京')])
        second, _, new = self.turn('我现在搬到上海了')
        self.h.apply_memory(new, [self.fact('用户住上海')])
        current = self.h.create()
        self.assertEqual([v['text'] for v in self.h.long_memories(current)], ['用户住上海'])
        third, _, forget = self.turn('忘记我的住址')
        self.h.apply_memory(forget, [self.fact('', 'forget')])
        self.assertEqual(self.h.long_memories(current), [])
        self.h.delete(third)
        self.assertEqual(self.h.long_memories(current)[0]['text'], '用户住上海')
        self.h.delete(second)
        self.assertEqual(self.h.long_memories(current)[0]['text'], '用户住北京')

    def test_processed_once_and_branch_changes_exclude_abandoned_fact(self):
        chat, user, job = self.turn('喜欢简洁')
        self.h.apply_memory(job, [self.fact('喜欢简洁', key='style')])
        self.assertEqual(self.h.memory_jobs(), [])
        self.h.append(chat, 'user', '另一分支', parent=None)
        self.assertEqual(self.h.long_memories(self.h.create()), [])
        self.h.select(user)
        self.assertEqual(self.h.long_memories(chat)[0]['text'], '喜欢简洁')

    def test_backfill_cannot_resurrect_an_older_correction_or_forgotten_source(self):
        from talkapp.memory import retrieve
        _, _, first = self.turn('我的仪表是 UT139C')
        _, _, last = self.turn('我的仪表改成 UT61E')
        self.assertEqual(self.h.memory_jobs(limit=1), [last])
        self.h.apply_memory(last, [self.fact('仪表 UT61E', key='meter')])
        self.h.apply_memory(first, [self.fact('仪表 UT139C', key='meter')])
        current = self.h.create()
        self.assertFalse(retrieve(self.h, 'UT139C', current))
        self.assertTrue(retrieve(self.h, 'UT61E', current))
        item, = self.h.long_memories(current)
        self.h.edit_long_memory(item['id'], None)
        self.assertFalse(retrieve(self.h, 'UT61E', current))
        self.assertFalse(self.h.long_memories(current))

    def test_budget_prioritizes_relevant_project_over_unrelated_profile(self):
        chat, _, job = self.turn('项目电源用 5V，我喜欢简洁回答')
        self.h.apply_memory(job, [self.fact('喜欢简洁回答', key='style'),
                                  self.fact('电源用 5V', key='v', category='project')])
        self.assertEqual(self.h.long_memories(chat, '电源', budget=12)[0]['key'], 'v')

    def test_project_facts_scoped_user_profile_global(self):
        chat, _, job = self.turn('我在做项目A，喜欢例子')
        self.h.apply_memory(job, [self.fact('项目A使用Python', category='project', key='language'),
                                  self.fact('喜欢例子', key='style')])
        other = self.h.create()
        self.assertEqual(len(self.h.long_memories(other)), 1)
        same = self.h.create(project_id=self.h.project(chat)['id'])
        self.assertEqual(len(self.h.long_memories(same)), 2)

    def test_invalid_json_is_not_successful_empty_extraction(self):
        with self.assertRaises(ValueError):
            parse_facts('I cannot return JSON')
        self.assertEqual(parse_facts('[]'), [])
        chat, _, job = self.turn('你好')
        self.h.apply_memory(job, [])
        self.assertEqual(self.h.memory_jobs(), [])
        self.h.delete(chat)
        self.assertFalse(self.h.apply_memory(job, [self.fact('迟到结果')]))

    def test_archive_wakes_only_on_relevant_use_and_core_survives(self):
        chat, user, job = self.turn('喜欢短句，用过 UT139C')
        self.h.apply_memory(job, [dict(self.fact('喜欢短句', key='style'), priority='core'),
                                  self.fact('仪表 UT139C', key='meter')])
        with self.h.db:
            self.h.db.execute("UPDATE messages SET created=datetime('now','-120 days') WHERE id=?", (user,))
        self.assertEqual([m['key'] for m in self.h.long_memories(chat, '你好', mode='轻量')], ['style'])
        self.assertEqual([m['key'] for m in self.h.long_memories(chat, '天气', mode='日常')], ['style'])
        matches = self.h.long_memories(chat, 'UT139C', mode='回溯')
        self.assertEqual(matches[0]['layer'], '归档')
        self.h.touch_memories(matches)
        items = {m['key']: m for m in self.h.long_memories(chat)}
        self.assertEqual(items['meter']['layer'], '活跃')
        self.assertEqual(items['style']['uses'], 0)

    def test_ai_merge_is_scoped_and_reversible(self):
        from talkapp.memory import merge_facts
        chat, _, first = self.turn('偏好先看例子，语言要简洁')
        self.h.apply_memory(first, [self.fact('先看例子', key='style'), self.fact('语言简洁', key='tone'),
                                    self.fact('项目调试记录', category='project', key='tone')])
        other, _, next_job = self.turn('喜欢简短示例')
        facts = parse_facts('[{"category":"user","key":"style","text":"喜欢简短示例","priority":"core","merge_keys":["tone","unknown"]}]')
        merged = merge_facts(facts, self.h.long_memories(other, confirmed=False))
        self.assertEqual(len(merged), 2)
        self.h.apply_memory(next_job, merged)
        self.assertEqual({m['text'] for m in self.h.long_memories(chat)}, {'喜欢简短示例', '项目调试记录'})
        self.h.delete(other)
        self.assertEqual(len(self.h.long_memories(chat)), 3)

    def test_budget_varies_without_changing_user_settings(self):
        from talkapp.storage import Config
        from talkapp.memory import memory_plan
        config = Config(context_tokens=22000, max_output_tokens=4000)
        plans = [memory_plan(t, config) for t in ('你好', '电阻的作用', '继续', '还记得上次测量的值吗')]
        self.assertEqual(plans[0].history, 0)
        self.assertTrue(all(a.history < b.history and a.facts < b.facts for a,b in zip(plans, plans[1:])))
        self.assertEqual((config.context_tokens,config.max_output_tokens), (22000,4000))

    def test_fact_index_cannot_revive_an_outdated_match(self):
        old, _, job = self.turn('仪表 UT139C')
        self.h.apply_memory(job, [self.fact('仪表 UT139C', key='meter_model', category='fact')])
        while self.h.index_batch(self.h.db):
            pass
        self.assertTrue(self.h.long_memories(old, 'UT139C', mode='日常'))
        new, _, job = self.turn('仪表更换为 UT61E')
        self.h.apply_memory(job, [self.fact('仪表 UT61E', key='meter-model', category='fact')])
        self.assertFalse(self.h.long_memories(new, 'UT139C', mode='回溯'))
        while self.h.index_batch(self.h.db):
            pass
        self.assertFalse(self.h.long_memories(new, 'UT139C', mode='回溯'))
        self.assertEqual(self.h.long_memories(new, 'UT61E', mode='回溯')[0]['text'], '仪表 UT61E')
        self.h.delete(new)
        self.assertTrue(self.h.long_memories(old, 'UT139C', mode='回溯'))
