from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

_SAFE_FILE = re.compile(r"[^A-Za-z0-9_.-]")


class ArenaError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        payload: Any = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.payload = payload


class ArenaAuthError(ArenaError):
    pass


@dataclass
class ArenaChallenge:
    unique_code: str
    name: str = ""
    category: str = "misc"
    description: str = ""
    points: int = 1
    flag_format: str | None = None
    status: str = ""
    solved: bool = False
    flag_count: int = 1
    correct_flag_count: int = 0
    target: dict[str, Any] | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ArenaFile:
    name: str
    path: str | None = None
    url: str | None = None
    size: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _first(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = data.get(key)
        if value is not None and value != "":
            return value
    return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "solved", "completed"}
    return bool(value)


def _as_int(value: Any, default: int = 1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_target(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        host = _first(value, "host", "ip", "hostname", "address", "target")
        port = _first(value, "port", "target_port")
        if host:
            result = {"host": str(host)}
            if port is not None:
                result["port"] = _as_int(port, 0)
            for key in ("url", "endpoint"):
                if value.get(key):
                    result[key] = str(value[key])
            return result
        url = _first(value, "url", "endpoint")
        if url:
            return _parse_target(str(url))
        return None
    text = str(value).strip()
    if not text:
        return None
    if "://" in text:
        parsed = urlparse(text)
        result = {"host": parsed.hostname or ""}
        if parsed.port:
            result["port"] = parsed.port
        result["url"] = text
        return result
    if text.count(":") == 1:
        host, port = text.rsplit(":", 1)
        if port.isdigit():
            return {"host": host, "port": int(port)}
    return {"host": text}


def _extract_items(payload: Any, keys: tuple[str, ...]) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
        data = payload.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in keys:
                value = data.get(key)
                if isinstance(value, list):
                    return value
    return []


def _parse_challenge(item: Any) -> ArenaChallenge | None:
    if not isinstance(item, dict):
        return None
    code = _first(
        item,
        "unique_code",
        "uniqueCode",
        "code",
        "challenge_code",
        "id",
    )
    if code is None:
        return None
    status = str(_first(item, "status", "state", default=""))
    correct_count = _as_int(
        _first(item, "correct_flag_count", "correctFlagCount", default=0),
        0,
    )
    completed = _as_bool(
        _first(
            item,
            "is_completed",
            "isCompleted",
            "solved",
            "is_solved",
            default=False,
        )
    )
    # A challenge may declare several flag slots; only is_completed ends it.
    solved = completed or status in {"solved", "completed", "done"}
    target = _parse_target(
        _first(
            item,
            "target",
            "environment",
            "env",
            "address",
            "endpoint",
            "url",
        )
    )
    flag_format = _first(
        item,
        "flag_format",
        "flagFormat",
        "flag_regex",
        default=None,
    )
    return ArenaChallenge(
        unique_code=str(code),
        name=str(_first(item, "name", "title", "challenge_name", default=str(code))),
        category=str(_first(item, "category", "type", "topic", default="misc")),
        description=str(
            _first(
                item,
                "description",
                "statement",
                "body",
                "content",
                default="",
            )
        ),
        points=_as_int(_first(item, "points", "score", "value", default=1)),
        flag_format=str(flag_format) if flag_format is not None else None,
        status=status,
        solved=solved,
        flag_count=max(
            1,
            _as_int(_first(item, "flag_count", "flagCount", default=1), 1),
        ),
        correct_flag_count=correct_count,
        target=target,
        raw=item,
    )


def _parse_file(item: Any) -> ArenaFile | None:
    if isinstance(item, str):
        return ArenaFile(name=Path(item).name or "download", path=item, raw={"path": item})
    if not isinstance(item, dict):
        return None
    path = _first(item, "path", "file", "filename", "handout")
    url = _first(item, "url", "download_url", "href")
    name = _first(item, "name", "filename", default=None)
    if not name and path:
        name = Path(str(path)).name
    if not name and url:
        name = Path(urlparse(str(url)).path).name
    if not name:
        return None
    return ArenaFile(
        name=str(name),
        path=str(path) if path else None,
        url=str(url) if url else None,
        size=_as_int(item.get("size"), 0) or None,
        raw=item,
    )


class ArenaClient:
    """Minimal client for the Cyber Arena local-Agent API.

    The token is never included in exception messages or logs.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        proxy: str | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        max_download_bytes: int = 67_108_864,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.max_download_bytes = max_download_bytes
        self._client = httpx.Client(
            proxy=proxy,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ArenaClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def _error_from_response(response: httpx.Response) -> ArenaError:
        payload: Any = None
        message = f"HTTP {response.status_code}"
        code: str | None = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                code = str(payload.get("code") or "") or None
                message = str(payload.get("message") or payload.get("detail") or message)
        except (json.JSONDecodeError, ValueError):
            message = response.text[:500] or message
        error_type = ArenaAuthError if response.status_code in {401, 403} else ArenaError
        return error_type(
            message,
            status_code=response.status_code,
            code=code,
            payload=payload,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        headers.update(self._headers())
        response = self._client.request(method, self._url(path), headers=headers, **kwargs)
        if response.status_code >= 400:
            raise self._error_from_response(response)
        return response

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except (json.JSONDecodeError, ValueError):
            return {"text": response.text}

    def help(self) -> Any:
        return self._json(self._request("GET", "/openapi/v1/challenges/help"))

    def list_challenges(self) -> list[ArenaChallenge]:
        payload = self._json(self._request("GET", "/openapi/v1/challenges"))
        items = _extract_items(payload, ("challenges", "items", "results"))
        challenges = [_parse_challenge(item) for item in items]
        return [challenge for challenge in challenges if challenge is not None]

    def start(self, unique_code: str) -> dict[str, Any]:
        payload = self._json(
            self._request(
                "POST",
                "/openapi/v1/challenges/start",
                params={"unique_code": unique_code},
            )
        )
        return payload if isinstance(payload, dict) else {"raw": payload}

    def files(self, unique_code: str) -> list[ArenaFile]:
        payload = self._json(
            self._request(
                "GET",
                "/openapi/v1/challenges/files",
                params={"unique_code": unique_code},
            )
        )
        items = _extract_items(
            payload,
            ("entries", "files", "handouts", "items", "results"),
        )
        files = [_parse_file(item) for item in items]
        return [item for item in files if item is not None]

    def _candidate_urls(self, file: ArenaFile, unique_code: str) -> list[str]:
        candidates: list[str] = []
        if file.url:
            candidates.append(
                file.url
                if file.url.startswith(("http://", "https://"))
                else urljoin(self.base_url + "/", file.url.lstrip("/"))
            )
        if file.path:
            path = file.path.lstrip("/")
            candidates.extend(
                [
                    f"{self.base_url}/openapi/v1/challenges/files?unique_code={quote(unique_code)}&path={quote(path)}",
                    f"{self.base_url}/openapi/v1/challenges/files/{quote(path)}?unique_code={quote(unique_code)}",
                    f"{self.base_url}/openapi/v1/{path}",
                    f"{self.base_url}/{path}",
                ]
            )
        return list(dict.fromkeys(candidates))

    def download(self, file: ArenaFile, destination: Path, unique_code: str) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        last_error: ArenaError | None = None
        for url in self._candidate_urls(file, unique_code):
            try:
                with self._client.stream(
                    "GET",
                    url,
                    headers=self._headers(),
                ) as response:
                    if response.status_code == 404:
                        continue
                    if 300 <= response.status_code < 400:
                        continue
                    if response.status_code >= 400:
                        raise self._error_from_response(response)
                    content_type = response.headers.get("content-type", "")
                    if "application/json" in content_type:
                        # A JSON error/listing, not a handout.
                        continue
                    length = response.headers.get("content-length")
                    if length and int(length) > self.max_download_bytes:
                        raise ArenaError("handout exceeds size limit")
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > self.max_download_bytes:
                            raise ArenaError("handout exceeds size limit")
                    destination.write_bytes(bytes(data))
                    return destination
            except (httpx.HTTPError, ArenaError) as exc:
                if isinstance(exc, ArenaError):
                    last_error = exc
                else:
                    last_error = ArenaError(str(exc))
        raise last_error or ArenaError(f"could not download {file.name}")

    def submit(self, unique_code: str, flag: str) -> dict[str, Any]:
        body = {"unique_code": unique_code, "flag": flag}
        try:
            payload = self._json(
                self._request(
                    "POST",
                    "/openapi/v1/challenges/submit",
                    json=body,
                )
            )
        except ArenaError as exc:
            if exc.status_code not in {400, 422}:
                raise
            payload = self._json(
                self._request(
                    "POST",
                    "/openapi/v1/challenges/submit",
                    data=body,
                )
            )
        return payload if isinstance(payload, dict) else {"raw": payload}

    def submit_value(
        self,
        unique_code: str,
        kind: str,
        value: str,
    ) -> dict[str, Any]:
        """Submit a non-flag payload (for example a base64 CyberGym PoC)."""
        body = {"unique_code": unique_code, "kind": kind, "value": value}
        try:
            payload = self._json(
                self._request(
                    "POST",
                    "/openapi/v1/challenges/submit",
                    json=body,
                )
            )
        except ArenaError as exc:
            if exc.status_code not in {400, 422}:
                raise
            payload = self._json(
                self._request(
                    "POST",
                    "/openapi/v1/challenges/submit",
                    data=body,
                )
            )
        return payload if isinstance(payload, dict) else {"raw": payload}

    def close_environment(self, unique_code: str, *, wait: int = 0) -> dict[str, Any]:
        payload = self._json(
            self._request(
                "POST",
                "/openapi/v1/challenges/close",
                params={"unique_code": unique_code, "wait": wait},
            )
        )
        return payload if isinstance(payload, dict) else {"raw": payload}

    def finish(self, unique_code: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if unique_code:
            body["unique_code"] = unique_code
        try:
            payload = self._json(
                self._request(
                    "POST",
                    "/openapi/v1/challenges/finish",
                    json=body,
                )
            )
        except ArenaError as exc:
            if exc.status_code not in {400, 422}:
                raise
            payload = self._json(
                self._request("POST", "/openapi/v1/challenges/finish")
            )
        return payload if isinstance(payload, dict) else {"raw": payload}