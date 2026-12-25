"""Command line entry point for yuketang-auto-checkin."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from typing import List, Optional

from .client import (
    RainClassroomClient,
    SOURCE_LABELS,
    SessionExpiredError,
    YktError,
)
from .config import AccountConfig, AppConfig, ConfigError, load_config
from .monitor import AccountWorker
from .notify import Notifier
from .state import StateStore

logger = logging.getLogger("ykt_checkin")

EPILOG = """\
示例:
  ykt-checkin -c config.json whoami
  ykt-checkin -c config.json lessons
  ykt-checkin -c config.json run
  ykt-checkin -c config.json checkin 1848225943055987072
"""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _setup_logging(level: str, verbose: bool = False) -> None:
    numeric = getattr(logging, "DEBUG" if verbose else level, logging.INFO)
    logging.basicConfig(
        level=numeric,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    # urllib3 connection-pool debug is too noisy even for -v
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _make_client(acc: AccountConfig, cfg: AppConfig) -> RainClassroomClient:
    return RainClassroomClient(acc.sessionid, acc.domain, user_agent=cfg.user_agent)


def _err(message: str) -> None:
    print("错误: %s" % message, file=sys.stderr)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_whoami(cfg: AppConfig, args: argparse.Namespace) -> int:
    failed = False
    for acc in cfg.account_by_name(args.account):
        client = _make_client(acc, cfg)
        try:
            info = client.whoami()
        except YktError as exc:
            _err("[%s] %s" % (acc.name, exc.message))
            failed = True
            continue
        print("[%s] %s（uid=%s） 学校=%s 学号=%s domain=%s" % (
            acc.name,
            info.get("name") or "?",
            info.get("id") or "?",
            info.get("school") or "-",
            info.get("schoolNumber") or "-",
            acc.domain,
        ))
    return 1 if failed else 0


def cmd_lessons(cfg: AppConfig, args: argparse.Namespace) -> int:
    failed = False
    for acc in cfg.account_by_name(args.account):
        client = _make_client(acc, cfg)
        try:
            lessons = client.on_lessons()
        except YktError as exc:
            _err("[%s] %s" % (acc.name, exc.message))
            failed = True
            continue
        if not lessons:
            print("[%s] 当前没有正在上的课" % acc.name)
            continue
        print("[%s] 正在上的课（%d 节）：" % (acc.name, len(lessons)))
        for lesson in lessons:
            print("  lessonId=%s  %s  %s  classroomId=%s" % (
                lesson.lesson_id, lesson.course_name or "?",
                lesson.classroom_name or "-", lesson.classroom_id or "-",
            ))
    return 1 if failed else 0


def cmd_checkin(cfg: AppConfig, args: argparse.Namespace) -> int:
    targets = cfg.account_by_name(args.account)
    if len(targets) > 1:
        _err("配置里有多个账号，请用 --account 指定一个")
        return 2
    acc = targets[0]
    source = args.source if args.source is not None else acc.source
    client = _make_client(acc, cfg)
    state = StateStore(cfg.state_file)
    notifier = Notifier(cfg.notify.url)
    try:
        result = client.checkin(
            args.lesson_id, source,
            join_if_not_in=acc.join_if_not_in,
            ticket=args.ticket,
        )
    except YktError as exc:
        _err("签到失败：%s（%s）" % (exc.message, exc.code))
        return 1
    now = time.time()
    state.record(
        acc.name, str(args.lesson_id),
        status="success", source=result.source, message=result.message,
        ticket_used=result.ticket_used, course="", checked_at=now, now=now,
    )
    print("[%s] 签到成功：lessonId=%s source=%s message=%s ticket_used=%s" % (
        acc.name, result.lesson_id, result.source, result.message, result.ticket_used,
    ))
    notifier.send("雨课堂签到成功", "手动签到 lessonId=%s（source=%s）" % (result.lesson_id, result.source))
    return 0


def cmd_run(cfg: AppConfig, args: argparse.Namespace) -> int:
    targets = cfg.account_by_name(args.account)
    state = StateStore(cfg.state_file)
    notifier = Notifier(cfg.notify.url)
    workers: List[AccountWorker] = []
    for acc in targets:
        client = _make_client(acc, cfg)
        workers.append(AccountWorker(acc, client, state=state, notifier=notifier))

    if args.once:
        failed = False
        for worker in workers:
            try:
                worker.tick()
                print("[%s] 本轮检查完成" % worker.account.name)
            except YktError as exc:
                _err("[%s] %s" % (worker.account.name, exc.message))
                failed = True
        return 1 if failed else 0

    threads = []
    for worker in workers:
        t = threading.Thread(target=worker.run, name="ykt-%s" % worker.account.name, daemon=True)
        t.start()
        threads.append(t)

    stopping = threading.Event()

    def _request_stop(*_args: object) -> None:
        if not stopping.is_set():
            stopping.set()
            for worker in workers:
                worker.stop()

    def _sigterm(*_args: object) -> None:  # pragma: no cover - signal path
        _request_stop()

    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except (AttributeError, ValueError, OSError):
        pass

    logger.info("已启动 %d 个账号的监听，按 Ctrl+C 退出", len(workers))
    try:
        while any(t.is_alive() for t in threads):
            if stopping.is_set():
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在停止……")
        _request_stop()
    for worker in workers:
        worker.stop()
    for t in threads:
        t.join(timeout=3)

    expired = [w.account.name for w in workers if w.session_expired is not None]
    if expired:
        _err("登录态已失效的账号：%s" % ", ".join(expired))
        return 1
    return 0


def cmd_sources(cfg: Optional[AppConfig], args: argparse.Namespace) -> int:
    for value in sorted(SOURCE_LABELS):
        print("%3d  %s" % (value, SOURCE_LABELS[value]))
    return 0


COMMANDS = {
    "run": cmd_run,
    "lessons": cmd_lessons,
    "checkin": cmd_checkin,
    "whoami": cmd_whoami,
    "sources": cmd_sources,
}


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ykt-checkin",
        description="雨课堂（www.yuketang.cn）自动签到：轮询正在上的课并用 source=91 免扫码签到。",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-c", "--config", default="config.json", help="配置文件路径（默认 config.json）")
    parser.add_argument("--account", default=None, help="只处理配置文件中的某个账号名（默认全部）")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出 DEBUG 日志")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="启动自动签到监听（常驻）")
    p_run.add_argument("--once", action="store_true", help="只轮询一轮就退出（适合 cron / 计划任务）")

    sub.add_parser("lessons", help="列出当前正在上的课")

    p_checkin = sub.add_parser("checkin", help="立即对某节课签到")
    p_checkin.add_argument("lesson_id", help="lessonId（可从 lessons 输出里看到）")
    p_checkin.add_argument("--source", type=int, default=None, help="覆盖配置里的 source（默认用账号配置，通常 91）")
    p_checkin.add_argument("--ticket", default=None, help="动态二维码 ticket（仅 source=21 之类需要时用）")

    sub.add_parser("whoami", help="查看当前登录账号并验证 sessionid 是否有效")
    sub.add_parser("sources", help="列出已知的签到 source 取值")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "sources":
        _setup_logging("WARNING", args.verbose)
        return cmd_sources(None, args)

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        _err(str(exc))
        return 2

    _setup_logging(cfg.log_level, args.verbose)
    try:
        return COMMANDS[args.command](cfg, args)
    except ConfigError as exc:
        _err(str(exc))
        return 2
    except KeyboardInterrupt:  # pragma: no cover
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
