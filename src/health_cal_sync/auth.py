from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence

from health_cal_sync.http_client import ApiError, HttpClient

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


class TokenProvider(Protocol):
    def get_access_token(self) -> str: ...


class AuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class ClientCredentials:
    client_id: str
    client_secret: str
    auth_uri: str = GOOGLE_AUTH_URI
    token_uri: str = GOOGLE_TOKEN_URI
    redirect_uris: tuple[str, ...] = ()


@dataclass
class OAuthToken:
    access_token: str
    refresh_token: Optional[str]
    expires_at: float
    token_type: str = "Bearer"
    scope: str = ""

    def is_expired(self, margin_seconds: float = 300.0) -> bool:
        return time.time() >= (self.expires_at - margin_seconds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "token_type": self.token_type,
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OAuthToken:
        return cls(
            access_token=str(data.get("access_token", "")),
            refresh_token=data.get("refresh_token"),
            expires_at=float(data.get("expires_at", 0.0)),
            token_type=str(data.get("token_type", "Bearer")),
            scope=str(data.get("scope", "")),
        )


def load_client_credentials(client_secrets_path: Optional[Path] = None) -> ClientCredentials:
    env_client_id = os.environ.get("GOOGLE_CLIENT_ID")
    env_client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    if env_client_id and env_client_secret:
        return ClientCredentials(
            client_id=env_client_id,
            client_secret=env_client_secret,
        )

    env_json = os.environ.get("GOOGLE_CLIENT_SECRET_JSON")
    if env_json:
        raw = json.loads(env_json)
        return _parse_client_secret_json(raw)

    if client_secrets_path is None or not Path(client_secrets_path).exists():
        raise AuthError(
            f"Google OAuth client secrets file not found at '{client_secrets_path}'. "
            "Download client_secret.json from Google Cloud Console or set "
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET."
        )

    raw = json.loads(Path(client_secrets_path).read_text(encoding="utf-8"))
    return _parse_client_secret_json(raw)


def _parse_client_secret_json(raw: dict[str, Any]) -> ClientCredentials:
    section = raw.get("installed") or raw.get("web") or raw
    client_id = section.get("client_id")
    client_secret = section.get("client_secret")
    if not client_id or not client_secret:
        raise AuthError("Invalid client_secret.json: missing client_id or client_secret.")
    return ClientCredentials(
        client_id=str(client_id),
        client_secret=str(client_secret),
        auth_uri=str(section.get("auth_uri", GOOGLE_AUTH_URI)),
        token_uri=str(section.get("token_uri", GOOGLE_TOKEN_URI)),
        redirect_uris=tuple(section.get("redirect_uris", ())),
    )


def generate_pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class GoogleOAuthManager:
    def __init__(
        self,
        client_secrets_path: Optional[Path] = None,
        token_path: Optional[Path] = None,
        scopes: Optional[Sequence[str]] = None,
        http_client: Optional[HttpClient] = None,
        client_credentials: Optional[ClientCredentials] = None,
        token_env_var: str = "GOOGLE_TOKEN_JSON",
        refresh_env_var: str = "GOOGLE_REFRESH_TOKEN",
    ) -> None:
        self._client_secrets_path = Path(client_secrets_path) if client_secrets_path else None
        self._token_path = Path(token_path) if token_path else None
        self._scopes = tuple(scopes or ())
        self._http = http_client or HttpClient()
        self._client_credentials = client_credentials
        self._token_env_var = token_env_var
        self._refresh_env_var = refresh_env_var
        self._cached_token: Optional[OAuthToken] = None

    def _get_credentials(self) -> ClientCredentials:
        if self._client_credentials is None:
            self._client_credentials = load_client_credentials(self._client_secrets_path)
        return self._client_credentials

    def load_token(self) -> Optional[OAuthToken]:
        if self._cached_token is not None:
            return self._cached_token

        env_token_json = os.environ.get(self._token_env_var)
        if env_token_json:
            self._cached_token = OAuthToken.from_dict(json.loads(env_token_json))
            return self._cached_token

        env_refresh = os.environ.get(self._refresh_env_var)
        if env_refresh:
            self._cached_token = OAuthToken(
                access_token="",
                refresh_token=env_refresh,
                expires_at=0.0,
            )
            return self._cached_token

        if self._token_path and self._token_path.exists():
            data = json.loads(self._token_path.read_text(encoding="utf-8"))
            self._cached_token = OAuthToken.from_dict(data)
            return self._cached_token

        return None

    def save_token(self, token: OAuthToken) -> None:
        self._cached_token = token
        if self._token_path is None:
            return
        if (
            os.environ.get(self._token_env_var) or os.environ.get(self._refresh_env_var)
        ) and not self._token_path.exists():
            return
        self._token_path.parent.mkdir(parents=True, exist_ok=True)
        self._token_path.write_text(json.dumps(token.to_dict(), indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(self._token_path, 0o600)
        except OSError:
            pass

    def get_access_token(self) -> str:
        token = self.load_token()
        if token is None:
            raise AuthError(
                "No OAuth token found. Run 'health-cal-sync auth login' first "
                "or set GOOGLE_REFRESH_TOKEN / GOOGLE_TOKEN_JSON."
            )
        if token.access_token and not token.is_expired():
            return token.access_token
        if not token.refresh_token:
            raise AuthError(
                "Access token expired and no refresh_token is stored. "
                "Run 'health-cal-sync auth login' to re-authorize."
            )
        refreshed = self.refresh_access_token(token.refresh_token, existing_scope=token.scope)
        self.save_token(refreshed)
        return refreshed.access_token

    def refresh_access_token(self, refresh_token: str, existing_scope: str = "") -> OAuthToken:
        creds = self._get_credentials()
        try:
            payload = self._http.request_json(
                "POST",
                creds.token_uri,
                form_body={
                    "client_id": creds.client_id,
                    "client_secret": creds.client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except ApiError as exc:
            if "invalid_grant" in exc.body_text or "invalid_grant" in str(exc):
                raise AuthError(
                    "Google OAuth refresh token was revoked or expired (invalid_grant). "
                    "If your GCP OAuth consent screen is in 'Testing' mode, refresh tokens expire "
                    "every 7 days. Switch the OAuth app to 'In production' (or use 'Personal' user "
                    "type on a dedicated GCP project) and run 'health-cal-sync auth login' again."
                ) from exc
            raise AuthError(f"Failed to refresh Google OAuth token: {exc}") from exc

        return OAuthToken(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload.get("refresh_token") or refresh_token),
            expires_at=time.time() + float(payload.get("expires_in", 3600)),
            token_type=str(payload.get("token_type", "Bearer")),
            scope=str(payload.get("scope") or existing_scope),
        )

    def build_authorization_url(
        self,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        scopes: Optional[Sequence[str]] = None,
    ) -> str:
        creds = self._get_credentials()
        scope_list = list(scopes or self._scopes)
        params = {
            "client_id": creds.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scope_list),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{creds.auth_uri}?{urllib.parse.urlencode(params)}"

    def exchange_authorization_code(
        self,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> OAuthToken:
        creds = self._get_credentials()
        payload = self._http.request_json(
            "POST",
            creds.token_uri,
            form_body={
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        token = OAuthToken(
            access_token=str(payload["access_token"]),
            refresh_token=payload.get("refresh_token"),
            expires_at=time.time() + float(payload.get("expires_in", 3600)),
            token_type=str(payload.get("token_type", "Bearer")),
            scope=str(payload.get("scope", "")),
        )
        self.save_token(token)
        return token

    def run_interactive_login(
        self,
        scopes: Optional[Sequence[str]] = None,
        port: int = 0,
        open_browser: bool = True,
        timeout_seconds: float = 300.0,
    ) -> OAuthToken:
        verifier, challenge = generate_pkce_pair()
        expected_state = secrets.token_urlsafe(24)
        callback_result: dict[str, Optional[str]] = {"code": None, "state": None, "error": None}

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                callback_result["code"] = (query.get("code") or [None])[0]
                callback_result["state"] = (query.get("state") or [None])[0]
                callback_result["error"] = (query.get("error") or [None])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                if callback_result["error"]:
                    html = "<h2>Authorization failed.</h2><p>You may close this tab and check the terminal.</p>"
                else:
                    html = "<h2>Authorization complete.</h2><p>You may close this tab and return to the terminal.</p>"
                self.wfile.write(html.encode("utf-8"))

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
        bound_port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{bound_port}/callback"
        auth_url = self.build_authorization_url(
            redirect_uri=redirect_uri,
            state=expected_state,
            code_challenge=challenge,
            scopes=scopes,
        )

        print("Open this URL to authorize health-cal-sync:")
        print(auth_url)
        if open_browser:
            webbrowser.open(auth_url)

        server.timeout = 1.0
        deadline = time.time() + timeout_seconds
        try:
            while time.time() < deadline:
                server.handle_request()
                if callback_result["code"] or callback_result["error"]:
                    break
        finally:
            server.server_close()

        if callback_result["error"]:
            raise AuthError(f"OAuth authorization failed: {callback_result['error']}")
        if not callback_result["code"]:
            raise AuthError("Timed out waiting for OAuth callback.")
        if callback_result["state"] != expected_state:
            raise AuthError("OAuth state mismatch; aborting token exchange.")

        return self.exchange_authorization_code(
            code=callback_result["code"],
            redirect_uri=redirect_uri,
            code_verifier=verifier,
        )


class StaticTokenProvider:
    def __init__(self, access_token: str) -> None:
        self._access_token = access_token

    def get_access_token(self) -> str:
        return self._access_token
