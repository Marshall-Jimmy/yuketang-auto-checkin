import tempfile
import unittest
from pathlib import Path

from ykt_checkin.client import CheckinResult, OnLesson, SessionExpiredError, YktError, NO_SCAN_SOURCE
from ykt_checkin.config import AccountConfig
from ykt_checkin.monitor import AccountWorker
from ykt_checkin.state import StateStore


class FakeClient:
    def __init__(self, lessons=None, checkin_error=None, poll_error=None, basic_info=None):
        self.lessons = list(lessons or [])
        self.checkin_error = checkin_error
        self.poll_error = poll_error
        self.basic_info = basic_info or {}
        self.checkin_calls = []
        self.poll_calls = 0

    def on_lessons(self):
        self.poll_calls += 1
        if self.poll_error is not None:
            raise self.poll_error
        return list(self.lessons)

    def checkin(self, lesson_id, source=NO_SCAN_SOURCE, *, join_if_not_in=False, ticket=None):
        self.checkin_calls.append({"lesson_id": str(lesson_id), "source": source,
                                   "join_if_not_in": join_if_not_in, "ticket": ticket})
        if self.checkin_error is not None:
            raise self.checkin_error
        return CheckinResult(lesson_id=str(lesson_id), source=source, lesson_token="tok",
                             set_auth="auth", message="OK")

    def lesson_basic_info(self):
        return dict(self.basic_info)


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, text=""):
        self.sent.append((title, text))
        return True


def lesson(lesson_id="1848", course="数字电子技术", classroom="31503931"):
    return OnLesson(lesson_id=lesson_id, course_name=course, classroom_id=classroom)


def make_worker(client, tmpdir, **acc_overrides):
    defaults = dict(name="main", sessionid="s", checkin_delay=0, poll_interval=5)
    defaults.update(acc_overrides)
    acc = AccountConfig(**defaults)
    state = StateStore(Path(tmpdir) / "state.json")
    notifier = FakeNotifier()
    clock = {"now": 1000.0}
    worker = AccountWorker(acc, client, state=state, notifier=notifier,
                           clock=lambda: clock["now"])
    return worker, state, notifier, clock


class MonitorTests(unittest.TestCase):
    def test_checks_in_new_lesson_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson()],
                                basic_info={"lessonName": "数字电子技术 第12讲", "teacher": {"name": "陈燕楠"}})
            worker, state, notifier, _ = make_worker(client, tmp)
            worker.tick()
            worker.tick()
            self.assertEqual(len(client.checkin_calls), 1)
            call = client.checkin_calls[0]
            self.assertEqual(call["lesson_id"], "1848")
            self.assertEqual(call["source"], 91)
            self.assertTrue(call["join_if_not_in"])
            entry = state.lesson("main", "1848")
            self.assertEqual(entry["status"], "success")
            self.assertEqual(entry["source"], 91)
            self.assertEqual(entry["teacher_name"], "陈燕楠")
            self.assertEqual(entry["lesson_name"], "数字电子技术 第12讲")
            self.assertEqual(len(notifier.sent), 1)
            self.assertIn("签到成功", notifier.sent[0][0])

    def test_second_lesson_triggers_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson("111")])
            worker, _, _, _ = make_worker(client, tmp)
            worker.tick()
            client.lessons = [lesson("222")]
            worker.tick()
            self.assertEqual([c["lesson_id"] for c in client.checkin_calls], ["111", "222"])

    def test_excluded_course_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson(course="电机学-2", classroom="31503949")])
            worker, _, _, _ = make_worker(client, tmp, exclude_courses=["电机"])
            worker.tick()
            self.assertEqual(client.checkin_calls, [])

    def test_failure_backs_off_then_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson()], checkin_error=YktError(50070, "需要动态码", stage="checkin"))
            worker, state, notifier, clock = make_worker(client, tmp, poll_interval=5)
            worker.tick()
            self.assertEqual(len(client.checkin_calls), 1)
            self.assertEqual(state.lesson("main", "1848")["status"], "error")
            self.assertEqual(state.lesson("main", "1848")["code"], 50070)
            self.assertIn("签到失败", notifier.sent[0][0])

            # still inside backoff window -> no new attempt
            clock["now"] += 3
            worker.tick()
            self.assertEqual(len(client.checkin_calls), 1)

            # after the window -> second attempt
            clock["now"] += 5
            worker.tick()
            self.assertEqual(len(client.checkin_calls), 2)

            # success now -> clears failure and remembers
            client.checkin_error = None
            clock["now"] += 60
            worker.tick()
            self.assertEqual(len(client.checkin_calls), 3)
            self.assertEqual(state.lesson("main", "1848")["status"], "success")

    def test_session_expired_propagates_from_tick(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(poll_error=SessionExpiredError(20003, "请先登录", stage="poll"))
            worker, _, _, _ = make_worker(client, tmp)
            with self.assertRaises(SessionExpiredError):
                worker.tick()

    def test_run_stops_on_session_expired(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(poll_error=SessionExpiredError(20003, "请先登录", stage="poll"))
            worker, _, notifier, _ = make_worker(client, tmp, poll_interval=1)
            worker.run()
            self.assertIsNotNone(worker.session_expired)
            self.assertIn("登录态失效", notifier.sent[0][0])

    def test_run_survives_transient_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(poll_error=YktError("network_error", "网络抖动", stage="poll"))
            worker, _, _, _ = make_worker(client, tmp, poll_interval=1)
            import threading
            timer = threading.Timer(0.3, worker.stop)
            timer.start()
            worker.run()
            timer.cancel()
            self.assertGreaterEqual(client.poll_calls, 1)
            self.assertIsNone(worker.session_expired)

    def test_checkin_delay_zero_and_source_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson()])
            worker, state, _, _ = make_worker(client, tmp, source=91)
            worker.tick()
            self.assertEqual(client.checkin_calls[0]["source"], 91)
            self.assertTrue(state.is_checked_in("main", "1848"))

    def test_stop_during_delay_prevents_checkin(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient(lessons=[lesson()])
            worker, _, _, _ = make_worker(client, tmp, checkin_delay=5)
            import threading
            threading.Timer(0.1, worker.stop).start()
            worker.tick()
            self.assertEqual(client.checkin_calls, [])


if __name__ == "__main__":
    unittest.main()
