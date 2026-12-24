import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import execute
from gemini_client import Gemini, GeminiUnavailable
from qa_queue import DONE_MARK, PREFIX
from test_runner import FakeGH, FakeAI, issue
import test_runner


class RoutingAI(FakeAI):
    def __init__(self, *answers):
        super().__init__(*answers)
        self.model = "lite"
        self.models = []
    def set_model(self, model):
        self.model = model
    def ask(self, instructions, context):
        self.models.append(self.model)
        answer = super().ask(instructions, context)
        if isinstance(answer, Exception):
            raise answer
        return answer


class RoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'Example.java').write_text('class Example {}')
        (self.root / 'guide.md').write_text('requirements')
        patcher = patch('runner.inventory', return_value=['Example.java', 'guide.md'])
        patcher.start()
        self.addCleanup(patcher.stop)
    def run_session(self, gh, ai, mode='work'):
        execute(gh, ai, mode, self.root, deep_model='hydrogen')
    def test_lightweight_noop(self):
        gh, ai = FakeGH(), RoutingAI({'action':'noop'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['lite'])
        self.assertFalse(gh.writes)
    def test_code_routes_to_hydrogen(self):
        gh, ai = FakeGH(), RoutingAI({'action':'read_files','paths':['Example.java']}, {'action':'create_issue','title':'Example QA','body':'Example.java: a potential test gap.'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['lite','hydrogen'])
        self.assertEqual(len(gh.writes), 1)
    def test_docs_stay_light(self):
        gh, ai = FakeGH(), RoutingAI({'action':'read_files','paths':['guide.md']}, {'action':'noop'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['lite','lite'])
    def test_defer_and_resume_without_duplicate(self):
        gh, ai = FakeGH(), RoutingAI({'action':'read_files','paths':['Example.java']}, GeminiUnavailable('429'))
        self.run_session(gh, ai)
        self.assertEqual(len(gh.writes), 1)
        _, title, body = gh.writes[0]
        self.assertIn(PREFIX, body)
        gh.items = [issue(99, title, 'sam[bot]', body)]
        ai = RoutingAI(GeminiUnavailable('429'))
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['hydrogen'])
        self.assertEqual(len(gh.writes), 1)
        ai = RoutingAI({'action':'noop'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['hydrogen'])
        self.assertEqual(gh.writes[1][0:2], ('comment',99))
        self.assertIn(DONE_MARK, gh.writes[1][2])
        gh.items[0]['comments'] = 1
        gh.comments = [{'id':10, 'body':gh.writes[1][2], 'user':{'login':'sam[bot]'}}]
        ai = RoutingAI({'action':'noop'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models, ['lite'])
        self.assertEqual(len(gh.writes), 2)
    def test_dry_run_no_queue(self):
        gh, ai = FakeGH(), RoutingAI({'action':'read_files','paths':['Example.java']}, GeminiUnavailable('429'))
        self.run_session(gh, ai, 'dry-run')
        self.assertFalse(gh.writes)
    def test_pr_routing(self):
        class PRGH(FakeGH):
            def get(self, suffix, **params):
                if suffix == '/pulls/7':
                    return {'state':'open','draft':False,'head':{'sha':'a'*40},'base':{'sha':'b'*40},'title':'PR','body':'Change'}
                if suffix == '/pulls/7/files':
                    return [{'filename':'Example.java','patch':'+class Example {}'}]
                if suffix in ('/pulls/7/reviews', '/pulls/7/comments'):
                    return []
                return super().get(suffix, **params)
            def review(self, number, commit_id, body):
                self.writes.append(('review', number, body))
        pr = issue(7, 'PR')
        pr['pull_request'] = {}
        gh = PRGH([pr]); ai = RoutingAI({'action':'review_pr','target':7}, {'action':'comment','target':7,'body':'Example.java: test gap.'})
        self.run_session(gh, ai)
        self.assertEqual(ai.models,['lite','hydrogen'])
        self.assertEqual(gh.writes[0][:2],('review',7))
    def test_429_no_retry_and_shared_budget(self):
        ai = Gemini('fake','lite',budget=4)
        ai.session.post = Mock(side_effect=[test_runner.GeminiTests.response(200, {'candidates':[{'content':{'parts':[{'text':'{"action":"noop"}'}]}}]}), test_runner.GeminiTests.response(429)])
        ai.ask('prompt',{})
        ai.set_model('hydrogen')
        with self.assertRaises(GeminiUnavailable):
            ai.ask('prompt',{})
        self.assertEqual(ai.used,2)
        self.assertEqual(ai.remaining,2)
        self.assertIn('hydrogen:generateContent',ai.session.post.call_args.args[0])

if __name__ == '__main__':
    unittest.main()
