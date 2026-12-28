"""Verify the pinned Capcom battle update and regenerate local, network-free frame tables.

Use the PowerShell companion for public pages, or supply a directory of previously saved HTML.
Never load application configuration or start either QQ adapter here.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.characters import PLAYABLE, resolve  # noqa: E402

ORIGIN = "https://www.streetfighter.com/6"
PATCH = ORIGIN + "/buckler/{}/battle_change"
FRAME = ORIGIN + "/zh-hans/character/{}/frame"
CATEGORIES = {
    "Normal Moves": "normal",
    "Unique Attacks": "unique",
    "Throws": "throw",
    "Special Moves": "special",
    "Super Arts": "super",
    "Common Moves": "common",
}
COLUMNS = (
    "startup", "activeWindow", "recovery", "onHit", "onBlock", "cancel", "dmg", "scaling",
    "driveGain", "driveBlock", "drivePunish", "superGain", "properties",
)
LIMIT = 8 * 1024 * 1024


def clean(value):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", value)).split())


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def public_sources():
    return {
        "patch.html": PATCH.format("zh-hans"),
        "patch-en.html": PATCH.format("en"),
        "patch-jp.html": PATCH.format("ja-jp"),
        "patch-tw.html": PATCH.format("zh-hant"),
        **{char.slug + "-frame.html": FRAME.format(char.slug) for char in PLAYABLE},
    }


def fetch(directory, filename):
    if directory is not None:
        path = directory / filename
        if path.stat().st_size > LIMIT:
            raise ValueError(f"{filename} too large")
        return path.read_text(encoding="utf-8-sig")
    # PowerShell sends an ASCII filename and base64 per line. No browser state or HTML is saved.
    packet = sys.stdin.buffer.readline(LIMIT * 2 + 1)
    name, _, payload = packet.strip().partition(b" ")
    if name != filename.encode("ascii") or not payload or len(packet) > LIMIT * 2:
        raise ValueError(f"missing or invalid input {filename}")
    body = base64.b64decode(payload, validate=True)
    if len(body) > LIMIT:
        raise ValueError(f"{filename} too large")
    return body.decode("utf-8-sig")


def patch_data(html, locale):
    tag = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not tag:
        raise ValueError("missing Buckler page data")
    page = json.loads(tag[1])["props"]["pageProps"]
    if page.get("__lang") != locale or not page.get("adjust"):
        raise ValueError(f"wrong patch locale or missing updates for {locale}")
    return page["adjust"]


def validate_patch(zh, en, other=()):
    if not zh.get("current_version") or zh.get("current_version") != en.get("current_version"):
        raise ValueError("inconsistent Buckler versions")
    expected = {char.buckler_id: char for char in PLAYABLE}
    for patch, locale in ((zh, "zh-hans"), (en, "en"), *other):
        if patch.get("current_version") != zh["current_version"]:
            raise ValueError(f"inconsistent Buckler version for {locale}")
        rows = patch.get("fighter_list", [])
        actual = {row["fighter_tool_name"]: row for row in rows}
        if len(rows) != len(actual) or actual.keys() != expected.keys():
            added = sorted(actual.keys() - expected.keys())
            missing = sorted(expected.keys() - actual.keys())
            raise ValueError(f"{locale} roster changed, added {added}, missing {missing}")
        details = {row["fighter_tool_name"]: row["fighter_id"] for row in patch["fighter"]}
        for key, char in expected.items():
            row = actual[key]
            name = row["fighter_alpha"]
            if row["fighter_url_name"] != ("honda" if key == "honda" else char.slug):
                raise ValueError(f"{locale} {key} changed its URL")
            if not row["exist"] or resolve(name) != char or resolve(details.get(key)) != char:
                raise ValueError(f"{locale} {key} unknown name {name} / {details.get(key)}")
            if locale == "zh-hans" and name != char.zh:
                raise ValueError(f"{key} official simplified Chinese name changed to {name}")
            if locale == "ja-jp" and details[key] != char.ja:
                raise ValueError(f"{key} official Japanese name changed to {details[key]}")
    return datetime.strptime(zh["current_version"], "%Y%m%d").date().isoformat()


def patch_items(patch):
    # Use stable tool IDs. fighter_id in individual entries may be localized.
    groups = {"common": patch["common"]}
    for fighter in patch["fighter"]:
        key = fighter["fighter_tool_name"]
        if key in groups:
            raise ValueError(f"duplicate patch section {key}")
        groups[key] = fighter["detail"]
    return groups


def parse_frame_page(html, slug):
    url = re.search(r'<meta property="og:url" content="([^"]+)"', html)
    if not url or url[1] != FRAME.format(slug):
        raise ValueError(f"{slug} wrong frame page")
    expected = (
        "Move Name", "Frame Start-up Active", "Recovery Hit Block", "Cancel ", "Damage",
        "Combo Scaling", "Drive Gauge Increase Hit", "Drive Gauge Decrease Block",
        "Super Art Gauge Increase", "Properties", "Miscellaneous",
    )
    headers = re.findall(r"<th\b[^>]*>(.*?)</th>", html, re.S)
    if len(headers) != len(expected) or any(
        not clean(h).startswith(prefix) for h, prefix in zip(headers, expected)
    ):
        raise ValueError(f"{slug} unrecognized frame table columns")
    result = []
    category = None
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
        if not cells:
            continue
        if len(cells) == 1:
            category = CATEGORIES.get(clean(cells[0]))
            continue
        if not category or len(cells) != 15:
            raise ValueError(f"{slug} unexpected columns at row {len(result) + 1}")
        title, _, command = cells[0].partition("</span>")
        name = clean(title)
        if not name:
            raise ValueError(f"{slug} empty title")
        icons = re.findall(r'controller/([^"]+?)\.png', command)
        result.append((category, name, icons, clean(command), [clean(c) for c in cells[1:]]))
    if not result or result[0][0] != "normal" or result[-1][0] != "common":
        raise ValueError(f"{slug} missing frame table")
    return result


def values(text):
    return int(text) if re.fullmatch(r"[+-]?\d+", text) else text


def conditions(note):
    # Extract only named conditions, never infer a recovery change or invincibility from a number.
    facts = []
    for pattern, template in (
        (r"(\d+) frames? of recovery added when blocked", "被防恢复增加 {} 帧"),
        (r"(\d+) frames? of recovery subtracted when (?:the )?attack is blocked", "被防恢复减少 {} 帧"),
        (r"(\d+) frames? of recovery added when the attack misses", "挥空恢复增加 {} 帧"),
        (r"(\d+) frames? of recovery added on armor hit or if the attack misses", "挥空或击中霸体时恢复增加 {} 帧"),
        (r"recovery is reduced by (\d+) frames? on hit", "命中恢复减少 {} 帧"),
        (r"completely invincible (?:from|on|between) frames? (\d+)\s*-\s*(\d+)", "完全无敌 {}-{} 帧"),
        (r"invincible to throws from frame (\d+) to frame (\d+)", "投技无敌 {}-{} 帧"),
        (r"hold down the button for over (\d+) frames to change", "长按超过 {} 帧切换招式性质"),
    ):
        match = re.search(pattern, note, re.I)
        if match:
            facts.append(template.format(*match.groups()))
    if "Forces the opponent into a standing position" in note:
        facts.append("命中强制站立")
    if "overhead only if the first attack whiffs" in note:
        facts.append("首击挥空时第二击才是中段")
    return facts


def frame(index, label, cells, category, name, icons):
    row = {"row": index, "officialName": name, "moveType": category}
    for field in ("numCmd", "plnCmd", "condition", "zh"):
        if label.get(field):
            row[field] = label[field]
    for icon, action in (("key-lc", "向后蓄力"), ("key-dc", "向下蓄力"), ("key-rc", "长按向前")):
        if icon in icons:
            row["condition"] = (action + " " + row.get("condition", "")).strip()
    facts = conditions(cells[-1])
    if facts:
        row["extraInfo"] = facts
    row.update({key: values(value) for key, value in zip(COLUMNS, cells) if value})
    # Active entries give frame numbers, sometimes multiple disjoint windows.
    window = re.fullmatch(r"(\d+)-(\d+)", cells[1])
    if window:
        row["active"] = int(window[2]) - int(window[1]) + 1
    total = re.fullmatch(r"(\d+) total frames", cells[2])
    if total:
        row["total"] = int(total[1])
        del row["recovery"]
    elif window and cells[2].isdigit() and category == "normal" and "Jumping" not in name:
        row["total"] = int(window[2]) + int(cells[2])
    return row


def build_frames(char, rows, labels, spec):
    if len(rows) != len(labels) or fingerprint([r[:4] for r in rows]) != spec["inputsSha256"]:
        raise ValueError(f"{char.key} move list or controls changed, review the command mapping")
    moves = {}
    for index, ((category, name, icons, _, cells), (key, label)) in enumerate(zip(rows, labels.items()), 1):
        if label["officialName"] != name:
            raise ValueError(f"{char.key} row {index} expected {name}, got {key}")
        moves[key] = frame(index, label, cells, category, name, icons)
    for command in ("Stand LP", "Stand HP", "Crouch MK"):
        if not moves.get(command, {}).get("startup"):
            raise ValueError(f"{char.key} missing normal {command}")
    return moves


def validate_review(review, zh, en, labels, other):
    version = validate_patch(zh, en, other)
    english = {row["fighter_tool_name"]: row["fighter_alpha"] for row in en["fighter_list"]}
    if review["version"] != version:
        raise ValueError(f"local {review['version']}, Buckler {version}, review this patch before updating")
    groups = patch_items(zh)
    if review["source"] != PATCH.format("zh-hans") or fingerprint(groups) != review["patchSha256"]:
        raise ValueError("official change list differs from the reviewed update")
    roster = {char.key for char in PLAYABLE}
    if roster != set(review["fighters"]) or roster != set(labels):
        raise ValueError("fighter list differs from local data")
    for char in PLAYABLE:
        spec = review["fighters"][char.key]
        if spec["en"] != english[char.buckler_id]:
            raise ValueError(f"{char.key} English display name changed")
        if (spec["id"], spec["slug"], spec["zh"]) != (char.buckler_id, char.slug, char.zh):
            raise ValueError(f"{char.key} stale local mapping")
        if [i["title"] for i in spec["changes"]] != [clean(d["title"]) for d in groups.get(spec["id"], [])]:
            raise ValueError(f"{char.key} mismatched adjustment details")
    return version


def render_text(data, review):
    lines = [
        f"街头霸王 6 · 官方帧数表 {review['version']}",
        "有效帧列为命中判定所在的帧序号。D 表示击倒，— 表示未列出。特殊条件请参照对应的官网行。",
        "招式使用经典操作数字指令。英文名来自官网，中文名和缩写用于检索。",
    ]
    for key, record in data.items():
        lines.extend((
            "", f"【{review['fighters'][key]['zh']} / {key}】 {record['source']}",
            "行\t招式\t中文索引\t经典指令\t条件\t启动\t有效帧\t恢复\t总帧\t命中\t被防\t伤害\t取消\t属性\t附注",
        ))
        for row in record["moves"]["normal"].values():
            fields = [row["row"], row["officialName"], row.get("zh") or "—"]
            fields.extend(row.get(k, "—") for k in (
                "numCmd", "condition", "startup", "activeWindow", "recovery", "total", "onHit",
                "onBlock", "dmg", "cancel", "properties",
            ))
            fields.append("，".join(row.get("extraInfo", [])) or "—")
            lines.append("\t".join(str(value) for value in fields))
    return "\n".join(lines) + "\n"


def sync(directory, destination, write=False):
    zh = patch_data(fetch(directory, "patch.html"), "zh-hans")
    en = patch_data(fetch(directory, "patch-en.html"), "en")
    other = [
        (patch_data(fetch(directory, file), locale), locale)
        for file, locale in (("patch-jp.html", "ja-jp"), ("patch-tw.html", "zh-hant"))
    ]
    review = json.loads((destination / "sf6_battle_change.json").read_text(encoding="utf-8"))
    labels = json.loads((destination / "sf6_move_names_zh.json").read_text(encoding="utf-8"))
    version = validate_review(review, zh, en, labels, other)
    data = {}
    for char in PLAYABLE:
        url = FRAME.format(char.slug)
        html = fetch(directory, char.slug + "-frame.html")
        rows = parse_frame_page(html, char.slug)
        spec = review["fighters"][char.key]
        moves = build_frames(char, rows, labels[char.key], spec)
        stats = {
            "fDash": moves["Forward Dash"]["total"],
            "bDash": moves["Backward Dash"]["total"],
            "fastestNormal": min(
                move["startup"] for name, move in moves.items()
                if name.startswith(("Stand ", "Crouch ")) and isinstance(move.get("startup"), int)
            ),
        }
        data[char.key] = {
            "version": version, "source": url, "stats": stats,
            "supplement": spec["supplement"], "moves": {"normal": moves},
        }
    # Do not overwrite a good file on partial input, conflicting names or a new patch.
    files = {
        "sf6_frame_data.txt": render_text(data, review),
        "sf6_frame_data.json": json.dumps(data, ensure_ascii=False, indent=2) + "\n",
    }
    changed = []
    for filename, contents in files.items():
        path = destination / filename
        if path.exists() and path.read_text(encoding="utf-8") == contents:
            continue
        changed.append(filename)
        if write:
            fd, tmp = tempfile.mkstemp(dir=destination, prefix=".sf6-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as file:
                    file.write(contents.encode("utf-8"))
                os.replace(tmp, path)
            finally:
                Path(tmp).unlink(missing_ok=True)
    print(f"{version} | fighters {len(data)} | rows {sum(len(v['moves']['normal']) for v in data.values())}")
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sources", action="store_true", help="list public inputs for the PowerShell client")
    source.add_argument("--stdin", action="store_true", help="accept the PowerShell stream")
    source.add_argument("--source-dir", type=Path, help="offline directory of public Capcom HTML files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read only, return 1 on drift (default)")
    mode.add_argument("--write", action="store_true", help="replace frame exports after successful validation")
    args = parser.parse_args()
    if args.sources:
        print(json.dumps(public_sources()))
        return 0
    try:
        changed = sync(args.source_dir, ROOT / "data", write=args.write)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"SF6 sync stopped: {exc}", file=sys.stderr)
        return 2
    if changed:
        print("Updated" if args.write else "Different", ", ".join(changed))
        return 0 if args.write else 1
    print("Up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
