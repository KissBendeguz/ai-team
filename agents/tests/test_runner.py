import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import execute, make_context, safe_path, read_file, INTRO_MARK, INTRO_TITLE, issue_key
from gemini_client import Gemini, GeminiError, parse_json


def issue(number=1, title="Example", author="human", body="Description", comments=0, state="open"):
    return {"number":number,"title":title,"user":{"login":author},"body":body,"state":state,"comments":comments}


class FakeGH:
    repository = "example/project"
    bot_login = "sam[bot]"
    def __init__(self, items=None, comments=None):
        self.items = items or []
        self.comments = comments or []
        self.writes = []
    def get(self, suffix, **params):
        if suffix == "/issues":
            return [x for x in self.items if params["state"] == "all" or x["state"] == "open"]
        if suffix.endswith("/comments"):
            return self.comments
        if suffix.startswith("/issues/"):
            return next(x for x in self.items if x["number"] == int(suffix.split("/")[-1]))
        raise AssertionError(suffix)
    def create_issue(self, title, body):
        self.writes.append(("issue",title,body))
        return {"number":99}
    def comment(self, number, body):
        self.writes.append(("comment",number,body))


class FakeAI:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.contexts = []
    def ask(self, instructions, context):
        self.contexts.append(dict(context))
        return self.answers.pop(0)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/"README.md").write_text("Project readme")
        (self.root/"example.py").write_text("def main(): pass")
        self.patch = patch("runner.inventory", return_value=["README.md","example.py",".env"])
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.tmp.cleanup)
    def test_intro_and_idempotence(self):
        gh = FakeGH()
        execute(gh, FakeAI({"action":"create_issue","body":"Hello, I am Sam."}), "intro", self.root)
        self.assertEqual(gh.writes[0][1], INTRO_TITLE)
        self.assertIn(INTRO_MARK, gh.writes[0][2])
        gh.items = [issue(title=INTRO_TITLE, author=gh.bot_login, body=INTRO_MARK)]
        execute(gh, FakeAI(), "intro", self.root)
        self.assertEqual(len(gh.writes),1)
    def test_dry_run(self):
        gh = FakeGH()
        execute(gh, FakeAI({"action":"create_issue","title":"Missing test","body":"Test gap in README.md"}), "dry-run", self.root)
        self.assertFalse(gh.writes)
    def test_noop(self):
        gh = FakeGH()
        execute(gh, FakeAI({"action":"noop"}), "work", self.root)
        self.assertFalse(gh.writes)
    def test_duplicate_title(self):
        gh = FakeGH([issue(title="Missing test", state="closed")])
        execute(gh, FakeAI({"action":"create_issue","title":"[QA] Missing test!","body":"Test gap"}), "work", self.root)
        self.assertFalse(gh.writes)
    def test_comment_and_repeat_guard(self):
        gh = FakeGH([issue()])
        answer = {"action":"comment","target":1,"body":"Consider verifying this behavior."}
        execute(gh, FakeAI(answer), "work", self.root)
        self.assertEqual(len(gh.writes),1)
        gh.items[0]["comments"] = 1
        gh.comments = [{"id":9,"body":gh.writes[0][2],"user":{"login":gh.bot_login}}]
        with self.assertRaises(ValueError):
            execute(gh, FakeAI(answer), "work", self.root)
        self.assertEqual(len(gh.writes),1)
    def test_disallowed_target(self):
        gh = FakeGH([issue()])
        with self.assertRaises(ValueError):
            execute(gh, FakeAI({"action":"comment","target":123,"body":"No"}), "work", self.root)
        self.assertFalse(gh.writes)
    def test_file_round_and_restrictions(self):
        gh = FakeGH()
        ai = FakeAI({"action":"read_files","paths":["example.py","../private.txt",".env"]},{"action":"noop"})
        execute(gh, ai, "work", self.root)
        self.assertEqual(ai.contexts[1]["requested_files"], {"example.py":"def main(): pass"})
        self.assertFalse(safe_path("private.key"))
        self.assertFalse(safe_path("src/config/secrets.py"))
        self.assertFalse(safe_path("/etc/passwd"))
    def test_secret_output_rejected(self):
        gh = FakeGH()
        with self.assertRaises(ValueError):
            execute(gh, FakeAI({"action":"create_issue","title":"test","body":"-----BEGIN PRIVATE KEY-----"}), "work", self.root)
        self.assertFalse(gh.writes)
    def test_open_issue_limit(self):
        gh = FakeGH([issue(i+1, f"[QA] existing {i}", "sam[bot]") for i in range(5)])
        execute(gh, FakeAI({"action":"create_issue","title":"New issue","body":"Test gap"}), "work", self.root)
        self.assertFalse(gh.writes)


class GeminiTests(unittest.TestCase):
    @staticmethod
    def response(status, data=None):
        r = Mock(status_code=status, headers={})
        r.json.return_value = data
        return r
    def test_retry_503_then_success(self):
        ai = Gemini("fake", budget=4)
        ai.session.post = Mock(side_effect=[self.response(503),self.response(200,{"candidates":[{"content":{"parts":[{"text":"{\"action\":\"noop\"}"}]}}],"usageMetadata":{"totalTokenCount":12}})])
        with patch("gemini_client.time.sleep"):
            self.assertEqual(ai.ask("prompt",{}),{"action":"noop"})
        self.assertEqual(ai.used,2)
    def test_404_is_not_retried(self):
        ai = Gemini("fake")
        ai.session.post = Mock(return_value=self.response(404))
        with self.assertRaises(GeminiError):
            ai.ask("prompt",{})
        self.assertEqual(ai.used,1)
    def test_budget_shared_across_calls(self):
        ai = Gemini("fake",budget=2)
        ai.session.post = Mock(return_value=self.response(200,{"candidates":[{"content":{"parts":[{"text":"{\"action\":\"noop\"}"}]}}]}))
        ai.ask("prompt",{})
        ai.ask("prompt",{})
        with self.assertRaises(GeminiError):
            ai.ask("prompt",{})
        self.assertEqual(ai.used,2)
    def test_json_validation(self):
        self.assertEqual(parse_json('```json\n{"action":"noop"}\n```'),{"action":"noop"})
        with self.assertRaises(ValueError):
            parse_json('[]')


if __name__ == "__main__":
    unittest.main()
