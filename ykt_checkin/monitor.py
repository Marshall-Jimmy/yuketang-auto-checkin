"""Poll live lessons and check in automatically."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from .client import CheckinResult, OnLesson, RainClassroomClient, SessionExpiredError, YktError
from .config import AccountConfig
from .notify import Notifier
from .state import StateStore

logger = logging.getLogger("ykt_checkin.monitor")

RETRY_MAX_SECONDS = 120.0


class AccountWorker:
    """One worker per account: poll -> wait delay -> check in -> remember."""

    def __init__(
        self,
        account: AccountConfig,
        client: RainClassroomClient,
        *,
        state: StateStore,
        notifier: Optional[Notifier] = None,
        clock: Callable[[], float] = time.time,
        retry_max: float = RETRY_MAX_SECONDS,
    ) -> None:
        self.account = account
        self.client = client
        self.state = state
        self.notifier = notifier or Notifier("")
        self._clock = clock
        self._retry_max = float(retry_max)
        self._stop = threading.Event()
        # lesson_id -> {"attempts": int, "next_at": epoch seconds}
        self._retry: Dict[str, Dict[str, float]] = {}
        self.session_expired: Optional[BaseException] = None

    # -- lifecycle ---------------------------------------------------------

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _wait(self, seconds: float) -> bool:
        """Wait up to ``seconds``; return False if stop was requested."""
        if seconds <= 0:
            return not self._stop.is_set()
        return not self._stop.wait(seconds)

    # -- one poll cycle ----------------------------------------------------

    def tick(self) -> None:
        """Poll once and handle every eligible lesson.

        May raise :class:`SessionExpiredError` when the sessionid is dead;
        other per-lesson failures are handled inside ``_handle``.
        """
        lessons = self.client.on_lessons()
        active_ids = set()
        for lesson in lessons:
            active_ids.add(lesson.lesson_id)
            self._maybe_checkin(lesson)
        for lesson_id in list(self._retry):
            if lesson_id not in active_ids:
                self._retry.pop(lesson_id, None)

    def _maybe_checkin(self, lesson: OnLesson) -> None:
        name = self.account.name
        if not self.account.course_allowed(lesson.course_name, lesson.classroom_id):
            logger.debug("[%s] 跳过课程 %s（被 include/exclude 过滤）", name, lesson.course_name)
            return
        if self.state.is_checked_in(name, lesson.lesson_id):
            return
        retry = self._retry.get(lesson.lesson_id)
        if retry and self._clock() < retry["next_at"]:
            return
        self._handle(lesson)

    def _handle(self, lesson: OnLesson) -> Optional[CheckinResult]:
        name = self.account.name
        if not self._stop.is_set():
            logger.info(
                "[%s] 发现正在上的课：%s（lessonId=%s），%s 秒后自动签到",
                name, lesson.course_name or "?", lesson.lesson_id, self.account.checkin_delay,
            )
            if self.account.checkin_delay > 0 and not self._wait(self.account.checkin_delay):
                return None
        if self._stop.is_set():
            return None

        now = self._clock()
        try:
            result = self.client.checkin(
                lesson.lesson_id,
                self.account.source,
                join_if_not_in=self.account.join_if_not_in,
            )
        except SessionExpiredError:
            raise
        except YktError as exc:
            previous = self._retry.get(lesson.lesson_id) or {}
            attempts = int(previous.get("attempts", 0)) + 1
            base = max(float(self.account.poll_interval), 5.0)
            backoff = min(base * (2 ** (attempts - 1)), self._retry_max)
            self._retry[lesson.lesson_id] = {"attempts": attempts, "next_at": now + backoff}
            self.state.record(
                name, lesson.lesson_id,
                status="error", source=self.account.source,
                code=exc.code, message=exc.message, attempts=attempts,
                course=lesson.course_name, classroom_id=lesson.classroom_id,
                now=now,
            )
            logger.warning(
                "[%s] 签到失败 lesson=%s：%s（%s），%.0f 秒后重试（第 %d 次）",
                name, lesson.lesson_id, exc.message, exc.code, backoff, attempts,
            )
            self.notifier.send(
                "雨课堂签到失败",
                "%s：%s（%s），%.0f 秒后重试" % (lesson.course_name or lesson.lesson_id, exc.message, exc.code, backoff),
            )
            return None

        self._retry.pop(lesson.lesson_id, None)
        meta = self.client.lesson_basic_info() or {}
        teacher = meta.get("teacher") if isinstance(meta.get("teacher"), dict) else {}
        lesson_name = str(meta.get("lessonName") or meta.get("courseName") or lesson.course_name or "")
        classroom_id = str(meta.get("classroomId") or meta.get("classroom_id") or lesson.classroom_id or "")
        teacher_name = str(teacher.get("name") or "") if isinstance(teacher, dict) else ""

        self.state.record(
            name, lesson.lesson_id,
            status="success", source=result.source, message=result.message,
            ticket_used=result.ticket_used,
            course=lesson.course_name or lesson_name,
            lesson_name=lesson_name, classroom_id=classroom_id,
            teacher_name=teacher_name,
            checked_at=now, now=now,
        )
        logger.info(
            "[%s] 签到成功：%s（lessonId=%s）source=%s message=%s",
            name, lesson_name or lesson.course_name or "?", lesson.lesson_id, result.source, result.message,
        )
        self.notifier.send(
            "雨课堂签到成功",
            "%s 已签到（source=%s）" % (lesson_name or lesson.course_name or lesson.lesson_id, result.source),
        )
        return result

    # -- long running loop -------------------------------------------------

    def run(self) -> None:
        """Run forever (until :meth:`stop` or the session dies)."""
        logger.info("[%s] 开始监听雨课堂正在上的课（每 %.0f 秒一次）", self.account.name, self.account.poll_interval)
        while not self._stop.is_set():
            try:
                self.tick()
            except SessionExpiredError as exc:
                self.session_expired = exc
                logger.error("[%s] 登录态失效，停止监听：%s", self.account.name, exc)
                self.notifier.send(
                    "雨课堂登录态失效",
                    "%s 的 sessionid 已失效或过期，请重新获取后重启。" % self.account.name,
                )
                break
            except YktError as exc:
                logger.warning("[%s] 本轮轮询失败，稍后重试：%s", self.account.name, exc)
            except Exception:  # noqa: BLE001
                logger.exception("[%s] 轮询时出现未预期的错误，稍后重试", self.account.name)
            if not self._wait(self.account.poll_interval):
                break
