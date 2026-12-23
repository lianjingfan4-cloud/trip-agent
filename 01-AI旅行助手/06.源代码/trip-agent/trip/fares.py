"""Direct train/flight quotes, AMap reference fares and auditable fallback budgets.

Only the server builds requests. Never send credentials, free-form wishes, profile data
or other days to a transport supplier. No booking or scraping.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import Request

import facts

from . import domain, places
from .gateway import read_json, secret
from .tools import LOOKUP_ERROR

SEATS = {"二等座": ("ed", "13"), "一等座": ("yd", "12"), "商务座": ("sw", "21")}
AIRPORTS = {
    "上海": "SHA",
    "北京": "BJS",
    "广州": "CAN",
    "深圳": "SZX",
    "成都": "CTU",
    "杭州": "HGH",
    "重庆": "CKG",
    "西安": "XIY",
    "青岛": "TAO",
    "南京": "NKG",
    "武汉": "WUH",
    "海口": "HAK",
    "三亚": "SYX",
    "昆明": "KMG",
    "厦门": "XMN",
    "长沙": "CSX",
    "天津": "TSN",
    "济南": "TNA",
    "哈尔滨": "HRB",
    "大连": "DLC",
}
_MULTI = {"BJS": {"PEK", "PKX"}, "SHA": {"SHA", "PVG"}, "CTU": {"CTU", "TFU"}}
TRAIN = re.compile(r"高铁|动车|城际列车|火车")
FLIGHT = re.compile(r"航班|飞机|乘机|机票|航空")
DECLINED = re.compile(
    r"(?:不坐|不乘|不选|拒绝|不要|不考虑|不用)(?:乘坐|坐)?(?:高铁|动车|火车|飞机|航班|机票)"
)
# Railway passenger-fare notice effective 2024-06-15, specified 300+ km/h services only.
PUBLISHED = {"二等座": (48, 87), "一等座": (None, 140), "商务座": (None, 306)}
HUHANG = {"上海": "上海虹桥", "杭州": "杭州东"}


def configured():
    return next((key for key in ("jisu", "juhe") if secret(key)), "")


def _post(url, params):
    request = Request(
        url,
        data=urlencode(params).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "TripAgent/2.0",
        },
    )
    return read_json(request, timeout=7)


def _time(raw):
    value = str(raw)
    if re.fullmatch(r"\d{4}", value):
        value = value[:2] + ":" + value[2:]
    domain.clock(value)
    return value


def _station(station, city):
    name = places.short(station, 32).removesuffix("站")
    return name if re.fullmatch(re.escape(city) + r"[\u4e00-\u9fff]{0,8}", name) else ""


def _row(code, dep, arr, start, end, price, availability, query):
    start, end = _time(start), _time(end)
    if not (dep and arr and price and 0 < domain.clock(end) - domain.clock(start) < 1440):
        return None
    if query["kind"] == "rail":
        dep, arr = _station(dep, query["origin"]), _station(arr, query["destination"])
        if not dep or not arr or not re.fullmatch(r"[GDC]\d{1,5}", str(code)):
            return None
        for station, key in ((dep, "from_station"), (arr, "to_station")):
            if query.get(key) and query[key] != station:
                return None
    if availability is not None:
        left = str(availability).strip()
        if not (left == "有" or (re.fullmatch(r"\d{1,5}", left) and int(left) >= query["people"])):
            return None
    return dict(
        number=code,
        departure=dep,
        arrival=arr,
        start=start,
        end=end,
        low=price,
        high=price,
        available=str(availability) if availability is not None else "",
    )


def _direct(provider, key, q, fetch):
    """Read the selected date only. An absent price or a sold-out seat is not a zero fare."""
    a, b, date = (
        q.get("from_station") or q["origin"],
        q.get("to_station") or q["destination"],
        q["date"],
    )
    seat = q["seat"]
    if provider == "juhe":
        result = fetch(
            "https://apis.juhe.cn/fapigw/train/query",
            dict(
                key=key,
                search_type="1",
                departure_station=a,
                arrival_station=b,
                date=date,
                filter="G,D",
                enable_booking="1",
            ),
        )
        if str(result.get("error_code")) != "0":
            raise ValueError
    else:
        params = dict(appkey=key, start=a, end=b, date=date)
        result = fetch("https://api.jisuapi.com/train/ticket", params)
        if str(result.get("status")) != "0":
            raise ValueError
    records = result.get("result")
    if not isinstance(records, list):
        raise ValueError
    found = []
    missing = {}
    suffix = SEATS[seat][0]
    for r in records[:1000]:
        if not isinstance(r, dict) or r.get("date", date) != date:
            continue
        try:
            if provider == "juhe":
                if r.get("enable_booking", "Y") not in ("Y", True, "1"):
                    continue
                option = next(
                    (s for s in r["prices"] if isinstance(s, dict) and s.get("seat_name") == seat),
                    {},
                )
                row = _row(
                    r["train_no"],
                    r["departure_station"],
                    r["arrival_station"],
                    r["departure_time"],
                    r["arrival_time"],
                    places.amount(option.get("price")),
                    option.get("num") or "",
                    q,
                )
            else:
                args = tuple(
                    r[k]
                    for k in ("trainno", "station", "endstation", "departuretime", "arrivaltime")
                )
                price = places.amount(r.get("price" + suffix))
                row = _row(*args, price or 1, r.get("num" + suffix) or "", q)
                if row and not price:
                    # Some ticket responses carry inventory only. Join dated prices on the exact trip.
                    missing[args] = row
                    continue
            if row:
                found.append(row)
        except LOOKUP_ERROR:
            continue
    if missing and not found:
        supplement = fetch("https://api.jisuapi.com/train/station2s", dict(params, ishigh=1))
        if str(supplement.get("status")) != "0" or not isinstance(supplement.get("result"), list):
            raise ValueError
        for r in supplement["result"][:1000]:
            if not isinstance(r, dict) or r.get("date", date) != date:
                continue
            signature = tuple(
                r.get(k)
                for k in ("trainno", "station", "endstation", "departuretime", "arrivaltime")
            )
            price = places.amount(r.get("price" + suffix))
            if price and all(isinstance(v, str) for v in signature) and signature in missing:
                found.append(dict(missing[signature], low=price, high=price))
    return found


def _flights(key, q, fetch):
    a, b = AIRPORTS.get(q["origin"]), AIRPORTS.get(q["destination"])
    if not a or not b:
        return []
    result = fetch(
        "https://apis.juhe.cn/flight/query",
        dict(key=key, departure=a, arrival=b, departureDate=q["date"], maxSegments=1),
    )
    if str(result.get("error_code")) != "0":
        raise ValueError
    info = result["result"]["flightInfo"]
    found = []
    for item in (info if isinstance(info, list) else [info])[:500]:
        try:
            if (
                item["departureDate"] != q["date"]
                or item["arrivalDate"] != q["date"]
                or item["departure"] not in _MULTI.get(a, {a})
                or item["arrival"] not in _MULTI.get(b, {b})
                or not re.fullmatch(r"[A-Z0-9]{2}\d{3,5}", item["flightNo"])
            ):
                continue
            row = _row(
                item["flightNo"],
                item["departure"],
                item["arrival"],
                item["departureTime"],
                item["arrivalTime"],
                places.amount(item["ticketPrice"]),
                None,
                q,
            )
            if row:
                found.append(row)
        except LOOKUP_ERROR:
            continue
    return found


def station_coordinate(city, place, provider):
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,16}", city):
        return None
    result = provider._fetch(
        "geocode",
        "https://restapi.amap.com/v3/geocode/geo",
        address=place + "站" if place else city + "市",
        city=city,
    )
    for hit in result["geocodes"]:
        if hit.get("city") in (city, city + "市") and (
            not place or place in hit.get("formatted_address", "")
        ):
            return places.coord(hit.get("location"))
    return None


def _amap(q, provider):
    """A bus plan can include several trains or non-rail charges. Use only a direct rail segment."""
    a, b = q["origin"], q["destination"]
    stations = HUHANG if {a, b} == set(HUHANG) else {}
    start = station_coordinate(a, q.get("from_station") or stations.get(a), provider)
    end = station_coordinate(b, q.get("to_station") or stations.get(b), provider)
    if not start or not end:
        return []
    result = provider._fetch(
        "transit",
        "https://restapi.amap.com/v3/direction/transit/integrated",
        origin=start,
        destination=end,
        city=a,
        cityd=b,
        extensions="all",
        date=q["date"],
        time="08:30" if q["phase"] == "去程" else "16:00",
    )
    rows = []
    for route in result["route"]["transits"][:10]:
        try:
            legs = [s["railway"] for s in route["segments"] if (s.get("railway") or {}).get("trip")]
            if len(legs) != 1:
                continue
            r = legs[0]
            dep, arr = r["departure_stop"], r["arrival_stop"]
            amounts = [
                n
                for s in r.get("spaces", [])
                if str(s["code"]) in {SEATS[q["seat"]][1], q["seat"], "火车" + q["seat"]}
                and (n := places.amount(s.get("cost")))
            ]
            if not amounts:
                continue
            row = _row(
                r["trip"], dep["name"], arr["name"], dep["time"], arr["time"], min(amounts), None, q
            )
            if row:
                rows.append(dict(row, high=max(amounts)))
        except LOOKUP_ERROR:
            continue
    return rows


def by_phase(text, phase):
    """Permit a different mode or seat for the return leg."""
    segments = re.split(r"(?=去程|返程|回程)|[，,。；;\n]", text.replace("回程", "返程"))
    return " ".join(
        part for part in segments if part.startswith(phase) or not part.startswith(("去程", "返程"))
    )


def query_for(trip, phase, kind, request=""):
    outgoing = phase == "去程"
    a, b = (trip["origin"].removesuffix("市"), trip["destination"].removesuffix("市"))
    if not outgoing:
        a, b = b, a
    request = by_phase(request, phase)
    match = re.search("|".join(SEATS), request)
    seat = (match[0] if match else "二等座") if kind == "rail" else "未指定舱位"
    q = dict(
        phase=phase,
        kind=kind,
        origin=a,
        destination=b,
        people=trip["party_size"],
        date=trip["start_date" if outgoing else "end_date"],
        seat=seat,
    )
    if kind == "rail":
        for key, city in (("from_station", a), ("to_station", b)):
            station = re.search(re.escape(city) + r"(?:虹桥|南|北|西|东)?(?:站|高铁站)", request)
            if station:
                q[key] = station[0].removesuffix("高铁站").removesuffix("站")
    return q


def requested(text):
    text = DECLINED.sub("", text)
    if TRAIN.search(text) and not FLIGHT.search(text):
        return "rail"
    if FLIGHT.search(text) and not TRAIN.search(text):
        return "flight"
    return ""


def _fetch(q, provider, stats):
    attempts = []
    status = "no_key"
    flight = q["kind"] == "flight"
    kind = "flight" if flight else configured()
    key = secret(kind)
    eligible = 0 <= (domain.parse_date(q["date"]) - domain.today()).days < 15

    def fetch(url, parameters):
        stats["requests"] += 1
        return _post(url, parameters)

    if (not flight and not eligible) or domain.parse_date(q["date"]) < domain.today():
        status = "out_of_range"
    elif key:
        attempts.append(kind)
        try:
            rows = _flights(key, q, fetch) if flight else _direct(kind, key, q, fetch)
            if rows:
                return dict(provider=kind, status="reference" if flight else "quoted", rows=rows)
            status = "no_match"
        except LOOKUP_ERROR:
            status = "unavailable"
    if not flight and provider.key and eligible:
        attempts.append("amap")
        try:
            rows = _amap(q, provider)
            if rows:
                return dict(provider="amap", status="reference", rows=rows, reason=status)
        except LOOKUP_ERROR:
            pass
    if (
        not flight
        and {q["origin"], q["destination"]} == set(HUHANG)
        and all(
            q.get(k, HUHANG[c]) == HUHANG[c]
            for k, c in (("from_station", q["origin"]), ("to_station", q["destination"]))
        )
    ):
        low, high = PUBLISHED[q["seat"]]
        row = dict(
            departure=HUHANG[q["origin"]],
            arrival=HUHANG[q["destination"]],
            low=low,
            high=high,
            available="",
        )
        return dict(provider="published", status="reference", rows=[row], reason=status)
    return dict(provider=attempts[0] if attempts else "", status="unknown", rows=[], reason=status)


def _local_slots(day):
    """Destination appointments only. A meal on the train needs no city transfer."""
    slots = [
        (domain.clock(a["time"]), a["duration_minutes"])
        for a in day["activities"]
        if not a.get("kind")
    ]
    for m in day["meals"]:
        if m.get("poi") or not re.search(
            "途中|出发前|车上|高铁上|机上|飞机上|返程后|到家|列车", m["place"]
        ):
            slots.append((domain.clock(m["time"]), domain.MEAL_MINUTES))
    return slots


def _connection_limit(day, phase, flight):
    slots = _local_slots(day)
    if not slots:
        return None
    buffer = 100 if flight else 45
    if phase == "去程":
        return min(t for t, _ in slots) - buffer, buffer
    return max(t + length for t, length in slots) + buffer, buffer


def _fits(row, phase, day, flight=False):
    if not day or not row.get("start"):
        return True
    limit = _connection_limit(day, phase, flight)
    if not limit:
        return True
    if phase == "去程":
        return domain.clock(row["end"]) <= limit[0]
    return domain.clock(row["start"]) >= limit[0]


def connection_note(day, leg):
    """Compute a booking constraint, never a departure from an unverified timetable."""
    quote = leg.get("fare") or {}
    kind = requested(leg["mode"])
    if not kind or quote.get("start") or not leg["duration_minutes"]:
        return ""
    phase = leg["phase"]
    limit = _connection_limit(day, phase, kind == "flight")
    if not limit:
        return ""
    boundary, buffer = limit
    duration = leg["duration_minutes"]
    outbound = phase == "去程"
    other = boundary - duration if outbound else boundary + duration
    if not 0 <= other < 1440:
        raise ValueError(
            f"第{day['day']}天{phase}按车程或飞行 {duration} 分钟和接驳 {buffer} 分钟"
            + (
                "无法赶上首项活动或用餐，请推迟当地首项安排"
                if outbound
                else "无法当日返回，请提前结束当地活动"
            )
        )
    at = f"{boundary // 60:02d}:{boundary % 60:02d}"
    target = f"最晚 {at} 抵达" if outbound else f"最早 {at} 出发"
    return f"第{day['day']}天{phase}按接驳 {buffer} 分钟预留，请选{target}的班次。此为选票条件，时刻待查。"


def select(result, q, day=None):
    """Use the upper end of ambiguous AMap fares. Never promise seats from a route planner."""
    phase = q["phase"]
    options = result["rows"]
    today = datetime.now(domain.SHANGHAI)
    cutoff = today.hour * 60 + today.minute if today.date().isoformat() == q["date"] else -1
    possible = [
        row
        for row in options
        if (not row.get("start") or domain.clock(row["start"]) > cutoff)
        and _fits(row, phase, day, q["kind"] == "flight")
    ]
    meta = {k: v for k, v in result.items() if k != "rows"}
    meta.update(date=q["date"], seat=q["seat"], kind=q["kind"], party_size=q["people"])
    if not options:
        return meta
    if not possible and result["provider"] != "amap":
        return dict(meta, status="unknown", reason="time_conflict")
    target = 9 * 60 if phase == "去程" else 17 * 60

    def score(item):
        if not item.get("start"):
            return 0
        return abs(domain.clock(item["start"]) - target) + item["high"] * 0.2

    best = min(possible or options, key=score)
    row = dict(best)
    if result["provider"] == "amap":
        # The public transit API samples routes. It cannot establish a bookable departure.
        row = {k: row[k] for k in ("low", "high", "departure", "arrival")}
    if not possible:
        meta["reason"] = "time_conflict"
    if row["high"] * q["people"] > 100000:
        return dict(meta, status="unknown", reason="no_match")
    return dict(meta, **row, total=math.ceil(round(row["high"] * q["people"], 2)))


class FareBook:
    def __init__(self, team, state):
        self.enabled = team.model.model != "demo"
        self.provider = team.city
        self.trip = state["trip"]
        self.revision = state.get("revision", {})
        self.instruction = self.revision.get("instruction", "")
        self.text = "。".join(
            [self.instruction, self.trip["custom_requirements"], self.trip["preferences"]]
        )
        self.cache = {}
        self.stats = dict(requests=0)

    def active(self, phase):
        day = 1 if phase == "去程" else self.trip["duration"]
        if not self.enabled or self.trip["origin"] == self.trip["destination"]:
            return False
        if not self.revision:
            return True
        request = by_phase(self.instruction, phase)
        if re.search(
            r"(高铁|车次|车票|票价|动车|航班|机票|飞机|往返交通)(保持)?(不变|别动|不改|照旧)",
            request,
        ):
            return False
        return day in self.revision["allowed_days"] and bool(
            re.search("高铁|车次|车票|票价|动车|改签|航班|机票|飞机|往返交通", request)
        )

    def quote(self, phase, kind, day=None):
        k = (phase, kind)
        q = query_for(self.trip, phase, kind, self.text)
        if k not in self.cache:
            self.cache[k] = dict(_fetch(q, self.provider, self.stats), checked_at=facts.now())
        return select(self.cache[k], q, day)

    def preview(self):
        result = {}
        for phase in ("去程", "返程"):
            kind = requested(by_phase(self.instruction, phase)) or requested(
                by_phase(self.text, phase)
            )
            if kind and self.active(phase):
                result[phase] = self.quote(phase, kind)
        return result

    def apply(self, days, changed):
        if not self.enabled:
            return
        for day in days:
            if day["day"] not in changed:
                continue
            for leg in day["travel_legs"]:
                phase = leg["phase"]
                kind = requested(leg["mode"])
                if not kind or not self.active(phase):
                    continue
                quote = self.quote(phase, kind, day)
                leg["fare"] = quote
                if quote["status"] == "unknown":
                    leg["description"] = "暂无可匹配的报价，金额仅为预算预留。请另查班次与价格。"
                    continue
                leg["cost"] = quote["total"]
                if quote.get("start"):
                    leg["duration_minutes"] = domain.clock(quote["end"]) - domain.clock(
                        quote["start"]
                    )
                if quote["status"] == "quoted":
                    leg["description"] = (
                        f"{quote['number']} {quote['departure']} {quote['start']} → {quote['arrival']} {quote['end']}，请在 12306 复核。"
                    )
                elif kind == "rail":
                    leg["description"] = (
                        f"{quote['departure']} → {quote['arrival']} · 按{quote['seat']}参考价上限估算，班次与余票待查。"
                    )
                else:
                    leg["description"] = (
                        f"{quote['number']} {quote['start']} → {quote['end']}，直飞参考价，税费与行李额待查。"
                    )
