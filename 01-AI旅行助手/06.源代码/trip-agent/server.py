"""Small same-origin DeepSeek proxy for the Trip Agent course demo."""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo


WEB = Path(__file__).with_name("web")
KEY_FILE = os.environ.get("TRIP_AGENT_KEY_FILE", "")
MODEL = os.environ.get("TRIP_AGENT_MODEL", "deepseek-flash")
API_URL = "https://api.deepseek.com/chat/completions"
MAX_BODY = 200_000
MAX_OUTPUT = 32_000
MODEL_TIMEOUT = float(os.environ.get("TRIP_AGENT_MODEL_TIMEOUT", "45"))
MODEL_BUDGET = float(os.environ.get("TRIP_AGENT_MODEL_BUDGET", "90"))
MODEL_THINKING = os.environ.get("TRIP_AGENT_THINKING", "disabled").strip().lower()
if MODEL_THINKING not in ("enabled", "disabled"):
    MODEL_THINKING = "disabled"
MEAL_MINUTES = 60
RATE_WINDOW = 60
RATE_LIMITS = {"generate": 8, "revise": 12, "map": 30, "weather": 30}
_calls: dict[tuple[str, str], list[float]] = {}
_lock = threading.Lock()
_model_slots = threading.BoundedSemaphore(2)
_aux_slots = threading.BoundedSemaphore(4)
_map_cache: dict[str, dict] = {}
_weather_cache: dict[str, tuple[float, dict]] = {}


class ModelRetryable(RuntimeError):
    """A model call or its JSON output failed in a way worth retrying."""


class ModelFatal(RuntimeError):
    """A model configuration or authorization error; retrying will not help."""


def coordinate(value: object, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError("地点坐标不正确")
    return round(float(value), 6)


def key() -> str:
    if not KEY_FILE:
        raise ValueError("服务器未配置 DeepSeek 密钥路径")
    value = Path(KEY_FILE).read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError("DeepSeek 密钥为空")
    return value


def text(value: object, maximum: int, name: str, required: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name}格式不正确")
    result = value.strip()
    if (required and not result) or len(result) > maximum:
        raise ValueError(f"{name}长度不正确")
    return result


def integer(value: object, minimum: int, maximum: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name}应为 {minimum}–{maximum}")
    return value


def clock_minutes(value: str) -> int:
    return int(value[:2]) * 60 + int(value[3:])


def trip_dates(start_raw: object, end_raw: object, allow_past: bool = False) -> tuple[str, str, int]:
    start_text = text(start_raw, 10, "出发日期")
    end_text = text(end_raw, 10, "结束日期")
    try:
        start, end = date.fromisoformat(start_text), date.fromisoformat(end_text)
    except ValueError as error:
        raise ValueError("日期应为 YYYY-MM-DD") from error
    if start.isoformat() != start_text or end.isoformat() != end_text:
        raise ValueError("日期应为 YYYY-MM-DD")
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if (start < today and not allow_past) or start > today + timedelta(days=365):
        raise ValueError("出发日期应在今天至一年内")
    duration = (end - start).days + 1
    if not 1 <= duration <= 10:
        raise ValueError("旅行日期范围应为 1–10 天，包含结束日期")
    return start_text, end_text, duration


def clean_day(raw: object, expected: int, complete: bool = False, overnight: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("行程日期格式不正确")
    day = integer(raw.get("day"), expected, expected, "日期")
    title = text(raw.get("title"), 60, "每日标题")
    transport = integer(raw.get("transport_cost"), 0, 20_000, "市内交通费用")
    activities = raw.get("activities")
    if not isinstance(activities, list) or not 1 <= len(activities) <= 6:
        raise ValueError("每天应包含 1–6 项活动")
    cleaned = []
    for item in activities:
        if not isinstance(item, dict):
            raise ValueError("活动格式不正确")
        at = text(item.get("time"), 5, "活动时间")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
            raise ValueError("活动时间应为 HH:MM")
        cleaned.append({
            "time": at,
            "place": text(item.get("place"), 90, "活动地点"),
            "description": text(item.get("description"), 180, "活动说明"),
            "cost": integer(item.get("cost"), 0, 20_000, "活动费用"),
            "category": text(item.get("category", "体验"), 20, "活动类别"),
            "duration_minutes": integer(item.get("duration_minutes", 60), 30, 240, "活动时长"),
        })
    cleaned.sort(key=lambda a: a["time"])
    for earlier, later in zip(cleaned, cleaned[1:]):
        start = int(earlier["time"][:2]) * 60 + int(earlier["time"][3:])
        end = int(later["time"][:2]) * 60 + int(later["time"][3:])
        if start + earlier["duration_minutes"] > end:
            raise ValueError(f"第 {day} 天活动时间冲突：{earlier['place']} 与 {later['place']}")
    for activity in cleaned:
        if clock_minutes(activity["time"]) + activity["duration_minutes"] > 24 * 60:
            raise ValueError(f"第 {day} 天活动跨越午夜：{activity['place']}")
    if len({a["place"] for a in cleaned}) != len(cleaned):
        raise ValueError(f"第 {day} 天有重复地点")
    meals = raw.get("meals", [] if not complete else None)
    if not isinstance(meals, list) or len(meals) > 3 or (complete and not meals):
        raise ValueError(f"第 {day} 天应安排 1–3 餐")
    clean_meals = []
    for meal in meals:
        if not isinstance(meal, dict):
            raise ValueError("餐饮格式不正确")
        meal_type = text(meal.get("meal_type"), 10, "餐别")
        at = text(meal.get("time"), 5, "用餐时间")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
            raise ValueError("用餐时间应为 HH:MM")
        clean_meals.append({"meal_type": meal_type, "time": at,
            "place": text(meal.get("place"), 90, "用餐地点"),
            "description": text(meal.get("description"), 180, "餐饮说明"),
            "cost": integer(meal.get("cost"), 0, 20_000, "餐饮费用")})
    if len({m["meal_type"] for m in clean_meals}) != len(clean_meals):
        raise ValueError(f"第 {day} 天有重复餐别")
    for meal in clean_meals:
        if clock_minutes(meal["time"]) + MEAL_MINUTES > 24 * 60:
            raise ValueError(f"第 {day} 天用餐时间过晚，跨越午夜：{meal['meal_type']}")
    ordered_meals = sorted(clean_meals, key=lambda m: clock_minutes(m["time"]))
    for earlier, later in zip(ordered_meals, ordered_meals[1:]):
        if clock_minutes(earlier["time"]) + MEAL_MINUTES > clock_minutes(later["time"]):
            raise ValueError(f"第 {day} 天用餐时间冲突：{earlier['meal_type']} 与 {later['meal_type']}")
    for activity in cleaned:
        activity_start = clock_minutes(activity["time"])
        activity_end = activity_start + activity["duration_minutes"]
        for meal in clean_meals:
            meal_start = clock_minutes(meal["time"])
            if activity_start < meal_start + MEAL_MINUTES and meal_start < activity_end:
                raise ValueError(f"第 {day} 天活动「{activity['place']}」与{meal['meal_type']}时间冲突")
    lodging = raw.get("lodging")
    if lodging is not None:
        if not isinstance(lodging, dict):
            raise ValueError("住宿格式不正确")
        lodging = {"name": text(lodging.get("name"), 90, "住宿建议"),
            "area": text(lodging.get("area"), 80, "住宿区域"),
            "description": text(lodging.get("description"), 180, "住宿说明"),
            "cost": integer(lodging.get("cost"), 0, 30_000, "住宿费用")}
    if complete and overnight and lodging is None:
        raise ValueError(f"第 {day} 天缺少住宿安排")
    if complete and not overnight and lodging is not None:
        raise ValueError(f"第 {day} 天为返程日，住宿应为空")
    legs = raw.get("travel_legs", [] if not complete else None)
    if not isinstance(legs, list) or len(legs) > 2:
        raise ValueError("往返交通格式不正确")
    clean_legs = []
    for leg in legs:
        if not isinstance(leg, dict):
            raise ValueError("往返交通格式不正确")
        clean_legs.append({"phase": text(leg.get("phase"), 12, "交通阶段"),
            "mode": text(leg.get("mode"), 30, "交通方式"),
            "from": text(leg.get("from"), 60, "交通起点"),
            "to": text(leg.get("to"), 60, "交通终点"),
            "description": text(leg.get("description"), 180, "交通说明"),
            "cost": integer(leg.get("cost"), 0, 50_000, "往返交通费用"),
            "duration_minutes": integer(leg.get("duration_minutes"), 0, 3_000, "交通时长")})
    return {"day": day, "title": title, "transport_cost": transport,
        "transport_plan": text(raw.get("transport_plan", "市内交通方式待确认"), 180, "市内交通方案"),
        "activities": cleaned, "meals": clean_meals, "lodging": lodging, "travel_legs": clean_legs}


def estimated_cost(days: list[dict]) -> int:
    return sum(day["transport_cost"] + sum(item["cost"] for item in day["activities"])
        + sum(meal["cost"] for meal in day.get("meals", []))
        + (day.get("lodging") or {}).get("cost", 0)
        + sum(leg["cost"] for leg in day.get("travel_legs", [])) for day in days)


def check_budget(days: list[dict], budget: int, maximum: int | None = None) -> dict:
    total = estimated_cost(days)
    if total <= 0:
        raise ValueError("全部费用估算为 0，缺少可用的预算估算")
    if total > budget:
        raise ValueError(f"行程总估算 {total} 元超过预算 {budget} 元")
    if maximum is not None and total > maximum:
        raise ValueError(f"行程总估算从 {maximum} 元增加到 {total} 元")
    return {"estimated_cost": total, "budget": budget, "within_budget": True,
            "cost_not_increased": maximum is None or total <= maximum}


def check_travel_legs(days: list[dict], origin: str, destination: str, duration: int) -> None:
    """Validate cross-city leg direction, phase placement and required first/last legs."""
    def same_place(value: str, city: str) -> bool:
        # Models often return station names such as "上海虹桥站" / "成都东站".
        normalized_city = re.sub(r"市$", "", city.strip())
        return normalized_city in value or value in normalized_city

    if origin != destination:
        if not any(leg["phase"] == "去程" for leg in days[0]["travel_legs"]):
            raise ValueError("缺少去程交通安排")
        if not any(leg["phase"] == "返程" for leg in days[-1]["travel_legs"]):
            raise ValueError("缺少返程交通安排")
    for n, day in enumerate(days, 1):
        for leg in day["travel_legs"]:
            if leg["phase"] == "去程":
                if n != 1:
                    raise ValueError(f"第 {n} 天不应安排去程")
                if not same_place(leg["from"], origin) or not same_place(leg["to"], destination):
                    raise ValueError(f"去程起终点应为 {origin}→{destination}，不能是 {leg['from']}→{leg['to']}")
            elif leg["phase"] == "返程":
                if n != duration:
                    raise ValueError(f"第 {n} 天不应安排返程")
                if not same_place(leg["from"], destination) or not same_place(leg["to"], origin):
                    raise ValueError(f"返程起终点应为 {destination}→{origin}，不能是 {leg['from']}→{leg['to']}")
            else:
                raise ValueError(f"第 {n} 天交通阶段应为去程或返程")


def build_check_items(days: list[dict], budget: int, estimated: int, *, origin: str, destination: str,
                      duration: int, complete_plan: bool = True, protected: set[int] | None = None,
                      changed_days: list[int] | None = None, keep_cost: bool = False,
                      previous_cost: int | None = None) -> list[dict]:
    """Human-readable, structured validation results shown before a revision is applied."""
    items: list[dict] = []
    if protected is not None:
        items.append({"id": "scope", "label": "仅修改允许日期，受保护日期不变", "status": "passed",
            "detail": f"受保护：{'、'.join(f'第 {n} 天' for n in sorted(protected)) or '无'}；"
                      f"实际变更：{'、'.join(f'第 {n} 天' for n in changed_days or []) or '无'}"})
    if complete_plan:
        items.extend([
            {"id": "structure", "label": "天数与每日食宿、往返交通齐全", "status": "passed",
             "detail": f"共 {duration} 天；每日 1–3 餐、每晚住宿（返程日除外）、首尾日去返程齐全"},
            {"id": "timeline", "label": "活动与用餐时间不重叠且不跨午夜", "status": "passed",
             "detail": f"按活动开始时间 + 时长检查；用餐按 {MEAL_MINUTES} 分钟预留检查"},
            {"id": "travel_legs", "label": "往返交通方向与日期正确", "status": "passed",
             "detail": f"去程 {origin}→{destination} 在第 1 天；返程 {destination}→{origin} 在第 {duration} 天"},
        ])
    budget_detail = f"估算 ¥{estimated} ≤ 预算 ¥{budget}"
    if keep_cost and previous_cost is not None:
        budget_detail += f"；且不高于调整前 ¥{previous_cost}"
    items.append({"id": "budget", "label": "总费用估算不超过全程预算" + ("且未增加" if keep_cost else ""),
                  "status": "passed", "detail": budget_detail})
    items.append({"id": "price_verification", "label": "实时票价、房价与开放时间核验", "status": "unverified",
                  "detail": "未接入实时票务/酒店/开放时间接口；所有金额和开放信息为规划估算，出行前请自行核对。"})
    return items


def changed_fields(old_day: dict, new_day: dict) -> list[dict]:
    labels = {"title": "每日标题", "transport_cost": "市内交通费用", "transport_plan": "市内交通安排",
              "activities": "景点与活动", "meals": "餐饮", "lodging": "住宿", "travel_legs": "往返交通"}
    return [{"field": field, "label": label} for field, label in labels.items()
            if old_day.get(field) != new_day.get(field)]


SYSTEM = """你是中文旅行行程规划助手。只输出一个有效 JSON 对象，不要 Markdown。
行程是供规划参考的建议，绝不声称已查询实时票价、房价、车次、开放时间或道路状况。不要编造酒店房源、车次号或航班号；住宿建议可以写区域或常见酒店类型。
所有 cost 都是人民币全体旅客合计粗略估算，必须包含景点活动、每日餐饮、住宿、市内交通和往返交通，且不能重复计算。
活动 cost 只含门票或体验，不含餐饮；meals 中单列用餐。住宿安排在每个过夜日，返程日 lodging 为 null。travel_legs 用于跨城去程和返程，若出发地与目的地相同可为空。
每天安排 1–4 项活动和 1–3 餐，地点尽量真实且相近。活动之间、活动与用餐之间不得重叠（每餐按 60 分钟预留），活动不得跨越午夜。
去程和返程的 from/to 必须与用户给定的出发地、目的地一致，且分别只安排在第 1 天和最后一天。"""


def deepseek(messages: list[dict], timeout: float | None = None) -> dict:
    payload = json.dumps({
        "model": MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "max_tokens": MAX_OUTPUT,
        "stream": False,
        "thinking": {"type": MODEL_THINKING},
    }, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(API_URL, data=payload, headers={
        "Authorization": f"Bearer {key()}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout or MODEL_TIMEOUT) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (401, 402, 403):
            raise ModelFatal("DeepSeek 密钥或账户不可用") from error
        if error.code == 429:
            raise ModelRetryable("DeepSeek 请求过于频繁，请稍后重试") from error
        if error.code >= 500 or error.code == 408:
            raise ModelRetryable(f"DeepSeek 返回 HTTP {error.code}，请稍后重试") from error
        raise ModelFatal(f"DeepSeek 返回 HTTP {error.code}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ModelRetryable("连接 DeepSeek 超时或失败，请重试") from error
    usage = answer.get("usage") or {}
    if usage:
        print(f"DeepSeek usage prompt={usage.get('prompt_tokens')} completion={usage.get('completion_tokens')}", flush=True)
    choices = answer.get("choices") or []
    if not choices:
        raise ModelRetryable("DeepSeek 响应不完整，请重试")
    if choices[0].get("finish_reason") == "length":
        raise ModelRetryable("DeepSeek 响应被截断，请重试")
    content = (choices[0].get("message") or {}).get("content") or ""
    if not content.strip():
        raise ModelRetryable("DeepSeek 返回了空内容，请重试")
    try:
        result = json.loads(content)
    except json.JSONDecodeError as error:
        raise ModelRetryable("DeepSeek 返回的 JSON 无法解析，请重试") from error
    if not isinstance(result, dict):
        raise ModelRetryable("DeepSeek 返回格式不正确，请重试")
    return result


SUMMARY_TOTAL_CLAIM = re.compile(r"(?:合计|总计|总共|总花费|总费用|总估算|一共)([^。；\n]{0,12}?)(\d[\d,]{2,6})\s*元")


def validate_summary_total(summary: str, total: int) -> None:
    """A model-written total in prose must agree with the structured cost sum."""
    for match in SUMMARY_TOTAL_CLAIM.finditer(summary):
        between = match.group(1)
        following = summary[match.end():match.end() + 3]
        if any(word in between or word in following for word in ("预算", "控制在", "以内", "不超过", "上限")):
            continue
        claimed = int(match.group(2).replace(",", ""))
        if abs(claimed - total) > max(50, round(total * 0.01)):
            raise ValueError(f"规划说明里的合计 {claimed} 元与分项计算的 {total} 元不一致")


def generate(data: dict) -> dict:
    origin = text(data.get("origin"), 40, "出发城市")
    destination = text(data.get("destination"), 40, "目的地")
    start_date, end_date, duration = trip_dates(data.get("start_date"), data.get("end_date"))
    if data.get("duration") != duration:
        raise ValueError("日期范围与旅行天数不一致")
    party_size = integer(data.get("party_size"), 1, 12, "出行人数")
    budget = integer(data.get("budget"), 100, 100_000, "预算")
    preferences = text(data.get("preferences", ""), 200, "旅行偏好", required=False)
    custom_requirements = text(data.get("custom_requirements", ""), 300, "自定义要求", required=False)
    prompt = (f"请为从{origin}出发、前往{destination}、{start_date}至{end_date}共{duration}天、{party_size}人、"
              f"全员总预算人民币{budget}元、偏好{preferences or '随心探索'}生成完整旅行计划。额外要求：{custom_requirements or '无'}。"
              "预算是所有人全程费用上限，必须同时覆盖景点活动、每日餐饮、住宿、市内交通、往返交通。"
              "只输出 JSON，结构如下："
              '{"days":[{"day":1,"title":"...","transport_cost":60,"transport_plan":"地铁与步行，费用为全员估算",'
              '"activities":[{"time":"09:30","place":"...","description":"...","cost":0,"category":"景点","duration_minutes":90}],'
              '"meals":[{"meal_type":"午餐","time":"12:30","place":"...","description":"...","cost":100}],'
              '"lodging":{"name":"市中心经济型酒店","area":"...","description":"建议住在地铁站附近，具体房源待核实","cost":300},'
              '"travel_legs":[{"phase":"去程","mode":"高铁","from":"...","to":"...","description":"建议预留车程，实际班次待查","cost":400,"duration_minutes":180}]}],'
              '"summary":"一句话说明规划思路（不要写金额数字，费用以结构化字段为准）"}。'
              f"days 必须恰好有 {duration} 项，day 从 1 连续编号。第1天安排去程，最后1天安排返程；"
              "如果出发城市与目的地相同，往返交通可为空。除最后一天外，每天必须有 lodging；最后一天 lodging 必须为 null。"
              f"所有 cost 和 transport_cost 均为 {party_size} 人合计，且费用总和不得超过 {budget} 元。"
              "活动与用餐时间不得重叠（每餐至少预留 60 分钟）；活动不得跨越午夜。"
              f"去程 travel_legs 的 from 必须是「{origin}」、to 必须是「{destination}」，只放在第 1 天；"
              f"返程 from 必须是「{destination}」、to 必须是「{origin}」，只放在最后一天。"
              "不要提供未经核实的具体酒店房价、车票价或车次，把金额写成规划估算。"
              "summary 只概括路线与节奏，不要写总花费或分项金额，避免文字与结构化费用不一致。")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    deadline = time.monotonic() + MODEL_BUDGET
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 2:
            raise RuntimeError("DeepSeek 生成超时，请稍后重试")
        try:
            result = deepseek(messages, timeout=max(2.0, min(MODEL_TIMEOUT, remaining)))
            raw_days = result.get("days")
            if not isinstance(raw_days, list) or len(raw_days) != duration:
                raise ValueError("返回的日期数量与请求不符")
            days = [clean_day(raw, n, complete=True, overnight=n < duration) for n, raw in enumerate(raw_days, 1)]
            check_travel_legs(days, origin, destination, duration)
            checks = check_budget(days, budget)
            checks["items"] = build_check_items(days, budget, checks["estimated_cost"], origin=origin,
                destination=destination, duration=duration, complete_plan=True)
            summary = text(result.get("summary", "已根据偏好生成行程"), 160, "规划说明")
            validate_summary_total(summary, checks["estimated_cost"])
            return {"days": days, "summary": summary, "checks": checks, "model": MODEL}
        except ModelFatal:
            raise
        except ModelRetryable as error:
            if attempt:
                raise
            messages.append({"role": "user", "content": "上一次响应未成功解析或连接中断。请重新输出完整、有效的 JSON，包含 days 与 summary。"})
        except ValueError as error:
            if attempt:
                raise RuntimeError(f"AI 行程未通过约束检查：{error}") from error
            messages.append({"role": "user", "content": f"上一次 JSON 未通过校验：{error}。请重新输出完整 JSON，补齐每日餐饮、过夜住宿、往返交通、检查时间与往返方向并修正预算。"})
    raise RuntimeError("DeepSeek 生成失败，请稍后重试")


def referenced_days(instruction: str, duration: int, start_date: str | None = None) -> set[int]:
    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    numbers = {int(s) if s.isdigit() else digits[s] for s in re.findall(r"第\s*([一二三四五六七八九十\d]+)\s*天", instruction) if s.isdigit() or s in digits}
    if start_date:
        start = date.fromisoformat(start_date)
        for n in range(1, duration + 1):
            day = start + timedelta(days=n - 1)
            if day.isoformat() in instruction or re.search(rf"(?<!\d)0?{day.month}\s*月\s*0?{day.day}\s*日", instruction):
                numbers.add(n)
    return {n for n in numbers if 1 <= n <= duration}


def protected_days_in(instruction: str, duration: int, start_date: str | None = None) -> set[int]:
    protected = set()
    protection = re.compile(r"保留|保持原样|保持不变|不要改|不要动|别改|别动|不修改|不变|原样")
    whole_instruction_days = referenced_days(instruction, duration, start_date)
    for clause in re.split(r"[，,。；;]", instruction):
        if not protection.search(clause):
            continue
        mentioned = referenced_days(clause, duration, start_date)
        if mentioned:
            protected.update(mentioned)
        elif re.search(r"其他|其余|别的|剩余", clause):
            protected.update(set(range(1, duration + 1)) - whole_instruction_days)
    return protected


KEEP_COST_PATTERN = re.compile(
    r"(?:花费|费用|成本|预算|总价|总费用)(?:不能|不要|不再|别|不)(?:增加|提高|上涨|变多|涨)"
    r"|(?:花费|费用|成本|预算|总价|总费用)不变|保持(?:预算|费用|总价)不变")


def wants_keep_cost(instruction: str) -> bool:
    return bool(KEEP_COST_PATTERN.search(instruction))


def revise(data: dict) -> dict:
    trip = data.get("trip")
    if not isinstance(trip, dict):
        raise ValueError("行程格式不正确")
    destination = text(trip.get("destination"), 40, "目的地")
    origin = text(trip.get("origin", destination), 40, "出发城市")
    complete_plan = trip.get("complete_plan", False)
    if not isinstance(complete_plan, bool):
        raise ValueError("行程类型格式不正确")
    duration = integer(trip.get("duration"), 1, 10, "旅行天数")
    party_size = integer(trip.get("party_size", 1), 1, 12, "出行人数")
    start_date = trip.get("start_date")
    if start_date is not None:
        start_date = text(start_date, 10, "出发日期")
        try:
            date.fromisoformat(start_date)
        except ValueError as error:
            raise ValueError("出发日期格式不正确") from error
    budget = integer(trip.get("budget"), 100, 100_000, "预算")
    raw_days = trip.get("days")
    if not isinstance(raw_days, list) or len(raw_days) != duration:
        raise ValueError("现有行程日期数量不正确")
    days = [clean_day(raw, n, complete=complete_plan, overnight=n < duration) for n, raw in enumerate(raw_days, 1)]
    instruction = text(data.get("instruction"), 300, "调整要求")
    raw_protected = data.get("protected_days", [])
    if not isinstance(raw_protected, list) or len(raw_protected) > duration:
        raise ValueError("保护日期格式不正确")
    protected = set()
    for item in raw_protected:
        protected.add(integer(item, 1, duration, "保护日期"))
    protected.update(protected_days_in(instruction, duration, start_date))
    targets = referenced_days(instruction, duration, start_date) - protected
    if len(protected) == duration:
        raise ValueError("所有日期都已保护，请先解除至少一天的保护")
    keep_cost = data.get("keep_cost", False)
    if not isinstance(keep_cost, bool):
        raise ValueError("费用约束格式不正确")
    keep_cost = keep_cost or wants_keep_cost(instruction)
    before_total = estimated_cost(days)
    instruction_context = f"只修改第 {','.join(map(str, sorted(targets)))} 天。" if targets else "可根据要求修改相关日期。"
    instruction_context += f"第 {','.join(map(str, sorted(protected)))} 天必须保持完全不变。" if protected else ""
    instruction_context += f"修改后全程总费用不得超过当前 {before_total} 元。" if keep_cost else ""
    prompt = (f"现有从{origin}到{destination}的{duration}日行程，出发日期{start_date or '未指定'}，{party_size}人，总预算人民币{budget}元。"
              f"用户要求：{instruction}。{instruction_context}"
              "请根据用户要求只返回需要改变的日期，未改变的日期不要放进 updates。"
              "请尽量保持原地点、预算和其余日期不变，遵守用户明确的保留条件。"
              f"所有费用均是 {party_size} 人合计估算，必须包含景点活动、餐饮、住宿、市内及往返交通；不得声称是实时价格。"
              "每日活动与用餐时间不得重叠（每餐按 60 分钟预留），活动不得跨午夜；去程与返程的 from/to 必须与出发地、目的地一致。"
              "每个 updates 项必须包含该日期完整的 activities、meals、lodging、transport_cost、transport_plan、travel_legs，保留未要求变更的细节。"
              "只输出 JSON："
              '{"updates":[{"day":2,"title":"...","transport_cost":30,"transport_plan":"地铁与步行",'
              '"activities":[{"time":"10:30","place":"...","description":"...","cost":0,"category":"景点","duration_minutes":90}],'
              '"meals":[{"meal_type":"午餐","time":"12:30","place":"...","description":"...","cost":100}],'
              '"lodging":null,"travel_legs":[]}],"summary":"一句话说明改动"}。'
              "现有行程 JSON：" + json.dumps(days, ensure_ascii=False))
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    deadline = time.monotonic() + MODEL_BUDGET
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 2:
            raise RuntimeError("DeepSeek 调整超时，请稍后重试")
        try:
            result = deepseek(messages, timeout=max(2.0, min(MODEL_TIMEOUT, remaining)))
            updates = result.get("updates")
            if not isinstance(updates, list) or not updates or len(updates) > duration:
                raise ValueError("没有返回可用的行程修改")
            patched = list(days)
            touched: set[int] = set()
            for raw in updates:
                if not isinstance(raw, dict) or isinstance(raw.get("day"), bool) or not isinstance(raw.get("day"), int):
                    raise ValueError("修改日期无效")
                n = raw["day"]
                if n in touched or not 1 <= n <= duration or n in protected or (targets and n not in targets):
                    raise ValueError("修改了未指定或已保护的日期")
                patched[n - 1] = clean_day(raw, n, complete=complete_plan, overnight=n < duration)
                touched.add(n)
            if complete_plan:
                check_travel_legs(patched, origin, destination, duration)
            if patched == days:
                raise ValueError("行程没有实际变化")
            changed = [n for n in range(1, duration + 1) if patched[n - 1] != days[n - 1]]
            changes = [{"day": n, "fields": changed_fields(days[n - 1], patched[n - 1])} for n in changed]
            checks = check_budget(patched, budget, before_total if keep_cost else None)
            checks["protected_days_unchanged"] = all(patched[n - 1] == days[n - 1] for n in protected)
            checks["protected_days"] = sorted(protected)
            checks["previous_estimated_cost"] = before_total
            checks["items"] = build_check_items(patched, budget, checks["estimated_cost"], origin=origin,
                destination=destination, duration=duration, complete_plan=complete_plan,
                protected=protected, changed_days=changed, keep_cost=keep_cost, previous_cost=before_total)
            summary = text(result.get("summary", "已调整行程"), 160, "调整说明")
            return {"days": patched, "changed_days": changed, "changes": changes,
                    "summary": summary, "checks": checks, "model": MODEL}
        except ModelFatal:
            raise
        except ModelRetryable as error:
            if attempt:
                raise
            messages.append({"role": "user", "content": "上一次响应未成功解析或连接中断。请重新输出完整、有效的 JSON，包含 updates 与 summary。"})
        except ValueError as error:
            if attempt:
                raise RuntimeError(f"AI 修改未通过约束检查：{error}") from error
            messages.append({"role": "user", "content": f"上一次 JSON 未通过校验：{error}。请保留受保护日期，并重新输出完整 JSON。"})
    raise RuntimeError("DeepSeek 调整失败，请稍后重试")


def route_map(data: dict) -> dict:
    destination = text(data.get("destination"), 40, "目的地")
    activities = data.get("activities")
    if not isinstance(activities, list) or not 1 <= len(activities) <= 6:
        raise ValueError("地图需要 1–6 个地点")
    places = []
    for activity in activities:
        if not isinstance(activity, dict):
            raise ValueError("地点格式不正确")
        places.append(text(activity.get("place"), 90, "地点名称"))
    cache_key = json.dumps([destination, places], ensure_ascii=False)
    with _lock:
        if cache_key in _map_cache:
            return _map_cache[cache_key]
    prompt = (f"请为{destination}的以下地点按顺序提供 WGS84 经纬度，用来在地图上展示。"
              "请尽量给真实地点的近似中心点；不确定时用该城市相应街区的近似位置。"
              "只输出 JSON，points 顺序与输入完全相同，坐标用十进制度。"
              '{"points":[{"lat":31.23,"lon":121.47}]}。'
              "地点：" + json.dumps(places, ensure_ascii=False))
    answer = deepseek([{"role": "system", "content": "你是地理坐标助手。只输出有效 JSON 对象，不要 Markdown。坐标应为 WGS84，经纬度不可交换。"},
                       {"role": "user", "content": prompt}])
    raw = answer.get("points")
    if not isinstance(raw, list) or len(raw) != len(places):
        raise RuntimeError("无法确定这些地点的地图位置，请换一个地点试试")
    points = []
    for name, item in zip(places, raw):
        if not isinstance(item, dict):
            raise RuntimeError("地点坐标格式不正确")
        points.append({"name": name, "lat": coordinate(item.get("lat"), -85, 85), "lon": coordinate(item.get("lon"), -180, 180)})
    for left, right in zip(points, points[1:]):
        dy = (left["lat"] - right["lat"]) * 111
        dx = (left["lon"] - right["lon"]) * 111 * math.cos(math.radians((left["lat"] + right["lat"]) / 2))
        if math.hypot(dx, dy) > 100:
            raise RuntimeError("地点位置相距过远，无法绘制可靠的当日路线")
    result = {"points": points, "path": [[point["lat"], point["lon"]] for point in points],
              "kind": "sequence", "distance_km": None, "duration_min": None, "source": "AI 估算地点坐标"}
    if len(points) >= 2:
        pairs = ";".join(f'{point["lon"]},{point["lat"]}' for point in points)
        url = f"https://routing.openstreetmap.de/routed-foot/route/v1/driving/{pairs}?overview=simplified&geometries=geojson&steps=false"
        request = urllib.request.Request(url, headers={"User-Agent": "TripAgentCourseDemo/1.0 (+https://github.com/Jolyndra/SoftwareSystemAnalysisandDesign-illumineer)"})
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                route = json.load(response)
            paths = route.get("routes") or []
            snaps = route.get("waypoints") or []
            if route.get("code") == "Ok" and paths and len(snaps) == len(points) and max(w.get("distance", 99999) for w in snaps) < 1500:
                line = paths[0].get("geometry", {}).get("coordinates") or []
                if len(line) >= 2 and len(line) <= 5000 and paths[0].get("distance", 0) < 200000:
                    result["path"] = [[round(lat, 6), round(lon, 6)] for lon, lat in line]
                    result["kind"] = "walking"
                    result["distance_km"] = round(paths[0]["distance"] / 1000, 1)
                    duration_seconds = paths[0].get("duration")
                    result["duration_min"] = round(duration_seconds / 60) if isinstance(duration_seconds, (int, float)) else None
                    result["source"] = "OSRM 步行道路参考"
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError):
            pass
    with _lock:
        if len(_map_cache) >= 128:
            _map_cache.pop(next(iter(_map_cache)))
        _map_cache[cache_key] = result
    return result


def weather_forecast(data: dict) -> dict:
    destination = text(data.get("destination"), 40, "目的地")
    start_date, end_date, _ = trip_dates(data.get("start_date"), data.get("end_date"), allow_past=True)
    cache_key = destination.casefold()
    with _lock:
        cached = _weather_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < 1800:
            forecast = cached[1]
        else:
            forecast = None
    if forecast is None:
        query = urllib.parse.urlencode({"name": destination, "count": 1, "language": "zh", "format": "json"})
        request = urllib.request.Request(f"https://geocoding-api.open-meteo.com/v1/search?{query}", headers={"User-Agent": "TripAgentCourseDemo/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                locations = json.load(response).get("results") or []
            if not locations:
                return {"status": "location_not_found", "days": {}, "source": "Open-Meteo"}
            location = locations[0]
            params = urllib.parse.urlencode({"latitude": location["latitude"], "longitude": location["longitude"],
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "auto", "forecast_days": 16})
            request = urllib.request.Request(f"https://api.open-meteo.com/v1/forecast?{params}", headers={"User-Agent": "TripAgentCourseDemo/1.0"})
            with urllib.request.urlopen(request, timeout=12) as response:
                values = json.load(response).get("daily") or {}
        except (urllib.error.URLError, TimeoutError, KeyError, TypeError, ValueError) as error:
            raise RuntimeError("天气服务暂时不可用，请稍后再试") from error
        forecast = {day: {"code": code, "high": high, "low": low, "rain": rain}
                    for day, code, high, low, rain in zip(values.get("time", []), values.get("weather_code", []),
                        values.get("temperature_2m_max", []), values.get("temperature_2m_min", []),
                        values.get("precipitation_probability_max", []))}
        with _lock:
            if len(_weather_cache) >= 128:
                _weather_cache.pop(next(iter(_weather_cache)))
            _weather_cache[cache_key] = (time.monotonic(), forecast)
    return {"status": "ok", "days": {day: value for day, value in forecast.items() if start_date <= day <= end_date},
            "source": "Open-Meteo", "coverage": "未来最多16天；天气预报可能变化"}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, format: str, *args: object) -> None:
        # Avoid writing user prompts or upstream credentials to logs.
        print(f"{self.address_string()} {format % args}", flush=True)

    def json_response(self, status: int, value: dict) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/health":
            self.json_response(200, {"ready": bool(KEY_FILE and Path(KEY_FILE).is_file()), "model": MODEL})
            return
        if self.path.startswith("/api/"):
            self.json_response(404, {"error": "接口不存在"})
            return
        super().do_GET()

    def do_POST(self) -> None:
        if self.path not in ("/api/trips/generate", "/api/trips/revise", "/api/map/day", "/api/weather/forecast"):
            self.json_response(404, {"error": "接口不存在"})
            return
        origin = self.headers.get("Origin")
        if origin:
            parsed_origin = urllib.parse.urlparse(origin)
            if parsed_origin.scheme not in ("http", "https") or parsed_origin.netloc != self.headers.get("Host", ""):
                self.json_response(403, {"error": "跨站请求被拒绝"})
                return
        size = self.headers.get("Content-Length", "")
        if not size.isdigit() or not 0 < int(size) <= MAX_BODY:
            self.json_response(413, {"error": "请求内容过大或为空"})
            return
        if self.path.endswith("generate"):
            scope = "generate"
        elif self.path.endswith("revise"):
            scope = "revise"
        elif self.path == "/api/map/day":
            scope = "map"
        else:
            scope = "weather"
        client_header = self.headers.get("X-Trip-Client", "")
        client_key = client_header if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", client_header) else self.client_address[0]
        with _lock:
            now = time.monotonic()
            bucket = (client_key, scope)
            history = [t for t in _calls.get(bucket, []) if now - t < RATE_WINDOW]
            if len(history) >= RATE_LIMITS[scope]:
                self.json_response(429, {"error": "请求过于频繁，请稍后再试"})
                return
            history.append(now)
            _calls[bucket] = history
        slot = _model_slots if scope in ("generate", "revise") else _aux_slots
        if not slot.acquire(blocking=False):
            self.json_response(503, {"error": "服务繁忙，请稍后重试"})
            return
        try:
            data = json.loads(self.rfile.read(int(size)))
            if not isinstance(data, dict):
                raise ValueError("请求格式不正确")
            if self.path.endswith("generate"):
                result = generate(data)
            elif self.path.endswith("revise"):
                result = revise(data)
            elif self.path == "/api/map/day":
                result = route_map(data)
            else:
                result = weather_forecast(data)
            self.json_response(200, result)
        except (ValueError, json.JSONDecodeError) as error:
            self.json_response(400, {"error": str(error)})
        except (RuntimeError, OSError) as error:
            self.json_response(502, {"error": str(error)})
        finally:
            slot.release()


if __name__ == "__main__":
    host = os.environ.get("TRIP_AGENT_HOST", "127.0.0.1")
    port = int(os.environ.get("TRIP_AGENT_PORT", "8765"))
    try:
        ThreadingHTTPServer((host, port), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\nTrip Agent 已停止。")
