"""Same-origin route data. AMap GCJ-02 and manual WGS84 maps never share a layer."""

import base64
import math
import time
from itertools import pairwise
from urllib.parse import urlencode
from urllib.request import Request, build_opener

import facts

from . import places
from .domain import rows, text
from .gateway import NoRedirect
from .tools import _LOCK, _ROUTES, LOOKUP_ERROR, CityTools, manual_route, reserve_amap_slot


def _pixel(y, x):
    return ((x + 180) / 360, (1 - math.asinh(math.tan(math.radians(y))) / math.pi) / 2)


def _frame(coords):
    """Fit the entire road shape including bends, with room for the pins and attribution."""
    cols, lines = zip(*[_pixel(y, x) for y, x in coords])
    width, height = 960, 600
    dx, dy = max(cols) - min(cols), max(lines) - min(lines)
    zoom = min(
        16,
        math.floor(
            math.log2(min((width - 130) / max(dx, 1e-8), (height - 140) / max(dy, 1e-8)) / 256)
        ),
    )
    x, y = (max(cols) + min(cols)) / 2, (max(lines) + min(lines)) / 2
    lon, lat = x * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y))))
    return dict(width=width, height=height, zoom=zoom, center=[round(lat, 6), round(lon, 6)])


def _backdrop(frame, key):
    # Keep credentials and upstream error bodies out of the browser, logs and localStorage.
    y, x = frame["center"]
    query = urlencode(
        dict(
            key=key,
            location=f"{x:.6f},{y:.6f}",
            zoom=frame["zoom"],
            size=f"{frame['width']}*{frame['height']}",
        )
    )
    request = Request(
        "https://restapi.amap.com/v3/staticmap?" + query, headers={"User-Agent": "TripAgent/2.0"}
    )
    reserve_amap_slot("static")
    with build_opener(NoRedirect).open(request, timeout=7) as response:
        body = response.read(1500001)
    if not body.startswith(b"\x89PNG\r\n\x1a\n") or len(body) > 1500000:
        return None
    return "data:image/png;base64," + base64.b64encode(body).decode("ascii")


def _location(city, ctx, stop):
    name, role, ident = stop
    if role == "sights":
        try:
            p = facts.resolve(ctx, name)
        except ValueError:
            p = {}
        if p.get("amap") and (not ident or ident == p["amap"]["id"]):
            return p["amap"]
        name = p.get("name", name)
    return city.point(name, role, ident)


def _amap_map(city, ctx, stops):
    points, locations, skipped = [], [], []
    for index, stop in enumerate(stops):
        p = _location(city, ctx, stop)
        if not p:
            skipped.append(stop[0])
            continue
        xy = places.entrance(p)
        lon, lat = map(float, xy.split(","))
        points.append(dict(index=index, name=p["name"], id=p["id"], role=stop[1], lon=lon, lat=lat))
        locations.append(xy)
    if not points:
        raise ValueError("高德没有返回可核对的同城坐标，请检查地点名称或密钥。")
    segments = []
    coords = [[p["lat"], p["lon"]] for p in points]
    frame_points = coords.copy()
    for i, (a, b) in enumerate(pairwise(locations)):
        dist = places.distance(a, b)
        if dist > 100000:
            raise ValueError("地点相距过远，请核对地点后重试")
        # Never label long cross-town or unresolved legs as street-level walking routes.
        adjacent = points[i + 1]["index"] == points[i]["index"] + 1
        path = city.walk(a, b) if adjacent and 0 < dist <= 5000 else None
        if path and len(path["path"]) >= 2:
            segments.append(dict(kind="walking", **path))
            frame_points.extend(path["path"])
        else:
            segments.append(dict(kind="sequence", path=coords[i : i + 2]))
    frame = _frame(frame_points)
    try:
        image = _backdrop(frame, city.key)
    except LOOKUP_ERROR:
        image = None
    roads = [s for s in segments if s["kind"] == "walking"]
    complete = bool(roads) and len(roads) == len(segments) and not skipped
    return dict(
        points=points,
        skipped=skipped,
        segments=segments,
        path=[pt for s in segments for pt in s["path"]] if complete else coords,
        kind="walking" if complete else "sequence",
        system="GCJ-02",
        frame=frame,
        backdrop=image,
        distance_km=round(sum(s["meters"] for s in roads) / 1000, 2) if complete else None,
        duration_min=math.ceil(sum(s["seconds"] for s in roads) / 60) if complete else None,
        checked_at=facts.now(),
        expires_at=time.time() + (1800 if image and not skipped else 60),
        source="高德地图",
        amap_usage=dict(city.counts),
    )


def route(data):
    destination = text(data.get("destination"), 40, "目的地").removesuffix("市")
    manual = facts.context(destination, allow_world=False)
    manual_ids = {p["id"] for p in manual["places"]}
    stops = []
    for item in rows(data.get("activities"), 1, 10, "路线地点"):
        name = text(item.get("place"), 90, "地点")
        if name == facts.FREE_TIME:
            continue
        role = item.get("role", "sights")
        if role not in ("sights", "hotel", "food"):
            raise ValueError("地点类型错误")
        identifier = text(item.get("place_id", ""), 100, "地点编号", True)
        if role != "sights" and not identifier:
            raise ValueError("商家缺少高德编号")
        if role == "sights" and identifier in manual_ids:
            identifier = ""
        stops.append((name, role, identifier.removeprefix("amap:")))
    if not stops:
        raise ValueError("当天为自由活动，没有可绘制的景点")
    city = CityTools(destination, lambda *_: None, enabled=data.get("demo") is not True)
    osm = any(ident.startswith("osm:") for _, _, ident in stops)
    if len(stops) <= 6 and all(role == "sights" for _, role, _ in stops):
        if osm or (not manual["places"] and not city.key):
            manual = facts.context(destination)
        try:
            matches = [facts.resolve(manual, name) for name, _, _ in stops]
        except ValueError:
            matches = []
        if osm and (
            not matches or any(p["id"] != stop[2] for p, stop in zip(matches, stops) if stop[2])
        ):
            raise ValueError("OpenStreetMap 地点已变化，请刷新来源再核对地图")
        if matches and all(p.get("coordinates") for p in matches):
            return manual_route(
                dict(destination=destination, activities=[{"place": name} for name, _, _ in stops]),
                manual,
            )
    if osm:
        raise ValueError("不同坐标系不能混合绘制，请切换为只看景点")
    if not city.key:
        raise ValueError(
            "这些地点缺少人工参考坐标。在线行程请配置高德 Web 服务或打开单个地点搜索。"
        )
    key = ("amap", destination, tuple(stops))
    with _LOCK:
        cached = _ROUTES.get(key)
        if cached and cached["expires_at"] > time.time():
            return cached
    city.reserve_details(3)
    ctx = facts.context(destination, provider=city, allow_world=False)
    result = _amap_map(city, ctx, stops)
    with _LOCK:
        if len(_ROUTES) >= 64:
            _ROUTES.pop(next(iter(_ROUTES)))
        _ROUTES[key] = result
    return result
