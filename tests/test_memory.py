import unittest

from talkapp.storage import History
from talkapp.memory import retrieve, supplement, parse_candidates, recall_query, recall_variants


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.h = History(':memory:')
        self.old = self.h.create()
        self.user = self.h.append(self.old, 'user', '我正在学习Python，想做安卓聊天软件')
        self.h.append(self.old, 'assistant', '可以从Python界面和安卓打包开始')
        self.new = self.h.create()

    def tearDown(self):
        self.h.close()

    def test_confirmation_required_and_rejection_not_reproposed(self):
        self.h.propose_memory('用户正在学习Python', self.user)
        self.assertEqual(self.h.memories('accepted'), [])
        candidate = self.h.memories('pending')[0]
        self.h.update_memory(candidate['id'], 'accepted')
        self.assertIn('学习Python', supplement(self.h.memories('accepted'), []))
        self.h.forget_memory(candidate['id'])
        self.h.propose_memory('用户正在学习Python', self.user)
        self.assertEqual(self.h.memories('pending'), [])
        self.assertEqual(self.h.memories('accepted'), [])

    def test_cross_chat_retrieval_has_source_and_excludes_current(self):
        values = retrieve(self.h, '上次Python安卓软件讨论的方案', self.new)
        self.assertEqual(values[0]['chat_id'], self.old)
        self.assertEqual(values[0]['message_id'], self.user)
        self.assertIn('[历史1]', supplement([], values))
        self.assertEqual(retrieve(self.h, 'Python安卓软件', self.old), [])

    def test_abandoned_branches_are_not_retrieved(self):
        self.h.append(self.old, 'user', '周末去公园散步', parent=None)
        self.assertEqual(retrieve(self.h, 'Python安卓软件', self.new), [])

    def test_index_backfill_voice_change_and_delete(self):
        h = self.h
        voice = h.append(self.old, 'user', '（语音消息）')
        h.append(self.old, 'assistant', '已记录')
        with h.db:
            h.db.execute('INSERT INTO audio_parses VALUES (?,?,?)', (voice, '仪表 UT139C', 'test'))
        initial = retrieve(h, 'UT139C', self.new)
        while h.index_batch(h.db, 1):
            self.assertEqual(retrieve(h, 'UT139C', self.new), initial)
        self.assertEqual(initial[0]['message_id'], voice)
        with h.db:
            h.db.execute('UPDATE audio_parses SET text=? WHERE message_id=?', ('仪表 UT61E', voice))
        self.assertFalse(retrieve(h, 'UT139C', self.new))
        self.assertTrue(retrieve(h, 'UT61E', self.new))
        h.index_batch(h.db)
        h.append(self.old, 'user', '新分支', parent=None)
        self.assertFalse(retrieve(h, 'UT61E', self.new))
        h.select(voice)
        self.assertTrue(retrieve(h, 'UT61E', self.new))
        h.delete(self.old)
        self.assertFalse(h.db.execute('SELECT 1 FROM recall_posting').fetchone())
        self.assertFalse(h.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_upgrade_persistent_db_preserves_originals(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'history.db'
            h = History(path)
            old, new = h.create(), h.create()
            h.append(old, 'user', '温湿度传感器')
            h.append(old, 'assistant', '使用 SHT31')
            h.db.executescript('DELETE FROM memory_branch; DELETE FROM recall_schema; DELETE FROM recall_pending;')
            h.close()
            h = History(path)
            self.assertEqual(h.index_batch(h.db), 2)
            h.close()
            h = History(path)
            self.assertEqual(h.index_batch(h.db), 0)
            self.assertIn('SHT31', retrieve(h, '温湿度', new)[0]['text'])
            h.close()

    def test_long_message_tail_and_cached_voice_are_recalled_together(self):
        user = self.h.append(self.old, 'user', '（语音消息）')
        with self.h.db:
            self.h.db.execute('INSERT INTO audio_parses VALUES (?,?,?)', (user, '我的仪表是 UT139C', 'parser'))
        self.h.append(self.old, 'assistant', '说明' * 2200 + 'UT139C 读数是 4.81 V')
        self.assertFalse(retrieve(self.h, 'UT139', self.new, automatic=True))
        found = retrieve(self.h, 'UT139C', self.new, automatic=True)
        self.assertEqual(found[0]['message_id'], user)
        for block in recall_variants(found, 2000, 'UT139C'):
            self.assertIn('我的仪表', block)
            self.assertIn('4.81 V', block)
        self.assertTrue(recall_variants(found, 2000, 'UT139C'))

    def test_continuation_finds_older_branch_evidence_not_recent_duplicates(self):
        self.h.append(self.old, 'user', '调光模块 LMX320 实测稳定')
        self.h.append(self.old, 'assistant', '已确认使用 D9')
        start = self.h.append(self.old, 'user', '调光模块 LMX320 下一阶段怎么做？')
        self.h.append(self.old, 'assistant', '开始采样')
        self.h.append(self.old, 'user', '继续')
        query = recall_query(self.h.path(self.old))
        found = retrieve(self.h, query, self.old, before=start, automatic=True)
        self.assertIn('D9', found[0]['text'])
        self.assertNotIn('开始采样', str(found))

    def test_temporary_chats_and_failed_turns_stay_out_of_recall(self):
        temp = self.h.create(temporary=True)
        self.assertEqual(retrieve(self.h, 'Python安卓软件', temp), [])
        self.h.append(temp, 'user', '仅供测试 XQ739')
        self.h.append(temp, 'assistant', '收到')
        self.h.append(self.old, 'user', 'XQ739')
        self.h.append(self.old, 'assistant', '不完整', state='failed')
        self.assertFalse(retrieve(self.h, 'XQ739', self.new))

    def test_bare_continue_in_new_chat_only_resumes_same_project(self):
        self.assertFalse(retrieve(self.h, '继续', self.new, automatic=True))
        same = self.h.create(project_id=self.h.project(self.old)['id'])
        result = retrieve(self.h, '继续', same, automatic=True)
        self.assertEqual([row['message_id'] for row in result], [self.user])

    def test_invalid_extraction_and_deleted_source(self):
        self.assertEqual(parse_candidates('not json'), [])
        self.assertEqual(parse_candidates('{"fact":"x"}'), [])
        self.assertEqual(parse_candidates('```json\n["喜欢举例说明", "喜欢举例说明"]\n```'), ['喜欢举例说明'])
        self.h.propose_memory('喜欢举例说明', self.user)
        self.h.delete(self.old)
        self.assertIsNone(self.h.memories()[0]['source_id'])
        self.h.propose_memory('已删除内容', self.user)
        self.assertEqual(len(self.h.memories()), 1)
