from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

logger = logging.getLogger(__name__)

DEFAULT_SNAPSHOT_URLS = [
    "https://dazn-versions.amagi.tv/data/live/dazn-blu4x/snapshot.json",
    "https://dazn-versions.amagi.tv/data/live/dazn-grn4x/snapshot.json",
    "https://dazn-versions.amagi.tv/data/live/dazn-red4x/snapshot.json",
    "https://dazn-versions.amagi.tv/data/live/dazn-yel4x/snapshot.json",
    "https://dazn-versions.amagi.tv/data/live/dazn-liprd/snapshot.json",
]
DEFAULT_SNAPSHOT_URL = DEFAULT_SNAPSHOT_URLS[2]
DEFAULT_CLIENT_ID = "31f8ndggbrjktln4e9033pkdp6"
DEFAULT_REDIRECT_URI = "https://dazn-versions.amagi.tv"
COGNITO_DOMAIN = "https://dazn-versions-amagi.auth.eu-west-1.amazoncognito.com"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_CSRF_RE = re.compile(
    r'name=["\']_csrf["\']\s+value=["\']([^"\']+)["\']'
    r'|value=["\']([^"\']+)["\']\s+name=["\']_csrf["\']',
    re.IGNORECASE,
)


class SnapshotFetchError(Exception):
    """Raised when login or snapshot download fails."""


def system_id_from_url(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 2 and parts[-1] == "snapshot.json":
        return parts[-2]
    return path or url


def parse_snapshot_urls(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return list(DEFAULT_SNAPSHOT_URLS)
    urls = [item.strip() for item in re.split(r"[\s,;]+", raw) if item.strip()]
    return urls or list(DEFAULT_SNAPSHOT_URLS)


class AmagiClient:
    def __init__(
        self,
        username: str,
        password: str,
        client_id: str = DEFAULT_CLIENT_ID,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
        timeout: int = 30,
    ) -> None:
        self.username = username
        self.password = password
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self._logged_in = False

    def reset(self) -> None:
        self.session.cookies.clear()
        self._logged_in = False

    def fetch_snapshot(self, snapshot_url: str) -> Any:
        if not self._logged_in:
            self.login(snapshot_url)
        payload = self._get_snapshot(snapshot_url)
        if payload is not None:
            return payload
        logger.info("Snapshot was not JSON; logging in again")
        self._logged_in = False
        self.session.cookies.clear()
        self.login(snapshot_url)
        payload = self._get_snapshot(snapshot_url)
        if payload is None:
            raise SnapshotFetchError(
                "Authenticated request did not return JSON snapshot"
            )
        return payload

    def login(self, snapshot_url: str) -> None:
        try:
            response = self.session.get(snapshot_url, timeout=self.timeout)
        except requests.TooManyRedirects as exc:
            raise SnapshotFetchError(
                "Cognito login redirected too many times; session was stale"
            ) from exc
        html = response.text
        if _looks_like_json(response):
            self._logged_in = True
            return

        csrf = _extract_csrf(html)
        if not csrf:
            raise SnapshotFetchError(
                "Cognito login page did not include a CSRF token"
            )

        action = _form_action(html, response.url)
        login_response = self.session.post(
            action,
            data={
                "username": self.username,
                "password": self.password,
                "_csrf": csrf,
                "cognitoAsfData": "",
                "signInSubmitButton": "Sign in",
            },
            headers={"Referer": response.url},
            timeout=self.timeout,
        )

        if "cognitoSignInForm" in login_response.text and not _looks_like_json(
            login_response
        ):
            raise SnapshotFetchError(
                "Cognito login failed; check username and password"
            )

        snapshot = self._get_snapshot(snapshot_url)
        if snapshot is None and "cognitoSignInForm" in login_response.text:
            raise SnapshotFetchError(
                "Cognito login failed; check username and password"
            )
        self._logged_in = True

    def _get_snapshot(self, snapshot_url: str) -> Any | None:
        try:
            response = self.session.get(snapshot_url, timeout=self.timeout)
        except requests.TooManyRedirects:
            return None
        if not _looks_like_json(response):
            return None
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise SnapshotFetchError("Snapshot body was not valid JSON") from exc


def _looks_like_json(response: requests.Response) -> bool:
    content_type = response.headers.get("Content-Type", "").lower()
    if "application/json" in content_type:
        return True
    text = response.text.lstrip()
    return bool(text) and text[0] in "{["


def _extract_csrf(html: str) -> str | None:
    match = _CSRF_RE.search(html)
    if not match:
        return None
    return match.group(1) or match.group(2)


def _form_action(html: str, current_url: str) -> str:
    match = re.search(
        r'<form[^>]*action=["\']([^"\']+)["\']', html, re.IGNORECASE
    )
    if not match:
        return urljoin(
            COGNITO_DOMAIN,
            "/login"
            f"?client_id={DEFAULT_CLIENT_ID}"
            f"&redirect_uri={DEFAULT_REDIRECT_URI}"
            "&response_type=code",
        )
    return urljoin(current_url, match.group(1).replace("&amp;", "&"))
