import json
import tempfile
import unittest
from pathlib import Path

from ykt_checkin.config import ConfigError, load_config, parse_config


def base_config(**overrides):
    acc = {
        "name": "main",
        "sessionid": "sess-abc",
        "domain": "www.yuketang.cn",
        "source": 91,
        "join_if_not_in": True,
        "checkin_delay": 10,
        "poll_interval": 20,
        "include_courses": [],
        "exclude_courses": [],
    }
    acc.update(overrides.pop("account", {}))
    cfg = {"accounts": [acc]}
    cfg.update(overrides)
    return cfg


class ConfigTests(unittest.TestCase):
    def test_minimal_config(self):
        cfg = parse_config(base_config(), base_dir=Path("/tmp/x"))
        self.assertEqual(len(cfg.accounts), 1)
        acc = cfg.accounts[0]
        self.assertEqual(acc.name, "main")
        self.assertEqual(acc.source, 91)
        self.assertEqual(acc.poll_interval, 20)
        self.assertTrue(acc.join_if_not_in)
        self.assertEqual(cfg.state_file, Path("/tmp/x/state.json").resolve())

    def test_placeholder_sessionid_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"sessionid": "PASTE_YOUR_SESSIONID_HERE"}), base_dir=Path("."))

    def test_empty_sessionid_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"sessionid": " "}), base_dir=Path("."))

    def test_env_sessionid(self):
        cfg = parse_config(
            base_config(account={"sessionid": "env:YKT_SESSIONID"}),
            base_dir=Path("."), env={"YKT_SESSIONID": "from-env"},
        )
        self.assertEqual(cfg.accounts[0].sessionid, "from-env")
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"sessionid": "env:YKT_SESSIONID"}), base_dir=Path("."), env={})

    def test_duplicate_names_rejected(self):
        data = base_config()
        data["accounts"].append(dict(data["accounts"][0]))
        with self.assertRaises(ConfigError):
            parse_config(data, base_dir=Path("."))

    def test_invalid_source_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"source": 777}), base_dir=Path("."))

    def test_invalid_numbers_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"poll_interval": 0}), base_dir=Path("."))
        with self.assertRaises(ConfigError):
            parse_config(base_config(account={"checkin_delay": -1}), base_dir=Path("."))

    def test_relative_state_file(self):
        cfg = parse_config(base_config(state_file="data/state.json"), base_dir=Path("/tmp/x"))
        self.assertEqual(cfg.state_file, Path("/tmp/x/data/state.json").resolve())

    def test_notify_url(self):
        cfg = parse_config(base_config(notify={"url": "https://notify.example.com/token"}), base_dir=Path("."))
        self.assertEqual(cfg.notify.url, "https://notify.example.com/token")
        cfg = parse_config(base_config(notify="https://notify.example.com/token"), base_dir=Path("."))
        self.assertEqual(cfg.notify.url, "https://notify.example.com/token")

    def test_course_allowed(self):
        cfg = parse_config(
            base_config(account={"exclude_courses": ["排除", "20000001"], "include_courses": ["示例", "排除"]}),
            base_dir=Path("."),
        )
        acc = cfg.accounts[0]
        self.assertTrue(acc.course_allowed("示例课程", "10000001"))
        self.assertFalse(acc.course_allowed("排除课程", "10000002"))
        self.assertFalse(acc.course_allowed("任意课", "20000001"))
        self.assertFalse(acc.course_allowed("其他课程", "20000002"))

        cfg2 = parse_config(base_config(), base_dir=Path("."))
        self.assertTrue(cfg2.accounts[0].course_allowed("任何课程", "1"))

    def test_load_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(base_config(), ensure_ascii=False), encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual(cfg.accounts[0].sessionid, "sess-abc")
            self.assertEqual(cfg.state_file, (Path(tmp) / "state.json").resolve())

    def test_load_config_missing(self):
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/config.json")


if __name__ == "__main__":
    unittest.main()
