"""Rain Classroom (雨课堂) check-in client.

Only the protocol pieces needed for automatic attendance check-in are
implemented here:

* poll the lessons that are currently being taught
  (``GET /api/v3/classroom/on-lesson-upcoming-exam``);
* check in without scanning a QR code by sending the community-observed
  ``source=91`` value to ``POST /api/v3/lesson/checkin``;
* read basic metadata for the lesson / the signed-in user.

No image decoding, QR forging or exam/homework logic lives in this package.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_DOMAIN = "www.yuketang.cn"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:104.0) "
    "Gecko/20100101 Firefox/104.0"
)

# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

URL_ON_LESSON = "https://{domain}/api/v3/classroom/on-lesson-upcoming-exam"
URL_CHECKIN = "https://{domain}/api/v3/lesson/checkin"
URL_LESSON_BASIC_INFO = "https://{domain}/api/v3/lesson/basic-info"
URL_USER_BASIC_INFO = "https://{domain}/api/v3/user/basic-info"

# ---------------------------------------------------------------------------
# Check-in source values
# ---------------------------------------------------------------------------

#: Community-discovered magic value: entering a v3 classroom with ``source=91``
#: is accepted without a dynamic-QR ticket.  It is NOT part of the official
#: enum and the server may stop honouring it at any time.
NO_SCAN_SOURCE = 91

#: Regular QR-code check-in source.  Requires a ``ticket`` obtained through the
#: App-only scan -> verify chain; a bare ``source=21`` request will be refused
#: by lessons that enforce dynamic QR codes (error 50070).
QR_SOURCE = 21

SOURCE_LABELS: Dict[int, str] = {
    91: "免扫码进课堂（动态码绕过，社区发现）",
    21: "二维码",
    23: "APP 点击课堂",
    5: "微信 / 小程序",
    14: "PC / Web",
    22: "暗号",
    1: "微信 / 扫二维码",
}

VALID_SOURCES = frozenset(SOURCE_LABELS)

#: Mobile markers used only for ticket-based v3 requests (scan -> verify chain).
APP_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Android",
    "version": "1.3.7",
    "x-app-flow": "v3",
    "xtua": "client=app&tag=1.3.7&platform=Android",
    "x-client": "app",
    "xtbz": "ykt",
}


class YktError(Exception):
    """A structured error returned by (or while talking to) Yuketang."""

    def __init__(self, code: Any, message: str, *, stage: str = "request") -> None:
        self.code = code
        self.message = message or ""
        self.stage = stage
        super().__init__("[%s] %s (%s)" % (stage, self.message, self.code))


class SessionExpiredError(YktError):
    """The ``sessionid`` cookie is missing, expired or rejected."""


@dataclass
class OnLesson:
    """One lesson that is currently live."""

    lesson_id: str
    course_name: str
    classroom_id: str
    classroom_name: str = ""
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, item: Dict[str, Any]) -> "OnLesson":
        return cls(
            lesson_id=str(item.get("lessonId") or ""),
            course_name=str(item.get("courseName") or ""),
            classroom_id=str(item.get("classroomId") or ""),
            classroom_name=str(item.get("classroomName") or ""),
            raw=item,
        )


@dataclass
class CheckinResult:
    lesson_id: str
    source: int
    lesson_token: str
    set_auth: str = field(repr=False)
    code: Any = 0
    message: str = ""
    ticket_used: bool = False


def validate_source(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("source 必须是整数")
    try:
        source = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("source 必须是整数") from exc
    if source not in VALID_SOURCES:
        raise ValueError(
            "未知的 source=%r，可用值：%s" % (value, ", ".join(str(s) for s in sorted(VALID_SOURCES)))
        )
    return source


def build_checkin_payload(
    lesson_id: Any,
    source: int,
    *,
    join_if_not_in: bool = False,
    ticket: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the JSON body for ``POST /api/v3/lesson/checkin``.

    ``source=91`` always opts into ``joinIfNotIn`` (same as the reference
    mobile client's classroom-entry path).  A ticket is only attached when the
    caller actually holds one.
    """
    source = validate_source(source)
    payload: Dict[str, Any] = {"source": source, "lessonId": lesson_id}
    if join_if_not_in or source == NO_SCAN_SOURCE:
        payload["joinIfNotIn"] = True
    ticket_value = ticket.strip() if isinstance(ticket, str) else ""
    if ticket_value:
        payload["ticket"] = ticket_value
    return payload


class RainClassroomClient:
    """Small client for the Rain Classroom web session.

    Parameters
    ----------
    sessionid:
        Value of the ``sessionid`` cookie from ``www.yuketang.cn``.
    domain:
        API host, defaults to ``www.yuketang.cn``.
    session:
        Optional ``requests.Session``-compatible object (used by tests).
    """

    def __init__(
        self,
        sessionid: str,
        domain: str = DEFAULT_DOMAIN,
        *,
        session: Optional[requests.Session] = None,
        timeout: float = 10.0,
        user_agent: str = DEFAULT_USER_AGENT,
        retries: int = 2,
    ) -> None:
        sessionid = (sessionid or "").strip()
        if not sessionid:
            raise ValueError("sessionid 不能为空")
        domain = (domain or "").strip() or DEFAULT_DOMAIN
        if "://" in domain or "/" in domain:
            raise ValueError("domain 只写主机名，例如 www.yuketang.cn")
        self.sessionid = sessionid
        self.domain = domain
        self.timeout = timeout
        self.user_agent = user_agent
        self.retries = max(0, int(retries))
        self._session = session or requests.Session()
        self._session.headers.pop("User-Agent", None)
        self.authorization: Optional[str] = None

    # -- low level ---------------------------------------------------------

    def _url(self, template: str) -> str:
        return template.format(domain=self.domain)

    def _web_headers(self) -> Dict[str, str]:
        return {
            "Cookie": "sessionid=%s" % self.sessionid,
            "Referer": "https://%s/" % self.domain,
            "xt-agent": "web",
            "User-Agent": self.user_agent,
        }

    def _request(
        self,
        method: str,
        template: str,
        *,
        stage: str,
        params: Optional[dict] = None,
        payload: Optional[dict] = None,
        app_headers: bool = False,
        with_auth: bool = False,
    ) -> requests.Response:
        headers = self._web_headers()
        if app_headers:
            headers.pop("xt-agent", None)
            headers.update(APP_HEADERS)
        if with_auth and self.authorization:
            headers["Authorization"] = "Bearer %s" % self.authorization
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload)
        url = self._url(template)

        last_exc: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                resp = self._session.request(
                    method, url, headers=headers, params=params, data=data, timeout=self.timeout
                )
            except requests.RequestException as exc:  # network hiccup -> retry
                last_exc = exc
                if attempt < self.retries:
                    continue
                raise YktError("network_error", "请求雨课堂失败：%s" % exc.__class__.__name__, stage=stage) from exc
            if resp.status_code >= 500 and attempt < self.retries:
                continue
            return resp
        raise YktError("network_error", "请求雨课堂失败：%s" % last_exc, stage=stage)

    @staticmethod
    def _read_json(resp: requests.Response, *, stage: str) -> Dict[str, Any]:
        if resp.status_code == 401:
            raise SessionExpiredError("session_expired", "登录态无效或已过期（HTTP 401）", stage=stage)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise YktError("invalid_json", "雨课堂返回的不是 JSON（HTTP %s）" % resp.status_code, stage=stage) from exc
        if not isinstance(data, dict):
            raise YktError("invalid_json", "雨课堂返回了非预期的 JSON", stage=stage)
        return data

    @staticmethod
    def _header(resp: requests.Response, name: str) -> Optional[str]:
        headers = getattr(resp, "headers", {}) or {}
        want = name.lower()
        for key, value in headers.items():
            if str(key).lower() == want and value:
                return str(value)
        return None

    # -- public API --------------------------------------------------------

    def whoami(self) -> Dict[str, Any]:
        """Return basic profile info of the signed-in account."""
        resp = self._request("GET", URL_USER_BASIC_INFO, stage="whoami")
        data = self._read_json(resp, stage="whoami")
        if data.get("code") != 0:
            raise SessionExpiredError(
                data.get("code"), data.get("msg") or "登录态无效或已过期", stage="whoami"
            )
        return data.get("data") or {}

    def on_lessons(self) -> List[OnLesson]:
        """Return the lessons that are currently live for this account."""
        resp = self._request("GET", URL_ON_LESSON, stage="poll")
        data = self._read_json(resp, stage="poll")
        code = data.get("code")
        if code != 0:
            raise SessionExpiredError(code, data.get("msg") or "拉取正在上课列表失败（登录态可能已过期）", stage="poll")
        payload = data.get("data") or {}
        items = payload.get("onLessonClassrooms") or []
        out: List[OnLesson] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            lesson = OnLesson.from_api(item)
            if lesson.lesson_id:
                out.append(lesson)
        return out

    def lesson_basic_info(self) -> Dict[str, Any]:
        """Best-effort metadata for the lesson just checked into."""
        try:
            resp = self._request("GET", URL_LESSON_BASIC_INFO, stage="basic_info", with_auth=True)
            data = self._read_json(resp, stage="basic_info")
        except YktError as exc:
            logger.debug("lesson basic-info failed: %s", exc)
            return {}
        if data.get("code") != 0:
            return {}
        return data.get("data") or {}

    def checkin(
        self,
        lesson_id: Any,
        source: int = NO_SCAN_SOURCE,
        *,
        join_if_not_in: bool = False,
        ticket: Optional[str] = None,
    ) -> CheckinResult:
        """POST the check-in request and return the issued lesson token.

        ``source=91`` uses plain web headers (the tested path).  When a
        ``ticket`` is supplied the request is sent with the mobile headers of
        the v3 QR chain instead.
        """
        payload = build_checkin_payload(
            lesson_id, source, join_if_not_in=join_if_not_in, ticket=ticket
        )
        ticket_value = isinstance(ticket, str) and bool(ticket.strip())
        resp = self._request(
            "POST",
            URL_CHECKIN,
            stage="checkin",
            payload=payload,
            app_headers=ticket_value,
        )
        data = self._read_json(resp, stage="checkin")
        code = data.get("code")
        if code != 0:
            raise YktError(
                code if code is not None else "checkin_failed",
                data.get("msg") or "签到失败",
                stage="checkin",
            )

        set_auth = self._header(resp, "Set-Auth")
        body = data.get("data") if isinstance(data.get("data"), dict) else {}
        lesson_token = body.get("lessonToken")
        if not set_auth:
            raise YktError("missing_set_auth", "签到响应缺少 Set-Auth", stage="checkin")
        if not isinstance(lesson_token, str) or not lesson_token:
            raise YktError("missing_lesson_token", "签到响应缺少 lessonToken", stage="checkin")

        self.authorization = set_auth
        return CheckinResult(
            lesson_id=str(lesson_id),
            source=payload["source"],
            lesson_token=lesson_token,
            set_auth=set_auth,
            code=code,
            message=str(data.get("msg") or ""),
            ticket_used=ticket_value,
        )
