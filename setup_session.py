"""Run explicitly to prepare or update the Buckler browser session."""

import argparse
import asyncio

from src.buckler.session import setup


def main():
    parser = argparse.ArgumentParser(description="手动设置 Buckler 登录状态")
    parser.add_argument("--refresh", action="store_true", help="只验证已有浏览器登录态，不发起交互登录")
    args = parser.parse_args()
    try:
        if asyncio.run(setup(interactive=not args.refresh)):
            print("已验证资料页并更新会话。")
            return 0
        print("未能验证玩家资料页，保留原会话。请手动登录并确认资料可见。")
    except Exception as exc:
        print("会话设置失败，请检查浏览器安装与登录状态。", type(exc).__name__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
