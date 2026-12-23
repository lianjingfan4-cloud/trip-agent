"""Source-backed examples and local revision rules for exercising the UI without a key."""

import json
import math
import re
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import facts

from .domain import clock, number, parse_date, today


def sample():
    start = today() + timedelta(days=7)
    if start.weekday() == 6:
        start += timedelta(days=1)  # Day two includes a museum closed on Mondays.
    return dict(
        origin="上海",
        destination="成都",
        party_size=2,
        duration=3,
        budget=5000,
        start_date=start.isoformat(),
        end_date=(start + timedelta(days=2)).isoformat(),
        preferences="美食、博物馆、慢节奏",
        custom_requirements="优先公共交通",
    )


def example_request(data):
    duration = number(data.get("duration", 3), 1, 10, "旅行天数")
    start = parse_date(data["start_date"]) if "start_date" in data else today() + timedelta(days=7)
    if start.year > 9998:
        raise ValueError("出发年份超出范围")
    return {
        "origin": "上海",
        "destination": "成都",
        "party_size": 2,
        "budget": 5000,
        "duration": duration,
        "start_date": start.isoformat(),
        "end_date": (start + timedelta(days=duration - 1)).isoformat(),
        **data,
    }


def example_days(trip, policy):
    """Build an example only from the same curated records that can pass the planner's checks."""
    destination, duration = trip["destination"], trip["duration"]
    party, origin = trip["party_size"], trip["origin"]
    start = parse_date(trip["start_date"])
    ctx = facts.context(destination, duration, policy)
    order = ["cd-people", "cd-kuanzhai", "cd-panda", "cd-chunxi", "cd-wuhou", "cd-jinli"]
    pool = sorted(
        ctx["places"], key=lambda p: order.index(p["id"]) if p["id"] in order else len(order)
    )
    days = []
    for n in range(1, duration + 1):
        when = start + timedelta(days=n - 1)
        available = [p for p in pool if p.get("closed_weekday") != when.weekday()]
        selected = available[:2]
        for place in selected:
            pool.remove(place)
        activities = [
            {
                "time": ["09:30", "14:00"][i],
                "place": p["name"],
                "place_id": p["id"],
                "description": "有来源的示例地点；预约、营业和临时公告请查看下方依据。",
                "cost": (p.get("ticket") or {}).get("unit_price", 0) * party,
                "category": "景点",
                "duration_minutes": 120,
            }
            for i, p in enumerate(selected)
        ]
        # Shared normalization supplies a non-overlapping rest slot only with consent.
        if not activities and ctx["policy"] != "relaxed":
            raise facts.CoverageError(destination, len(ctx["places"]), duration)
        legs = []
        if origin != destination:
            for phase, source, target in ([("去程", origin, destination)] if n == 1 else []) + (
                [("返程", destination, origin)] if n == duration else []
            ):
                legs.append(
                    {
                        "phase": phase,
                        "from": source,
                        "to": target,
                        "mode": "交通方式待确认",
                        "description": "仅预留预算；未查询真实班次、票价和车程，请按到达/离开时间调整活动。",
                        "cost": 600 * party,
                        "duration_minutes": 240,
                    }
                )
        days.append(
            {
                "day": n,
                "title": "城市慢游" if selected else "自由安排 · 行程留白",
                "transport_cost": 30 * party,
                "transport_plan": "公交/出租车/步行为候选，具体线路与营业情况待核实；没有实时导航",
                "activities": activities,
                "meals": [
                    {
                        "meal_type": "早餐",
                        "time": "07:30",
                        "place": "住处或出发地附近早餐店",
                        "description": "早餐类型建议，费用为全员预算",
                        "cost": 20 * party,
                    },
                    {
                        "meal_type": "午餐",
                        "time": "12:00",
                        "place": "活动区域附近餐馆（类型建议）",
                        "description": "未查询门店，费用为全员预算",
                        "cost": 60 * party,
                    },
                    {
                        "meal_type": "晚餐",
                        "time": "18:00",
                        "place": "住宿区域附近餐馆（类型建议）",
                        "description": "未查询门店，费用为全员预算",
                        "cost": 80 * party,
                    },
                ],
                "lodging": None
                if n == duration
                else {
                    "name": "市区经济型酒店（类型建议）",
                    "area": destination + "市区",
                    "description": "没有查询房源；每两人一间的预算示例",
                    "cost": 300 * math.ceil(party / 2),
                },
                "travel_legs": legs,
            }
        )
    return days


def change(state):
    instruction = state["revision"]["instruction"]
    updates = []
    originals = {day["day"]: day for day in state["current_days"]}
    for n in state["revision"]["allowed_days"]:
        day = deepcopy(originals[n])
        activities = day["activities"]
        if re.search("晚点|晚起|晚出发|轻松|不早起", instruction):
            first = activities[0]
            start = clock(first["time"])
            stop = clock(activities[1]["time"]) if len(activities) > 1 else 1440
            for meal in day["meals"]:
                if clock(meal["time"]) > start:
                    stop = min(stop, clock(meal["time"]))
            new_start = min(start + 60, stop - 30)
            if new_start > start:
                first["time"] = f"{new_start // 60:02d}:{new_start % 60:02d}"
                first["duration_minutes"] = min(first["duration_minutes"], stop - new_start)
                day["title"] = re.sub("早起打卡|清晨出发|早起出发", "悠闲游览", day["title"])
                first["description"] = (
                    "自由安排时段已推迟，可休息或自行安排。"
                    if first.get("kind") == "free_time"
                    else (
                        "出发时间已推迟，游览约"
                        + str(first["duration_minutes"])
                        + "分钟，请重新核对开放时间和接驳。"
                    )
                )
        if re.search("少走|减少步行|减少活动|轻松|少安排", instruction) and len(activities) > 1:
            activities.pop()
        if re.search("省钱|降低预算|便宜|减少预算", instruction):
            day["transport_cost"] = round(day["transport_cost"] * 0.7)
            day["transport_plan"] = "改乘公交或地铁，优先使用公共交通"
        if "博物馆" in instruction and not any("博物馆" in a["place"] for a in activities):
            if state["trip"]["destination"].removesuffix("市") != "成都":
                raise ValueError("当前示例没有可替换的已收录博物馆")
            activities[0].pop("place_id", None)
            activities[0].pop("kind", None)
            activities[0].update(
                place="成都博物馆",
                category="博物馆",
                description="参观展览，需核对预约与开放时间",
                cost=0,
            )
        if day != originals[n]:
            updates.append(day)
    if not updates:
        raise ValueError("示例可尝试晚点出发、减少步行、降低预算或增加博物馆")
    return dict(updates=updates, summary="按示例规则调整指定日期，确认后保存")


class Demo:
    """Return example contributions by role. Never make a paid model call."""

    model, calls = "demo", 0

    def __init__(self, *, example_policy=None):
        self.example_policy = example_policy
        self.days = json.loads(Path(__file__).with_name("chengdu.json").read_text(encoding="utf-8"))

    def ask(self, role, task, state, *args):
        if self.example_policy is not None:
            if role == "需求分析":
                return {"brief": "按候选库和日期制作示例行程"}
            if role == "行程规划":
                return dict(
                    days=example_days(state["trip"], self.example_policy),
                    summary="按候选库展示路线与预算示例",
                )
            if role == "行程审查":
                return {"ok": True, "note": "示例仅执行程序校验，未调用在线模型"}
            return {"advice": "示例不调用在线模型，核对可用地点与预算"}
        if role == "需求分析":
            if "revision" in state:
                return dict(brief="保留锁定日，按本地规则试改行程", specialists=[])
            return dict(
                brief="两人上海出发，三天两晚，偏好美食与博物馆",
                specialists=["sights", "food", "hotel", "transport"],
            )
        if role == "行程规划":
            return (
                change(state)
                if "revision" in state
                else dict(days=self.days, summary="两人三天，茶馆、熊猫与成都街巷")
            )
        if role == "行程审查":
            return {"ok": True, "note": "示例仅执行程序校验，未调用在线模型"}
        advice = {
            "景点": "人民公园、熊猫基地、成都博物馆和武侯祠",
            "美食": "市区面馆、川菜与火锅，按两人合计估算",
            "住宿": "春熙路附近经济型酒店，两晚",
            "交通": "预留往返交通，市内优先乘地铁和公交",
        }
        return {"advice": advice[role]}
