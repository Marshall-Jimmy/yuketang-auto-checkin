"""Optional push notification sender.

Any HTTP endpoint that accepts a plain-text POST works.  The payload contains
course names and check-in results, so prefer a private/self-hosted endpoint
with a long, unguessable token; avoid public push services with weak topic
names (that would broadcast your activity).  Failures are logged and never
interrupt the check-in loop.
"""

from __future__ import annotations

import logging
from typing import Optional

import requests

logger = logging.getLogger(__name__)


class Notifier:
    def __init__(self, url: str = "", *, timeout: float = 5.0, session: Optional[requests.Session] = None) -> None:
        self.url = (url or "").strip()
        self.timeout = timeout
        self._session = session or requests.Session()

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def send(self, title: str, text: str = "") -> bool:
        """POST ``[title] text`` as UTF-8 plain text.  Never raises."""
        if not self.enabled:
            return False
        body = ("[%s] %s" % (title, text)).strip() if text else title
        try:
            resp = self._session.post(
                self.url,
                data=body.encode("utf-8"),
                headers={"Content-Type": "text/plain; charset=utf-8"},
                timeout=self.timeout,
            )
            ok = 200 <= int(getattr(resp, "status_code", 0)) < 300
            if not ok:
                logger.warning("通知推送返回 HTTP %s", getattr(resp, "status_code", "?"))
            return ok
        except Exception as exc:  # noqa: BLE001
            logger.warning("通知推送失败：%s", exc)
            return False
