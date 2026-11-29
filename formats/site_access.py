"""Read the site's shared credential; standalone authentication stays available inactive."""
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SiteCredential:
    version: str = ''
    password_hash: str = ''


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Invalid shared credential')
        result[key] = value
    return result


def load_credential():
    """Unset means standalone; a configured missing/malformed file never falls back."""
    path = os.environ.get('SITE_ACCESS_FILE')
    if path is None:
        return SiteCredential()
    try:
        if not Path(path).is_absolute():
            raise ValueError
        data = json.loads(Path(path).read_text('utf-8'), object_pairs_hook=_object)
        if not isinstance(data, dict) or set(data) != {'version', 'password_hash'}:
            raise ValueError
        version, encoded = data['version'], data['password_hash']
        if version == '' and encoded == '':
            return SiteCredential()
        if (not isinstance(version, str) or not re.fullmatch(r'[0-9a-f]{32}', version) or
                not isinstance(encoded, str) or
                not re.fullmatch(r'scrypt\$16384\$8\$1\$[0-9a-f]{32}\$[0-9a-f]{128}', encoded)):
            raise ValueError
        return SiteCredential(version, encoded)
    except (OSError, ValueError, TypeError, UnicodeError):
        raise ValueError('Shared access is unavailable') from None


def password_matches(password, encoded):
    """Mexico backend/security.py scrypt parameters and digest format."""
    try:
        algorithm, n, r, p, salt, expected = encoded.split('$')
        if (algorithm, n, r, p) != ('scrypt', '16384', '8', '1'):
            return False
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False
