"""Keyless worldwide place discovery for cities outside the hand-curated catalogue.

Only public, documented, anonymous endpoints are used:
- Photon (OpenStreetMap geocoder) for the city centre;
- OpenStreetMap Overpass for named tourism/historic/park features;
- DBpedia Lookup for short encyclopaedic descriptions and article links.

Xiaohongshu is NOT scraped: its robots policy disallows generic automated
crawlers and its search state requires login/anti-bot checks. We only build
outbound search links that a person can open in their own browser.
"""
from __future__ import annotations

import copy
import html
import json
import math
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException

from trip.gateway import NoRedirect

UA = "TripAgentCourse/2.0 (local course prototype; public-data lookup)"
TTL = 6 * 3600
PHOTON = "https://photon.komoot.io/api/?"
OVERPASS = "https://overpass-api.de/api/interpreter"
DBPEDIA = "https://lookup.dbpedia.org/api/search?"
RADIUS_METRES = 20_000
FAMILY_QUOTAS = {"landmark": 10, "museum": 8, "historic": 10, "park": 5, "family": 4}
ENRICH_LIMIT = 8
_cache: dict[str, tuple[float, dict]] = {}
_dbpedia_cache: dict[str, tuple[float, dict | None]] = {}
_lock = threading.Lock()

FAMILY_LABELS = {
    "landmark": "地标/景点",
    "museum": "博物馆/美术馆",
    "historic": "历史/宗教建筑",
    "park": "公园/园林",
    "family": "动物园/水族馆/主题乐园",
}
# Chinese display names for common overseas destinations; Photon indexes local/English
# names much better than simplified Chinese exonyms. Unknown names still go to Photon as typed.
CITY_ALIASES = {
    "东京": "Tokyo", "东京都": "Tokyo", "大阪": "Osaka", "京都": "Kyoto", "札幌": "Sapporo",
    "福冈": "Fukuoka", "名古屋": "Nagoya", "奈良": "Nara", "神户": "Kobe", "冲绳": "Naha",
    "首尔": "Seoul", "釜山": "Busan", "济州": "Jeju", "济州岛": "Jeju", "曼谷": "Bangkok",
    "清迈": "Chiang Mai", "普吉": "Phuket", "普吉岛": "Phuket", "新加坡": "Singapore",
    "吉隆坡": "Kuala Lumpur", "巴厘岛": "Denpasar", "雅加达": "Jakarta", "河内": "Hanoi",
    "胡志明市": "Ho Chi Minh City", "岘港": "Da Nang", "金边": "Phnom Penh", "马尼拉": "Manila",
    "台北": "Taipei", "香港": "Hong Kong", "澳门": "Macau", "迪拜": "Dubai", "多哈": "Doha",
    "伊斯坦布尔": "Istanbul", "巴黎": "Paris", "伦敦": "London", "爱丁堡": "Edinburgh",
    "都柏林": "Dublin", "阿姆斯特丹": "Amsterdam", "布鲁塞尔": "Brussels", "柏林": "Berlin",
    "慕尼黑": "Munich", "苏黎世": "Zurich", "日内瓦": "Geneva", "维也纳": "Vienna",
    "布拉格": "Prague", "布达佩斯": "Budapest", "罗马": "Rome", "佛罗伦萨": "Florence",
    "威尼斯": "Venice", "米兰": "Milan", "马德里": "Madrid", "巴塞罗那": "Barcelona",
    "里斯本": "Lisbon", "雅典": "Athens", "莫斯科": "Moscow", "圣彼得堡": "Saint Petersburg",
    "哥本哈根": "Copenhagen", "斯德哥尔摩": "Stockholm", "奥斯陆": "Oslo", "赫尔辛基": "Helsinki",
    "雷克雅未克": "Reykjavik", "纽约": "New York", "洛杉矶": "Los Angeles",
    "旧金山": "San Francisco", "芝加哥": "Chicago", "波士顿": "Boston", "华盛顿": "Washington",
    "西雅图": "Seattle", "拉斯维加斯": "Las Vegas", "夏威夷": "Honolulu", "温哥华": "Vancouver",
    "多伦多": "Toronto", "蒙特利尔": "Montreal", "墨西哥城": "Mexico City", "圣保罗": "Sao Paulo",
    "里约热内卢": "Rio de Janeiro", "布宜诺斯艾利斯": "Buenos Aires", "利马": "Lima",
    "圣地亚哥": "Santiago", "开罗": "Cairo", "开普敦": "Cape Town", "内罗毕": "Nairobi",
    "马拉喀什": "Marrakech", "悉尼": "Sydney", "墨尔本": "Melbourne", "布里斯班": "Brisbane",
    "珀斯": "Perth", "奥克兰": "Auckland", "皇后镇": "Queenstown",
}
BASE_SCORE = {
    "museum": 5, "gallery": 4, "attraction": 4, "viewpoint": 2,
    "zoo": 5, "aquarium": 5, "theme_park": 5, "garden": 4, "park": 2, "nature_reserve": 4,
    "castle": 5, "palace": 6, "manor": 4, "fort": 4, "ruins": 4, "archaeological_site": 3,
    "temple": 5, "shrine": 5, "city_gate": 3, "abbey": 5, "monastery": 5,
    "monument": 1, "memorial": 1,
}
GENERIC_NAMES = re.compile(
    r"記念碑|慰霊碑|モニュメント|銅像|石碑|(?:の)?像$|memorial|monument|statue|plaque", re.I)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    # Do not collapse distinct names written in kana, Hangul or other non-Latin scripts.
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))).strip()


def _https(url: str) -> str:
    url = str(url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    if re.match(r"^https?://", url, re.I):
        return url.replace("http://", "https://", 1) if url.startswith("http://") and "wikipedia.org" in url else url
    return ""


def _wiki_url(tag: str) -> str:
    tag = str(tag or "").strip()
    if not tag:
        return ""
    if tag.startswith("http"):
        return _https(tag)
    if ":" not in tag:
        tag = "en:" + tag
    language, title = tag.split(":", 1)
    if not re.fullmatch(r"[a-z-]{2,12}", language) or not title.strip():
        return ""
    return f"https://{language}.wikipedia.org/wiki/{urllib.parse.quote(title.strip().replace(' ', '_'))}"


def _get_json(url: str, timeout: float = 12.0, body: bytes | None = None):
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
        obj = json.loads(response.read(8_000_000).decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("Expected JSON object")
        return obj


def geocode(city: str) -> dict | None:
    """Resolve a city name without a key; prefer populated places over stations/roads."""
    lookup_name = CITY_ALIASES.get(city.strip(), city)
    url = PHOTON + urllib.parse.urlencode({"q": lookup_name, "limit": 8, "lang": "en"})
    try:
        data = _get_json(url, timeout=12)
    except (OSError, HTTPException, ValueError, TypeError, AttributeError):
        return None
    best, best_score = None, -10_000
    features = data.get("features")
    if not isinstance(features, list):
        return None
    for feature in features[:8]:
        if not isinstance(feature, dict) or not isinstance(feature.get("properties"), dict):
            continue
        props = feature.get("properties") or {}
        if props.get("osm_key") != "place":
            continue
        value = str(props.get("osm_value") or "")
        if value in (
            "country",
            "continent",
            "ocean",
            "sea",
            "island",
            "islet",
            "locality",
            "hamlet",
            "square",
        ):
            continue
        geometry = feature.get("geometry")
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if (
            not isinstance(coords, list)
            or len(coords) != 2
            or not all(type(v) in (int, float) for v in coords)
            or not (-180 <= coords[0] <= 180 and -85 < coords[1] < 85)
        ):
            continue
        country_code = str(props.get("country_code") or props.get("countrycode") or "").upper()
        score = {
            "city": 10,
            "town": 8,
            "village": 5,
            "municipality": 8,
            "county": 2,
            "region": 2,
            "province": 3,
            "state": 3,
        }.get(value, 0)
        if props.get("type") == "city":
            score += 5
        if _fold(props.get("name", "")) in {_fold(lookup_name), _fold(city)}:
            score += 6
        if country_code == "CN" and re.search(r"[\u4e00-\u9fff]", city):
            score += 1
        if score > best_score:
            best, best_score = (
                {
                    "name": str(props.get("name") or city),
                    "country": str(props.get("country") or ""),
                    "country_code": country_code,
                    "lat": float(coords[1]),
                    "lon": float(coords[0]),
                    "osm_type": str(props.get("osm_type") or ""),
                    "osm_id": props.get("osm_id"),
                    "checked_at": now(),
                },
                score,
            )
    return best


def _overpass_query(lat: float, lon: float) -> str:
    radius = RADIUS_METRES
    return f"""[out:json][timeout:12];
(
 nwr["tourism"~"attraction|museum|gallery|viewpoint|zoo|theme_park|aquarium|garden"](around:{radius},{lat},{lon});
 nwr["historic"~"castle|palace|manor|fort|ruins|archaeological_site|temple|shrine|city_gate|abbey|monastery"](around:{radius},{lat},{lon});
 nwr["historic"~"monument|memorial"]["wikidata"](around:{radius},{lat},{lon});
 nwr["leisure"~"park|garden|nature_reserve"]["wikidata"](around:{radius},{lat},{lon});
 nwr["amenity"="place_of_worship"]["wikidata"](around:{radius},{lat},{lon});
);
out center tags;"""


def _fetch_osm(lat: float, lon: float) -> list[dict]:
    body = urllib.parse.urlencode({"data": _overpass_query(lat, lon)}).encode()
    try:
        data = _get_json(OVERPASS, timeout=14, body=body)
    except (OSError, HTTPException, ValueError):
        return []
    elements = data.get("elements")
    return elements if isinstance(elements, list) else []


def _nearby(geo: dict) -> list[dict]:
    """Fallback to a single bounded Photon query, retaining original OSM IDs and tags."""
    types = {"N": "node", "W": "way", "R": "relation"}
    categories = [
        "tourism:museum",
        "tourism:attraction",
        "historic:castle",
        "leisure:garden",
        "leisure:park",
    ]
    url = "https://photon.komoot.io/reverse?" + urllib.parse.urlencode(
        {
            "lat": geo["lat"],
            "lon": geo["lon"],
            "radius": 12,
            "limit": 40,
            "lang": "en",
            "osm_tag": categories,
        },
        doseq=True,
    )
    try:
        data = _get_json(url, timeout=7)
    except (OSError, HTTPException, ValueError):
        return []
    rows = []
    features = data.get("features")
    if not isinstance(features, list):
        return []
    for feature in features[:40]:
        try:
            info = feature["properties"]
            lon, lat = feature["geometry"]["coordinates"]
            osm_type = types[info["osm_type"]]
            key, value = info["osm_key"], info["osm_value"]
            if f"{key}:{value}" not in categories or not info.get("name"):
                continue
            if (
                geo.get("country_code")
                and info.get("countrycode")
                and (info["countrycode"].upper() != geo["country_code"].upper())
            ):
                continue
            tags = {"name": info["name"], key: value}
            for part in ("city", "district", "street", "housenumber"):
                if info.get(part):
                    tags["addr:" + part] = info[part]
            rows.append(dict(type=osm_type, id=info["osm_id"], tags=tags, lat=lat, lon=lon))
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
    return rows


def _family(tags: dict) -> str:
    tourism, historic, leisure, amenity = (tags.get("tourism"), tags.get("historic"),
                                           tags.get("leisure"), tags.get("amenity"))
    if tourism in ("museum", "gallery"):
        return "museum"
    if tourism in ("zoo", "aquarium", "theme_park"):
        return "family"
    if tourism in ("attraction", "viewpoint"):
        return "landmark"
    if leisure in ("park", "garden", "nature_reserve"):
        return "park"
    if historic or amenity == "place_of_worship":
        return "historic"
    return "landmark"


def _alias_names(tags: dict) -> list[str]:
    names = []
    for key in ("name:zh", "name:zh-Hans", "name:zh-Hant", "name:en", "name", "official_name",
                "alt_name", "old_name", "int_name"):
        value = str(tags.get(key) or "").strip()
        if not value:
            continue
        for part in re.split(r"[;；]", value):
            part = part.strip()
            if part and part not in names:
                names.append(part)
    return names


def _display_name(tags: dict) -> str:
    return str(tags.get("name:zh") or tags.get("name:zh-Hans") or tags.get("name:en")
               or tags.get("name") or "").strip()


def _score(tags: dict, lat: float, lon: float, center_lat: float, center_lon: float) -> float:
    tourism, historic, leisure, amenity = (tags.get("tourism"), tags.get("historic"),
                                           tags.get("leisure"), tags.get("amenity"))
    base = BASE_SCORE.get(tourism or historic or leisure or amenity, 0)
    if tourism is None and historic is None and leisure is None and amenity == "place_of_worship":
        base = 5
    if not base:
        return 0
    score = base
    if tags.get("wikidata"):
        score += 3
    if tags.get("wikipedia"):
        score += 3
    if any(str(key).startswith("heritage") for key in tags):
        score += 2
    if tags.get("website") or tags.get("url") or tags.get("contact:website"):
        score += 1
    if tags.get("description") or tags.get("description:en"):
        score += 1
    if tags.get("image"):
        score += 0.5
    languages = {str(key).split(":", 1)[1].lower() for key in tags
                 if str(key).startswith("name:") and ":" in str(key)}
    # Widely translated names are a useful fame signal for major sights.
    score += min(8, len(languages - {"en"}))
    name = str(tags.get("name") or "")
    if GENERIC_NAMES.search(name):
        score -= 4
    distance = math.hypot((lat - center_lat) * 111, (lon - center_lon) * 111 * math.cos(math.radians(center_lat)))
    score -= distance * 0.10
    return round(score, 2)


def _address(tags: dict, city: str) -> str:
    full = tags.get("addr:full")
    if full:
        return str(full)
    parts = [tags.get(key) for key in ("addr:city", "addr:district", "addr:suburb", "addr:street", "addr:housenumber")
             if tags.get(key)]
    if parts:
        return " ".join(str(part) for part in parts)
    return city


def _fee_note(tags: dict) -> str:
    fee = str(tags.get("fee") or "").strip().lower()
    if fee == "no":
        return "OSM 标注免费（以现场为准）"
    if fee == "yes":
        return "OSM 标注需购票；具体票价未核验"
    if tags.get("charge"):
        return f"OSM 标注收费信息：{tags['charge']}（未核验）"
    return "票价/费用未核验"


def _opening(tags: dict) -> str:
    value = tags.get("opening_hours")
    if value:
        return f"OSM 开放时间：{value}；节假日以官网为准"
    return "开放时间未在 OSM 标注，请查看官网/地图确认"


def _short_summary(text: str, limit: int = 320) -> str:
    text = _plain(text)
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    result = ""
    for sentence in sentences:
        candidate = (result + " " + sentence).strip()
        if result and len(candidate) > limit:
            break
        result = candidate
        if len(result) >= min(limit, 180):
            break
    return result[:limit].strip()


def _dbpedia_lookup(query: str, city: str = "", country: str = "") -> dict | None:
    query = query.strip()
    if not query:
        return None
    lookup_key = _fold(query)
    key = f"{lookup_key}|{_fold(city)}|{_fold(country)}"
    with _lock:
        cached = _dbpedia_cache.get(key)
    if cached and time.monotonic() - cached[0] < TTL:
        return copy.deepcopy(cached[1])
    url = DBPEDIA + urllib.parse.urlencode({"query": query, "format": "json", "maxResults": 10})
    result = None
    try:
        data = _get_json(url, timeout=5)
        for doc in data.get("docs", []):
            labels = doc.get("label") or []
            label = _plain(labels[0]) if labels else ""
            comment = _plain((doc.get("comment") or [""])[0])
            resource = str((doc.get("resource") or [""])[0])
            if not label or not comment or _fold(label) != lookup_key:
                continue
            words = re.findall(r"[A-Za-zÀ-ÿ]+", label)
            folded_comment = _fold(comment)
            specific = len(words) >= 3 or any(c and c in folded_comment for c in (_fold(city), _fold(country)))
            if not specific:
                continue
            slug = urllib.parse.unquote(resource.rsplit("/", 1)[-1])
            result = {"label": label, "summary": _short_summary(comment), "dbpedia_url": "https://dbpedia.org/page/" + urllib.parse.quote(slug),
                      "wikipedia_url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(slug),
                      "resource": resource, "checked_at": now()}
            break
    except (OSError, HTTPException, ValueError, TypeError, AttributeError):
        result = None
    with _lock:
        if len(_dbpedia_cache)>=512:
            _dbpedia_cache.pop(next(iter(_dbpedia_cache)))
        _dbpedia_cache[key] = (time.monotonic(), copy.deepcopy(result))
    return result


def _fallback_summary(tags: dict, family: str, address: str) -> str:
    desc = tags.get("description:zh") or tags.get("description:en") or tags.get("description")
    if desc:
        return _short_summary(str(desc), 240)
    return (f"{FAMILY_LABELS.get(family, '真实地点')}，位于{address}。"
            "信息来自 OpenStreetMap 公开标注；详情可打开地图/官网核对。")


def _public_place(element: dict, geo: dict, city: str) -> dict | None:
    if not isinstance(element, dict) or not isinstance(element.get("tags"), dict):
        return None
    tags = {k: v for k, v in element["tags"].items() if isinstance(k, str) and isinstance(v, str)}
    name = _display_name(tags)
    if not name or len(name) > 90 or not tags.get("name"):
        return None
    center = element.get("center") if isinstance(element.get("center"), dict) else {}
    lat = element.get("lat", center.get("lat"))
    lon = element.get("lon", center.get("lon"))
    if lat is None or lon is None:
        return None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    family = _family(tags)
    element_type = str(element.get("type") or "node")
    element_id = str(element.get("id") or "")
    distance = math.hypot(
        (lat - geo["lat"]) * 111, (lon - geo["lon"]) * 111 * math.cos(math.radians(geo["lat"]))
    )
    if not (-85 < lat < 85 and -180 <= lon <= 180 and distance < RADIUS_METRES / 1000 + 1):
        return None
    if element_type not in {"node", "way", "relation"} or not re.fullmatch(
        r"[0-9]{1,18}", element_id
    ):
        return None
    aliases = [alias for alias in _alias_names(tags) if alias != name]
    address = _address(tags, city)
    opening = _opening(tags)
    fee_note = _fee_note(tags)
    aliases = aliases or []
    summary = _fallback_summary(tags, family, address)
    website = _https(tags.get("website") or tags.get("contact:website") or tags.get("url"))
    wikipedia_url = _wiki_url(tags.get("wikipedia", ""))
    qid = str(tags.get("wikidata") or "").strip()
    wikidata_url = f"https://www.wikidata.org/wiki/{qid}" if re.fullmatch(r"Q\d+", qid) else ""
    osm_url = f"https://www.openstreetmap.org/{element_type}/{element_id}"
    map_url = (
        f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=16/{lat:.5f}/{lon:.5f}"
    )
    xhs_url = "https://www.xiaohongshu.com/search_result?keyword=" + urllib.parse.quote(
        f"{name} {city} 攻略"
    )
    return {
        "id": f"osm:{element_type}/{element_id}",
        "name": name,
        "aliases": aliases,
        "source": osm_url,
        "source_label": "OpenStreetMap 地点要素（社区标注，可打开核对）",
        "checked_at": now(),
        "ticket": None,
        "opening": opening,
        "coordinates": [lat, lon],
        "summary": summary,
        "category": FAMILY_LABELS.get(family, "真实地点"),
        "address": address,
        "fee_note": fee_note,
        "website": website,
        "wikipedia_url": wikipedia_url,
        "wikidata_url": wikidata_url,
        "dbpedia_url": "",
        "map_url": map_url,
        "xhs_url": xhs_url,
        "osm_tags": {k: v for k, v in tags.items() if len(str(v)) < 160},
        "family": family,
        "score": _score(tags, lat, lon, geo["lat"], geo["lon"]),
        "enrich_name": str(
            tags.get("name:en")
            or (
                tags.get("name") if not re.search(r"[\u4e00-\u9fff]", str(tags.get("name"))) else ""
            )
        ).strip(),
    }


def _enrich(places: list[dict], city: str, country: str) -> None:
    targets = [place for place in places if place.get("enrich_name")][:ENRICH_LIMIT]
    if not targets:
        return
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda place: _dbpedia_lookup(place["enrich_name"], city, country), targets))
    for place, info in zip(targets, results):
        if info:
            place["summary"] = info["summary"]
            place["dbpedia_url"] = info["dbpedia_url"]
            if not place.get("wikipedia_url"):
                place["wikipedia_url"] = info["wikipedia_url"]


def cached_geo(city: str) -> dict | None:
    """Use the same centre as the OSM catalogue for the weather lookup."""
    with _lock:
        cached = _cache.get(("places", _fold(city.removesuffix("市"))))
    if cached and time.monotonic() - cached[0] < TTL:
        return copy.deepcopy(cached[1].get("geo"))
    return None


def places_for(city: str) -> tuple[list[dict], str, dict | None]:
    """Return (places, note, overview) for a city; failures are explicit, never fabricated."""
    city = re.sub(r"市$", "", city.strip()) or city.strip()
    with _lock:
        cached = _cache.get(("places", _fold(city)))
    if cached and time.monotonic() - cached[0] < TTL:
        data = copy.deepcopy(cached[1])
        return data["places"], data["note"], data.get("overview")
    geo = geocode(city)
    if not geo:
        return [], "全球开放数据未找到该城市中心；未生成替代地点。", None
    raw = _fetch_osm(geo["lat"], geo["lon"])
    provider = "Overpass"
    if not raw:
        raw = _nearby(geo)
        provider = "Photon"
    if not raw:
        return [], "全球开放数据暂未返回可定位的景点，未生成替代地点。", None
    ranked: list[tuple[float, dict]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for element in raw:
        place = _public_place(element, geo, city)
        if not place or place["score"] <= 0:
            continue
        tags = element.get("tags") or {}
        qid = str(tags.get("wikidata") or "").strip()
        identity = qid or ("name:" + _fold(place["name"]))
        if identity in seen_ids or _fold(place["name"]) in seen_names:
            continue
        seen_ids.add(identity)
        seen_names.add(_fold(place["name"]))
        ranked.append((place["score"], place))
    selected: list[dict] = []
    for family, quota in FAMILY_QUOTAS.items():
        chosen = [
            item
            for score, item in sorted(ranked, key=lambda pair: (-pair[0], pair[1]["name"]))
            if item["family"] == family
        ][:quota]
        selected.extend(chosen)
    # Remove near-duplicate names of the same compound (e.g. zoo east/west gardens).
    final: list[dict] = []
    cores: set[str] = set()
    for place in sorted(selected, key=lambda item: (-item["score"], item["name"])):
        core = _fold(re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", place["name"]))
        if core in cores and place["family"] in ("family", "park", "museum"):
            continue
        if place["family"] in ("landmark", "historic"):
            near = any(
                other["family"] == place["family"]
                and math.hypot(
                    (other["coordinates"][0] - place["coordinates"][0]) * 111,
                    (other["coordinates"][1] - place["coordinates"][1])
                    * 111
                    * math.cos(math.radians(place["coordinates"][0])),
                )
                < (0.45 if place["family"] == "landmark" else 0.65)
                for other in final
            )
            if near:
                continue
        cores.add(core)
        final.append(place)
    _enrich(final[:ENRICH_LIMIT], city, geo.get("country", ""))
    for place in final:
        place.pop("enrich_name", None)
        place.pop("family", None)
        place.pop("score", None)
    overview = None
    city_info = _dbpedia_lookup(geo["name"] or city, geo["name"] or city, geo.get("country", ""))
    if city_info:
        overview = {
            "label": city_info["label"],
            "summary": city_info["summary"],
            "url": city_info.get("dbpedia_url", ""),
            "wikipedia_url": city_info.get("wikipedia_url", ""),
            "source": "DBpedia Lookup（维基百科摘要）",
            "checked_at": city_info["checked_at"],
            "country": geo.get("country", ""),
            "coordinates": [geo["lat"], geo["lon"]],
            "geo_source": "Photon / OpenStreetMap 地理编码",
            "map_url": f"https://www.openstreetmap.org/?mlat={geo['lat']:.5f}&mlon={geo['lon']:.5f}#map=12/{geo['lat']:.5f}/{geo['lon']:.5f}",
            "xhs_url": "https://www.xiaohongshu.com/search_result?keyword="
            + urllib.parse.quote(f"{city} 旅游攻略"),
        }
    if final:
        note = (
            f"新增 {len(final)} 个 OpenStreetMap 地点（{provider}）。地点名称、坐标、类型与开放时间取自 OSM 公开标注；"
            "部分简介来自 DBpedia 百科摘要，其余为 OSM 标签说明。票价与实时营业未核验；小红书仅提供外部搜索链接，未抓取笔记。"
        )
    else:
        note = "全球开放数据（Photon/Overpass）暂未找到足够景点候选；未生成替代地点。"
    data = {"places": final, "note": note, "overview": overview, "geo": geo}
    if final:
        with _lock:
            if len(_cache) > 128:
                _cache.clear()
            _cache[("places", _fold(city))] = (time.monotonic(), copy.deepcopy(data))
    return final, note, overview


def links_for(place: dict, city: str) -> list[dict]:
    """Outbound links shown on the source card; no page is fetched for these links."""
    links: list[dict] = []
    def add(label: str, url: str, kind: str):
        if url and all(item["url"] != url for item in links):
            links.append({"label": label, "url": url, "kind": kind})
    add("地点来源", place.get("source", ""), "source")
    add("官网/页面", place.get("website", ""), "official")
    add("维基百科", place.get("wikipedia_url", ""), "encyclopedia")
    add("DBpedia 摘要", place.get("dbpedia_url", ""), "encyclopedia")
    add("Wikidata", place.get("wikidata_url", ""), "encyclopedia")
    map_url = place.get("map_url", "")
    coordinates = place.get("coordinates")
    if not map_url and isinstance(coordinates, list) and len(coordinates) == 2:
        map_url = f"https://www.openstreetmap.org/?mlat={coordinates[0]:.5f}&mlon={coordinates[1]:.5f}#map=16/{coordinates[0]:.5f}/{coordinates[1]:.5f}"
    add("地图定位", map_url, "map")
    xhs_url = place.get("xhs_url") or ("https://www.xiaohongshu.com/search_result?keyword="
                                       + urllib.parse.quote(f"{place.get('name', '')} {city} 攻略"))
    add("小红书搜索", xhs_url, "social_search")
    return links
