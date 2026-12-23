"""Narrow tool interfaces. The model cannot choose hosts, credentials, cities or dates."""

import math
import re
import threading
import time
from datetime import datetime, timezone
from http.client import HTTPException
from itertools import pairwise
from urllib.parse import urlencode
from urllib.request import Request

import facts
import world

from . import places as geo
from .domain import parse_date, rows, text, today
from .gateway import read_json, secret, valid_amap_key
from .weather import DAILY, unpack_daily

_CACHE = {}
_LOCK = threading.Lock()
_AMAP_LOCK = threading.Lock()
_AMAP_NEXT = {}


def reserve_amap_slot(kind):
    # Space calls by Web Service API across all local HTTP workers.
    with _AMAP_LOCK:
        now = time.monotonic()
        when = max(now, _AMAP_NEXT.get(kind, 0))
        _AMAP_NEXT[kind] = when + 0.35
    if when > now:
        time.sleep(when - now)


def amap_get(kind, url, **params):
    reserve_amap_slot(kind)
    return get(url, **params)


_ROUTES = {}
_POINTS = {}
POI_TYPES = {"sights": "110000|140100", "food": "050000", "hotel": "100000", "transport": "150000"}
LOOKUP_ERROR = (OSError, HTTPException, ValueError, TypeError, IndexError, KeyError, AttributeError)


def get(url, **params):
    request = Request(url + "?" + urlencode(params), headers={"User-Agent": "TripAgent/2.0"})
    return read_json(request, timeout=7)


def weather(trip):
    city = text(trip.get("destination"), 40, "目的地")
    start = parse_date(trip.get("start_date"))
    end = parse_date(trip.get("end_date"))
    if not 0 <= (end - start).days <= 9:
        raise ValueError("天气预报范围应为 1–10 天")
    result = {"source": "Open-Meteo", "status": "out_of_range", "days": {}}
    if (start - today()).days >= 16 or end < today():
        return result
    with _LOCK:
        timestamp, days = _CACHE.get(city, (0, None))
    if days is None or time.monotonic() - timestamp > 1800:
        try:
            geo = world.cached_geo(city)
            if not geo and city in world.CITY_ALIASES:
                geo = world.geocode(city)
            if geo:
                lat, lon = geo["lat"], geo["lon"]
            else:
                hits = get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    name=world.CITY_ALIASES.get(city, city),
                    count=1,
                    language="zh",
                    format="json",
                ).get("results")
                if not hits:
                    return dict(result, status="location_not_found")
                lat, lon = hits[0]["latitude"], hits[0]["longitude"]
            data = get(
                "https://api.open-meteo.com/v1/forecast",
                latitude=lat,
                longitude=lon,
                timezone="auto",
                forecast_days=16,
                daily=",".join(DAILY.values()),
            )["daily"]
            days = unpack_daily(data)
            if not days:
                return dict(result, status="unavailable")
        except LOOKUP_ERROR:
            return dict(result, status="unavailable")
        with _LOCK:
            if len(_CACHE) >= 128:
                _CACHE.pop(next(iter(_CACHE)))
            timestamp = time.monotonic()
            _CACHE[city] = timestamp, days
    selected = {k: v for k, v in days.items() if start.isoformat() <= k <= end.isoformat()}
    status = (
        "ok"
        if len(selected) == (end - start).days + 1
        else "partial"
        if selected
        else "out_of_range"
    )
    checked = time.time() - (time.monotonic() - timestamp)
    return dict(
        result,
        status=status,
        days=selected,
        checked_at=datetime.fromtimestamp(checked, timezone.utc).isoformat(timespec="seconds"),
        expires_at=checked + 1800,
    )


def function(name, description, **args):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "required": list(args),
                "properties": {k: {"type": "string", "description": v} for k, v in args.items()},
            },
        },
    }


class CityTools:
    def __init__(self, city, report, enabled=True):
        key = secret("amap") if enabled else ""
        self.key, self.city, self.report = key if valid_amap_key(key) else "", city, report
        self.issue = "高德密钥格式异常，地点与时间需另行核实" if key and not self.key else ""
        self._region = ""
        self._lock = threading.Lock()
        self._cache = {}
        self._known = {}
        self._blocked = set()
        self.counts = {"search": 0, "walk": 0, "cache_hits": 0}
        self.limits = {"search": 6, "walk": 2, "geocode": 2, "transit": 2}
        self._lookups = set()
        self._points = {}

    def reserve_details(self, days):
        """Server-only budget after the model's optional searches. Shared across repairs."""
        self.limits.update(search=min(26, 8 + 4 * days), walk=min(16, 2 + 4 * days))

    def remember(self, record):
        self._points[record["id"]] = record
        with _LOCK:
            if len(_POINTS) >= 1200:
                _POINTS.pop(next(iter(_POINTS)))
            _POINTS[(record["city"], record["id"])] = (time.monotonic(), record)

    def point(self, name, role="sights", ident=""):
        """Exact city/name/id only. Never pick the first fuzzy result for a map marker."""

        def match(p):
            return (
                p
                and p["role"] == role
                and facts.canonical(p["name"]) == facts.canonical(name)
                and (not ident or p["id"] == ident)
            )

        if not self.key:
            return None
        if ident:
            with _LOCK:
                stamp, stored = _POINTS.get((self.city.removesuffix("市"), ident), (0, None))
            if time.monotonic() - stamp < 3600 and match(stored):
                self.counts["cache_hits"] += 1
                return stored
        known = [p for p in self._points.values() if match(p)]
        if len(known) == 1:
            return known[0]
        try:
            if ident and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ident):
                hits = self._fetch(
                    "search",
                    "https://restapi.amap.com/v5/place/detail",
                    id=ident,
                    show_fields="business,navi",
                )["pois"][:1]
            else:
                hits = self._search(name, role if role in ("food", "hotel") else None, limit=10)
            found = {}
            for row in hits:
                p = geo.poi(row, self.city, role, facts.now())
                if match(p):
                    found[p["id"]] = p
            if len(found) == 1:
                p = next(iter(found.values()))
                self.remember(p)
                return p
        except LOOKUP_ERROR:
            pass
        return None

    def around(self, center, role, keyword="", radius=1200):
        if not self.key or role not in ("food", "hotel") or not geo.coord(center):
            return []
        params = dict(
            location=center,
            radius=radius,
            types=POI_TYPES[role],
            sortrule="distance",
            page_size=20,
            show_fields="business,navi",
        )
        if keyword:
            params["keywords"] = text(keyword, 40, "商家关键词")
        try:
            result = self._fetch("search", "https://restapi.amap.com/v5/place/around", **params)
            found = {}
            for row in result["pois"][:20]:
                p = geo.poi(row, self.city, role, facts.now())
                if p and geo.distance(center, p["location"]) <= radius + 50:
                    self.remember(p)
                    found[p["id"]] = p
            return list(found.values())
        except LOOKUP_ERROR:
            return []

    def walk(self, start, end):
        if not self.key or not geo.coord(start) or not geo.coord(end):
            return None
        try:
            result = self._fetch(
                "walk",
                "https://restapi.amap.com/v5/direction/walking",
                origin=start,
                destination=end,
                show_fields="cost,polyline",
            )
            path = result["route"]["paths"][0]
            meters, seconds = int(path["distance"]), int(path["cost"]["duration"])
            if not (0 < meters <= 100000 and 0 < seconds <= 86400):
                return None
            coords = []
            for step in (path.get("steps") or [])[:500]:
                for pair in str(step.get("polyline", "")).split(";"):
                    point = geo.coord(pair)
                    if point and len(coords) < 5000:
                        x, y = map(float, point.split(","))
                        if not coords or coords[-1] != [y, x]:
                            coords.append([y, x])
            return dict(meters=meters, seconds=seconds, path=coords)
        except LOOKUP_ERROR:
            return None

    def schemas(self, role):
        tools = []
        if self.key and role in POI_TYPES:
            tools.append(
                function(
                    "find_places",
                    "按当前专业在目的地查找地点，不返回价格库存。",
                    keyword="一个搜索关键词，最多40字",
                )
            )
        if self.key and role == "transport":
            tools.append(
                function(
                    "walk_between",
                    "估算目的地两处地点间的步行距离与时间。",
                    start="出发地点名称",
                    end="抵达地点名称",
                )
            )
        return tools

    def _fetch(self, kind, url, **params):
        # A per-run cache prevents repeated POI/route charges without retaining trip history.
        cache_key = (kind, url, tuple(sorted(params.items())))
        with self._lock:
            if cache_key in self._cache:
                self.counts["cache_hits"] += 1
                return self._cache[cache_key]
            if kind in self._blocked or self.counts.get(kind, 0) >= self.limits[kind]:
                raise ValueError("本次高德查询额度已用完")
            self.counts[kind] = self.counts.get(kind, 0) + 1
            try:
                result = amap_get(kind, url, key=self.key, **params)
            except (OSError, HTTPException):
                self._blocked.add(kind)
                self.issue = "高德服务未连接，相关地点信息待核实"
                raise
            if not isinstance(result, dict) or result.get("status", "1") != "1":
                self._blocked.add(kind)
                self.issue = {
                    "10001": "高德密钥认证失败（10001），请检查 Web 服务 Key",
                    "10003": "高德查询额度已用完",
                    "10009": "高德密钥与接口平台不匹配",
                }.get(
                    str(result.get("infocode")) if isinstance(result, dict) else "",
                    "高德服务未返回可用结果",
                )
                raise ValueError("高德服务暂不可用")
            self._cache[cache_key] = result
            return result

    def candidates(self, pages=1):
        """One city-limited catalog query counts against the same six searches."""
        found, seen = [], set()
        for page in range(1, max(1, min(int(pages), 3)) + 1):
            try:
                rows = self._search(
                    "景点", "sights", limit=25, fields="business,photos,navi",
                    region_fallback=True, page=page,
                )
            except LOOKUP_ERROR:
                break
            if not rows:
                break
            for row in rows:
                ident = row.get("id") if isinstance(row, dict) else None
                if isinstance(ident, str) and ident not in seen:
                    seen.add(ident)
                    found.append(row)
            if len(rows) < 25:
                break
        return found

    def verify_place(self, name):
        """Look up a model-mentioned place on AMap; caller still checks the name closely."""
        if not self.key:
            return []
        keyword = text(name, 80, "地点名称")
        if len(keyword) < 2:
            return []
        try:
            return self._search(keyword, "sights", limit=8, region_fallback=True)
        except LOOKUP_ERROR:
            return []

    def _search(self, keyword, role=None, *, limit=4, fields="business", region_fallback=False, page=1):
        base = dict(
            keywords=text(keyword, 90, "关键词")[:80],
            city_limit="true",
            page_size=limit,
            show_fields=fields,
        )
        if role:
            base["types"] = POI_TYPES[role]
        if page > 1:
            base["page_num"] = page
        # AMap rejects bare county names such as 阳朔 for city-limited search
        # even though the same place works as 阳朔县. Try unambiguous suffixes
        # only when the plain city name returns no POIs; one resolved region is
        # reused for later lookups/hours in the same request.
        if self._region:
            regions = [self._region]
        elif not region_fallback or re.search(r"(?:市|县|区|旗|新区)$", self.city):
            regions = [self.city]
        else:
            regions = [self.city, self.city + "县", self.city + "区", self.city + "市"]
        for region in regions:
            response = self._fetch(
                "search", "https://restapi.amap.com/v5/place/text", **dict(base, region=region)
            )
            if response.get("status") != "1":
                raise ValueError("地点服务暂不可用")
            places = response.get("pois")
            if not isinstance(places, list):
                raise ValueError("地点服务返回格式异常")
            if not places:
                continue
            if region != self.city:
                self._region = region
            for poi in places[:limit]:
                if isinstance(poi, dict) and isinstance(poi.get("name"), str):
                    with self._lock:
                        self._known[poi["name"]] = poi.get("business")
            return places[:limit]
        return []

    def hours(self, place, date):
        """Only use exact matches. Today's opening hours are never projected to a future date."""
        if not self.key or not re.search(
            "馆|基地|乐园|公园|寺|景区|故居|动物园|遗址|宫|院|塔", place
        ):
            return None
        if (
            place not in self._known
            and place not in self._lookups
            and len(self._lookups) < 3
            and len(place) <= 40
        ):
            self._lookups.add(place)
            try:
                self._search(place)
            except LOOKUP_ERROR:
                return None
        business = self._known.get(place)
        if not isinstance(business, dict):
            return None
        current = date == today().isoformat()
        raw = business.get("opentime_today") if current else business.get("opentime_week")
        if isinstance(raw, str) and raw.strip() and raw.strip() not in ("[]", "暂无"):
            prefix = "今日营业时间" if current else "常规营业时间"
            return dict(
                source="高德地图", status="reference", hours=prefix + " " + raw.strip()[:180]
            )
        return None

    def call(self, role, name, args):
        if name not in {tool["function"]["name"] for tool in self.schemas(role)}:
            raise ValueError("该角色无权调用此工具")
        try:
            if name == "find_places":
                places = self._search(args["keyword"], role)
                result = {
                    "places": [
                        {k: str(p.get(k, ""))[:100] for k in ("name", "adname", "address")}
                        for p in places
                    ]
                }
            else:
                a, b = (self._search(args[key])[0] for key in ("start", "end"))
                walk = self._fetch(
                    "walk",
                    "https://restapi.amap.com/v5/direction/walking",
                    origin=a["location"],
                    destination=b["location"],
                    show_fields="cost",
                )
                path = walk["route"]["paths"][0]
                result = {
                    "from": a["name"],
                    "to": b["name"],
                    "meters": int(path["distance"]),
                    "seconds": int(path["cost"]["duration"]),
                }
            if name == "find_places" and not result["places"]:
                self.report(role, "warning", "高德地点没有匹配项，请核实")
                return {"status": "empty", "source": "高德地图", "places": []}
            self.report(
                role, "tool", "已查询高德地点" if name == "find_places" else "已查询高德步行路线"
            )
            return dict(result, source="高德地图")
        except LOOKUP_ERROR:
            self.report(role, "warning", "高德查询未完成，采用待核实建议")
            return {"status": "unavailable", "source": "高德地图"}


def route(data):
    from .maps import route as day_route

    return day_route(data)


def manual_route(data, ctx=None):
    city = text(data.get("destination"), 40, "目的地")
    ctx = ctx or facts.context(city)
    world_points = any(p["id"].startswith("osm:") for p in ctx["places"])
    places, coords = [], []
    for item in rows(data.get("activities"), 1, 6, "活动"):
        name = text(item.get("place"), 90, "地点")
        if name == facts.FREE_TIME:
            continue
        place = facts.resolve(ctx, name)
        if "coordinates" not in place:
            raise ValueError(f"{name} 暂无可靠坐标，请用地图搜索核对")
        places.append(place["name"])
        coords.append(place["coordinates"])
    if not places:
        raise ValueError("当天为自由活动，没有可绘制的景点")
    cache_key = (ctx["city"], tuple(places), tuple(tuple(c) for c in coords))
    with _LOCK:
        cached = _ROUTES.get(cache_key)
        if cached and cached["expires_at"] > time.time():
            return cached
    for (y, x), (lat, lon) in pairwise(coords):
        if math.hypot(lat - y, (lon - x) * math.cos(math.radians(lat))) * 111 > 100:
            raise ValueError("地点相距过远，请核对地点后重试")
    points = [dict(name=n, lat=y, lon=x) for n, (y, x) in zip(places, coords, strict=True)]
    result = dict(
        points=points,
        path=coords,
        system="WGS84",
        source="OpenStreetMap" if world_points else "人工参考坐标，尚未经地图服务核验",
        checked_at=facts.now(),
        expires_at=time.time() + 3600,
        kind="sequence",
        distance_km=None,
        duration_min=None,
    )
    if len(coords) > 1:
        pairs = ";".join(f"{x:.6f},{y:.6f}" for y, x in coords)
        try:
            route_data = get(
                "https://routing.openstreetmap.de/routed-foot/route/v1/driving/" + pairs,
                overview="simplified",
                geometries="geojson",
                steps="false",
            )
            road = route_data["routes"][0]
            path = [[lat, lon] for lon, lat in road["geometry"]["coordinates"]]
            snaps = route_data["waypoints"]
            if (
                route_data["code"] == "Ok"
                and len(snaps) == len(places)
                and all(p["distance"] < 1500 for p in snaps)
                and 2 <= len(path) <= 5000
                and 0 <= road["distance"] < 200000
            ):
                result.update(
                    path=path,
                    kind="walking",
                    distance_km=round(road["distance"] / 1000, 1),
                    duration_min=round(road["duration"] / 60),
                )
        except LOOKUP_ERROR:
            pass
    with _LOCK:
        if len(_ROUTES) >= 128:
            _ROUTES.pop(next(iter(_ROUTES)))
        _ROUTES[cache_key] = result
    return result
