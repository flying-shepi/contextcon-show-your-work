import unittest

from src.meko_client import MekoClient
from src.audit import TraceLog, Auditor, Role


class TestAudit(unittest.TestCase):
    def setUp(self):
        self.c = MekoClient(mode='mock')
        self.log = TraceLog(self.c)
        self.aud = Auditor(self.log)

    def test_record_and_replay_chain(self):
        t = self.log.record(
            Role.EXECUTOR, 'exec-1', 'submit', 'revenue grew 47%', confidence=0.9
        )
        t2 = self.log.record(
            Role.AUDITOR, 'aud', 'audit', 'ok', parent_id=t.id
        )
        rep = self.log.replay(t2.id)
        self.assertGreaterEqual(len(rep.chain), 2)
        self.assertEqual(rep.chain[0].id, t.id)
        self.assertEqual(rep.chain[-1].id, t2.id)
        self.assertIn('revenue grew 47%', rep.timeline)

    def test_audit_claim_unapproved_without_evidence(self):
        v = self.aud.audit_claim('revenue grew 47%', [], [])
        self.assertFalse(v.approved)

    def test_audit_claim_approved_with_evidence(self):
        v = self.aud.audit_claim(
            'revenue grew 47%', ['evidence'], ['Q3 report']
        )
        self.assertTrue(v.approved)

    def test_lesson_escalation_severities(self):
        self.aud.record_lesson(
            'EXP-001', 'unverified numbers revenue report', 'cite sources'
        )
        q = 'revenue report numbers grew 52%'
        hits1 = self.aud.check_against_experience(q)
        self.assertEqual(hits1[0].severity, 'notice')
        hits2 = self.aud.check_against_experience(q)
        self.assertEqual(hits2[0].severity, 'warn')
        hits3 = self.aud.check_against_experience(q)
        self.assertEqual(hits3[0].severity, 'systemic')

    def test_search_memory_roundtrip(self):
        self.c.add_memory('revenue grew 47%', tags=['x'], agent='a')
        results = self.c.search_memory('revenue')
        self.assertIsInstance(results, list)
        self.assertTrue(results)
        self.assertIn('revenue', getattr(results[0], 'text', ''))

    def test_context_search_mock_flag(self):
        self.c.add_memory('revenue grew 47%', tags=['x'], agent='a')
        ctx = self.c.context_search('revenue')
        self.assertIsInstance(ctx, list)
        self.assertTrue(ctx)
        self.assertTrue(ctx[0].get('mock') is True)


if __name__ == '__main__':
    unittest.main()

class TestMemoryConflicts(unittest.TestCase):
    def setUp(self):
        self.c = MekoClient(mode='mock')
        self.log = TraceLog(self.c)
        self.aud = Auditor(self.log)

    def test_missing_context_memory_is_not_a_contradiction(self):
        self.c.add_memory(
            'User reported revenue grew by 47%; no period was specified.',
            ['revenue'], 'executor-1')
        v = self.aud.audit_claim('revenue grew 47%', 'Q3 report', ['Q3 finance report'],
                                 confidence=0.9, record=False)
        self.assertTrue(v.approved, v.reasons)

    def test_same_figure_denial_is_a_contradiction(self):
        self.c.add_memory('Revenue did not grow 47% in Q3.', ['revenue'], 'executor-1')
        v = self.aud.audit_claim('revenue grew 47%', 'Q3 report', ['Q3 finance report'],
                                 confidence=0.9, record=False)
        self.assertFalse(v.approved)
