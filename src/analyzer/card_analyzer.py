"""Card analyzer for offense/defense deep dive"""
from src.buckler.models import PlayerData

def _judge(val, mn, mx, is_pct=False):
    if val < mn: return "偏低", "#3b82f6"
    elif val > mx: return "偏高", "#f39c12"
    return "正常", "#2ecc71"


TAG_RULES = {
    "di": {"high": "#爱开迸发", "low": "#不太爱迸"},
    "throw": {"high": "#投神", "low": "#投得太少"},
    "punish": {"high": "#确反机器", "low": "#确反得练"},
    "drive_throw": {"high": "#蓝防投手", "low": "#蓝防投偏少"},
    "stun": {"high": "#打晕流", "low": "#打晕偏少"},
    "corner_time": {"high": "#压角狂魔", "low": "#压角偏少"},
    "pressed_time": {"high": "#总被压", "low": "#不常被压"},
    "corner_ratio": {"high": "#角落压制党", "low": "#角落压力小"},
    "parry": {"high": "#蓝防战士", "low": "#蓝防偏少"},
    "perfect_parry": {"high": "#精防大神", "low": "#精防得练"},
    "tech": {"high": "#拆投机器", "low": "#拆投偏弱"},
    "drive_reversal": {"high": "#斗反流", "low": "#斗反省着用"},
    "di_received": {"high": "#总吃迸", "low": "#防迸不错"},
    "punish_received": {"high": "#总被确反", "low": "#很少被确反"},
    "thrown": {"high": "#总被投", "low": "#防投不错"},
    "drive_thrown": {"high": "#总被蓝防投", "low": "#蓝防投防得不错"},
    "stun_received": {"high": "#总被晕", "low": "#晕抗不错"},
    "parry_rate": {"high": "#精防率怪", "low": "#精防率偏低"},
}

DRIVE_TAG_RULES = {
    "取消绿冲": "#爱取消绿冲",
    "裸绿冲": "#裸绿冲上头",
    "斗爆技(OD)": "#OD狂魔",
    "蓝防": "#蓝防当饭吃",
    "迸发消耗": "#爱开迸发",
    "斗气反击": "#斗反流",
    "其他": "#斗气去向成谜",
}

def _calc_streaks(results):
    if not results: return 0, 0, 0, ""
    max_w = max_l = 0; cnt = 1
    for i in range(1, len(results)):
        if results[i] == results[i-1]: cnt += 1
        else:
            if results[i-1] == "win" and cnt > max_w: max_w = cnt
            if results[i-1] == "lose" and cnt > max_l: max_l = cnt
            cnt = 1
    if results[-1] == "win" and cnt > max_w: max_w = cnt
    if results[-1] == "lose" and cnt > max_l: max_l = cnt
    cur = 1
    for i in range(1, len(results)):
        if results[i] == results[0]: cur += 1
        else: break
    return max_w, max_l, cur, results[0]

def analyze_card(data: "PlayerData", chars_list: list):
    ts = data.tech_stats; du = data.drive_usage
    # Buckler battle_stats are already per-game averages
    s = {
        "di": round(ts.drive_impacts, 1),
        "throw": round(ts.throws_landed, 1),
        "punish": round(ts.punish_counters, 1),
        "drive_throw": round(ts.throw_drive_parry, 1),
        "stun": round(ts.stuns, 2),
        "corner_time": round(ts.corner_pressure_time, 1),
        "pressed_time": round(ts.corner_pressured_time, 1),
        "corner_ratio": round(ts.corner_pressure_time / max(ts.corner_pressured_time, 0.1), 1),
        "parry": round(ts.drive_parry, 1),
        "perfect_parry": round(ts.perfect_parries, 1),
        "tech": round(ts.throw_escapes, 1),
        "drive_reversal": round(ts.drive_reversal, 2),
        "di_received": round(ts.drive_impacts_received, 1),
        "punish_received": round(ts.punished_received, 1),
        "thrown": round(ts.throws_landed + ts.throw_escapes, 1),
        "drive_thrown": round(ts.received_throw_drive_parry, 1),
        "stun_received": round(ts.stuns_received, 2),
        "parry_rate": round(ts.perfect_parries / max(ts.drive_parry, 1) * 100, 1),
    }

    OFF = {
        "di": {"min": 0.2, "max": 0.4, "label": "迸发(DI)"},
        "throw": {"min": 2.0, "max": 3.0, "label": "投"},
        "punish": {"min": 0.1, "max": 0.2, "label": "确反"},
        "drive_throw": {"min": 0.1, "max": 0.3, "label": "蓝防投"},
        "stun": {"min": 0.0, "max": 0.1, "label": "打晕"},
        "corner_time": {"min": 7.4, "max": 10.9, "unit": "s", "label": "压角落"},
        "pressed_time": {"min": 7.2, "max": 9.8, "unit": "s", "label": "被压"},
        "corner_ratio": {"min": 0.8, "max": 1.4, "unit": "x", "label": "角落压制比"},
    }
    DEF = {
        "parry": {"min": 0.8, "max": 1.5, "label": "蓝防"},
        "perfect_parry": {"min": 0.1, "max": 0.4, "label": "精准招架"},
        "tech": {"min": 0.2, "max": 0.5, "label": "拆投"},
        "drive_reversal": {"min": 0.0, "max": 0.1, "label": "斗反"},
        "di_received": {"min": 0.2, "max": 0.4, "label": "被迸发"},
        "punish_received": {"min": 0.1, "max": 0.3, "label": "被确反"},
        "thrown": {"min": 1.9, "max": 2.5, "label": "被投"},
        "drive_thrown": {"min": 0.1, "max": 0.3, "label": "被蓝防投"},
        "stun_received": {"min": 0.0, "max": 0.1, "label": "被晕"},
        "parry_rate": {"min": 11, "max": 20, "unit": "%", "label": "精准招架率"},
    }

    def _build(cfg):
        items = []
        for key, c in cfg.items():
            val = s.get(key, 0); unit = c.get("unit", ""); mn, mx = c["min"], c["max"]
            status, color = _judge(val, mn, mx, is_pct=(unit == "%"))
            ref = "MR15 " + str(mn) + "-" + str(mx) + unit
            items.append({"key": key, "label": c["label"], "value": val, "unit": unit, "ref": ref, "status": status, "color": color, "min": mn, "max": mx})
        return items
    off_items = _build(OFF)
    def_items = _build(DEF)

    drive_items = []
    if du:
        pcts = du.percentages()
        drive_items = [{"label": k, "pct": round(v, 1)} for k, v in sorted(pcts.items(), key=lambda x: x[1], reverse=True)]

    sa_items = []
    total_sa = max(ts.sa_lv1_rate + ts.sa_lv2_rate + ts.sa_lv3_rate + (ts.ca_rate or 0), 0.01)
    for label, rate, color in [("SA1", ts.sa_lv1_rate, "#E8B923"), ("SA2", ts.sa_lv2_rate, "#F09C2A"), ("SA3", ts.sa_lv3_rate, "#E64E38")]:
        sa_items.append({"label": label, "pct": round(rate / total_sa * 100, 1), "color": color})
    if ts.ca_rate and ts.ca_rate > 0:
        sa_items.append({"label": "CA", "pct": round(ts.ca_rate / total_sa * 100, 1), "color": "#D42020"})

    tag_candidates = []
    for item in off_items + def_items:
        if item["status"] == "正常":
            continue
        rule = TAG_RULES.get(item["key"])
        if not rule:
            continue
        phrase = rule["high"] if item["status"] == "偏高" else rule["low"]
        base = item.get("value", 0)
        mn = item.get("min", 0)
        mx = item.get("max", 1)
        severity = abs(base - mn) / max(abs(mx - mn), 0.0001)
        tag_candidates.append((severity, phrase))

    for item in drive_items[:4]:
        if item.get("pct", 0) >= 12:
            phrase = DRIVE_TAG_RULES.get(item["label"], "#" + item["label"])
            tag_candidates.append((0.5 + item["pct"] / 100, phrase))

    tag_candidates.sort(key=lambda item: (-item[0], item[1]))
    tags = [phrase for _, phrase in tag_candidates[:7]]

    ranked_res = [m.result for m in data.recent_matches if "rank" in m.mode.lower() and m.result in ("win", "lose")]
    all_res = [m.result for m in data.recent_matches if m.result in ("win", "lose")][:30]
    rmax_w, rmax_l, rcur, rcur_t = _calc_streaks(ranked_res)
    amax_w, amax_l, acur, acur_t = _calc_streaks(all_res)
    streaks = {"ranked_max_win": rmax_w, "ranked_max_lose": rmax_l, "ranked_cur": rcur, "ranked_cur_type": rcur_t,
               "all_max_win": amax_w, "all_max_lose": amax_l, "all_cur": acur, "all_cur_type": acur_t}

    vs_list = []; low_sample = []
    for mu in data.ranked_matchups[:10]:
        if mu.total < 2: low_sample.append(mu.opponent_char)
        elif mu.total > 0: vs_list.append({"name": mu.opponent_char, "rate": round(mu.win_rate * 100, 1), "detail": str(mu.wins) + "/" + str(mu.total), "pct": round(mu.win_rate * 100, 1)})

    mc = chars_list[0] if chars_list else {}
    main_rank = mc.get("rank", "?") if isinstance(mc, dict) else "?"
    return {"username": data.username, "player_id": data.player_id, "platform": data.platform,
        "main_char": mc.get("name", "?") if isinstance(mc, dict) else "?", "main_rank": main_rank,
        "offense_items": off_items, "defense_items": def_items, "drive_items": drive_items,
        "sa_items": sa_items, "tags": tags, "vs_list": vs_list[:6], "low_sample": low_sample,
        "streaks": streaks, "games": ts.games_played}
