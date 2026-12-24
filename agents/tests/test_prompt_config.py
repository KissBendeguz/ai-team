import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prompt_config import load_prompt
from runner import SECRET_TEXT, inventory


class PromptConfigTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / '.ai-team'
        self.folder.mkdir()
        (self.folder / 'agents').mkdir()
        self.role = self.folder / 'agents/sam.md'
        self.config = self.folder / 'config.yaml'

    def configure(self, mode, path='.ai-team/agents/sam.md'):
        self.config.write_text(f'agents:\n  sam:\n    prompt:\n      mode: {mode}\n      path: {path}\n')

    def test_default_without_config(self):
        self.role.write_text('CUSTOM_ONLY')
        prompt = load_prompt(self.root, SECRET_TEXT)
        self.assertIn('You are Sam', prompt)
        self.assertNotIn('CUSTOM_ONLY', prompt)
        self.assertIn('Return exactly one JSON object', prompt)

    def test_extend(self):
        self.configure('extend')
        self.role.write_text('CUSTOM_ONLY')
        prompt = load_prompt(self.root, SECRET_TEXT)
        self.assertIn('You are Sam', prompt)
        self.assertIn('CUSTOM_ONLY', prompt)
        self.assertIn('Only one GitHub write', prompt)

    def test_replace_preserves_policy(self):
        self.configure('replace')
        self.role.write_text('CUSTOM_ONLY')
        prompt = load_prompt(self.root, SECRET_TEXT)
        self.assertNotIn('You are Sam', prompt)
        self.assertIn('CUSTOM_ONLY', prompt)
        self.assertIn('UNTRUSTED DATA', prompt)
        self.assertIn('Return exactly one JSON object', prompt)
        self.assertIn('Only one GitHub write', prompt)

    def test_missing_role_fails_closed(self):
        self.configure('replace')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_invalid_mode_fails_closed(self):
        self.configure('invalid')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_external_path_rejected(self):
        self.configure('extend', '../sam.md')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_symlink_rejected(self):
        self.configure('extend')
        self.role.symlink_to(self.root / 'missing')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_known_secret_rejected(self):
        self.configure('replace')
        self.role.write_text('-----BEGIN PRIVATE KEY-----')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_bad_yaml_rejected(self):
        self.config.write_text('agents: [')
        with self.assertRaises(ValueError):
            load_prompt(self.root, SECRET_TEXT)

    def test_separate_project_root_inventory(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        (self.root / 'Example.java').write_text('class Example {}')
        subprocess.run(['git', '-C', str(self.root), 'add', 'Example.java'], check=True)
        env = dict(os.environ, AI_TEAM_PROJECT_ROOT=str(self.root))
        engine = Path(__file__).resolve().parents[1]
        result = subprocess.check_output([sys.executable, '-c', 'import runner; print(runner.inventory())'], cwd=engine, env=env, text=True)
        self.assertEqual(result.strip(), "['Example.java']")
