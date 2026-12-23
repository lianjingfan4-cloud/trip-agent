"""Explicit local constraints that can be checked without another language-model call."""

import os
import re
from itertools import pairwise
from unicodedata import normalize

from .domain import COST_LOCK, MEAL_MINUTES, STAY_LOCK, clock
from .domain import total as trip_total

_DAY = r"第\s*(\d{1,2}|[一二三四五六七八九十])\s*天"
_TIME = r"(?:[01]?\d|2[0-3]):[0-5]\d"
_FIRST = r"(?:第一项|首项|第一个)(?:游览|活动|景点|行程)?"
_LATE = r"(?:推迟|延后|改|调|挪)(?:至|到|在|为)"
_START = re.compile(_FIRST + r"(?:的?开始时间)?(?:不早于|" + _LATE + r")(" + _TIME + r")")
_LIMIT = re.compile(r"(?:最多|不超过)([1-6一二两三四五六])(?:个|项)?(?:景点|游览|活动|景区)")
_NUMBER = dict(zip("一二三四五六七八九十两", [*range(1, 11), 2], strict=True))


def _number(raw):
    return int(raw) if raw.isdigit() else _NUMBER[raw]


def _plain(text):
    return re.sub(r"\s+", "", normalize("NFKC", text))


def _name(place):
    return re.sub(r"(?:成都)?大?熊猫(?:繁育研究|研究)?基地", "熊猫基地", place)


def transfer_intervals(days):
    """Give the reviewer actual clock deltas, without inferring a ticket or transfer time."""
    intervals = []
    for day in days:
        if not day["travel_legs"]:
            continue
        text = " ".join(
            [day["transport_plan"], *(leg["description"] for leg in day["travel_legs"])]
        )
        times = sorted(
            {
                t.zfill(5)
                for t in re.findall(r"(?<!\d)" + _TIME + r"(?!\d)", normalize("NFKC", text))
            }
        )
        for left, right in pairwise(times):
            intervals.append(
                dict(day=day["day"], start=left, end=right, minutes=clock(right) - clock(left))
            )
    return intervals


def agenda_gaps(day):
    """For already validated days, return the minutes available before each next stop."""
    items = sorted([*day["activities"], *day["meals"]], key=lambda item: item["time"])
    gaps = []
    for prev, nxt in pairwise(items):
        end = clock(prev["time"]) + prev.get("duration_minutes", MEAL_MINUTES)
        gaps.append(
            {
                "from": prev.get("meal_type", prev["place"]),
                "end": f"{end // 60:02d}:{end % 60:02d}",
                "to": nxt.get("meal_type", nxt["place"]),
                "start": nxt["time"],
                "minutes": clock(nxt["time"]) - end,
            }
        )
    return gaps


def check_locked_visits(days, limits):
    """Fail early only for explicit visits that would duplicate an uneditable day."""
    clauses = re.split("[,。;!]", _plain(limits["instruction"]))
    conflicts = []
    for day in days:
        n = day["day"]
        if n in limits["allowed_days"]:
            continue
        for item in day["activities"]:
            name = _name(_plain(item["place"]))
            if item.get("kind") or len(name) < 3:
                continue
            visit = re.compile(
                r"(?:前往|去|游览|参观|改为|改成|换成|移到|安排)"
                + re.escape(name)
                + r"(?:$|[、和与]|游览|散步|慢游|参观|打卡)"
            )
            for clause in clauses:
                if re.search(
                    "别|不|取消|去掉|删|保留|如果|假如|原来|原先|原定|原计划|经过", clause
                ):
                    continue
                if visit.search(_name(clause)):
                    conflicts.append(f"第{n}天的{item['place']}")
                    break
    if conflicts:
        raise ValueError(
            "指定景点已安排在不可修改的日期（"
            + "、".join(conflicts[:4])
            + "）。行程不重复安排景点，请更换目标或将相应日期也纳入修改范围并解除保护。"
        )


def pinned_places(days, instruction):
    """Match explicit requests to keep a named stop against the actual old plan."""
    request = _name(_plain(instruction))
    pinned = {}
    for day in days:
        places = []
        for activity in day["activities"]:
            place = _name(_plain(activity["place"]))
            if re.search(
                r"(?:保留|不删(?:除)?|不取消|不要去掉)(?:原有的?|原来的?)?[^,。;]{0,16}"
                + re.escape(place),
                request,
            ):
                places.append(activity["place"])
        if places:
            pinned[day["day"]] = places
    return pinned


def time_revision(state):
    """Route only self-contained, single-day timing edits. Everything else uses normal dispatch."""
    limits = state.get("revision")
    if not limits or len(limits["allowed_days"]) != 1 or limits["conversation"]:
        return False
    if state["trip"]["duration"] == 1:
        return False
    text = _plain(limits["instruction"])
    has_time = False
    for clause in re.split("[,。;!]", text):
        if not clause:
            continue
        if re.fullmatch(r"(?:只|仅)?(?:调整|改动|修改|改)?" + _DAY, clause):
            continue
        if re.fullmatch(
            r"(?:"
            + _DAY
            + r")?(?:把|将)?(?:"
            + _FIRST
            + r")?(?:的?开始时间)?(?:"
            + _LATE
            + _TIME
            + r"(?:或更晚|以后|之后)?|晚点出发|晚起|不早起|推迟一小时|晚一小时出发)",
            clause,
        ):
            has_time = True
            continue
        if re.fullmatch(r"(?:全程|总)?" + COST_LOCK.pattern, clause) or STAY_LOCK.fullmatch(clause):
            continue
        if re.fullmatch(r"(?:全天|当天)?" + _LIMIT.pattern, clause):
            continue
        if re.fullmatch(r"(?:其他|其余)天(?:保持)?不变", clause):
            continue
        if re.fullmatch(r"保留[^,。;]{1,40}", clause):
            continue
        return False
    return has_time


def full_board(trip, revision):
    """Interpret an explicit request for three daily meals, including the arrival and return."""
    requirements = _plain(trip["custom_requirements"])
    request = _plain(revision.get("instruction", ""))
    if re.search(
        r"(?:取消|去掉|不吃|不安排|不含|不要)(?:第.{1,3}天)?(?:早|午|中|晚|三)餐", request
    ):
        return False
    for clause in re.split("[,。;!]", requirements + "。" + request):
        if re.search(r"(?:不含|不包|不用|无需|不需要|不计|不要)[^,。;]{0,4}三餐", clause):
            continue
        if re.search(
            r"(?:每天|每日|一日|含|安排|包括|覆盖|提供)三餐|三餐(?:均|都|计入|全|齐|包含|包括|不能少)|早中晚三餐",
            clause,
        ):
            return True
    return False


def spend_target_requested(state, *, online=True):
    """Support main's automatic target mode while respecting an explicit savings request."""
    if "revision" in state:
        return False
    request = state["trip"].get("custom_requirements", "")
    default_target = online and os.getenv("TRIP_AGENT_BUDGET_POLICY", "").strip().lower() == "target"
    return (
        default_target
        or bool(
            re.search(r"用足预算|用满预算|充分利用预算|花满预算|按消费目标|预算尽量用完", request)
        )
    ) and not re.search(
        r"(?:不必|不要|不用|无需)(?:刻意|特意|强行|一定要|再)?(?:用足|花满|用完|用满|充分利用|消费目标)|尽量省|节省|省钱|能省则省",
        request,
    )


def budget_check(trip, days, total):
    budget = trip["budget"]
    low = max(1, round(budget * 0.7))
    parts = {"活动": 0, "餐饮": 0, "住宿": 0, "交通": 0}
    for d in days:
        parts["活动"] += sum(a["cost"] for a in d["activities"])
        parts["餐饮"] += sum(m["cost"] for m in d["meals"])
        parts["住宿"] += (d.get("lodging") or {}).get("cost", 0)
        parts["交通"] += d["transport_cost"] + sum(leg["cost"] for leg in d["travel_legs"])
    assert sum(parts.values()) == total
    detail = "、".join(f"{label} ¥{v}" for label, v in parts.items())
    return dict(
        id="budget_target",
        label=f"预算使用 {total / budget:.1%}",
        status="passed" if total >= low else "warning",
        detail=f"全员估算 ¥{total}，占预算 {total / budget:.1%}。参考区间 ¥{low}–{budget}，建议目标约 ¥{round(budget * 0.85)}。{detail}。",
    )


def budget_guide(trip):
    """Distribute an 85% target across the actual travel days, nights and legs."""
    days = trip["duration"]
    cross_city = trip["origin"] != trip["destination"]
    nights = days - 1
    # Weights scale with the number of travel legs, nights, and days respectively.
    units = (32 if cross_city else 0) + 8 * nights + (4 + 2 + 1) * days
    share = trip["budget"] * 0.85 / units
    return {
        "ticket_per_direction": int(16 * share) if cross_city else 0,
        "lodging_per_night": int(8 * share) if nights else 0,
        "meals_per_day": int(4 * share),
        "activities_per_day": int(2 * share),
        "local_transport_per_day": int(share),
    }


def feedback(draft, state, issue):
    """Surface independent errors together so a single retry can address all of them."""
    if not isinstance(draft, dict):
        return issue
    days = draft.get("days") if "revision" not in state else draft.get("updates")
    if (
        not isinstance(days, list)
        or len(days) > 10
        or not all(isinstance(day, dict) for day in days)
    ):
        return issue
    problems = [issue]
    trip = state["trip"]
    if full_board(trip, state.get("revision", {})):
        incomplete = [
            str(d["day"])
            for d in days
            if type(d.get("day")) is int
            and isinstance(d.get("meals"), list)
            and len(d["meals"]) < 3
        ]
        if incomplete and "三餐" not in issue:
            problems.append("第" + "、".join(incomplete) + "天补全早午晚三餐，出行途中也可用餐")
    if "revision" not in state and len(days) == trip["duration"]:
        try:
            total = trip_total(days)
            if total > trip["budget"]:
                tickets = sum(leg["cost"] for d in days for leg in d["travel_legs"])
                local = sum(d["transport_cost"] for d in days)
                problems.append(
                    f"明细总价{total}元，超出{total - trip['budget']}元。往返共{tickets}元，"
                    f"去返程各只计单程。市内交通共{local}元，transport_cost 不得重复计入车票或机票"
                )
        except (TypeError, KeyError, ValueError):
            pass
    if "跨日期重复" in issue or "重复景点" in issue:
        problems.append(
            "全程每个景点只能出现一次：保留首次出现的当天，把后面重复的景点替换为候选库中尚未使用的其他地点；"
            "不要只改别名、不要删到低于当天活动数要求，也不要编造新地点。"
        )
    if "无法赶上" in issue:
        problems.append(
            "请把抵达当天首项活动和首餐顺延到车程/飞行加至少45分钟接驳之后；宁可少排一个活动，也不要让时间表赶不上。"
        )
    if "天气备选" in issue:
        problems.append(
            "每个需要天气备选的日期都要填 weather_backup，长度1–240字，写明具体室内备选地点或调整方式；不能为空或超长。"
        )
    if "超出" in issue and "元" in issue:
        problems.append(
            "总费用不得超过预算：优先减少付费活动、改用更经济住宿或交通，保留真实地点与基本餐食，不得虚编价格。"
        )
    return "。".join(problems)[:650]


def validate(proposal, state):
    """Apply trip-wide limits to new plans and edits only to their actual targets."""
    trip = state["trip"]
    requirements = _plain(trip["custom_requirements"])
    revision = state.get("revision", {})
    request = _plain(revision.get("instruction", ""))
    first = _START.search(request) if len(revision.get("allowed_days", [])) == 1 else None
    daily_limit = re.search(r"(?:每天|每日)" + _LIMIT.pattern, requirements)
    edit_limit = _LIMIT.search(request)
    required_meals = full_board(trip, revision)
    for day in proposal["days"]:
        n = day["day"]
        if n not in proposal["changed_days"]:
            continue
        activities = day["activities"]
        if first and clock(activities[0]["time"]) < clock(first[1].zfill(5)):
            raise ValueError(f"第{n}天首项游览不能早于 {first[1]}")
        limit = edit_limit or daily_limit
        if limit and len(activities) > _number(limit[1]):
            raise ValueError(f"第{n}天最多安排{limit[1]}项游览")
        if required_meals and len(day["meals"]) < 3:
            raise ValueError(f"第{n}天需将早、中、晚三餐均计入预算")
        for place in revision.get("pinned_places", {}).get(n, []):
            if not any(_name(place) == _name(a["place"]) for a in activities):
                raise ValueError(f"第{n}天须保留{place}作为主活动，恶劣天气注明条件与室内备选")


def diet_reminder(proposal, hints):
    """Flag missing diet instructions without changing a user's existing reservations."""
    restrictions = {
        "素食": r"素食|素斋|吃素|素餐|纯素|全素|无肉|素面|(?:素菜|素包).{0,24}(?:不含|不加|无)荤油",
        "纯素": r"纯素|全素|素食.{0,12}无蛋奶",
        "不吃辣": r"不吃辣|无辣|不辣|免辣|不放辣|不加辣|不要辣|忌辣|(?:无|不用|不含)(?:(?:肉汤|荤汤|荤油|肉馅)[、及和])*辣",
        "不吃海鲜": r"不吃海鲜|无海鲜|不含海鲜|避开海鲜|不加海鲜|忌海鲜",
    }
    needs = [item for item in hints.values() if item in restrictions]
    if not needs:
        return
    missing = []
    for day in proposal["days"]:
        if day["day"] not in proposal["changed_days"]:
            continue
        for meal in day["meals"]:
            description = meal["place"] + " " + meal["description"]
            absent = [v for v in needs if not re.search(restrictions[v], description)]
            if absent:
                missing.append(f"第{day['day']}天{meal['meal_type']}（{'、'.join(absent)}）")
    if missing:
        proposal["checks"]["items"].append(
            dict(
                id="diet",
                status="unverified",
                label="饮食偏好待确认",
                detail="以下餐食未写明相应偏好，"
                + "、".join(missing)
                + "。请向餐厅确认配料、调味和汤底。",
            )
        )
