"""Configuration loading for yuketang-auto-checkin."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .client import DEFAULT_DOMAIN, DEFAULT_USER_AGENT, NO_SCAN_SOURCE, validate_source

PLACEHOLDER_SESSIONID = "PASTE_YOUR_SESSIONID_HERE"


class ConfigError(ValueError):
    """Raised when config.json is missing fields or has invalid values."""


@dataclass
class AccountConfig:
    name: str
    sessionid: str = field(repr=False)
    domain: str = DEFAULT_DOMAIN
    source: int = NO_SCAN_SOURCE
    join_if_not_in: bool = True
    checkin_delay: float = 10.0
    poll_interval: float = 20.0
    include_courses: List[str] = field(default_factory=list)
    exclude_courses: List[str] = field(default_factory=list)

    def course_allowed(self, course_name: str, classroom_id: str = "") -> bool:
        """Return True if a live lesson passes include / exclude filters."""
        name = (course_name or "").strip()
        cid = str(classroom_id or "")

        def hit(pattern: str) -> bool:
            p = str(pattern).strip()
            if not p:
                return False
            return p == cid or p.lower() in name.lower()

        if any(hit(p) for p in self.exclude_courses):
            return False
        if self.include_courses:
            return any(hit(p) for p in self.include_courses)
        return True


@dataclass
class NotifyConfig:
    url: str = ""


@dataclass
class AppConfig:
    accounts: List[AccountConfig]
    state_file: Path
    log_level: str = "INFO"
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    user_agent: str = DEFAULT_USER_AGENT
    config_path: Optional[Path] = None

    def account_by_name(self, name: Optional[str]) -> List[AccountConfig]:
        if not name:
            return list(self.accounts)
        chosen = [a for a in self.accounts if a.name == name]
        if not chosen:
            raise ConfigError("配置里没有名为 %r 的账号" % name)
        return chosen


def _resolve_sessionid(raw: Any, env: Dict[str, str], where: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError("%s: sessionid 不能为空" % where)
    value = raw.strip()
    if value.lower().startswith("env:"):
        var = value[4:].strip()
        if not var:
            raise ConfigError("%s: sessionid 的 env: 写法缺少变量名" % where)
        value = (env.get(var) or "").strip()
        if not value:
            raise ConfigError("%s: 环境变量 %s 为空，读不到 sessionid" % (where, var))
    if value == PLACEHOLDER_SESSIONID or "PASTE" in value.upper():
        raise ConfigError("%s: 请把 sessionid 换成真实的 Cookie 值" % where)
    return value


def _str_list(raw: Any, where: str) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(x, (str, int)) for x in raw):
        raise ConfigError("%s 必须是字符串数组" % where)
    return [str(x).strip() for x in raw if str(x).strip()]


def _number(raw: Any, default: float, where: str, minimum: float) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError("%s 必须是数字" % where)
    value = float(raw)
    if value < minimum:
        raise ConfigError("%s 不能小于 %s" % (where, minimum))
    return value


def parse_config(data: Dict[str, Any], *, base_dir: Path, env: Optional[Dict[str, str]] = None,
                 config_path: Optional[Path] = None) -> AppConfig:
    env = os.environ if env is None else env
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是 JSON 对象")

    raw_accounts = data.get("accounts")
    if not isinstance(raw_accounts, list) or not raw_accounts:
        raise ConfigError("accounts 必须是非空数组")

    accounts: List[AccountConfig] = []
    seen_names = set()
    for index, item in enumerate(raw_accounts):
        where = "accounts[%d]" % index
        if not isinstance(item, dict):
            raise ConfigError("%s 必须是对象" % where)
        name = str(item.get("name") or ("account%d" % (index + 1))).strip() or ("account%d" % (index + 1))
        if name in seen_names:
            raise ConfigError("账号名 %r 重复" % name)
        seen_names.add(name)
        where = "账号 %r" % name

        domain = str(item.get("domain") or DEFAULT_DOMAIN).strip()
        if "://" in domain or "/" in domain:
            raise ConfigError("%s: domain 只写主机名，例如 www.yuketang.cn" % where)

        try:
            source = validate_source(item.get("source", NO_SCAN_SOURCE))
        except ValueError as exc:
            raise ConfigError("%s: %s" % (where, exc)) from exc

        sessionid = _resolve_sessionid(item.get("sessionid"), env, where)
        accounts.append(AccountConfig(
            name=name,
            sessionid=sessionid,
            domain=domain,
            source=source,
            join_if_not_in=bool(item.get("join_if_not_in", True)),
            checkin_delay=_number(item.get("checkin_delay"), 10.0, where + ": checkin_delay", 0),
            poll_interval=_number(item.get("poll_interval"), 20.0, where + ": poll_interval", 1),
            include_courses=_str_list(item.get("include_courses"), where + ": include_courses"),
            exclude_courses=_str_list(item.get("exclude_courses"), where + ": exclude_courses"),
        ))

    state_raw = str(data.get("state_file") or "state.json").strip() or "state.json"
    state_path = Path(state_raw)
    if not state_path.is_absolute():
        state_path = (base_dir / state_path).resolve()

    notify_raw = data.get("notify") or {}
    if isinstance(notify_raw, str):
        notify_raw = {"url": notify_raw}
    if not isinstance(notify_raw, dict):
        raise ConfigError("notify 必须是对象或字符串 URL")
    notify = NotifyConfig(url=str(notify_raw.get("url") or "").strip())

    log_level = str(data.get("log_level") or "INFO").upper()
    if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        raise ConfigError("log_level 只能是 DEBUG/INFO/WARNING/ERROR/CRITICAL")

    user_agent = str(data.get("user_agent") or DEFAULT_USER_AGENT).strip() or DEFAULT_USER_AGENT

    return AppConfig(
        accounts=accounts,
        state_file=state_path,
        log_level=log_level,
        notify=notify,
        user_agent=user_agent,
        config_path=config_path,
    )


def load_config(path: str | os.PathLike, *, env: Optional[Dict[str, str]] = None) -> AppConfig:
    config_path = Path(path).expanduser()
    if not config_path.is_file():
        raise ConfigError("找不到配置文件：%s（可复制 examples/config.example.json 后修改）" % config_path)
    try:
        raw = config_path.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("配置文件不是合法 JSON：%s" % exc) from exc
    return parse_config(data, base_dir=config_path.resolve().parent, env=env, config_path=config_path)
