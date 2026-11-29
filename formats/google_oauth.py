"""Google OAuth: только drive.file, одноразовый state и PKCE. Без журналов токенов."""
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPE = 'https://www.googleapis.com/auth/drive.file'
CALLBACK = os.getenv('FORMATS_ORIGIN', 'https://formats.example.test').rstrip('/') + '/formats/oauth/google/callback'
TOKEN_URL = 'https://oauth2.googleapis.com/token'


class GoogleError(RuntimeError):
    def __init__(self, status=0):
        self.status = status
        super().__init__(f'Google: запрос не завершён (HTTP {status})')


def request_json(method, url, body=None, headers=None):
    """Один HTTP-запрос, без скрытых повторов и без текста ответа в ошибках."""
    headers = dict(headers or {})
    if isinstance(body, dict):
        body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        error.close()
        raise GoogleError(error.code) from None
    except (OSError, ValueError):
        raise GoogleError() from None


class GoogleOAuth:
    def __init__(self, store, client_file, token_file, transport=request_json):
        self.store = store
        self.client_file = Path(client_file)
        self.token_file = Path(token_file)
        self.transport = transport

    def client(self):
        web = json.loads(self.client_file.read_text('utf-8-sig'))['web']
        if CALLBACK not in web['redirect_uris']:
            raise GoogleError()
        return web

    def begin(self, session_hash):
        client = self.client()
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with self.store.connection(True) as db:
            db.execute('DELETE FROM google_states WHERE expires<=? OR session_hash=?', (time.time(), session_hash))
            db.execute('INSERT INTO google_states VALUES (?,?,?,?)', (hashlib.sha256(state.encode()).hexdigest(), session_hash, verifier, time.time() + 600))
        # This URL is returned only as a browser redirect; never log or report it.
        return 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode({
            'client_id': client['client_id'], 'redirect_uri': CALLBACK,
            'response_type': 'code', 'scope': SCOPE, 'access_type': 'offline',
            'prompt': 'consent', 'include_granted_scopes': 'false', 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256',
        })

    def exchange(self, state, code, session_hash):
        with self.store.connection(True) as db:
            row = db.execute('SELECT * FROM google_states WHERE state_hash=? AND session_hash=? AND expires>?',
                             (hashlib.sha256(state.encode()).hexdigest(), session_hash, time.time())).fetchone()
            if not row:
                raise GoogleError(403)
            db.execute('DELETE FROM google_states WHERE state_hash=?', (row['state_hash'],))
        result = self.token_request(grant_type='authorization_code', code=code,
                                    redirect_uri=CALLBACK, code_verifier=row['verifier'])
        if not result.get('refresh_token') or set(result.get('scope', '').split()) != {SCOPE}:
            raise GoogleError()
        owner = json.loads(self.client_file.read_text('utf-8-sig')).get('formats_owner_email')
        if not owner or not result.get('access_token'):
            raise GoogleError()
        account = self.transport('GET', 'https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)',
                                 None, {'Authorization': 'Bearer ' + result['access_token']})
        if account.get('user', {}).get('emailAddress', '').casefold() != owner.casefold():
            raise GoogleError(403)
        self.save_refresh(result['refresh_token'])
        # A separate refresh request proves offline access before reporting success.
        self.access_token()

    def token_request(self, **values):
        client = self.client()
        values.update(client_id=client['client_id'], client_secret=client['client_secret'])
        return self.transport('POST', TOKEN_URL, urllib.parse.urlencode(values).encode(),
                              {'Content-Type': 'application/x-www-form-urlencoded'})

    def save_refresh(self, token):
        self.token_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.oauth-', dir=self.token_file.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'refresh_token': token}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(name, 0o600)
            os.replace(name, self.token_file)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def access_token(self):
        saved = json.loads(self.token_file.read_text('utf-8'))
        result = self.token_request(grant_type='refresh_token', refresh_token=saved['refresh_token'])
        if not result.get('access_token') or (result.get('scope') and set(result['scope'].split()) != {SCOPE}):
            raise GoogleError()
        return result['access_token']
