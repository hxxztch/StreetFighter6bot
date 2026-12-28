"""Explicit desktop session setup. The user signs in only on the official site."""

import asyncio
import queue
import threading
from pathlib import Path

from src.buckler.bridge import Outcome, open_official, validate_and_save
from src.buckler.client import valid_player_id
from src.messaging import UserError

_BLUE = "#204BCB"
_INK = "#122141"
_MUTED = "#51637F"
_LIGHT = "#F0F5FF"
_WHITE = "#FFFFFF"
_FONT = "Microsoft YaHei UI"


def _verify(outbox, stop, sid, supplied):
    try:
        result = asyncio.run(validate_and_save(sid, supplied, cancelled=stop))
    except Exception:
        result = Outcome(False, "验证未完成，请检查本机环境。")
    if not stop.is_set():
        outbox.put(result)


def _authorize_browser(outbox, stop):
    from src.buckler.browser import login_in_window
    if stop.is_set():
        return
    try:
        ok = asyncio.run(login_in_window(cancelled=stop))
        result = Outcome(ok, "专用窗口已启用。下次查询将使用官网会话。" if ok
                         else "未能确认玩家资料，已保留原来的登录方式。")
    except UserError as exc:
        result = Outcome(False, str(exc))
    except Exception:
        result = Outcome(False, "专用窗口无法启动，请检查 WebView2 和安装状态。")
    if not stop.is_set():
        outbox.put(result)


class LoginWindow:
    def __init__(self, root):
        import tkinter as tk

        self.root = root
        self.busy = False
        self.stop = threading.Event()
        self.outbox = queue.Queue()
        self.root.title("街霸 6 · 战绩登录")
        self.root.configure(bg=_WHITE)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", self.close)
        self.root.bind("<Return>", self.verify)
        available = root.winfo_screenwidth()
        self.scale = min(1.55, root.winfo_fpixels("1i") / 96, (available - 34) / 892,
                         (root.winfo_screenheight() - 95) / 552)
        self.scale = max(.76, self.scale)
        u = self.units
        w, h = u(892), u(552)
        root.geometry(f"{w}x{h}+{max(0,(available-w)//2)}+{max(0,(root.winfo_screenheight()-h)//2-24)}")
        root.resizable(False, False)

        panel = tk.Canvas(root, bg=_BLUE, width=u(304), height=h, bd=0, highlightthickness=0)
        panel.place(x=0, y=0)
        self.artwork(panel)
        form = tk.Frame(root, bg=_WHITE, width=u(500), height=h)
        form.place(x=u(348), y=0)
        self.label(form, 27, "战绩登录", 30, bold=True)
        self.label(form, 77, "专用窗口内登录官网并打开资料，无需复制 Cookie。", 15, color=_MUTED)
        self.browser = self.button(form, "专用窗口登录", self.open_browser, 0, 114, 238, 43, primary=True)
        self.launch = self.button(form, "用 Edge 打开官网  ↗", self.open_site, 256, 114, 244, 43)
        tk.Frame(form, bg="#DFE7F5").place(x=0, y=u(181), width=u(500), height=1)
        self.label(form, 202, "十位玩家 ID", 16, bold=True)
        self.label(form, 204, "用于验证官网能否返回该玩家的战绩", 13, color=_MUTED, x=123)
        self.sid = self.field(form, 234, False)
        self.label(form, 302, "Buckler Cookie", 16, bold=True)
        self.label(form, 304, "留空可验证已保存的会话", 13, color=_MUTED, x=150)
        self.header = self.field(form, 334, True)
        self.clear = self.button(form, "清空", self.wipe, 422, 334, 78, 44)
        self.submit = self.button(form, "验证并启用 Cookie", self.verify, 0, 403, 500, 50, primary=True)
        self.status = tk.Label(form, text="下方表单仅用于单独验证 Cookie。账号和密码只填在官网。",
                               bg=_WHITE, fg=_MUTED, font=self.font(14), justify="left", anchor="nw",
                               bd=0, padx=0, pady=0, wraplength=u(494))
        self.status.place(x=0, y=u(474), width=u(500), height=u(69))
        self.sid.focus_set()

    def units(self, value):
        return int(round(self.scale * value))

    def font(self, size, bold=False):
        return (_FONT, -self.units(size), "bold" if bold else "normal")

    def artwork(self, panel):
        from PIL import Image, ImageTk

        u = self.units
        panel.create_polygon(0, u(175), u(304), u(43), u(304), u(456), 0, u(505),
                             fill="#3561DF", outline="")
        panel.create_polygon(0, u(326), u(304), u(232), u(304), u(255), 0, u(350),
                             fill="#FFAC4E", outline="")
        panel.create_text(u(25), u(36), text="街霸 6", fill=_WHITE, font=self.font(25, True), anchor="w")
        panel.create_text(u(277), u(39), text="QQ 机器人", fill="#E9F1FF", font=self.font(14), anchor="e")
        art = Path(__file__).resolve().parents[1] / "charts" / "assets" / "characters" / "chunli.png"
        try:
            with Image.open(art) as source:
                self.portrait = ImageTk.PhotoImage(
                    source.resize((u(349), u(379)), Image.Resampling.LANCZOS), master=self.root
                )
            panel.create_image(u(-21), u(66), anchor="nw", image=self.portrait)
        except OSError:
            panel.create_text(u(152), u(250), text="SF6", font=self.font(74, True), fill=_WHITE)
        panel.create_text(u(26), u(477), text="仅限本机使用", fill=_WHITE, font=self.font(16, True), anchor="w")
        panel.create_text(u(26), u(510), text="请勿把 Cookie 发到聊天或群里。", fill="#E9F1FF",
                          font=self.font(14), anchor="w")

    def label(self, parent, y, text, size, *, color=_INK, x=0, bold=False):
        import tkinter as tk
        label = tk.Label(parent, text=text, bg=_WHITE, fg=color, font=self.font(size, bold),
                         bd=0, padx=0, pady=0, anchor="w")
        label.place(x=self.units(x), y=self.units(y))

    def button(self, parent, text, command, x, y, w, h, primary=False):
        import tkinter as tk
        button = tk.Button(parent, text=text, command=command, font=self.font(17 if primary else 15, True),
                           fg=_WHITE if primary else _BLUE, bg=_BLUE if primary else "#E7EFFF",
                           activeforeground=_WHITE, activebackground="#143CA9", cursor="hand2",
                           disabledforeground="#97ACD4", relief="flat", borderwidth=0,
                           highlightthickness=1, highlightcolor="#DA7500", takefocus=True)
        button.place(x=self.units(x), y=self.units(y), width=self.units(w), height=self.units(h))
        return button

    def field(self, parent, y, hidden):
        import tkinter as tk
        u = self.units
        frame = tk.Frame(parent, highlightthickness=1, highlightbackground="#B9C9E3", bg=_LIGHT)
        frame.place(x=0, y=u(y), width=u(412 if hidden else 500), height=u(44))
        field = tk.Entry(frame, font=("Segoe UI", -u(18)), show="●" if hidden else "",
                         fg=_INK, bg=_LIGHT, relief="flat", borderwidth=0, exportselection=False,
                         insertbackground=_INK, disabledbackground=_LIGHT)
        field.pack(expand=True, fill="both", padx=u(12), pady=u(3))
        field.bind("<FocusIn>", lambda e: frame.config(highlightbackground=_BLUE))
        field.bind("<FocusOut>", lambda e: frame.config(highlightbackground="#B9C9E3"))
        if hidden:
            field.bind("<<Copy>>", lambda e: "break")
            field.bind("<<Cut>>", lambda e: "break")
        return field

    def show(self, message, color="#AB3428"):
        self.status.config(text=message, fg=color)

    def open_site(self):
        try:
            open_official()
        except Exception:
            self.show("未能打开 Edge。请在 Microsoft Edge 中手动打开 Buckler 官网资料。")
        else:
            self.show("完成登录后请回到这里。助手不会读取 Edge 的账号或浏览器数据。", _MUTED)

    def wipe(self):
        self.header.delete(0, "end")

    def open_browser(self):
        if self.busy:
            return
        self.wipe()
        self.set_busy(True)
        self.show("登录后打开官网「资料」，点击右上角的「验证资料并启用」。", _BLUE)
        try:
            # Give cancellation time to close the native child even if the Tk window is gone.
            threading.Thread(target=_authorize_browser, args=(self.outbox, self.stop), daemon=False).start()
        except RuntimeError:
            self.set_busy(False)
            self.show("无法启动专用窗口，请关闭后重试。")
            return
        self.root.after(100, self.poll)

    def set_busy(self, busy):
        self.busy = busy
        for control in (self.browser, self.launch, self.submit, self.sid, self.header, self.clear):
            control.config(state="disabled" if busy else "normal")
        self.submit.config(text="正在验证…" if busy else "验证并启用 Cookie")

    def verify(self, event=None):
        if self.busy:
            return
        sid = self.sid.get().strip()
        if not valid_player_id(sid):
            self.show("请输入十位数字玩家 ID，不能填写 QQ 号或昵称。")
            self.sid.focus_set()
            return
        supplied = self.header.get()
        self.wipe()
        self.set_busy(True)
        self.show("正在从官网核对玩家资料，成功后才会更新会话。", _BLUE)
        try:
            threading.Thread(target=_verify, args=(self.outbox, self.stop, sid, supplied), daemon=True).start()
        except RuntimeError:
            self.set_busy(False)
            self.show("无法启动验证，请关闭窗口后重试。")
            return
        self.root.after(100, self.poll)

    def poll(self):
        try:
            result = self.outbox.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll)
            return
        self.set_busy(False)
        self.show(result.message, "#09705A" if result.ok else "#AB3428")

    def close(self, event=None):
        self.stop.set()
        self.root.destroy()


def run_window():
    import tkinter as tk

    root = tk.Tk()
    LoginWindow(root)
    root.mainloop()
    return 0
