import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import execute
from github_client import GitHub
from gemini_client import GeminiUnavailable
from qa_queue import PREFIX, DONE_MARK
from pr_review import marker
from test_runner import FakeGH, FakeAI, issue

HEAD, BASE = 'a' * 40, 'b' * 40


class ReviewGH(FakeGH):
    def __init__(self):
        pr = issue(7, 'PR'); pr['pull_request'] = {}
        super().__init__([pr])
        self.pr = {'state':'open', 'draft':False, 'head':{'sha':HEAD}, 'base':{'sha':BASE},
                   'title':'PR', 'body':'Change', 'changed_files':1}
        self.files = [{'filename':'Example.java','patch':'+class Example {}','status':'added'}]
        self.reviews = []
        self.calls = []
    def get(self, suffix, **params):
        self.calls.append((suffix, params))
        if suffix == '/pulls/7': return {**self.pr}
        if suffix == '/pulls/7/files': return self.files if params.get('page',1)==1 else []
        if suffix == '/pulls/7/reviews': return self.reviews
        if suffix == '/pulls/7/comments': return []
        return super().get(suffix, **params)
    def review(self, number, commit_id, body):
        self.writes.append(('review', number, commit_id, body))
        self.reviews.append({'user':{'login':self.bot_login}, 'commit_id':commit_id,'state':'COMMENTED','body':body})


class ReviewAI(FakeAI):
    def __init__(self, *answers, on_ask=None):
        super().__init__(*answers)
        self.models = []
        self.on_ask = on_ask
    def set_model(self, model): self.models.append(model)
    def ask(self, instructions, context):
        self.instructions = instructions
        if self.on_ask: self.on_ask()
        result = super().ask(instructions, context)
        if isinstance(result, Exception): raise result
        return result


class PRTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/'docs').mkdir()
        (self.root/'docs/ARCHITECTURE.md').write_text('Architecture rule\n'+'a'*17000)
        p = patch('runner.inventory', return_value=['docs/ARCHITECTURE.md','Example.java']); p.start(); self.addCleanup(p.stop)
        self.gh = ReviewGH()
    def run_pr(self, ai, mode='work'):
        execute(self.gh, ai, mode, self.root, deep_model='hydrogen', pr_number=7)
    def test_native_review_uses_deep_model_and_full_architecture_doc(self):
        ai = ReviewAI({'action':'comment','target':7,'body':'Example.java: add verification.'})
        self.run_pr(ai)
        self.assertEqual(ai.models,['hydrogen'])
        self.assertEqual(self.gh.writes[0][:3],('review',7,HEAD))
        self.assertIn('Tests were not executed',self.gh.writes[0][3])
        self.assertIn(marker(HEAD),self.gh.writes[0][3])
        self.assertGreater(len(ai.contexts[0]['documents']['docs/ARCHITECTURE.md']),17000)
        self.assertEqual(ai.contexts[0]['comment_targets'],[7])
        self.assertFalse(any(path=='/issues' for path,_ in self.gh.calls))
    def test_noop_records_neutral_review(self):
        self.run_pr(ReviewAI({'action':'noop'}))
        self.assertIn('not an approval',self.gh.writes[0][3])
    def test_duplicate_current_sha_skips_ai(self):
        self.run_pr(ReviewAI({'action':'noop'})); ai=ReviewAI(); self.run_pr(ai)
        self.assertEqual(len(self.gh.writes),1); self.assertFalse(ai.contexts)
    def test_new_sha_can_be_reviewed(self):
        self.run_pr(ReviewAI({'action':'noop'})); self.gh.pr['head']={'sha':'c'*40}
        self.run_pr(ReviewAI({'action':'noop'})); self.assertEqual(len(self.gh.writes),2)
    def test_dry_run_no_write(self):
        self.run_pr(ReviewAI({'action':'noop'}),'dry-run'); self.assertFalse(self.gh.writes)
    def test_draft_and_closed_skip_ai(self):
        self.gh.pr['draft']=True; self.run_pr(ReviewAI()); self.gh.pr.update(draft=False,state='closed')
        self.run_pr(ReviewAI()); self.assertFalse(self.gh.writes)
    def test_wrong_target_and_action_rejected(self):
        for decision in ({'action':'comment','target':8,'body':'wrong'}, {'action':'create_issue'}, {'action':'approve'}):
            with self.assertRaises(ValueError): self.run_pr(ReviewAI(decision))
        self.assertFalse(self.gh.writes)
    def test_stale_head_or_base_never_written(self):
        for key in ('head','base'):
            with self.subTest(key=key):
                original=self.gh.pr[key]
                self.run_pr(ReviewAI({'action':'noop'},on_ask=lambda: self.gh.pr.update({key:{'sha':'d'*40}})))
                self.gh.pr[key]=original
        self.assertFalse(self.gh.writes)
    def test_unavailable_defers_and_resumes_native_review(self):
        self.run_pr(ReviewAI(GeminiUnavailable('429')))
        _,title,body=self.gh.writes[0]; self.assertIn(PREFIX,body)
        self.gh.items.append(issue(99,title,self.gh.bot_login,body))
        self.run_pr(ReviewAI(GeminiUnavailable('429')))
        self.assertEqual(len(self.gh.writes),1)
        execute(self.gh,ReviewAI({'action':'noop'}),'work',self.root,deep_model='hydrogen')
        self.assertEqual(self.gh.writes[1][:3],('review',7,HEAD))
        # A separate session marks the queue issue complete (one write per session).
        execute(self.gh,ReviewAI(),'work',self.root,deep_model='hydrogen')
        self.assertEqual(self.gh.writes[2][:2],('comment',99)); self.assertIn(DONE_MARK,self.gh.writes[2][2])
    def test_no_eligible_patches_no_ai_and_explicit_scope(self):
        self.gh.files=[{'filename':'.env','patch':'+SECRET=example'}]
        self.run_pr(ReviewAI()); self.assertIn('No eligible text patches', self.gh.writes[0][3])
    def test_sensitive_output_and_forged_marker_blocked(self):
        for body in ('-----BEGIN PRIVATE KEY-----','<!-- sam-agent:pr-review:v1:fake -->'):
            with self.assertRaises(ValueError): self.run_pr(ReviewAI({'action':'comment','target':7,'body':body}))
        self.assertFalse(self.gh.writes)
    def test_review_api_is_fixed_to_comment(self):
        gh=GitHub.__new__(GitHub); gh.prefix='/repos/example/project'; gh._request=Mock()
        gh.review(7,HEAD,'result')
        gh._request.assert_called_once_with('POST','/repos/example/project/pulls/7/reviews',json={'commit_id':HEAD,'event':'COMMENT','body':'result'})

if __name__ == '__main__': unittest.main()
