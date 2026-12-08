"""Offline regression for outcomes, archive restoration and execution gates."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ['VORI_VERIFY'] = '0'


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, VORI_HOME=self.tmp.name)
        self.env.start()
        from vori import work
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter
        self.vault = bootstrap.start(skip_lock=True).vault
        index = Index.load_or_rebuild(self.vault)
        self.writer = VaultWriter(self.vault, index=index, content_lint=secrets.lint_content)
        self.work = work.Work(vault=self.vault, writer=self.writer, index=index)
        self.work.product_create(name='Relay')
        self.work.project_create(name='Delivery', product='relay', problem='Original prose; design.md:919 stays here.')
        self.work.section_write(scope='projects/delivery', file='tasks.md', content='- [ ] First ^0123456789ab\n- [x] Second ^abcdef012345\n')
        work.set_current(self.work)

    def tearDown(self):
        from vori import work
        work.set_current(None)
        self.env.stop()
        self.tmp.cleanup()

    def test_outcomes_keep_files_and_tickback_does_not_reopen(self):
        self.work.set_active('delivery')
        before = self.vault.read('projects/delivery/tasks.md')
        problem = self.work.project('delivery')['problem']
        self.assertTrue(self.work.project_status(slug='delivery', status='complete')[0])
        self.assertEqual(self.work.active(), '')
        self.assertEqual(self.work._local()['active_project'], '')
        self.assertEqual(self.work.product('relay')['projects_open'], 0)
        self.assertEqual(self.work.project('delivery')['problem'], problem)
        self.assertEqual(self.vault.read('projects/delivery/tasks.md'), before)
        self.assertFalse(self.work.set_active('delivery')[0])
        self.assertIn('reopen', self.work.bind_task_line('delivery', task_line_id='0123456789ab')[1])
        self.assertTrue(self.work.tick_task('delivery', 'renamed', task_line_id='0123456789ab'))
        self.assertEqual(self.work.project('delivery')['status'], 'complete')
        self.assertTrue(self.work.tick_task('delivery', '', task_line_id='0123456789ab', done=False))
        self.assertTrue(self.work.project_status(slug='delivery', status='active')[0])
        self.assertEqual(self.work.product('relay')['projects_open'], 1)
        self.assertEqual(self.work.active(), '')
        self.assertEqual(self.vault.read('projects/delivery/tasks.md'), before)
        self.assertEqual(self.work.bind_task_line('delivery', task_line_id='0123456789ab'), ('0123456789ab', ''))

    def test_archive_restores_each_outcome_idempotently(self):
        for status in ('active', 'complete', 'cancelled'):
            self.work.project_status(slug='delivery', status=status)
            self.assertTrue(self.work.archive(scope='projects/delivery')[0])
            self.work.archive(scope='projects/delivery')
            p = self.work.project('delivery')
            self.assertEqual((p['status'], p['archived_from']), ('archived', status))
            self.work.archive(scope='projects/delivery', archived=False)
            self.work.archive(scope='projects/delivery', archived=False)
            self.assertEqual(self.work.project('delivery')['status'], status)
            self.assertNotIn('archived_from', self.vault.read_frontmatter('projects/delivery/project.md')[0])

    def test_legacy_read_only_and_stale_pointer(self):
        from vori.work import render_project
        for status in ('active', 'archived'):
            text = render_project(name='Delivery', slug='delivery', status=status, problem='Unchanged legacy note.')
            self.work.section_write(scope='projects/delivery', file='project.md', content=text)
            self.work._save_local({'active_project': 'delivery'})
            self.assertEqual(self.work.project('delivery')['status'], status)
            self.assertEqual(self.work.active(), 'delivery' if status == 'active' else '')
            self.assertEqual(self.vault.read('projects/delivery/project.md'), text)
        self.work.archive(scope='projects/delivery', archived=False)
        self.assertEqual(self.work.project('delivery')['status'], 'active')

    def test_delete_clears_persisted_pointer_after_note_is_gone(self):
        self.work.set_active('delivery')
        self.assertTrue(self.work.delete(scope='projects/delivery')[0])
        self.assertEqual(self.work._local()['active_project'], '')

    def test_ids_and_registry_refusals(self):
        from vori.state.registry import Registry, HandlerError
        from vori.work import register
        reg = Registry()
        register(reg, self.work, review_open=lambda *_: (True, 'review'))
        reg.run_command('project_status', {'slug': 'delivery', 'status': 'cancelled'})
        self.assertEqual(self.work.project('delivery')['status'], 'cancelled')
        for params in ({'slug': 'Delivery', 'status': 'complete'}, {'slug': '../other', 'status': 'complete'}, {'slug': 'missing', 'status': 'active'}, {'slug': 'delivery', 'status': 'done'}):
            with self.assertRaises(HandlerError):
                reg.run_command('project_status', params)
        with self.assertRaises(HandlerError):
            reg.run_command('stage_review', {'project': 'delivery', 'stage': 'tasks'})

    def test_queued_and_direct_spawns_refuse_closed_project(self):
        from vori.workers import WorkerPool
        from vori.tasks import TaskRecord
        # Refusal happens before auth, worktrees, or any process construction.
        pool = WorkerPool.__new__(WorkerPool)
        self.work.project_status(slug='delivery', status='cancelled')
        # Resolved by task_line_id alone (unified-state Phase 1) — the id
        # is stamped into delivery's tasks.md in setUp, so this refuses
        # regardless of anything else on the record.
        rec = TaskRecord(label='queued', task_line_id='0123456789ab')
        ok, why = pool.spawn('queued', 'Never run', existing=rec)
        self.assertFalse(ok)
        self.assertIn('cancelled', why)
        pool._resolve_project_task = WorkerPool._resolve_project_task.__get__(pool)
        ok, why = pool.spawn('direct', 'Never run', project='delivery', task_line_id='0123456789ab')
        self.assertFalse(ok)
        self.assertIn('reopen', why)

    def test_review_accepted_after_closure_saves_without_advancing(self):
        from vori.session import VoiceSession
        from types import SimpleNamespace
        from unittest.mock import Mock
        self.work.project_status(slug='delivery', status='complete')
        pool = Mock()
        session = SimpleNamespace(_work=self.work, _pool=pool)
        # `_work_review_closed` hands the accepted stage to this method, and
        # it is the one that refuses a closed project — so it must be real.
        session._work_stage_accepted = (
            lambda project, stage: VoiceSession._work_stage_accepted(session, project, stage))
        VoiceSession._work_review_closed(session, 'vori:projects/delivery/tasks.md', accepted=True)
        pool.queue_task.assert_not_called()
        self.assertEqual(self.work.project('delivery')['status'], 'complete')

    def test_cli_uses_the_same_session_verb(self):
        from vori import taskctl
        from vori.session import VoiceSession
        from types import SimpleNamespace
        session = SimpleNamespace(_work=self.work)
        def request(payload):
            return VoiceSession._work_verb(session, payload)
        with patch.object(taskctl, 'request', side_effect=request), contextlib.redirect_stdout(io.StringIO()):
            for verb, status in (('complete', 'complete'), ('reopen', 'active'), ('cancel', 'cancelled')):
                self.assertEqual(taskctl.main(['work', verb, 'delivery']), 0)
                self.assertEqual(self.work.project('delivery')['status'], status)


if __name__ == '__main__':
    unittest.main()
