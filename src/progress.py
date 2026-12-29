"""In-memory progress for passive QQ replies. Never store questions or fighter IDs."""
import asyncio
import re
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

TITLES = {"dashboard": "战绩面板", "card": "攻防分析", "weekly": "本群周榜",
          "weekrefresh": "本群周榜", "ai": "教练分析"}
OUTCOMES = {
    "sent": "已发送，QQ 已确认接收。",
    "failed": "未完成，请查看刚才的提示。",
    "unbound": "未找到当前会话中的绑定，可以直接指定十位玩家 ID 查询。",
    "timeout": "查询超时，未生成完整结果，请稍后重新查询。",
    "expired": "回复时限已过，请重新发起查询。",
    "unconfirmed": "发送未确认，请先检查聊天记录。",
    "blocked": "图片未能上传，请查看刚才的提示。",
    "cancelled": "查询已中断，请重新发起查询。",
}
EMPTY = "你在当前会话里没有进行中的查询，也没有最近 10 分钟的查询记录。"
_CURRENT = ContextVar("sf6_query", default=None)
_QUESTION = re.compile(
    r"(?:请问|帮我看看|看下|问下)?(?:我的|刚才的|这次的)?(?:战绩|面板|周榜|对局|查询|任务|分析)?"
    r"(?:进度(?:怎样|怎么样|如何|到哪|到哪了|是多少)?|状态|"
    r"(?:怎么|为什么|咋)?还(?:没|没有)(?:有)?(?:出|查到|查完|查好|查出来|返回|发|发来|收到|看到|给我)?"
    r"(?:结果|消息|回复|回应|反应|动静|好|出来|完成|发图|查完|出图|好消息)?|"
    r"(?:查|处理|查询|分析)(?:得|的)?(?:到哪了|到哪里了|到哪一步了|得怎么样了|怎么样了|好了|完了|完|好)|"
    r"(?:有|出|查到)结果了?|还(?:要|得)(?:等)?多久|好了|好没|搞定了|完成了|在查|还在查)"
    r"(?:呢|吗|么|嘛|了没|没有|没|啊|呀|啦|了)?"
)


def is_progress_question(text):
    if len(text) > 64:
        return False
    cleaned = re.sub(r"[\s，,。！!？?~～…]", "", text)
    return bool(_QUESTION.fullmatch(cleaned)) and cleaned not in {"状态", "还没", "还没有"}


@dataclass
class Query:
    owner: tuple
    command: str
    started: float
    stage: str = "正在排队"
    notice_attempted: bool = False
    result_ready: asyncio.Event = field(default_factory=asyncio.Event)
    notice: object = None
    outcome: str = ""

    def acknowledgement(self, direct):
        title = TITLES[self.command]
        if self.stage == "正在排队":
            detail = f"已收到{title}请求，正在排队。"
        else:
            detail = f"已开始查询{title}。"
        estimate = "预计需要 10～30 秒"
        if self.command in ("weekly", "weekrefresh"):
            estimate = "首次更新需要逐一核对玩家战绩，人数多时会更久"
        hint = "发送 /progress" if direct else "@我 发送 /progress"
        return f"{detail}{estimate}，请耐心等候。{hint} 可查看进度。"


@contextmanager
def observe(job):
    token = _CURRENT.set(job)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def advance(stage, *, player=False):
    job = _CURRENT.get()
    if job is None or job.outcome or job.result_ready.is_set():
        return
    if player and job.command in ("weekly", "weekrefresh"):
        return  # Parallel lookups cannot overwrite group-wide progress.
    job.stage = stage


class QueryBook:
    """Tracks only active requests and one short-lived outcome per sender and room."""

    def __init__(self):
        self.active = {}
        self.recent = OrderedDict()

    @staticmethod
    def owner(msg):
        return msg.direct, msg.group, msg.sender

    def begin(self, msg, command, started=None):
        job = Query(self.owner(msg), command, time.monotonic() if started is None else started)
        self.active[id(job)] = job
        return job

    def finish(self, job, outcome):
        self.active.pop(id(job), None)
        job.outcome = outcome
        self.recent[job.owner] = (time.monotonic(), TITLES[job.command], OUTCOMES[outcome])
        self.recent.move_to_end(job.owner)
        self._prune()

    def _prune(self):
        cutoff = time.monotonic() - 600
        while self.recent and (len(self.recent) > 256 or next(iter(self.recent.values()))[0] <= cutoff):
            self.recent.popitem(last=False)

    def describe(self, msg):
        self._prune()
        owner = self.owner(msg)
        jobs = [j for j in self.active.values() if j.owner == owner]
        if jobs:
            now = time.monotonic()
            lines = []
            for job in jobs:
                elapsed = max(0, int(now - job.started))
                lines.append(f"{TITLES[job.command]} · {job.stage}，已用 {elapsed} 秒。")
            return "\n".join(lines) + "\n完成后会在这里回复，无需重复查询。"
        if owner in self.recent:
            _, title, outcome = self.recent[owner]
            return f"上一次{title}{outcome}"
        return EMPTY
