"""A shareable command reference using the same local art and PNG pipeline as player reports."""

from src.charts.renderer import BLUE, FIRE, INK, LINE, MUTED, PAPER, SKY, TEAL, Page, render_page

_SECTIONS = (
    ("绑定玩家", "在当前群使用自己的十位玩家 ID", BLUE, (
        ("/bind", "玩家 ID", "绑定自己的街霸 6 账号"),
        ("/myid", "", "查看当前绑定的玩家 ID"),
        ("/unbind", "", "解除绑定，换号后重新绑定"),
    )),
    ("查看战绩", "省略玩家 ID 时查询自己", "#BE3920", (
        ("/dashboard", "ID 或 @群友", "实时战绩、段位和近期对局"),
        ("/card", "ID 或 @群友", "查看角色表现和攻防分析"),
        ("/weekly", "页码", "每周首次或新增、换绑后更新"),
        ("/progress", "", "查看自己在这里的查询进度"),
    )),
    ("请教练分析", "直接 @机器人 也可以提问", TEAL, (
        ("/ai", "你的问题", "结合个人战绩给出练习建议"),
        ("/help", "", "显示文字帮助"),
    )),
)


def guide():
    page = Page(0, "街霸 6", "指令速查", "群聊中先 @机器人", fighters=("隆", "春丽", "肯"))
    intro = page.block(88, "#15294B")
    intro.slash(46, 24, 100, 40, FIRE, 14)
    intro.text(96, 44, "示例", 26, INK, "bold", "center")
    intro.text(177, 43, "@机器人", 34, PAPER, "bold")
    intro.text(338, 43, "/dashboard", 37, SKY, "num")
    intro.text(1036, 44, "绑定后查看自己的战绩", 29, PAPER, "text", "right")
    for title, hint, accent, rows in _SECTIONS:
        page.heading(title, hint, accent)
        for index, (command, argument, detail) in enumerate(rows):
            line = page.block(85)
            if index:
                line.rect(44, 0, 992, 1, LINE)
            line.text(44, 41, command, 36, accent, "num", width=265)
            line.text(326, 43, argument, 29, MUTED, width=191)
            line.text(540, 43, detail, 32, INK, width=496)
    foot = page.block(83, INK)
    foot.text(44, 41, "STREET FIGHTER 6", 28, PAPER, "italic")
    foot.text(1036, 41, "发送 /help 图片 获取本图", 27, "#D4DFF5", "bold", "right")
    return page


async def render_guide():
    return await render_page("guide", guide, memory=True)
