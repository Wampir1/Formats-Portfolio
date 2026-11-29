"""Start an isolated Formats demo using temporary local state."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from argon2 import PasswordHasher


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=18080, type=int, choices=range(1024, 65536),
                        metavar='PORT', help='local HTTP port (default: 18080)')
    args = parser.parse_args()
    password = getpass('Set a local demo password (12 or more characters): ')
    if len(password) < 12:
        parser.error('Choose a password with at least 12 characters')

    root = Path(__file__).resolve().parent.parent
    environment = {key: value for key, value in os.environ.items() if not key.startswith('FORMATS_')}
    origin = f'http://127.0.0.1:{args.port}'
    with tempfile.TemporaryDirectory(prefix='formats-demo-') as folder:
        directory = Path(folder)
        auth = directory / 'auth.json'
        auth.write_text(json.dumps({'username': 'demo', 'password_hash': PasswordHasher().hash(password)}),
                        encoding='utf-8')
        del password
        environment.update(FORMATS_AUTH_FILE=str(auth), FORMATS_DATABASE=str(directory / 'formats.sqlite3'),
                           FORMATS_ORIGIN=origin, FORMATS_SECURE_COOKIE='false', FORMATS_WORKER_MODE='demo')
        web = [sys.executable, '-m', 'uvicorn', 'formats.main:create_app', '--factory', '--host', '127.0.0.1',
               '--port', str(args.port), '--no-access-log', '--no-proxy-headers']
        worker = [sys.executable, '-m', 'formats.worker']
        children = []
        try:
            children.append(subprocess.Popen(worker, cwd=root, env=environment))
            children.append(subprocess.Popen(web, cwd=root, env=environment))
            print(f'Open {origin}/formats/login and sign in as demo. Press Ctrl+C to stop.', flush=True)
            while all(child.poll() is None for child in children):
                time.sleep(0.25)
            return next((child.returncode for child in children if child.returncode), 1)
        except KeyboardInterrupt:
            return 0
        finally:
            for child in children:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == '__main__':
    sys.exit(main())
