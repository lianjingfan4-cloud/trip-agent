"""Dated closures and optional venue hours. Unknown availability never implies admission."""

from datetime import date as calendar_date, timedelta

# Record authoritative notices with finite dates. General business hours cannot override these.
NOTICES = (
    {
        "city": "成都",
        "place": "金沙遗址博物馆",
        "start": "2025-12-05",
        "end": "2027-04-30",
        "source": "https://www.jinshasitemuseum.com/node/179",
    },
)


def notices(trip):
    return [
        info
        for info in NOTICES
        if trip["destination"].removesuffix("市") == info["city"]
        and info["start"] <= trip["end_date"]
        and info["end"] >= trip["start_date"]
    ]


def screen(days, trip, changed_days):
    """Block known closures before resolving candidate names. Do not edit locked originals."""
    start = calendar_date.fromisoformat(trip["start_date"])
    rules = notices(trip)
    references = []
    for day in days:
        n = day["day"]
        date = (start + timedelta(days=n - 1)).isoformat()
        changed = n in changed_days
        for activity in day["activities"]:
            place = activity["place"]
            for rule in rules:
                if rule["place"] in place and rule["start"] <= date <= rule["end"]:
                    note = f"第{n}天 {place} 在 {date} 处于公告闭馆期"
                    if changed:
                        raise ValueError(note + "，请改用其他地点")
                    references.append(
                        dict(day=n, place=place, date=date, source=rule["source"], status="closed")
                    )
        if changed and any(
            rule["start"] <= date <= rule["end"] and rule["place"] in day.get("weather_backup", "")
            for rule in rules
        ):
            raise ValueError(f"第{n}天天气备选涉及闭馆场馆，请重新选择")
    return references


def check(proposal, state, city):
    start = calendar_date.fromisoformat(state["trip"]["start_date"])
    checks = proposal["checks"]
    references = list(checks.get("venue_references", []))
    closed = [
        f"第{r['day']}天 {r['place']} 在 {r['date']} 处于公告闭馆期"
        for r in references
        if r["status"] == "closed"
    ]
    # Do not send private descriptions, profiles, dates or the trip to the provider.
    if city.key:
        for day in proposal["days"]:
            if day["day"] not in proposal["changed_days"]:
                continue
            date = (start + timedelta(days=day["day"] - 1)).isoformat()
            for activity in day["activities"]:
                info = city.hours(activity["place"], date)
                if info:
                    references.append(
                        dict(day=day["day"], date=date, place=activity["place"], **info)
                    )

    checks["venue_references"] = references
    if closed:
        checks["items"].append(
            dict(
                id="closures",
                status="unverified",
                label="原行程有闭馆场馆",
                detail="。".join(closed) + "。请单独修改对应日期。",
            )
        )
    hours = [r for r in references if r["status"] == "reference"]
    if hours:
        checks["items"].append(
            dict(
                id="venue_hours",
                status="unverified",
                label="高德营业时间参考",
                detail="。".join(f"第{r['day']}天 {r['place']} · {r['hours']}" for r in hours)
                + "。仅供参考，请核对当日开放与预约。",
            )
        )
    return closed
