"""Resolve the planner's meal areas and overnight stays against the final editable itinerary."""

from __future__ import annotations

import math
import re
from datetime import timedelta
from itertools import pairwise, product

import facts

from . import domain, fares, places
from .tools import LOOKUP_ERROR

OUTSIDE = re.compile(
    r"出发前|自理|自备|自带|返程后|途中|路上|列车|车上|机上|飞机上|高铁上|酒店含早|含早餐|酒店早餐|酒店内"
)
BOOKED = re.compile(
    r"(已订|自己订|已预[定订]).{0,5}(酒店|住宿|宾馆)|(?:住宿|酒店|民宿)(?:自理|已订|自备)|住家|住亲友|不安排酒店"
)
DIET = re.compile("纯素|素食|吃素|素斋|全素")
SPICY = re.compile(r"不吃辣|不能吃辣|不要辣|不辣|忌辣|免辣|清淡")
SEAFOOD = re.compile(r"不吃海鲜|海鲜过敏|忌海鲜")
BREAKFAST = re.compile("早餐|早饭|早茶")
REGIONAL = re.compile("本地美食|当地美食|本地菜|当地菜|地方特色|当地特色|本地特色")
CUISINES = (
    "杭帮菜",
    "江浙菜",
    "川菜",
    "粤菜",
    "湘菜",
    "本帮菜",
    "鲁菜",
    "东北菜",
    "清真",
    "素食",
    "火锅",
    "面馆",
    "小吃",
    "日料",
    "西餐",
    "烤鸭",
)
STAYS = (
    "民宿",
    "青年旅舍",
    "青旅",
    "经济型酒店",
    "四星级酒店",
    "五星级酒店",
    "度假酒店",
    "亲子酒店",
)
CHANGE_STAY = re.compile(
    r"(?:更换|另选|换|改住|重新推荐)(?:一[家间个]|别的|其他)?(?:酒店|住宿|民宿|宾馆)|(?:住宿|酒店|民宿)换"
)
CHANGE_MEAL = re.compile(
    r"(?:更换|改|换|重新推荐)[^，。；、]{0,7}(?:餐|饭店|小吃|饭馆|馆子)|(?:午餐|晚餐|早餐|饭店|餐厅)(?:想|请)?换"
)
LOCAL_FOOD = {
    "杭州": "杭帮菜",
    "上海": "本帮菜",
    "成都": "川菜",
    "广州": "粤菜",
    "长沙": "湘菜",
    "高密": "鲁菜",
}


def snapshot(record, center, role):
    # Coordinates stay server-side. A saved POI is re-resolved before a new map request.
    public = {k: v for k, v in record.items() if k not in ("location", "entrance", "tag")}
    public.update(
        near=center["name"],
        distance_m=places.distance(record["location"], center["location"]),
        price_type="per_person" if role == "food" and record.get("per_person") else "budget",
    )
    return public


def _food_query(meal, wishes, city=""):
    if DIET.search(wishes):
        return "素食"
    if "清真" in wishes:
        return "清真"
    if BREAKFAST.search(meal["meal_type"]):
        return "早餐"
    intent = meal["place"] + meal["description"]
    preferred = next((s for s in CUISINES if s in intent and ("不吃" + s) not in wishes), None)
    if SPICY.search(wishes) and preferred in ("川菜", "湘菜"):
        return "小吃" if "小吃" in intent or REGIONAL.search(wishes) else "中餐厅"
    if preferred:
        return preferred
    local = LOCAL_FOOD.get(city.removesuffix("市"))
    if local and re.search("本地|当地|地方特色", wishes) and ("不吃" + local) not in wishes:
        if local not in ("湘菜", "川菜") or not SPICY.search(wishes):
            return local
    return "中餐厅"


def required_cuisine(meal, request, day=None):
    aliases = {"早餐": "早餐|早饭|早上", "午餐": "午餐|中午|午饭|中餐", "晚餐": "晚餐|晚上|晚饭"}
    for clause in re.split("[，,。；;！]", request):
        target = re.search(r"第(\d+|[一二三四五六七八九十])天", clause)
        if target and day:
            n = int(target[1]) if target[1].isdigit() else "零一二三四五六七八九十".index(target[1])
            if n != day:
                continue
        if re.search(aliases.get(meal["meal_type"], re.escape(meal["meal_type"])), clause):
            match = next((s for s in CUISINES if s in clause and ("不吃" + s) not in clause), "")
            if match:
                return match
    return ""


def transport_note(value):
    """Replace model disclaimers only when real walking results follow the plan."""
    return (
        re.sub(
            r"(?:[^，。；]*(?:未(?:能|使用|调用|查询|核验|实时|获取)|无法)[^，。；]*(?:步行工具|高德|步行路线)"
            r"|[^，。；]*(?:高德|步行路线)[^，。；]*未(?:能|使用|调用|查询|核验|实时|获取))[^，。；]*[，。；]?",
            "",
            value,
        ).strip("，；")
        or "步行衔接见高德分段明细，其余请核实"
    )


def food_score(p, *, anchor, onward, keyword, wishes, cost, budget, start, date, cautious):
    text = p["name"] + p.get("tag", "") + p.get("cuisine", "")
    if (
        REGIONAL.search(wishes)
        and keyword not in ("日料", "西餐")
        and re.search("西式快餐|汉堡|披萨|西餐|日料|日式|泰式|韩式", text)
    ):
        return None
    if DIET.search(wishes) and not re.search("素食|素斋|蔬食|素餐|斋饭|素面|全素|纯素", text):
        return None
    if "清真" in wishes and not re.search("清真|HALAL", text, re.I):
        return None
    if SEAFOOD.search(wishes) and re.search("海鲜|海味|鱼鲜|水产|虾|蟹|生蚝", text):
        return None
    if SPICY.search(wishes) and re.search("辣|麻婆|川菜|湘菜|冒菜|串串", text):
        return None
    if re.search("酒吧|咖啡|奶茶|饮品|甜品|茶饮|冰淇淋|已关闭|暂停营业", p["name"]):
        return None
    hours = places.hours_at(p.get("hours"), date, start)
    if hours is False or cost > budget or cost <= 0:
        return None
    distance = places.distance(p["location"], anchor["location"])
    if onward:
        distance += max(
            0,
            places.distance(p["location"], onward["location"])
            - places.distance(anchor["location"], onward["location"]),
        )
    near = max(0, 1 - distance / (750 if cautious else 1600))
    preference = 1 if keyword in text else (0.55 if keyword in ("中餐厅", "早餐") else 0)
    rating = (p.get("rating") or 3) / 5
    price = max(0.1, 1 - cost / budget * 0.5) if p.get("per_person") else 0.25
    if cautious and "露天" in text:
        return None
    return 30 * near + 25 * preference + 20 * rating + 15 * price + (10 if hours else 0)


def matched_description(meal, poi, wishes):
    """Do not advertise an uncorroborated draft cuisine at a newly chosen shop."""
    description = meal["description"]
    tags = poi["name"] + poi.get("tag", "") + poi.get("cuisine", "")
    if not any(kind in description and kind not in tags for kind in CUISINES):
        return description
    checks = []
    if SPICY.search(wishes):
        checks.append("不放辣")
    if SEAFOOD.search(wishes):
        checks.append("不含海鲜")
    if DIET.search(wishes):
        checks.append("纯素" if re.search("纯素|全素", wishes) else "素食")
    if "清真" in wishes:
        checks.append("清真")
    note = "、".join(checks) + "等要求及" if checks else ""
    return f"就近安排{meal['meal_type']}，请向门店确认{note}当天菜单。"


class Itinerary:
    def __init__(self, team, state, days, changed):
        self.team = team
        self.city = team.city
        self.state = state
        self.trip = state["trip"]
        self.days = days
        self.changed = changed
        self.old = state.get("current_days")
        self.revision = state.get("revision", {})
        self.instruction = self.revision.get("instruction", "")
        self.timing = state.get("timing_only", False)
        hints = team.recall.hints if team.recall else {}
        self.wishes = " ".join(
            [
                self.instruction,
                self.trip["custom_requirements"],
                self.trip["preferences"],
                *hints.values(),
            ]
        )
        self.start = domain.parse_date(self.trip["start_date"])
        self.lookup = {}
        self.notes = []
        self.unmatched = []
        self.hotels = {}
        self.selected = set()
        self.stations = {}
        self.city.reserve_details(len(changed))

    def _activity(self, item):
        name = item["place"]
        if name not in self.lookup:
            place = facts.resolve(self.team.catalog, name)
            self.lookup[name] = place.get("amap") or self.city.point(
                place["name"], ident=place.get("amap_id", "")
            )
        return self.lookup[name]

    def _hub(self, phrase):
        dest = self.trip["destination"].removesuffix("市")
        match = re.search(re.escape(dest) + r"(?:虹桥|东|西|南|北)?站", phrase)
        if not match:
            return None
        name = match[0]
        if name not in self.stations:
            # Use the exact station, never a similarly named stop in another part of town.
            try:
                spot = fares.station_coordinate(dest, name.removesuffix("站"), self.city)
            except LOOKUP_ERROR:
                spot = None
            self.stations[name] = dict(location=spot, name=name) if spot else None
        return self.stations[name]

    def _stops(self, day):
        return [(a, p) for a in day["activities"] if not a.get("kind") and (p := self._activity(a))]

    def _district(self, phrase):
        """Prefer the requested landmark or subway stop over the citywide medoid."""
        matched = [
            p["amap"]
            for p in self.team.catalog["places"]
            if p.get("amap") and len(p["name"]) > 2 and p["name"] in phrase
        ]
        if matched:
            return max(matched, key=lambda p: len(p["name"]))
        station = re.search(r"([\u4e00-\u9fff]{2,10})地铁站", phrase)
        if station:
            target = station[1].removeprefix(self.trip["destination"]) + "(地铁站)"
            return self.city.point(target, "transport")
        return None

    def _keep(self, day):
        """A time edit must not replace a hotel, a meal booking or an unrelated rail ticket."""
        if not self.old:
            return
        previous = self.old[day["day"] - 1]
        if (
            self.timing
            or self.revision.get("keep_lodging")
            or ("hotel" not in self.state["roles"] and not CHANGE_STAY.search(self.instruction))
        ):
            day["lodging"] = previous["lodging"]
        original = {leg["phase"]: leg for leg in previous["travel_legs"]}
        for i, leg in enumerate(day["travel_legs"]):
            phase = leg["phase"]
            if (
                phase in original
                and not self.team.fares.active(phase)
                and not re.search(
                    "交通方式|自驾|返程时间|去程时间|出发方式|交通费用",
                    fares.by_phase(self.instruction, phase),
                )
            ):
                day["travel_legs"][i] = original[phase]
        for m in day["meals"]:
            prior = next((x for x in previous["meals"] if x["meal_type"] == m["meal_type"]), None)
            if prior and (
                self.timing
                or m["place"] == prior["place"]
                and not required_cuisine(m, self.instruction, day["day"])
                and not CHANGE_MEAL.search(self.instruction)
            ):
                if self.timing or prior.get("poi"):
                    m.update(prior, time=m["time"])

    def _accommodation(self):
        nights = [day for day in self.days if day["day"] in self.changed and day.get("lodging")]
        if (
            not nights
            or self.timing
            or self.revision.get("keep_lodging")
            or BOOKED.search(self.wishes)
        ):
            return
        replacing = CHANGE_STAY.search(self.instruction)
        if self.old and "hotel" not in self.state["roles"] and not replacing:
            return
        sites = [p for d in self.days if d["day"] in self.changed for _, p in self._stops(d)]
        first = nights[0]["lodging"]
        fixed = next(
            (
                d["lodging"]
                for d in self.days
                if d["day"] not in self.changed and d.get("lodging") and d["lodging"].get("poi")
            ),
            None,
        )
        if fixed and re.search("同一家|连住|不换酒店", self.wishes) and not replacing:
            for d in nights:
                d["lodging"] = fixed.copy()
            return
        requested = next((k for k in STAYS if k in self.wishes), "酒店")
        anchor = self._hub(first["area"] + first["name"]) or self._district(first["area"])
        anchor = anchor or (
            min(
                sites,
                key=lambda p: sum(places.distance(p["location"], q["location"]) for q in sites),
            )
            if sites
            else None
        )
        if not anchor:
            return

        def score(p):
            average = sum(places.distance(p["location"], s["location"]) for s in sites) / max(
                1, len(sites)
            )
            distance = places.distance(p["location"], anchor["location"])
            return (
                (p.get("rating") or 3) * 12
                - average / 500
                - distance / 65
                + (15 if requested in p["name"] else 0)
            )

        candidates = self.city.around(anchor["location"], "hotel", requested, 1600)
        if not candidates and requested != "酒店":
            candidates = self.city.around(anchor["location"], "hotel", "酒店", 1600)
        if replacing and self.old:
            previous_names = {(self.old[d["day"] - 1]["lodging"] or {}).get("name") for d in nights}
            candidates = [p for p in candidates if p["name"] not in previous_names]
        if not candidates:
            self.team.report("hotel", "warning", "未匹配到可核对的酒店，保留住宿建议和预算")
            return
        chosen = max(candidates, key=score)
        for day in nights:
            stay = day["lodging"]
            self.hotels[day["day"]] = chosen
            room = re.search(
                r"(?:[一二三四五六七八九十\d]+间)?(?:标准间|标间|双床房|大床房|家庭房|亲子房|三人间|套房)",
                stay["name"] + stay["description"],
            )
            wish = "建议询问" + room[0] + "，" if room else ""
            stay.update(
                name=chosen["name"],
                area=(chosen["district"] + " · " + anchor["name"])[:88] + "附近",
                description=f"{wish}按 {self.trip['party_size']} 人预留。房型、房价及余房待核实。",
                poi=snapshot(chosen, anchor, "hotel"),
            )
        self.team.report(
            "hotel", "tool", f"高德匹配 {chosen['name']}，住宿费用保留预算，未查询库存"
        )

    def _choices(self, day, meal, stops, date, cautious, limit):
        start = domain.clock(meal["time"])
        text = meal["place"] + " " + meal["description"]
        fixed = [(0, None, meal["cost"], None, "")]
        if meal.get("poi"):
            p = self.city.point(meal["place"], "food", meal["poi"].get("id", ""))
            return [(0, p, meal["cost"], None, "")]
        origin = self.trip["origin"]
        if (
            self.timing
            or not meal["cost"]
            or OUTSIDE.search(text)
            or (origin != self.trip["destination"] and origin in meal["place"])
        ):
            return fixed
        prior = next((p for a, p in reversed(stops) if a["time"] < meal["time"]), None)
        after = next((p for a, p in stops if a["time"] > meal["time"]), None)
        hotel = None
        if BREAKFAST.search(meal["meal_type"]) or re.search(
            r"(酒店|住宿|宾馆)(附近|周边|旁|对面)|回酒店休息后", text
        ):
            n = max(1, day["day"] - 1) if not prior else day["day"]
            hotel = self.hotels.get(n)
            stay = self.days[n - 1]["lodging"]
            if not hotel and stay and stay.get("poi"):
                hotel = self.city.point(stay["name"], "hotel", stay["poi"].get("id", ""))
        area = re.split(r"(?:前往|抵达|到达|→|至)", meal["place"])[-1]
        center = self._hub(area) or hotel or self._district(area) or prior or after
        if not center:
            return fixed
        required = required_cuisine(
            meal, self.instruction + "。" + self.trip["custom_requirements"], day["day"]
        )
        keyword = required or _food_query(meal, self.wishes, self.trip["destination"])
        previous = set()
        if self.old and CHANGE_MEAL.search(self.instruction):
            previous = {
                m["place"]
                for m in self.old[day["day"] - 1]["meals"]
                if m["meal_type"] == meal["meal_type"]
            }
        generic = "早餐" if BREAKFAST.search(meal["meal_type"]) else "中餐厅"
        choices = {}
        for word in dict.fromkeys([keyword, generic]):
            for p in self.city.around(center["location"], "food", word, 1000 if cautious else 1400):
                if p["name"] in previous or (required and required not in p["name"] + p["tag"]):
                    continue
                unit = p.get("per_person")
                price = (
                    math.ceil(round(unit * self.trip["party_size"], 2)) if unit else meal["cost"]
                )
                score = food_score(
                    p,
                    anchor=center,
                    onward=after if prior else None,
                    keyword=keyword,
                    wishes=self.wishes,
                    cost=price,
                    budget=limit,
                    start=start,
                    date=date,
                    cautious=cautious,
                )
                if score is None:
                    continue
                score -= 15 if p["id"] in self.selected else 0
                if unit:
                    score -= 12 * max(0, price / meal["cost"] - 1)
                choices[p["id"]] = (score + (150 if required else 30), p, price, center, word)
            if choices or required:
                break
        # Keep the fallback area and budget explicit if no compatible, affordable choice exists.
        return [*choices.values(), (0, None, meal["cost"], center, required)]

    def _meals(self, day, stops, date, cautious):
        """Compare up to three meals together, so a better lunch can use dinner savings."""
        ceiling = self.trip["budget"]
        if self.revision.get("keep_cost"):
            ceiling = min(ceiling, self.state["previous_total"])
        cap = sum(m["cost"] for m in day["meals"]) + max(0, ceiling - domain.total(self.days))
        options = [self._choices(day, m, stops, date, cautious, cap) for m in day["meals"]]

        def score(combo):
            ids = [p["id"] for _, p, _, _, _ in combo if p]
            return sum(x[0] for x in combo) - 25 * (len(ids) - len(set(ids)))

        best = max((c for c in product(*options) if sum(x[2] for x in c) <= cap), key=score)
        timeline = []
        for meal, (_, p, price, center, keyword) in zip(day["meals"], best):
            if p and center:
                self.selected.add(p["id"])
                info = snapshot(p, center, "food")
                info["hours_status"] = (
                    "regular"
                    if places.hours_at(p.get("hours"), date, domain.clock(meal["time"]))
                    else "unknown"
                )
                meal.update(
                    place=p["name"],
                    poi=info,
                    cost=price,
                    description=matched_description(meal, p, self.wishes),
                )
            elif center:
                preference = keyword or "餐厅"
                meal["place"] = center["name"][:55] + "附近 · " + preference + "待核实"
                self.unmatched.append(f"第{day['day']}天{meal['meal_type']}")
            timeline.append((meal, p))
        return timeline

    def _walks(self, day, ordered, date):
        """Check the two real legs of a lunch detour, not the distance between the parks."""
        legs = {}
        for (a, first), (b, last) in pairwise(ordered):
            if not first or not last or ("meal_type" in a and "meal_type" in b):
                continue
            start, end = places.entrance(first), places.entrance(last)
            if places.distance(start, end) > 2500:
                continue
            route = self.city.walk(start, end)
            if route:
                legs[(a["place"], b["place"])] = (route["meters"], math.ceil(route["seconds"] / 60))
        if not legs:
            return

        def end_time(a):
            return domain.clock(a["time"]) + a.get("duration_minutes", domain.MEAL_MINUTES)

        transfers = []
        for i, ((a, _), (b, _)) in enumerate(pairwise(ordered)):
            leg = legs.get((a["place"], b["place"]))
            if not leg:
                continue
            meters, minutes = leg
            gap = domain.clock(b["time"]) - end_time(a)
            # Move a flexible meal only within the available window, never a locked date.
            fixed = "meal_type" in b and domain.fixed_meal(b["meal_type"], self.wishes)
            if gap < minutes and "meal_type" in b and not self.timing and not fixed:
                shift = math.ceil((minutes - gap) / 5) * 5
                nxt = ordered[i + 2][0] if i + 2 < len(ordered) else None
                free = (
                    domain.clock(nxt["time"]) - legs.get((b["place"], nxt["place"]), (0, 0))[1]
                    if nxt
                    else 1440
                )
                start = domain.clock(b["time"]) + shift
                if (
                    shift <= 30
                    and end_time(b) + shift <= free
                    and b.get("poi")
                    and places.hours_at(b["poi"].get("hours"), date, start) is not False
                ):
                    b["time"] = f"{start // 60:02d}:{start % 60:02d}"
                    gap += shift
            transfers.append(
                dict(start=a["place"], end=b["place"], meters=meters, minutes=minutes, gap=gap)
            )
            if gap < minutes:
                self.notes.append(
                    f"第{day['day']}天从{a['place']}到{b['place']}步行约{minutes}分钟，仅留{gap}分钟，需调整时间或交通方式"
                )
        if transfers:
            day["transfers"] = transfers

    def apply(self):
        if self.team.model.model == "demo":
            return []
        for day in self.days:
            if day["day"] in self.changed:
                self._keep(day)
        self.team.fares.apply(self.days, self.changed)
        if not self.city.key:
            return []
        self._accommodation()
        count = checked = 0
        for d in self.days:
            if d["day"] not in self.changed:
                continue
            date = (self.start + timedelta(days=d["day"] - 1)).isoformat()
            cautious = (
                self.state["weather_guide"].get(date, {}).get("level") in {"alert", "caution"}
                or "少走路" in self.wishes
            )
            stops = self._stops(d)
            points = {a["place"]: p for a, p in stops}
            timeline = [(a, points.get(a["place"])) for a in d["activities"] if not a.get("kind")]
            chosen = self._meals(d, stops, date, cautious)
            timeline.extend(chosen)
            count += sum(bool(p) for _, p in chosen)
            self._walks(d, sorted(timeline, key=lambda pair: pair[0]["time"]), date)
            if d.get("transfers"):
                d["transport_plan"] = transport_note(d["transport_plan"])
            checked += len(d.get("transfers", []))
        if self.unmatched:
            self.team.report(
                "food",
                "warning",
                "、".join(self.unmatched[:6])
                + "没有满足时间、偏好与预算的可核对门店，保留区域建议",
            )
        if count:
            self.team.report(
                "food", "tool", f"已按行程匹配 {count} 餐的高德地点，菜品与营业时间需复核"
            )
        if checked:
            self.team.report("transport", "tool", f"高德核对了 {checked} 段步行衔接")
        return self.notes
