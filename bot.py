"""Street Fighter 6 QQ bot. Run 'python bot.py --help' for local diagnostics."""

import argparse
import asyncio
import json
import logging
import os
import signal
import sys

from src import config
from src.messaging import Disconnected, StopService, UserError
from src.runtime import Health, health_status, instance
from src.service import run


def _check(settings):
    from src.ai.sf6_ai import valid_ai_url
    from src.buckler.browser import session_status
    from src.buckler.client import _valid_base

    print("接入模式", settings.transport)
    try:
        status = session_status(config.BUCKLER_COOKIE_FILE) if _valid_base(config.BUCKLER_BASE_URL) else "请检查 Buckler 地址"
    except UserError as exc:
        status = str(exc)
    print("战绩配置", status)
    print(
        "AI 配置",
        "已有配置，未调用" if config.AI_ENABLED and valid_ai_url(config.AI_BASE_URL) else "不可用",
    )
    print("群消息范围", "已限制群" if settings.groups else "平台已授权的群")
    try:
        from src.charts.renderer import check_assets

        check_assets()
    except UserError as error:
        print("图片服务不可用。", error, file=sys.stderr)
        return 78
    except (ImportError, OSError, ValueError):
        print("图片服务不可用，请检查 Pillow、SF6_FONT 与本地画稿。", file=sys.stderr)
        return 78
    print("图片服务 本地字体和三种画稿就绪")
    return 0


async def _serve(settings, health, probe):
    if os.name != "nt":
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, task.cancel)
    await run(settings, health, probe=probe)


def main():
    parser = argparse.ArgumentParser(description="街霸 6 QQ 机器人")
    parser.add_argument("--transport", choices=["official", "napcat"], help="仅本次启动使用指定入口")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只检查本机依赖与配置，不联网")
    mode.add_argument("--probe", action="store_true", help="只验证一次连接，不处理消息")
    mode.add_argument("--status", action="store_true", help="查看运行状态，不连接 QQ")
    mode.add_argument("--supervise", action="store_true", help="前台守护官方进程，异常退出或卡住时有限恢复")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        config.ensure_environment()
    except ValueError as error:
        print("配置不可用。", error, file=sys.stderr)
        return 78
    status = config.DATA_DIR / "sf6-service.json"
    if args.status:
        snapshot = health_status(status)
        print(json.dumps(snapshot, ensure_ascii=False))
        return 0 if snapshot["state"] == "online" else 1
    try:
        settings = config.Settings.load(args.transport)
    except ValueError as error:
        print("配置不可用。", error, file=sys.stderr)
        return 78
    if args.check:
        return _check(settings)
    try:
        if args.supervise:
            if settings.transport != "official":
                raise StopService("进程守护仅适用于官方接入。")
            from src.supervisor import supervise

            if os.name != "nt":

                def stop(signum, frame):
                    raise KeyboardInterrupt()

                signal.signal(signal.SIGTERM, stop)
            command = [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(config.ROOT_DIR / "bot.py"),
                "--transport",
                "official",
            ]
            with instance(config.DATA_DIR / "sf6-supervisor.lock"):
                return supervise(command, status)
        with instance(config.DATA_DIR / "sf6.lock"):
            health = Health(None if args.probe else status, settings.transport)
            asyncio.run(_serve(settings, health, args.probe))
            if args.probe:
                print("连接验证成功，已断开。未处理或发送消息。")
    except StopService as exc:
        logging.error("需要人工检查，已停止。%s", exc)
        return 78
    except (KeyboardInterrupt, asyncio.CancelledError):
        logging.info("已停止。")
    except Disconnected as exc:
        logging.error("连接中断。%s", exc)
        return 1
    except Exception as exc:
        logging.error("服务未能继续，异常类型 %s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
