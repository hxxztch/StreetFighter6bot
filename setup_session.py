"""Run explicitly to prepare or update the Buckler browser session."""

import argparse
import asyncio

from src.buckler.login_window import run_window
from src.buckler.session import setup, verify_profile
from src.messaging import UserError


def main():
    parser = argparse.ArgumentParser(description="手动设置 Buckler 登录状态")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="兼容旧版专用会话的非交互验证")
    mode.add_argument("--browser-login", action="store_true", help="打开机器人专用的 Edge WebView2 登录窗口")
    args = parser.parse_args()
    try:
        if args.browser_login:
            from src.buckler.browser import login_in_window
            if asyncio.run(login_in_window()):
                print("专用窗口已验证并启用。机器人从下次查询开始使用此会话。")
                return 0
            print("专用窗口未完成验证，登录方式未切换。")
            return 1
        if not args.refresh:
            return run_window()
        from src.buckler.browser import browser_enabled
        if browser_enabled():
            print("当前使用专用窗口，请通过登录助手更新。未启动旧版浏览器。")
            return 1
        if asyncio.run(setup(interactive=False, verify=verify_profile, report=print)):
            print("浏览器和机器人均已读到资料，登录状态已更新。可以直接在 QQ 重新查询战绩。")
            return 0
        print("未更新登录文件，已保留原会话。")
    except UserError as error:
        print(str(error))
    except (KeyboardInterrupt, EOFError):
        print("已取消，保留原会话。")
    except ImportError:
        print("缺少运行依赖，请检查 Tk 与 Pillow。旧版 --refresh 还需要 Playwright。")
    except Exception as exc:
        print("无法启动登录助手，请检查本机环境。", type(exc).__name__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
