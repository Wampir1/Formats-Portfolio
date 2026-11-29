import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from argon2 import extract_parameters, Type


@dataclass(frozen=True)
class Settings:
    database: Path
    origin: str
    secure_cookie: bool
    username: str
    password_hash: str
    session_seconds: int = 12 * 60 * 60
    login_window: int = 15 * 60
    login_per_ip: int = 5
    login_global: int = 30
    google_client_file: Path | None = None
    google_token_file: Path | None = None
    editorial_enabled: bool = False
    delivery_enabled: bool = False

    @classmethod
    def load(cls):
        # The application never opens the owner's general access file.
        auth = json.loads(Path(os.getenv("FORMATS_AUTH_FILE", "/run/secrets/app_auth")).read_text("utf-8"))
        if not auth.get("username") or "password" in auth:
            raise ValueError("Нужен закрытый файл входа с логином и хешем, без пароля")
        try:
            parameters = extract_parameters(auth["password_hash"])
            if parameters.type != Type.ID:
                raise ValueError
        except (KeyError, ValueError):
            raise ValueError("Нужен корректный Argon2id-хеш") from None
        origin = os.getenv("FORMATS_ORIGIN", "https://formats.example.test").rstrip("/")
        parsed = urlsplit(origin)
        secure = os.getenv("FORMATS_SECURE_COOKIE", "true").lower() == "true"
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise ValueError("FORMATS_ORIGIN должен содержать только схему, имя и порт")
        if not secure and (parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}):
            raise ValueError("Незащищённая cookie разрешена только для локального HTTP")
        if secure and parsed.scheme != "https":
            raise ValueError("Защищённая cookie требует HTTPS")
        client_file = os.getenv('FORMATS_GOOGLE_CLIENT_FILE')
        token_file = os.getenv('FORMATS_GOOGLE_TOKEN_FILE')
        if bool(client_file) != bool(token_file):
            raise ValueError('Нужны оба пути закрытых Google-настроек')
        return cls(Path(os.getenv("FORMATS_DATABASE", "/data/formats.sqlite3")), origin, secure, auth["username"], auth["password_hash"],
                   google_client_file=Path(client_file) if client_file else None,
                   google_token_file=Path(token_file) if token_file else None,
                   editorial_enabled=os.getenv('FORMATS_EDITORIAL_ENABLED', 'false').lower() == 'true',
                   delivery_enabled=os.getenv('FORMATS_DELIVERY_ENABLED', 'false').lower() == 'true')
