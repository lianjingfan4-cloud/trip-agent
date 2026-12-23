"""Convert daily observations into planning instructions and review exposed activities.

Thresholds are local itinerary heuristics, not official weather alerts.
"""

import re
from datetime import timedelta
from math import isfinite

from .domain import parse_date

DAILY = {
    "code": "weather_code",
    "low": "temperature_2m_min",
    "high": "temperature_2m_max",
    "rain": "precipitation_probability_max",
    "wind": "wind_speed_10m_max",
}
NAMES = {
    "晴": (0,),
    "少云": (1,),
    "多云": (2,),
    "阴": (3,),
    "雾": (45, 48),
    "毛毛雨": (51, 53, 55),
    "冻雨": (56, 57, 66, 67),
    "雨": (61, 63),
    "大雨": (65, 82),
    "雪": (71, 73, 77, 85),
    "大雪": (75, 86),
    "阵雨": (80, 81),
    "雷暴": (95, 96, 97, 99),
}
CODES = {code: name for name, group in NAMES.items() for code in group}
OUTDOORS = re.compile(
    r"户外|露天|爬山|登山|徒步|漂流|游船|划船|骑行|海滩|沙滩|露营|观景台|公园|山顶|登顶|滨海|步道|栈道|峡谷|古道|citywalk|"
    r"熊猫(?:繁育研究|研究)?基地|动物园|植物园|户外景区|长城|自然保护区|户外步行街|湿地|海滨|露台",
    re.I,
)
INDOORS = re.compile("室内|博物馆|美术馆|科技馆|展览馆|电影院|剧院|水族馆|图书馆|商场")


def unpack_daily(data):
    """Keep valid numeric values, including zero. Never invent measurements for gaps."""
    days = {}
    for i, date in enumerate(data["time"]):
        if not isinstance(date, str):
            continue
        values = {}
        for key, field in DAILY.items():
            series = data.get(field)
            value = series[i] if isinstance(series, list) and i < len(series) else None
            if type(value) not in (float, int) or not isfinite(value):
                value = None
            if key == "code" and value not in CODES:
                value = None
            if key == "rain" and value is not None and not 0 <= value <= 100:
                value = None
            if key == "wind" and value is not None and value < 0:
                value = None
            values[key] = value
        if any(v is not None for v in values.values()):
            days[date] = values
    return days


def analyze_day(values):
    if not values or all(values.get(k) is None for k in DAILY):
        return dict(
            level="unknown",
            label="暂无预报",
            factors=[],
            indoor=False,
            advice="暂不判断天气，保留可替换的活动，出发前再查。",
        )
    label = CODES.get(values.get("code"), "天气现象未知")
    low, high, wind, rain = (values.get(k) for k in ("low", "high", "wind", "rain"))
    factors, tips = [], []
    alert = label in ("雷暴", "冻雨", "大雨", "大雪")
    wet = label in ("毛毛雨", "冻雨", "雨", "大雨", "雪", "大雪", "阵雨", "雷暴")
    if alert:
        factors.append(label)
        tips.append("优先室内场馆，替换登山、游船等露天项目，交通留出机动时间")
    elif wet or (rain is not None and rain >= 50):
        factors.append(label if wet else "降水概率较高")
        tips.append("优先安排室内活动，减少露天排队，准备就近的室内备选")
    if label == "雾":
        factors.append("雾")
        tips.append("避开依赖能见度的观景点，预留交通时间")
    if high is not None and high >= 33:
        factors.append("高温")
        tips.append("午间避开高温，优先室内活动" if alert else "午间安排室内活动，户外游览放在早晚")
    if low is not None and low <= 0:
        factors.append("低温")
        tips.append("缩短清晨和夜间户外停留，优先直达交通")
    if wind is not None and wind >= 40:
        factors.append("大风")
        tips.append("减少高处、临水和骑行项目，出发前核实运营情况")
        alert = alert or wind >= 60
    return dict(
        level="alert" if alert else "caution" if factors else "normal",
        label=label,
        factors=factors,
        indoor=alert
        or wet
        or (rain is not None and rain >= 50)
        or (high is not None and high >= 33),
        advice="。".join(tips) + "。" if tips else "按原有节奏安排，出发前复查预报。",
    )


def guidance(trip, forecast):
    start = parse_date(trip["start_date"])
    duration = (parse_date(trip["end_date"]) - start).days + 1
    dates = [(start + timedelta(days=i)).isoformat() for i in range(duration)]
    return {date: analyze_day(forecast["days"].get(date)) for date in dates}


def summary(guide):
    known = [v for v in guide.values() if v["level"] != "unknown"]
    if not known:
        return "暂无可用预报，保留天气备选方案"
    issues = [
        f"第{i}天{'、'.join(day['factors'])}"
        for i, day in enumerate(guide.values(), 1)
        if day["factors"]
    ]
    return f"预报覆盖 {len(known)}/{len(guide)} 天" + (" · " + "，".join(issues) if issues else "")


def exposed(activity):
    label = activity["category"] + " " + activity["place"]
    # An "indoor" category alone does not move a zoo or a hiking trail indoors.
    if OUTDOORS.search(activity["place"]) and not INDOORS.search(activity["place"]):
        return True
    return bool(OUTDOORS.search(label) and not INDOORS.search(label))


def outdoor_places(days):
    """Keep a forecast-independent index for later browser forecast refreshes."""
    return {day["day"]: [a["place"] for a in day["activities"] if exposed(a)] for day in days}


def review(result, state, places, *, demo=False):
    """Flag outdoor plans and require alternatives for new, high-exposure plans only."""
    conflicts = []
    missing = []
    original = state.get("current_days")
    for day, (date, info) in zip(result["days"], state["weather_guide"].items(), strict=True):
        if not info["factors"]:
            continue
        n = day["day"]
        backup = day.get("weather_backup", "")
        if not places[n]:
            continue
        conflicts.append(
            dict(
                day=n,
                date=date,
                places=places[n],
                factors=info["factors"],
                has_backup=bool(backup),
                level=info["level"],
            )
        )
        if demo or info["level"] != "alert" or n not in result["changed_days"]:
            continue
        # A meal-only revision must not force changes to existing activities.
        if original and original[n - 1]["activities"] == day["activities"]:
            continue
        if not backup or not re.search(
            r"室内|博物|展览|展馆|美术馆|科技馆|水族|商场|图书馆|影城|电影院|剧院|酒店|茶馆|咖啡馆|艺术馆|购物中心|商业中心|文化馆",
            backup,
        ):
            missing.append(f"第{n}天（{'、'.join(info['factors'])}）")
    if missing:
        raise ValueError(
            "、".join(missing) + "有露天活动，请改为室内项目或提供明确的 weather_backup 室内备选"
        )
    return conflicts


def repeat_venue(place, backup):
    """A note keeping the afternoon visit in place is not a second booking."""
    for clause in re.split(r"[，,；;。]", backup):
        if place not in clause:
            continue
        if not re.search("原时段|保持不变|仍按|不变|照旧|另行|分别安排|原安排|保留|合并", clause):
            return True
    return False


def alternatives(days, guide):
    """Backups are conditional text. Keep them separate from scheduled outdoor activities."""
    return [
        dict(
            day=d["day"],
            date=date,
            level=info["level"],
            backup=d["weather_backup"],
            also_scheduled=[
                a["place"]
                for a in d["activities"]
                if not exposed(a) and repeat_venue(a["place"], d["weather_backup"])
            ],
        )
        for d, (date, info) in zip(days, guide.items(), strict=True)
        if info["factors"] and d.get("weather_backup")
    ]
