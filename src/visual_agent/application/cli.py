"""命令行与交互会话共用参数解析、命令分派和错误处理。"""

import argparse
import json
import os
import shlex
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from io import TextIOWrapper
from pathlib import Path
from uuid import UUID

from visual_agent.bootstrap import build_runtime
from visual_agent.domain.models import JsonValue
from visual_agent.domain.transitions import InvalidTransition
from visual_agent.infrastructure.session import SessionBusy, session_active

from .planning import configure_plan, run_plan
from .service import AgentService
from .tasks import TaskRegistry, builtin_tasks
from .vision import configure_vision, run_vision


def _goal(text: str) -> JsonValue:
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as error:
        raise argparse.ArgumentTypeError("目标必须是有效的 JSON") from error


def _parser(registry: TaskRegistry, *, interactive: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent" if interactive else "visual-agent",
        description="Visual Agent 模拟任务运行时、视觉感知与路径规划",
    )
    if not interactive:
        try:
            release = version("visual-agent")
        except PackageNotFoundError:
            release = "dev"
        parser.add_argument("--version", action="version", version=release)
        parser.add_argument("--db", type=Path, default=Path("data/agent.db"), help="SQLite 文件路径")
        parser.add_argument("--log", action="store_true", help="将 JSON 日志写入标准错误流")

    groups = parser.add_subparsers(dest="group", required=True)
    tasks = groups.add_parser("task", help="创建、查询和控制任务").add_subparsers(
        dest="command", required=True,
    )
    create = tasks.add_parser("create", help="提交已注册的任务")
    create.add_argument("--type", choices=registry.names, default=registry.names[0])
    create.add_argument("--goal", type=_goal, default="{}", help="JSON 目标对象")
    create.add_argument("--request-id", help="幂等请求标识，默认生成 UUID")
    create.add_argument("--delay-ms", type=int, default=0, help="每次动作尝试的模拟耗时")
    tasks.add_parser("list", help="列出全部任务")
    for name, help_text in (
        ("status", "查看任务和动作"), ("events", "查看事件"), ("pause", "暂停任务"),
        ("resume", "恢复任务"), ("cancel", "取消任务"),
    ):
        command = tasks.add_parser(name, help=help_text)
        command.add_argument("task_id", help="任务 UUID，交互会话可用 last")

    runtime = groups.add_parser("runtime", help="管理运行时").add_subparsers(
        dest="command", required=True,
    )
    runtime.add_parser("status", help="查看会话状态和任务计数")
    if interactive:
        runtime.add_parser("wait", help="等待调度空闲")
    else:
        runtime.add_parser("start", help="进入交互会话，输入 exit 退出")
        vision = groups.add_parser("vision", help="在一帧画面中查找目标")
        vision.set_defaults(standalone=run_vision)
        configure_vision(vision)
        plan = groups.add_parser("plan", help="在栅格地图上规划路径")
        plan.set_defaults(standalone=run_plan)
        configure_plan(plan)
    return parser


def _serialize(value: object):
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"无法输出 {type(value).__name__}")


def _print(value: object) -> None:
    # Windows 管道的代码页可能与控制台不同，重定向时用 JSON 转义保留所有字符。
    print(json.dumps(
        value, default=_serialize, ensure_ascii=not sys.stdout.isatty(), allow_nan=False,
    ), flush=True)


def _dispatch(service: AgentService, args: argparse.Namespace) -> object:
    if args.group == "runtime":
        if args.command == "wait":
            service.runtime.wait_until_idle()
        running = True if service.interactive else session_active(args.db)
        return service.runtime_status(running)
    if args.command == "create":
        return service.create(args.goal, args.request_id, args.delay_ms, task_type=args.type)
    if args.command == "list":
        return service.runtime.list_tasks()
    task_id = service.resolve_id(args.task_id)
    if args.command == "status":
        return service.describe(task_id)
    if args.command == "events":
        return service.events(task_id)
    return service.control(args.command, task_id)


def _error(error: Exception) -> int:
    if isinstance(error, KeyError):
        code, message = 3, f"任务不存在 {error.args[0]}"
    elif isinstance(error, (InvalidTransition, SessionBusy)):
        code, message = 4, f"操作被拒绝，{error}"
    elif isinstance(error, ValueError):
        code, message = 2, f"参数错误，{error}"
    else:
        code, message = 1, f"运行失败，{error}"
    print(message, file=sys.stderr, flush=True)
    return code


_COMMAND_ERRORS = (KeyError, ValueError, RuntimeError, OSError, sqlite3.Error)


def _session(service: AgentService) -> None:
    parser = _parser(service.registry, interactive=True)
    terminal = sys.stdin.isatty()
    service.start()
    _print(service.runtime_status(True))
    if terminal:
        print("输入 task -h 查看命令，last 表示最近提交的任务，exit 退出。", file=sys.stderr)
    while True:
        if terminal:
            print("agent> ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line or line.strip() == "exit":
            return
        if not line.strip():
            continue
        try:
            args = parser.parse_args(shlex.split(line))
            _print(_dispatch(service, args))
        except SystemExit as error:
            # 帮助命令可以继续。管道遇到错误必须停止，防止后续 last 误操作上一项任务。
            if error.code and not terminal:
                raise
        except _COMMAND_ERRORS as error:
            if not terminal:
                raise
            _error(error)


def main(argv: Sequence[str] | None = None, *, registry: TaskRegistry | None = None) -> int:
    # Windows 下重定向会回退到系统代码页。统一管道编码，同时尊重用户显式配置。
    if os.name == "nt" and not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper) and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors=stream.errors)
    registry = registry if registry is not None else builtin_tasks()
    parser = _parser(registry)
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        parser.print_help()
        return 0
    args = parser.parse_args(arguments)
    interactive = args.command == "start"
    try:
        # 只读能力无需创建任务、打开数据库或持有调度锁。
        if hasattr(args, "standalone"):
            _print(args.standalone(args))
            return 0
        runtime = build_runtime(
            registry, args.db, log_stream=sys.stderr if args.log else None, verifier=registry.verify,
        )
        service = AgentService(runtime, interactive=interactive, registry=registry)
        try:
            if interactive:
                _session(service)
            else:
                _print(_dispatch(service, args))
        finally:
            runtime.shutdown(wait_for_boundary=True)
    except _COMMAND_ERRORS as error:
        return _error(error)
    except KeyboardInterrupt:
        return 130
    return 0
