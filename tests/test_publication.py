"""Public-source hygiene guard. Does not inspect runtime folders or user data."""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PublicationTests(unittest.TestCase):
    def test_tracked_files_exclude_runtime_and_private_artifacts(self):
        files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
        forbidden_parts = {'.data', '.agent', '.tools', '.venv', 'node_modules', '__pycache__', 'backups'}
        forbidden_suffixes = {'.sqlite', '.sqlite3', '.db', '.wav', '.mp3', '.m4a', '.ogg', '.har', '.pem', '.key'}
        for name in filter(None, files):
            path = Path(name)
            with self.subTest(path=name):
                self.assertFalse(set(path.parts) & forbidden_parts)
                self.assertNotIn(path.suffix.lower(), forbidden_suffixes)
                self.assertFalse(path.name == '.env' or path.name.startswith('.env.'))

    def test_tracked_text_has_no_private_endpoints_or_credential_shapes(self):
        patterns = {
            'personal filesystem path': r'/(?:home|Users)/[a-zA-Z0-9_.-]+/',
            'private tailnet host': r'[a-zA-Z0-9.-]+\.ts\.net',
            'provider or GitHub credential': r'\b(?:sk-(?:proj-)?|gh[pousr]_)[A-Za-z0-9_-]{24,}',
            'private key block': r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
        }
        files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
        for name in filter(None, files):
            path = ROOT / name
            if not path.is_file():
                continue
            content = path.read_text(encoding='utf-8')
            for label, pattern in patterns.items():
                with self.subTest(path=name, check=label):
                    self.assertIsNone(re.search(pattern, content), f'{label} in {name}; do not print secret bytes')

    def test_public_site_cannot_contact_private_services_or_store_user_data(self):
        if not (ROOT / 'site').is_dir():
            self.skipTest('Project page not present in this snapshot')
        for path in (ROOT / 'site').glob('*'):
            if not path.is_file():
                continue
            body = path.read_text()
            for forbidden in ('localStorage', 'sessionStorage', 'indexedDB', 'serviceWorker', 'getUserMedia', 'RTCPeerConnection'):
                self.assertNotIn(forbidden, body, path.name)
            if path.suffix == '.js':
                self.assertIsNone(re.search(r'\b(?:fetch|XMLHttpRequest|WebSocket)\s*\(', body), path.name)
            self.assertNotIn('/api/live', body)
            self.assertNotIn('?access=', body)


if __name__ == '__main__': unittest.main()
