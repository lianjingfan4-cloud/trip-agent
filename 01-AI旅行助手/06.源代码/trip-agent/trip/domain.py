"""Validation and merge rules. Model suggestions are always treated as untrusted."""

import re
from datetime import date, datetime, timedelta, timezone
from unicodedata import normalize as normalize_unicode

import facts

from . import venues

SHANGHAI = timezone(timedelta(hours=8))
MEAL_MINUTES = 60
MEAL_WINDOWS = {"早餐": (360, 630), "午餐": (630, 930), "晚餐": (1020, 1320)}
GENERIC_PLACE = re.compile(
    r"(?:城市中心|市中心|城市特色|城市|当地|本地|商业|特色|风情)"
    r"(?:公园|街区|步行街|广场|博物馆|景区|景点|商圈|街道|小镇)?"
)
CHANGE_FIELDS = {
    "title": "每日标题",
    "activities": "景点与活动",
    "meals": "餐饮",
    "lodging": "住宿",
    "travel_legs": "往返交通",
    "transport_plan": "市内交通安排",
    "transport_cost": "市内交通费用",
    "weather_backup": "天气备选",
    "transfers": "地点间步行",
}
COST_LOCK = re.compile(
    r"(?:花费|费用|成本|预算|总价)(?:(?:不能|不要|不得|不再|别|不)(?:增加|提高|上涨|变多|涨)|(?:保持)?不变)"
    r"|不增加(?:花费|费用|成本|预算|总价)"
)
STAY_LOCK = re.compile(
    r"(?:住宿|酒店|宾馆|民宿)(?:保持)?(?:不变|原样|别动|不改|不换|照旧)|"
    r"(?:不换|别换|保留|不改|不要改|不调整|保持)(?:原有|原来|原定)?的?(?:住宿|酒店|宾馆|民宿)"
)


def today():
    return datetime.now(SHANGHAI).date()


def text(value, limit, name, optional=False):
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise ValueError(f"{name}应为{'0' if optional else '1'}–{limit}个字符")
    return value.strip()


def number(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name}应为 {low}–{high} 的整数")
    return value


def rows(value, low, high, name):
    if (
        not isinstance(value, list)
        or not low <= len(value) <= high
        or any(not isinstance(item, dict) for item in value)
    ):
        raise ValueError(f"{name}应包含 {low}–{high} 项")
    return value


def parse_date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (ValueError, TypeError):
        pass
    raise ValueError("日期应为 YYYY-MM-DD")


def read_trip(data, *, existing=False):
    if not isinstance(data, dict):
        raise ValueError("行程格式不正确")
    start = parse_date(data.get("start_date"))
    duration = number(data.get("duration"), 1, 10, "旅行天数")
    if not existing and not today() <= start <= today() + timedelta(days=365):
        raise ValueError("出发日期应在今天至一年内")
    if start.year < 1900 or start.year > 9998:
        raise ValueError("出发年份超出范围")
    end = start + timedelta(days=duration - 1)
    if (not existing or "end_date" in data) and parse_date(data.get("end_date")) != end:
        raise ValueError("日期范围与旅行天数不一致")
    origin = text(data.get("origin"), 40, "出发地")
    destination = text(data.get("destination"), 40, "目的地")
    if origin.removesuffix("市") == destination.removesuffix("市"):
        origin = destination
    return dict(
        origin=origin,
        destination=destination,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        duration=duration,
        party_size=number(data.get("party_size"), 1, 12, "出行人数"),
        budget=number(data.get("budget"), 100, 100000, "预算"),
        preferences=text(data.get("preferences", ""), 200, "偏好", True),
        custom_requirements=text(data.get("custom_requirements", ""), 300, "自定义要求", True),
    )


def scope(data, trip):
    """Resolve explicit locks and targets before asking any agent."""
    count = trip["duration"]
    start = parse_date(trip["start_date"])
    instruction = text(data.get("instruction"), 300, "修改要求")
    locks = data.get("protected_days", [])
    if (
        not isinstance(locks, list)
        or len(locks) > count
        or type(data.get("keep_cost", False)) is not bool
    ):
        raise ValueError("保护条件格式错误")
    locked = {number(n, 1, count, "保护日期") for n in locks}
    targets = set()
    lock_others = False
    for part in re.split(r"[，,。；;！\n]|但是|然后", normalize_unicode("NFKC", instruction)):
        # A lock on a price, hotel or attraction need not lock the whole day.
        part = STAY_LOCK.sub("", COST_LOCK.sub("", part))
        found = set()
        for raw in re.findall(r"第\s*(\d+|[零〇一二两三四五六七八九十百]+)\s*天", part):
            if not raw.isdigit() and len(raw) != 1:
                raise ValueError(f"指定日期应为 1–{count} 的整数")
            n = (
                int(raw)
                if raw.isdigit()
                else "零一二三四五六七八九十".index(raw.replace("两", "二").replace("〇", "零"))
            )
            found.add(number(n, 1, count, "指定日期"))
        date_text = re.sub(r"\s+", "", part)
        for token in re.findall(
            r"\d{4}-\d{2}-\d{2}|(?<!\d)(?:\d{4}年)?\d{1,2}月\d{1,2}日", date_text
        ):
            for i in range(count):
                day = start + timedelta(days=i)
                if token == day.isoformat() or re.fullmatch(
                    rf"(?:{day.year}年)?0?{day.month}月0?{day.day}日", token
                ):
                    found.add(i + 1)
                    break
            else:
                raise ValueError("指定日期不在行程中")
        protect = re.search(
            r"保留(?:原有|原来)?(?:的)?(?:第|\d)|不变|不要改|不要动|别改|别动|不修改|不动|锁定|锁住|原样",
            re.sub(r"\s+", "", part),
        )
        if protect and re.search(r"其他|其余|别的|剩余", part):
            lock_others = True
        elif protect:
            locked.update(found)
        else:
            targets.update(found)
    if lock_others:
        if not targets:
            raise ValueError("请指明需要修改的日期")
        locked.update(set(range(1, count + 1)) - targets)
    allowed = (targets or set(range(1, count + 1))) - locked
    if not allowed:
        raise ValueError("目标日期已被保护，请先解除保护")
    keep = data.get("keep_cost", False) or bool(COST_LOCK.search(instruction))
    history = rows(data.get("conversation", []), 0, 12, "对话记录")
    memory = [
        {
            "role": "user" if item.get("role") == "user" else "agent",
            "text": text(item.get("text"), 500, "对话内容"),
        }
        for item in history[-6:]
    ]
    return dict(
        instruction=instruction,
        allowed_days=sorted(allowed),
        protected_days=sorted(locked),
        keep_cost=keep,
        keep_lodging=bool(STAY_LOCK.search(instruction)),
        conversation=memory,
    )


def clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("时间应为 HH:MM")
    return int(value[:2]) * 60 + int(value[-2:])


def check_place_quality(days, changed):
    """Reject standalone placeholders, not real names such as 清河坊历史文化特色街区."""
    seen = {}
    for day in days:
        n = day["day"]
        for item in day["activities"]:
            if item.get("kind") == "free_time":
                continue
            name = re.sub(r"\s+", "", item["place"]).casefold()
            if n in changed and GENERIC_PLACE.fullmatch(name):
                raise ValueError(f"第{n}天的{item['place']}是泛化占位，请换成有来源的具体景点")
            previous = seen.get(name)
            if previous and previous != n and (n in changed or previous in changed):
                raise ValueError(f"跨日期重复景点：{item['place']}（第{previous}天和第{n}天）")
            seen[name] = n


def fixed_meal(meal_type, wishes):
    aliases = {"早餐": r"早饭|早点", "午餐": r"午饭|中饭|中餐", "晚餐": r"晚饭"}
    for part in re.split(r"[。；，,！]", wishes):
        if re.search(r"\d{1,2}[:：点时]", part) and (
            meal_type in part or re.search(aliases.get(meal_type, r"吃饭") + "|吃饭|用餐", part)
        ):
            return True
    return False


def repair_meal_conflicts(day, activities, meals, adjustments, wishes=""):
    """Only a fresh draft is repairable. Never move a fixed meal or a saved itinerary."""
    occupied = [(clock(a["time"]), clock(a["time"]) + a["duration_minutes"]) for a in activities]

    def fits(start):
        return start + MEAL_MINUTES <= 1440 and all(
            start >= end or start + MEAL_MINUTES <= begin for begin, end in occupied
        )

    for meal in sorted(meals, key=lambda m: (not fixed_meal(m["meal_type"], wishes), m["time"])):
        start = clock(meal["time"])
        if not fits(start) and not fixed_meal(meal["meal_type"], wishes):
            low, high = MEAL_WINDOWS.get(meal["meal_type"], (360, 1320))
            options = [t for t in range(low, high + 1, 5) if fits(t)]
            if not options:
                raise ValueError(
                    f"第{day}天{meal['meal_type']}时间冲突，需在正常用餐时段留出60分钟"
                )
            start = min(options, key=lambda t: (abs(t - start), t))
            replacement = f"{start // 60:02d}:{start % 60:02d}"
            adjustments.append(
                {
                    "day": day,
                    "meal_type": meal["meal_type"],
                    "from": meal["time"],
                    "to": replacement,
                }
            )
            meal["time"] = replacement
        occupied.append((start, start + MEAL_MINUTES))


def clean_day(raw, n, count, *, adjustments=None, wishes="", existing=False):
    if not isinstance(raw, dict):
        raise ValueError("每日行程格式错误")
    number(raw.get("day"), n, n, "日期编号")
    label = f"第{n}天"

    def cost(item):
        return number(item.get("cost"), 0, 100000, label + "费用")

    def fields(item, *names):
        out = {
            key: text(item.get(key), 240 if key == "description" else 90, label + key)
            for key in names
        }
        if "time" in out:
            # Unambiguous model variations only. Keep the stored representation sortable.
            value = normalize_unicode("NFKC", out["time"])
            if re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", value):
                value = value.zfill(5)
            try:
                clock(value)
            except ValueError:
                raise ValueError(f"{label}{item.get('meal_type', '活动')}时间应为 HH:MM") from None
            out["time"] = value
        return out

    activities = []
    for item in rows(raw.get("activities"), 1, 6, label + "活动"):
        activity = dict(
            **fields(item, "time", "place", "description", "category"),
            cost=cost(item),
            duration_minutes=number(item.get("duration_minutes"), 30, 240, label + "活动时长"),
        )
        if "place_id" in item:
            activity["place_id"] = text(item["place_id"], 100, "地点编号")
        if item.get("kind") == "free_time" or activity["place"] == facts.FREE_TIME:
            activity["kind"] = "free_time"
        activities.append(activity)
    activities.sort(key=lambda a: clock(a["time"]))
    finish = 0
    for item in activities:
        at = clock(item["time"])
        if at < finish:
            raise ValueError(label + "活动时间冲突")
        finish = at + item["duration_minutes"]
        if finish > 1440:
            raise ValueError(label + "活动跨越午夜")
    if len({a["place"] for a in activities}) != len(activities):
        raise ValueError(label + "有重复地点")

    meals = []
    for item in rows(raw.get("meals"), 1, 3, label + "餐饮"):
        meals.append(
            dict(**fields(item, "meal_type", "time", "place", "description"), cost=cost(item))
        )
    if len({m["meal_type"] for m in meals}) != len(meals):
        raise ValueError(label + "餐别重复")
    if adjustments is not None:
        repair_meal_conflicts(n, activities, meals, adjustments, wishes)
    previous_end = 0
    for meal in sorted(meals, key=lambda m: m["time"]):
        at = clock(meal["time"])
        if at < previous_end:
            raise ValueError(label + "用餐时间冲突，每餐预留 60 分钟")
        previous_end = at + MEAL_MINUTES
        if previous_end > 1440:
            raise ValueError(label + "用餐跨越午夜")
    for activity in activities:
        at = clock(activity["time"])
        for meal in meals:
            meal_at = clock(meal["time"])
            if at < meal_at + MEAL_MINUTES and meal_at < at + activity["duration_minutes"]:
                raise ValueError(
                    f"{label}{activity['place']}与{meal['meal_type']}时间冲突，每餐预留 60 分钟"
                )
    stay = raw.get("lodging")
    if n < count:
        if not isinstance(stay, dict):
            raise ValueError(label + "缺少过夜住宿")
        stay = dict(**fields(stay, "name", "area", "description"), cost=cost(stay))
    elif stay is not None:
        raise ValueError("返程日不应安排住宿")
    legs = []
    for item in rows(raw.get("travel_legs"), 0, 2, label + "往返交通"):
        legs.append(
            dict(
                **fields(item, "phase", "mode", "from", "to", "description"),
                cost=cost(item),
                # Older main itineraries used zero for an unknown travel duration.
                duration_minutes=number(
                    item.get("duration_minutes"), 0 if existing else 1, 3000, label + "交通时长"
                ),
            )
        )
    day = dict(
        day=n,
        title=text(raw.get("title"), 90, "每日标题"),
        activities=activities,
        meals=meals,
        lodging=stay,
        travel_legs=legs,
        transport_plan=text(raw.get("transport_plan"), 240, "交通计划"),
        transport_cost=number(raw.get("transport_cost"), 0, 100000, label + "市内交通"),
    )
    backup = raw.get("weather_backup")
    if not backup:
        # Some models attach the backup to the affected activity. Keep the association
        # when converting it to the single day-level field used by review and the UI.
        backup = "。".join(
            item["place"] + " · " + text(item["weather_backup"], 240, label + "天气备选")
            for item in raw["activities"]
            if item.get("weather_backup")
        )
    if backup:
        day["weather_backup"] = text(backup, 240, label + "天气备选")
    return day


def _snapshot(source, target, field, allowed):
    # Existing day snapshots are for display and undo only. Do not pass them to
    # suppliers or trust them as fresh evidence, and never accept them from a model.
    value = source.get(field)
    if isinstance(value, dict):
        obj = {
            k: v
            for k, v in value.items()
            if k in allowed
            and (
                v is None
                or isinstance(v, str)
                and len(v) <= 200
                or type(v) in (int, float)
                and 0 <= v <= 1000000
            )
        }
        if obj:
            target[field] = obj


def normalize(days, count):
    result = []
    merchant = {
        "id",
        "name",
        "role",
        "city",
        "address",
        "district",
        "rating",
        "checked_at",
        "per_person",
        "hours",
        "hours_status",
        "price_type",
        "distance_m",
        "near",
        "cuisine",
    }
    fare = {
        "kind",
        "provider",
        "status",
        "date",
        "number",
        "departure",
        "arrival",
        "start",
        "end",
        "seat",
        "low",
        "high",
        "total",
        "available",
        "party_size",
        "checked_at",
        "reason",
    }
    for i, item in enumerate(rows(days, count, count, "行程天数"), 1):
        day = clean_day(item, i, count, existing=True)
        for raw, meal in zip(item["meals"], day["meals"]):
            _snapshot(raw, meal, "poi", merchant)
        if day["lodging"]:
            _snapshot(item["lodging"], day["lodging"], "poi", merchant)
        for raw, leg in zip(item["travel_legs"], day["travel_legs"]):
            _snapshot(raw, leg, "fare", fare)
        if item.get("transfers"):
            day["transfers"] = []
            for hop in rows(item["transfers"], 1, 10, "步行衔接"):
                day["transfers"].append(
                    dict(
                        start=text(hop.get("start"), 90, "起点"),
                        end=text(hop.get("end"), 90, "终点"),
                        meters=number(hop.get("meters"), 1, 100000, "距离"),
                        minutes=number(hop.get("minutes"), 1, 1440, "步行时间"),
                        gap=number(hop.get("gap"), 0, 1440, "可用时间"),
                    )
                )
        result.append(day)
    return result


def total(days):
    return sum(
        d["transport_cost"]
        + (d["lodging"] or {}).get("cost", 0)
        + sum(a["cost"] for k in ("activities", "meals", "travel_legs") for a in d[k])
        for d in days
    )


def endpoint(value, city):
    """Allow a named terminal within the city, without matching arbitrary substrings."""
    base = city.removesuffix("市") or city
    return value in {city, base, base + "市"} or bool(
        re.fullmatch(
            re.escape(base) + r"市?[\u4e00-\u9fffA-Za-z0-9·]{0,16}(?:站|机场|码头)(?:T\d+航站楼)?",
            value,
        )
    )


def check_travel_legs(days, origin, destination, count):
    dates = {"去程": 1, "返程": count}
    expected = (
        {}
        if origin == destination
        else {"去程": (origin, destination), "返程": (destination, origin)}
    )
    for day in days:
        for leg in day["travel_legs"]:
            phase = leg["phase"]
            if phase in dates and day["day"] != dates[phase]:
                raise ValueError(f"第 {day['day']} 天不应安排{phase}")
            if phase not in expected:
                raise ValueError("往返交通重复、阶段无效或同城行程包含跨城交通")
            start, end = expected.pop(phase)
            if not endpoint(leg["from"], start) or not endpoint(leg["to"], end):
                raise ValueError(f"{phase}起终点应为 {start}→{end}，请检查起止城市")
    if expected:
        raise ValueError("缺少往返交通中的" + "、".join(expected))


def check_budget(days, budget, maximum=None):
    price = total(days)
    if price <= 0:
        raise ValueError("全部费用估算为 0，缺少可用的预算估算")
    if price > budget:
        raise ValueError(f"全员估算 {price} 元超过预算 {budget} 元")
    if maximum is not None and price > maximum:
        raise ValueError(f"全程费用不能增加，原估算 {maximum} 元，现估算 {price} 元")
    return price


def check_items(trip, limits, changed, price, previous):
    def passed(key, label, detail):
        return dict(id=key, label=label, status="passed", detail=detail)

    def labels(numbers):
        return "、".join(f"第 {i} 天" for i in numbers) or "无"

    items = []
    if limits:
        items.append(
            passed(
                "scope",
                "只修改允许日期",
                f"受保护日期为{labels(limits['protected_days'])}，实际变更为{labels(changed)}",
            )
        )
    origin, dest = trip["origin"], trip["destination"]
    legs = (
        "同城未计算跨城交通"
        if origin == dest
        else f"首日 {origin} → {dest}，末日 {dest} → {origin}"
    )
    budget = f"估算 ¥{price}，预算 ¥{trip['budget']}"
    if limits.get("keep_cost"):
        budget += f"，不高于修改前 ¥{previous}"
    items.extend(
        [
            passed(
                "structure",
                "每日食宿齐全",
                f"共 {trip['duration']} 天，每日 1 至 3 餐，按过夜天数安排住宿",
            ),
            passed(
                "timeline",
                "游览与用餐无重叠",
                "按活动时长及每餐 60 分钟检查，不跨午夜。通勤与班次需另行核对。",
            ),
            passed("travel_legs", "往返方向与日期正确", legs),
            passed("budget", "全程费用在预算内", budget),
            dict(
                id="price_verification",
                label="票价与开放情况待核实",
                status="unverified",
                detail="未接入酒店库存及预订。请在出发前复查票价、余票、房源及营业时间。",
            ),
        ]
    )
    return items


def summary_text(value, price):
    # Treat any free-form RMB amounts as untrusted. Retain the route and render the total once.
    value = text(value, 350, "规划说明")
    if re.search(
        r"(?:[¥￥]|人民币)|[\d零一二三四五六七八九十百千万]\s*(?:元|块)|(?:预算|费用|总计|合计|总价|估算)[^。]{0,9}\d",
        value,
    ):
        parts = [
            s
            for s in re.split(r"[。；;！\n]", value)
            if s and not re.search(r"¥|￥|人民币|元|块|费用|预算|总计|合计|总价|估算", s)
        ]
        value = "。".join(parts[:2])[:290]
        value = (value + "。" if value else "") + f"全员费用按明细合计约 {price} 元。"
    return value


def restore_generation(patch, original, count):
    """Recover a partial *repair* against the same complete draft, then revalidate all days."""
    if not isinstance(original, dict):
        raise ValueError("修复缺少原始行程，请完整输出 days")
    days = rows(original.get("days"), count, count, "原始行程天数").copy()
    for n, day in enumerate(days, 1):
        number(day.get("day"), n, n, "原始日期编号")
    seen = set()
    for item in rows(patch["updates"], 1, count, "修复日期"):
        n = number(item.get("day"), 1, count, "修复日期编号")
        if n in seen:
            raise ValueError("修复日期重复")
        seen.add(n)
        days[n - 1] = item
    return dict(days=days, summary=patch.get("summary") or original.get("summary"))


def prepare_days(draft, state, catalog=None, *, adjustments=None, verify=None):
    trip = state["trip"]
    count = trip["duration"]
    old = state.get("current_days")
    limits = state.get("revision", {})

    def clean(item, n):
        raw = facts.normalize_free_day(item, catalog) if catalog else item
        wishes = limits.get("instruction", "") + "。" + trip.get("custom_requirements", "")
        return clean_day(raw, n, count, adjustments=adjustments, wishes=wishes)

    if old:
        days = old.copy()
        seen = set()
        for change in rows(draft.get("updates"), 1, count, "修改日期"):
            n = number(change.get("day"), 1, count, "指定日期")
            if n in seen or n not in limits["allowed_days"]:
                raise ValueError("出现重复、未指定或受保护日期")
            if limits.get("keep_lodging"):
                change = dict(change, lodging=old[n - 1]["lodging"])
            days[n - 1] = clean(change, n)
            if limits.get("keep_lodging"):
                days[n - 1]["lodging"] = old[n - 1]["lodging"]
            seen.add(n)
    else:
        raw = rows(draft.get("days"), count, count, "行程天数")
        days = [clean(item, n) for n, item in enumerate(raw, 1)]
        seen = set(range(1, count + 1))
    check_travel_legs(days, trip["origin"], trip["destination"], count)
    seen = {n for n in seen if not old or days[n - 1] != old[n - 1]}
    references = venues.screen(days, trip, seen)
    check_place_quality(days, seen)
    warnings = []
    if catalog is not None:
        warnings = facts.ground(
            days,
            catalog,
            trip["party_size"],
            trip["start_date"],
            price_days=seen,
            preserve_legacy=bool(old),
            verify=verify,
        )
    return days, seen, references, warnings


def review(draft, state, catalog=None, *, prepared=None):
    trip = state["trip"]
    old = state.get("current_days")
    limits = state.get("revision", {})
    days, seen, references, warnings = prepared or prepare_days(draft, state, catalog)
    changed = [i for i in sorted(seen) if not old or days[i - 1] != old[i - 1]]
    if not changed:
        raise ValueError("修改前后内容没有变化")
    previous = total(old) if old else None
    price = check_budget(days, trip["budget"], previous if limits.get("keep_cost") else None)
    changes = []
    if old:
        for n in changed:
            fields = [
                {"field": field, "label": label}
                for field, label in CHANGE_FIELDS.items()
                if days[n - 1].get(field) != old[n - 1].get(field)
            ]
            changes.append({"day": n, "fields": fields})
    items = check_items(trip, limits, changed, price, previous)
    if catalog is not None:
        items.append(
            dict(
                id="place_evidence",
                label="地点来源与跨日去重",
                status="unverified" if warnings else "passed",
                detail=("未修改原计划。" + "。".join(warnings))
                if warnings
                else "活动已匹配候选库，全程无重复景点。营业、预约及库存需另行核实。",
            )
        )
    return dict(
        days=days,
        changed_days=changed,
        changes=changes,
        summary=summary_text(draft.get("summary"), price),
        checks=dict(
            estimated_cost=price,
            budget=trip["budget"],
            within_budget=True,
            previous_estimated_cost=previous,
            cost_not_increased=not old or price <= previous,
            protected_days=limits.get("protected_days", []),
            protected_days_unchanged=True,
            items=items,
            venue_references=references,
        ),
    )
