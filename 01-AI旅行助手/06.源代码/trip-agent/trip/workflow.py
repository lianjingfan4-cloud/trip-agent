"""The compiled LangGraph is shared. Runtime.context is one Supervisor per HTTP request."""

from operator import or_
from typing import Annotated

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from typing_extensions import TypedDict

import facts

from . import constraints, domain, fares, itinerary, venues, weather
from .gateway import GatewayError


class ResearchResult(TypedDict, total=False):
    weather: dict
    weather_guide: dict
    indoor_priority_dates: list[str]
    advice: Annotated[dict, or_]


class PlanningState(ResearchResult, total=False):
    trip: dict
    sparse_policy: str
    tickets: dict
    fares: dict
    prepared: tuple
    walk_notes: list[str]
    meal_adjustments: list[dict]
    current_days: list
    previous_total: int
    revision: dict
    timing_only: bool
    closed_venues: list[dict]
    brief: str
    roles: list[str]
    outdoor_places: dict[int, list[str]]
    attempt: int
    draft: dict | None
    proposal: dict
    issue: str
    feedback: dict
    result: dict


def select(state, *keys):
    """Keep graph bookkeeping, unrelated requests and past rejected drafts out of role inputs."""
    return {k: state[k] for k in keys if k in state}


TRIP = ("trip", "revision", "current_days", "previous_total")
BRIEF = (*TRIP, "brief", "weather_guide", "indoor_priority_dates", "closed_venues")


def scoped(state, role):
    """Send only the editable days, with distinct inputs for each stage of a revision."""
    request = select(state, *(TRIP if role == "needs" else BRIEF))
    if role in ("planner", "transport") and state.get("fares"):
        request["fares"] = {
            phase: select(
                data,
                "status",
                "date",
                "total",
                "seat",
                "departure",
                "arrival",
                *(("number", "start", "end") if data["status"] == "quoted" else ()),
            )
            for phase, data in state["fares"].items()
        }
    if role != "needs":
        raw = state["weather"]["days"]
        request["weather_guide"] = {
            date: dict(
                info,
                **{k: v for k, v in raw.get(date, {}).items() if v is not None and k != "code"},
            )
            for date, info in state["weather_guide"].items()
        }
    if role == "reviewer":
        proposal = state["proposal"]
        days = [
            dict(
                domain.clean_day(d, d["day"], state["trip"]["duration"], existing=True),
                **select(d, "transfers"),
            )
            for d in proposal["days"]
            if d["day"] in proposal["changed_days"]
        ]
        request["proposal"] = {
            "days": days,
            "checks": {
                "estimated_cost": proposal["checks"]["estimated_cost"],
                "weather_exposure": [
                    row
                    for row in proposal["checks"]["weather_exposure"]
                    if row["day"] in proposal["changed_days"]
                ],
                "transfer_intervals": constraints.transfer_intervals(days),
                "booking_constraints": [
                    item["detail"]
                    for item in proposal["checks"]["items"]
                    if item["id"].startswith("connection_")
                ],
                "gaps": {d["day"]: constraints.agenda_gaps(d) for d in days},
            },
        }
        request.pop("brief", None)
    if "revision" not in request:
        if role not in ("needs", "reviewer"):
            request["budget_guide"] = constraints.budget_guide(request["trip"])
            request["budget_guide"].pop("ticket_per_direction", None)
        return request
    limits = request["revision"].copy()
    request["revision"] = limits
    allowed = limits["allowed_days"]
    if role not in ("needs", "planner"):
        limits.pop("conversation", None)
    visible = [d for d in request["current_days"] if d["day"] in allowed]
    # Keep supplier snapshots out of the model context. A locked day stays byte-for-byte local.
    request["current_days"] = [
        domain.clean_day(d, d["day"], state["trip"]["duration"], existing=True) for d in visible
    ]
    request["unchanged_cost"] = state["previous_total"] - domain.total(visible)
    ceiling = request["trip"]["budget"]
    if limits["keep_cost"]:
        ceiling = min(ceiling, state["previous_total"])
    request["available_for_allowed_days"] = ceiling - request["unchanged_cost"]
    if role not in ("planner", "reviewer"):
        request["current_days"] = [
            dict(
                day=d["day"],
                title=d["title"],
                activities=[
                    select(a, "time", "place", "duration_minutes") for a in d["activities"]
                ],
                **select(
                    d,
                    *{
                        "hotel": ("lodging",),
                        "food": ("meals",),
                        "transport": ("travel_legs", "transport_plan"),
                    }.get(role, ()),
                ),
            )
            for d in request["current_days"]
        ]
    if "weather_guide" in request:
        request["weather_guide"] = {
            date: info
            for n, (date, info) in enumerate(request["weather_guide"].items(), 1)
            if n in allowed
        }
        request["indoor_priority_dates"] = [
            date for date in request["indoor_priority_dates"] if date in request["weather_guide"]
        ]
    return request


def prepare(state: PlanningState, runtime: Runtime):
    runtime.context.prepare(state)
    return {}


def ticket_prices(state: PlanningState, runtime: Runtime):
    team = runtime.context
    return {"tickets": facts.warm_tickets(team.catalog, team.ticket_lookup)}


def fare_search(state: PlanningState, runtime: Runtime):
    team = runtime.context
    quotes = team.fares.preview()
    if quotes:
        known = sum(q["status"] != "unknown" for q in quotes.values())
        team.report(
            "fares",
            "done" if known else "warning",
            f"获得 {known}/{len(quotes)} 段价格信息，参考价不保证可购",
        )
    return {"fares": quotes}


def needs(state: PlanningState, runtime: Runtime):
    if state.get("timing_only"):
        brief = "单日时间调整，沿用已有地点与费用，核对用餐、衔接及天气备选"
        runtime.context.report("needs", "done", brief)
        return {"brief": brief, "roles": []}
    brief, roles = runtime.context.analyze(scoped(state, "needs"))
    return {"brief": brief, "roles": roles}


def weather_analysis(state: PlanningState, runtime: Runtime):
    team = runtime.context
    team.report("weather", "active", "查询目的地逐日预报")
    try:
        forecast = team.forecast(state["trip"])
    except OSError:
        forecast = {"status": "unavailable", "days": {}}
    guide = weather.guidance(state["trip"], forecast)
    incomplete = any(info["level"] == "unknown" for info in guide.values())
    team.report("weather", "warning" if incomplete else "done", weather.summary(guide))
    return {
        "weather": forecast,
        "weather_guide": guide,
        "indoor_priority_dates": [date for date, info in guide.items() if info["indoor"]],
    }


def dispatch(state: PlanningState, runtime: Runtime):
    runtime.context.announce(state["roles"])
    return {}


def generation_dispatch(state: PlanningState, runtime: Runtime):
    roles = runtime.context.generation_roles(state["trip"])
    runtime.context.announce(roles)
    return {"roles": roles}


def specialist(role):
    def consult(state: PlanningState, runtime: Runtime):
        advice = runtime.context.consult(role, scoped(state, role))
        return {"advice": {role: advice}}

    return consult


def compose(state: PlanningState, runtime: Runtime):
    attempt = state.get("attempt", 0) + 1
    context = scoped(state, "planner")
    if "feedback" in state:
        context["feedback"] = state["feedback"]
    context["advice"] = {
        role: state["advice"][role] for role in state["roles"] if state["advice"][role]
    }
    try:
        draft = runtime.context.draft(context)
        if (
            "revision" not in state
            and "feedback" in state
            and "days" not in draft
            and "updates" in draft
        ):
            draft = domain.restore_generation(draft, state["draft"], state["trip"]["duration"])
        return {"draft": draft, "attempt": attempt, "issue": ""}
    except ValueError as exc:
        return {"draft": None, "attempt": attempt, "issue": str(exc)[:450]}


def resolve_stops(state: PlanningState, runtime: Runtime):
    team = runtime.context
    try:
        team.catalog["tickets"] = state["tickets"]
        adjustments = []
        prepared = domain.prepare_days(
            state["draft"],
            state,
            team.catalog,
            adjustments=None if state.get("timing_only") else adjustments,
            verify=team.verify_place,
        )
        before = {(d["day"], m["meal_type"]): m["time"] for d in prepared[0] for m in d["meals"]}
        for a in adjustments:
            before[a["day"], a["meal_type"]] = a["from"]
        notes = itinerary.Itinerary(team, state, prepared[0], prepared[1]).apply()
        changes = [
            {"day": d["day"], "meal_type": m["meal_type"], "from": old, "to": m["time"]}
            for d in prepared[0]
            for m in d["meals"]
            if (old := before[d["day"], m["meal_type"]]) != m["time"]
        ]
        return {"prepared": prepared, "walk_notes": notes, "meal_adjustments": changes}
    except ValueError as exc:
        return {"issue": str(exc)[:450]}


def rules(state: PlanningState, runtime: Runtime):
    team = runtime.context
    try:
        proposal = domain.review(state["draft"], state, team.catalog, prepared=state["prepared"])
        if state["walk_notes"]:
            proposal["checks"]["items"].append(
                dict(
                    id="walk_gaps",
                    label="步行时间不足",
                    status="unverified",
                    detail="。".join(state["walk_notes"][:5]),
                )
            )
        for d in proposal["days"]:
            for leg in d["travel_legs"]:
                if d["day"] in proposal["changed_days"] and team.model.model != "demo":
                    note = fares.connection_note(d, leg)
                    if note:
                        proposal["checks"]["items"].append(
                            dict(
                                id="connection_" + leg["phase"],
                                label=leg["phase"] + "接驳要求",
                                status="unverified",
                                detail=note,
                            )
                        )
                if (q := leg.get("fare")) and q.get("status") == "unknown":
                    proposal["checks"]["items"].append(
                        dict(
                            id="fare_" + leg["phase"],
                            label=leg["phase"] + "票价待查",
                            status="unverified",
                            detail="未获取可用票价，交通金额仅作为预算预留。",
                        )
                    )
        constraints.validate(proposal, state)
        if state["meal_adjustments"]:
            edits = "、".join(
                f"第{m['day']}天{m['meal_type']} {m['from']} → {m['to']}"
                for m in state["meal_adjustments"]
            )
            proposal["checks"]["items"].append(
                dict(
                    id="meal_repair",
                    label="用餐时间已调整",
                    status="warning",
                    detail="为避开活动或留出步行时间，已调整" + edits + "。",
                )
            )
        target = constraints.budget_check(
            state["trip"], proposal["days"], proposal["checks"]["estimated_cost"]
        )
        proposal["checks"]["items"].append(target)
        if (
            target["status"] == "warning"
            and constraints.spend_target_requested(state, online=team.model.model != "demo")
            and state["attempt"] < 3
        ):
            return {
                "issue": target["detail"] + "按消费目标优先改善体验或房型，避免虚构报价及无关消费。"
            }
        if team.recall:
            constraints.diet_reminder(proposal, team.recall.hints)
        team.report(
            "rules",
            "done",
            f"日期、活动和预算检查通过，全员估算 {proposal['checks']['estimated_cost']} 元",
        )
        return {"proposal": proposal}
    except ValueError as exc:
        return {"issue": str(exc)[:450]}


def weather_review(state: PlanningState, runtime: Runtime):
    team = runtime.context
    proposal = state["proposal"]
    places = weather.outdoor_places(proposal["days"])
    try:
        exposed = weather.review(proposal, state, places, demo=team.model.model == "demo")
    except ValueError as exc:
        return {"issue": str(exc)[:450]}
    if exposed:
        affected = "、".join(f"第{item['day']}天" for item in exposed)
        team.report("weather", "warning", f"{affected}有受天气影响的露天项目，请核对备选方案")
    checks = dict(
        proposal["checks"],
        weather_exposure=exposed,
        weather_alternatives=weather.alternatives(proposal["days"], state["weather_guide"]),
    )
    repeated = [
        f"第{item['day']}天的{place}"
        for item in checks["weather_alternatives"]
        for place in item["also_scheduled"]
    ]
    if repeated:
        checks["items"] = [
            *checks["items"],
            dict(
                id="backup_overlap",
                status="unverified",
                label="备选与主行程有相同地点",
                detail="、".join(repeated)
                + "也出现在备选里。启用备选时请合并参观时段，或另选室内地点。",
            ),
        ]
    if any(item["level"] == "alert" for item in exposed):
        checks["items"] = [
            *checks["items"],
            dict(
                id="weather_alert",
                status="unverified",
                label="天气影响待确认",
                detail="天气风险较高，当天请先确认预报和场馆状态。风险持续时采用室内备选或取消露天活动。",
            ),
        ]
    return {
        "proposal": dict(proposal, checks=checks),
        "outdoor_places": places,
    }


def venue_review(state: PlanningState, runtime: Runtime):
    team = runtime.context
    proposal = state["proposal"]
    checks = dict(proposal["checks"], items=proposal["checks"]["items"].copy())
    result = dict(proposal, checks=checks)
    try:
        conflicts = venues.check(result, state, team.city)
    except ValueError as exc:
        return {"issue": str(exc)[:450]}
    if conflicts:
        team.report("venues", "warning", "。".join(conflicts))
    if team.city.issue and team.city.key:
        team.report("venues", "warning", team.city.issue)
    if not conflicts:
        team.report("venues", "done", "已比对收录的闭馆公告，实际开放与预约仍需核实")
    return {"proposal": result}


def audit(state: PlanningState, runtime: Runtime):
    context = scoped(state, "reviewer")
    try:
        runtime.context.audit(context)
        return {}
    except ValueError as exc:
        return {"issue": str(exc)[:450]}


def repair(state: PlanningState, runtime: Runtime):
    issue = constraints.feedback(state["draft"], state, state["issue"])
    runtime.context.report("supervisor", "warning", "需要修正 · " + issue)
    target = constraints.spend_target_requested(state, online=runtime.context.model.model != "demo")
    # Complex, repairable checks often surface one issue per draft with real
    # models (arrival timing, then budget, then a missing weather backup).
    # Keep the ordinary two-draft bound, but allow one extra repair for these
    # concrete, actionable problems. Terminal errors (invented places, bad
    # structured output) and the audit-only case still stop after two drafts.
    repairable = any(
        marker in issue
        for marker in ("无法赶上", "天气备选", "超出", "跨日期重复", "匹配到多个候选")
    )
    maximum = 3 if target or repairable else 2
    if state["attempt"] >= maximum:
        raise GatewayError(("三次" if maximum == 3 else "两次") + "规划均未通过审查：" + issue)
    return {"feedback": {"issue": issue, "previous_draft": state["draft"]}}


def finish(state: PlanningState, runtime: Runtime):
    result = runtime.context.finish(state)
    return {"result": result}


def generation_research(supervisor_type, specialists):
    """Research starts as soon as the forecast arrives, independently of the needs summary."""
    research = StateGraph(
        PlanningState, context_schema=supervisor_type, output_schema=ResearchResult
    )
    research.add_node(weather_analysis)
    research.add_node(generation_dispatch)
    research.add_edge(START, "weather_analysis")
    research.add_edge("weather_analysis", "generation_dispatch")
    research.add_conditional_edges("generation_dispatch", lambda s: s["roles"], list(specialists))
    for role in specialists:
        research.add_node(role, specialist(role))
        research.add_edge(role, END)
    return research.compile(name="generation_research")


def build_workflow(supervisor_type, specialists):
    graph = StateGraph(PlanningState, context_schema=supervisor_type)
    for node in (
        prepare,
        ticket_prices,
        fare_search,
        needs,
        weather_analysis,
        dispatch,
        compose,
        resolve_stops,
        rules,
        weather_review,
        venue_review,
        audit,
        repair,
        finish,
    ):
        graph.add_node(node)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "needs")
    graph.add_edge("prepare", "ticket_prices")
    graph.add_edge("prepare", "fare_search")
    graph.add_node("research", generation_research(supervisor_type, specialists))
    graph.add_conditional_edges(
        "prepare",
        lambda s: "weather_analysis" if "revision" in s else "research",
        ["weather_analysis", "research"],
    )
    graph.add_edge(["needs", "ticket_prices", "fare_search", "research"], "compose")
    graph.add_edge(["needs", "ticket_prices", "fare_search", "weather_analysis"], "dispatch")

    # Revision roles depend on the needs analysis. A timing-only edit skips all specialists.
    for role in specialists:
        graph.add_node(role, specialist(role))
        graph.add_edge(role, "compose")
    graph.add_conditional_edges(
        "dispatch", lambda s: s["roles"] or ["compose"], [*specialists, "compose"]
    )

    for source, target in (
        ("compose", "resolve_stops"),
        ("resolve_stops", "rules"),
        ("rules", "weather_review"),
        ("weather_review", "venue_review"),
        ("venue_review", "audit"),
        ("audit", "finish"),
    ):
        graph.add_conditional_edges(
            source, lambda s: "error" if s["issue"] else "ok", {"error": "repair", "ok": target}
        )
    graph.add_edge("repair", "compose")
    graph.add_edge("finish", END)
    return graph.compile(name="trip_planner")
