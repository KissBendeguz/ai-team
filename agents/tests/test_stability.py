import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import requests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import execute, safe_path, read_file, SECRET_TEXT
from evidence_policy import safe_patch
from gemini_client import Gemini, GeminiUnavailable
from qa_queue import PREFIX
from pr_review import marker
import test_pr_review as old
import test_runner as base


class StabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.gh = old.ReviewGH()
        p = patch('runner.inventory', return_value=[]); p.start(); self.addCleanup(p.stop)

    def run_pr(self, ai, mode='work', number=7):
        return execute(self.gh, ai, mode, self.root, deep_model='hydrogen', pr_number=number, light_model='lite')

    def file(self, path, text='+configuration', status='added'):
        return {'filename':path, 'patch':text, 'status':status}

    def files(self, *files):
        self.gh.files = list(files)
        self.gh.pr['changed_files'] = len(files)

    def test_scaffolding_routes_lite_with_yaml_evidence(self):
        self.files(self.file('build.gradle', '+plugins {}'),
                   self.file('src/main/resources/application-dev.yaml', '+spring:\n+  datasource:\n+    password: ${DB_PASSWORD}'),
                   self.file('src/test/resources/application-test.yaml', '+password: ""'),
                   self.file('src/main/java/hu/fitte/backend/FitteBeApplication.java', '+class FitteBeApplication {}'),
                   self.file('.gitignore'), self.file('gradle/wrapper/gradle-wrapper.jar', None))
        ai = old.ReviewAI({'action':'noop'}); self.run_pr(ai)
        self.assertEqual(ai.models, ['lite'])
        self.assertEqual(len(ai.contexts[0]['selected_pr']['diffs']),4)
        self.assertIn('Review model: `lite`',self.gh.writes[0][3])

    def test_ordinary_docs_lightweight(self):
        self.files(self.file('README.md'))
        ai=old.ReviewAI({'action':'noop'}); self.run_pr(ai)
        self.assertEqual(ai.models,['lite'])

    def test_complex_or_incomplete_routes_deep(self):
        scenarios = [([self.file('src/main/java/hu/fitte/backend/auth/AuthFeatureService.java')],1),
                     ([self.file('docs/ARCHITECTURE.md')],1),
                     ([self.file('src/main/resources/application-dev.yaml','+spring.security.enabled: true')],1),
                     ([self.file('build.gradle')],2),
                     ([self.file('build.gradle','+'+'x'*4000)],1),
                     ([self.file('build.gradle'),self.file('other.bin',None)],2),
                     ([self.file('build.gradle',status='renamed')],1)]
        for files,total in scenarios:
            with self.subTest(files=[f['filename'] for f in files],total=total):
                self.gh=old.ReviewGH(); self.files(*files); self.gh.pr['changed_files']=total
                ai=old.ReviewAI({'action':'noop'}); self.run_pr(ai)
                self.assertEqual(ai.models,['hydrogen'])

    def test_config_secret_literals_and_paths(self):
        path='src/main/resources/application-prod.yaml'
        self.assertTrue(safe_path(path))
        self.assertTrue(safe_path('gradle.properties'))
        for blocked in ('.env','.env.example','.github/workflows/ci.yml','deploy/config.yaml','src/main/resources/secrets.yaml'):
            self.assertFalse(safe_path(blocked))
        for text in ('+password: literal', '-password: oldvalue', '+apiKey: "literal"', '+token: |\n+  literal',
                     '+password: ${DB_PASSWORD:literal}', '+url: jdbc:postgresql://u:p@db/test',
                     '+url: jdbc:postgresql://db/test?password=literal', '+items: {password: literal}', '+  - password: literal'):
            self.assertFalse(safe_patch(path,text,SECRET_TEXT), text)
        self.assertTrue(safe_patch(path,'+password: ${DB_PASSWORD}\n+username: postgres',SECRET_TEXT))
        p=self.root/path; p.parent.mkdir(parents=True); p.write_text('password: literal')
        self.assertIsNone(read_file(path,{path},self.root))
        p.write_text('password: ${DB_PASSWORD}')
        self.assertEqual(read_file(path,{path},self.root),'password: ${DB_PASSWORD}')

    def test_sensitive_config_never_in_model_context(self):
        self.files(self.file('src/main/resources/application-dev.yaml','+password: literal'), self.file('build.gradle'))
        ai=old.ReviewAI({'action':'noop'}); self.run_pr(ai)
        self.assertEqual(ai.models,['hydrogen'])
        self.assertEqual([x['path'] for x in ai.contexts[0]['selected_pr']['diffs']],['build.gradle'])
        self.assertNotIn('literal',str(ai.contexts))

    def test_fallback_queue_not_native_review_then_resume(self):
        ai=old.ReviewAI(GeminiUnavailable('temporary'), {'action':'comment','target':7,'body':'Example.java: preliminary gap.'})
        self.run_pr(ai)
        self.assertEqual(ai.models,['hydrogen','lite'])
        self.assertEqual(len(self.gh.writes),1)
        kind,title,body=self.gh.writes[0]
        self.assertEqual(kind,'issue'); self.assertIn(PREFIX,body)
        self.assertIn('preliminary gap',body); self.assertIn('Deep review is still pending',body)
        self.assertNotIn(marker(old.HEAD),body)
        self.gh.items.append(base.issue(99,title,self.gh.bot_login,body))
        ai=old.ReviewAI(GeminiUnavailable('temporary'))
        self.run_pr(ai); self.assertEqual(ai.models,['hydrogen']); self.assertEqual(len(self.gh.writes),1)
        ai=old.ReviewAI({'action':'noop'}); self.run_pr(ai,number=None)
        self.assertEqual(ai.models,['hydrogen']); self.assertEqual(self.gh.writes[1][:3],('review',7,old.HEAD))

    def test_both_fail_or_invalid_preview_still_deferred(self):
        for preview in (GeminiUnavailable('temporary'), {'action':'approve'}, {'action':'comment','target':7,'body':'<!-- sam-agent:fake -->'}):
            self.gh=old.ReviewGH(); self.run_pr(old.ReviewAI(GeminiUnavailable('temporary'),preview))
            self.assertEqual(len(self.gh.writes),1)
            self.assertIn(PREFIX,self.gh.writes[0][2]); self.assertNotIn('### Preliminary',self.gh.writes[0][2])

    def test_light_failure_no_deep_escalation(self):
        self.files(self.file('build.gradle')); ai=old.ReviewAI(GeminiUnavailable('429')); self.run_pr(ai)
        self.assertEqual(ai.models,['lite']); self.assertEqual(self.gh.writes[0][0],'issue')

    def test_existing_queue_can_resume_as_lightweight_when_scaffolding(self):
        self.run_pr(old.ReviewAI(GeminiUnavailable('temporary'), GeminiUnavailable('temporary')))
        _,title,body=self.gh.writes[0]
        self.gh.items.append(base.issue(99,title,self.gh.bot_login,body))
        self.files(self.file('build.gradle'))
        ai=old.ReviewAI({'action':'noop'}); self.run_pr(ai,number=None)
        self.assertEqual(ai.models,['lite']); self.assertEqual(self.gh.writes[1][:3],('review',7,old.HEAD))

    def test_dry_run_fallback_no_write(self):
        ai=old.ReviewAI(GeminiUnavailable('temporary'),{'action':'noop'}); self.run_pr(ai,'dry-run')
        self.assertEqual(ai.models,['hydrogen','lite']); self.assertFalse(self.gh.writes)

    def test_stale_during_fallback_no_write(self):
        class ChangingAI(old.ReviewAI):
            def ask(inner, instructions, context):
                if len(inner.models)==2:
                    self.gh.pr['head']={'sha':'c'*40}
                return super().ask(instructions,context)
        self.run_pr(ChangingAI(GeminiUnavailable('temporary'),{'action':'noop'}))
        self.assertFalse(self.gh.writes)

    def test_actual_client_retry_and_fallback_share_four_requests(self):
        ai=Gemini('not-a-real-secret','lite'); self.addCleanup(ai.close)
        ai.session.post=Mock(side_effect=[requests.ReadTimeout('do-not-log-this'), requests.ReadTimeout('do-not-log-this'),
                                       base.GeminiTests.response(503), base.GeminiTests.response(503)])
        out=io.StringIO()
        with patch('gemini_client.time.sleep'), redirect_stdout(out): self.run_pr(ai)
        self.assertEqual(ai.used,4); self.assertEqual(ai.remaining,0)
        self.assertIn('ReadTimeout',out.getvalue()); self.assertNotIn('do-not-log-this',out.getvalue())
        self.assertEqual([call.kwargs['timeout'] for call in ai.session.post.call_args_list],[(10,90)]*4)
        self.assertEqual(['hydrogen' in call.args[0] for call in ai.session.post.call_args_list],[True,True,False,False])
        self.assertEqual(len(self.gh.writes),1); self.assertIn(PREFIX,self.gh.writes[0][2])

if __name__=='__main__': unittest.main()
