import json
import unittest

from ykt_checkin.client import (
    APP_HEADERS,
    NO_SCAN_SOURCE,
    QR_SOURCE,
    RainClassroomClient,
    SessionExpiredError,
    YktError,
    build_checkin_payload,
    validate_source,
)


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, headers=None):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        self.calls.append({
            "method": method, "url": url, "headers": dict(headers or {}),
            "params": params, "data": data, "timeout": timeout,
        })
        if not self.responses:
            raise AssertionError("unexpected request: %s %s" % (method, url))
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def make_client(responses, **kwargs):
    session = FakeSession(responses)
    client = RainClassroomClient("sess-123", "www.yuketang.cn", session=session, retries=0, **kwargs)
    return client, session


class PayloadTests(unittest.TestCase):
    def test_no_scan_source_always_joins(self):
        payload = build_checkin_payload("123", NO_SCAN_SOURCE)
        self.assertEqual(payload, {"source": 91, "lessonId": "123", "joinIfNotIn": True})

    def test_qr_source_without_join_flag(self):
        self.assertEqual(build_checkin_payload("123", QR_SOURCE), {"source": 21, "lessonId": "123"})

    def test_qr_source_with_ticket(self):
        payload = build_checkin_payload("123", QR_SOURCE, join_if_not_in=True, ticket=" T1 ")
        self.assertEqual(payload, {"source": 21, "lessonId": "123", "joinIfNotIn": True, "ticket": "T1"})

    def test_source_validation(self):
        self.assertEqual(validate_source("91"), 91)
        with self.assertRaises(ValueError):
            validate_source(True)
        with self.assertRaises(ValueError):
            validate_source(12345)


class ClientTests(unittest.TestCase):
    def test_empty_sessionid_rejected(self):
        with self.assertRaises(ValueError):
            RainClassroomClient("   ")

    def test_checkin_no_scan_success(self):
        resp = FakeResponse(200, {"code": 0, "msg": "OK", "data": {"lessonToken": "tok-1"}},
                            {"Set-Auth": "auth-1"})
        client, session = make_client([resp])
        result = client.checkin("1848", NO_SCAN_SOURCE)

        self.assertEqual(result.lesson_id, "1848")
        self.assertEqual(result.source, 91)
        self.assertEqual(result.lesson_token, "tok-1")
        self.assertEqual(result.set_auth, "auth-1")
        self.assertEqual(result.message, "OK")
        self.assertFalse(result.ticket_used)
        self.assertEqual(client.authorization, "auth-1")

        call = session.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://www.yuketang.cn/api/v3/lesson/checkin")
        body = json.loads(call["data"])
        self.assertEqual(body, {"source": 91, "lessonId": "1848", "joinIfNotIn": True})
        headers = {k.lower(): v for k, v in call["headers"].items()}
        self.assertEqual(headers["cookie"], "sessionid=sess-123")
        self.assertEqual(headers["xt-agent"], "web")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertNotIn("authorization", headers)
        self.assertNotIn("x-app-flow", headers)

    def test_checkin_non_zero_code_raises(self):
        resp = FakeResponse(200, {"code": 50070, "msg": "该课堂已开启动态二维码签到，请扫码签到进班"})
        client, _ = make_client([resp])
        with self.assertRaises(YktError) as ctx:
            client.checkin("1848", 21)
        self.assertEqual(ctx.exception.code, 50070)
        self.assertEqual(ctx.exception.stage, "checkin")
        self.assertIn("动态二维码", ctx.exception.message)

    def test_checkin_missing_set_auth_raises(self):
        resp = FakeResponse(200, {"code": 0, "data": {"lessonToken": "tok"}})
        client, _ = make_client([resp])
        with self.assertRaises(YktError) as ctx:
            client.checkin("1848", NO_SCAN_SOURCE)
        self.assertEqual(ctx.exception.code, "missing_set_auth")

    def test_checkin_with_ticket_uses_app_headers(self):
        resp = FakeResponse(200, {"code": 0, "msg": "OK", "data": {"lessonToken": "tok"}}, {"set-auth": "a"})
        client, session = make_client([resp])
        result = client.checkin("1848", QR_SOURCE, ticket="ticket-1")
        self.assertTrue(result.ticket_used)
        headers = {k.lower(): v for k, v in session.calls[0]["headers"].items()}
        self.assertEqual(headers["x-client"], APP_HEADERS["x-client"])
        self.assertEqual(headers["x-app-flow"], "v3")
        self.assertNotIn("xt-agent", headers)
        body = json.loads(session.calls[0]["data"])
        self.assertEqual(body["ticket"], "ticket-1")

    def test_http_401_means_session_expired(self):
        client, _ = make_client([FakeResponse(401, {"code": 41001, "msg": "no"})])
        with self.assertRaises(SessionExpiredError):
            client.checkin("1", NO_SCAN_SOURCE)

    def test_network_error_wrapped(self):
        import requests
        client, _ = make_client([requests.ConnectionError("boom")])
        with self.assertRaises(YktError) as ctx:
            client.on_lessons()
        self.assertEqual(ctx.exception.code, "network_error")

    def test_on_lessons_parses_list(self):
        resp = FakeResponse(200, {"code": 0, "msg": "OK", "data": {"onLessonClassrooms": [
            {"lessonId": 1848, "courseName": "数字电子技术", "classroomId": 31503931, "classroomName": "2026秋"},
            {"courseName": "no id"},
        ]}})
        client, session = make_client([resp])
        lessons = client.on_lessons()
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0].lesson_id, "1848")
        self.assertEqual(lessons[0].classroom_id, "31503931")
        self.assertEqual(lessons[0].course_name, "数字电子技术")
        headers = {k.lower(): v for k, v in session.calls[0]["headers"].items()}
        self.assertEqual(headers["xt-agent"], "web")

    def test_on_lessons_empty_data(self):
        client, _ = make_client([FakeResponse(200, {"code": 0, "data": {}})])
        self.assertEqual(client.on_lessons(), [])

    def test_on_lessons_expired_session(self):
        client, _ = make_client([FakeResponse(200, {"code": 20003, "msg": "请先登录"})])
        with self.assertRaises(SessionExpiredError) as ctx:
            client.on_lessons()
        self.assertEqual(ctx.exception.code, 20003)

    def test_whoami(self):
        client, session = make_client([FakeResponse(200, {"code": 0, "data": {"id": "1", "name": "张三"}})])
        self.assertEqual(client.whoami()["name"], "张三")
        self.assertEqual(session.calls[0]["url"], "https://www.yuketang.cn/api/v3/user/basic-info")

    def test_lesson_basic_info_soft_fails(self):
        client, _ = make_client([FakeResponse(403, {"code": 403, "msg": "forbidden"})])
        self.assertEqual(client.lesson_basic_info(), {})

    def test_domain_validation(self):
        with self.assertRaises(ValueError):
            RainClassroomClient("s", "https://www.yuketang.cn/")


if __name__ == "__main__":
    unittest.main()
