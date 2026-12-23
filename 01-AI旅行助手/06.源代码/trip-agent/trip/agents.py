"""Role definitions, shared-memory contracts and bounded supervision."""

from threading import Lock
from time import monotonic

import facts

from . import constraints, domain, fares, tools, venues
from .gateway import BadAnswer, GatewayError
from .memory import Conflict, Unavailable
from .workflow import build_workflow

NAMES = {
    "supervisor": "主控",
    "memory": "旅行记忆",
    "needs": "需求分析",
    "sights": "景点",
    "food": "美食",
    "hotel": "住宿",
    "transport": "交通",
    "fares": "城际票价",
    "weather": "天气分析",
    "planner": "行程规划",
    "rules": "规则校验",
    "venues": "场馆核对",
    "reviewer": "行程审查",
}
SPECIALISTS = {
    "sights": "按天推荐相邻景点、建议停留时长、按 weather_guide 提供具体室内备选地点和全员费用。",
    "food": "按用餐时段推荐适合的本地菜系与片区，恶劣天气优先室内用餐，考虑饮食禁忌和全员费用。确定景点后系统将核对附近具体商户。",
    "hotel": "逐晚建议适合人数的房间数、住宿区域、酒店类型和全员每晚费用。雨雪天优先便于换乘、少走露天路段的区域。房源待核实。",
    "transport": "建议往返方式、全员费用、时长和市内衔接。结合天气减少受影响的步行、骑行与水上路段，考虑同城、抵离时间和用户步行能力。",
}
NEEDS = """提炼本次 1–3 项关键约束，不改变预算、天数或保护条件。不生成行程。
返回 {"brief":"一句话说明本次重点"}。"""
ROUTING = """提取修改要求，选择需要的专业同事。纯时间移动可选空数组。不改变预算、天数或保护条件。
返回 {"brief":"一句话说明本次重点","specialists":["sights","food","hotel","transport"]}。"""
PLAN = """以请求、日期限制、已知闭馆清单和天气为准，专业建议仅供参考。闭馆期内不要推荐相应场馆。
游览日每天1–6个活动，每项30–240分钟。仅当 place_requirements 明确允许留白时可将休息日的 activities 设为空数组。
每天1–3餐，每餐占60分钟。三餐要求包含往返日，可在车站、机场或途中用餐。
活动与用餐之间不得重叠或跨午夜。所有时间均为24小时 HH:MM。预留通勤时间，首尾日给出估计抵离时段，不编造班次。
费用为全员人民币整数。交通、餐饮、住宿、活动分开计价，合计不得超预算。去返程各计单程，往返报价须拆分，
不能在两段中各填往返总价。transport_cost 仅为当日市内车费，绝对不能重复计入 travel_legs 的机票或车票。
budget_guide 是全员各项建议额度，目标约预算85%，合理区间70%至100%。优先满足节省、时间与硬约束，不为凑数抬价。可在项目间调配，不能当作报价。修改日合计上限见 available_for_allowed_days。
有 fares 时按对应去程或返程的 total 填全员单程费用。reference 仅为票价参考，不能据此指定班次。不要捏造车次、店名、菜单或酒店库存。
活动与餐饮间至少预留15分钟，异地接驳另留时间。餐饮写就餐片区与菜系，酒店写清区域。出发前、返程途中、酒店含早要在 place 明示。
核对所有明细之和后输出。摘要只写路线与调整内容，不写金额。
首日去程、末日返程各一段，from、to 用输入城市原文，同城及中间日 travel_legs=[]。返程日 lodging=null，其他日有住宿。
抵离、接驳时间写在 transport_plan，不可只写在 travel_legs。用 HH:MM 写出计划出发和预计抵达时间，
明确只是选票目标，不能冒充班次。目的地车站与当地首末项活动或餐饮之间留至少45分钟，机场留至少100分钟。
给候机、离站及取行李留出时间。不能在航班起飞前一小时安排机场就餐。
具体开销只填数值字段，不在文字里另报总价。
天气未知不猜测。高温避开正午。alert 日优先室内。用户要求保留的露天地点仍列入 activities，
写明仅天气允许时游览，并用 weather_backup 列出恶劣天气默认执行的具体室内替代、对应活动和差价。
备选不重复计价。优先选择当天尚未安排的地点，若与主行程相同须说明如何合并时段。
无天气风险时可省略 weather_backup。每项介绍约20字，交通计划和天气备选各约60字，最多240字。不要重复免责声明。
单日结构
{"day":1,"title":"主题","transport_cost":40,"transport_plan":"地铁","weather_backup":"当日备选",
"activities":[{"time":"14:00","place":"地点","description":"介绍","category":"景点","cost":0,"duration_minutes":90}],
"meals":[{"time":"12:00","meal_type":"午餐","place":"地点","description":"介绍","cost":60}],
"lodging":{"area":"片区","name":"酒店类型","description":"建议","cost":300},
"travel_legs":[{"phase":"去程","mode":"高铁","from":"出发地","to":"目的地","description":"建议","cost":300,"duration_minutes":120}]}"""
GENERATE = """
当前任务为新建行程。无论是否有 feedback，必须输出 {"summary":"简要说明","days":[全部单日对象]}。
days 从1连续编号，长度严格等于 trip.duration，修复时也要输出全部日期。"""
REVISE = """
当前任务为局部修改。只输出 {"summary":"简要说明","updates":[改变的单日完整对象]}。
只改 revision.allowed_days 中必要日期。保留未涉及的内容，按 previous_total 和 keep_cost 控制费用。
keep_lodging 为真时原样复制住宿。pinned_places 中的地点保留在主活动。上午指开始时间早于12:00，允许跨中午。
只要求改时间时沿用原地点，若时间不足可缩短游览时长、调整餐时或按要求减少活动。给所有接驳留出合理余量。"""
AUDIT = """独立审查用户明确要求、实际游览与交通可行性、天气备选。只看可修改的日期，不要求调整锁定日。
fare 的 reference 仅为预算参考，未选定车次。高德商家为推荐，营业时间和房型未实时核验。优先用 transfers 判断已有步行衔接。
booking_constraints 是程序按当地活动和餐时计算的选票时间边界。已有边界且未发现明确时间矛盾时，
提醒用户按边界核实余票即可。不要因尚未购票或没有实际车次而拒绝，若有明确时间矛盾则指出具体时刻。
程序已核对餐时、活动重叠、预算和日期。上午指开始时间早于12:00，不要求结束于中午前。
gaps 是上一项结束到下一项开始的可用分钟数，transfer_intervals 是交通描述中各时刻的间隔分钟数。
禁止心算间隔，以程序结果为准。若没有已知接驳下限，或可用间隔足够，按估算可行处理，提醒复查，ok=true。
alert 日保留用户点名的室外活动并明确按天气转入室内是合规的。天气未知不猜测。系统字段由程序计算，勿要求模型更改。
仅因明确的要求遗漏、确定的时间冲突或缺乏可行替代而拒绝。拒绝时说明具体违反了哪条硬性要求。
可选优化、未确认的营业时间、班次及担心迟到只列为提醒，不得因此拒绝。
输出 {"ok":true,"note":"一句话说明结果或给出可操作的修正意见"}，不复述金额。"""


class Supervisor:
    """One instance per request. A fresh context is sent to each model role."""

    def __init__(
        self, model, emit=None, forecast=None, memory=None, *, ticket_lookup=facts.snapshot
    ):
        self.ticket_lookup = ticket_lookup
        self.model = model
        self.memory = memory
        self.recall = None
        self.emit = emit
        self.forecast = forecast or tools.weather
        self.trace = []
        self.lock = Lock()

    def report(self, role, status, message):
        entry = dict(agent=role, name=NAMES[role], status=status, message=message)
        with self.lock:
            self.trace.append(entry)
            if self.emit:
                self.emit(entry)

    def verify_place(self, name):
        """Verify a model-mentioned attraction that missed the first AMap list."""
        if self.model.model == "demo":
            return None
        return facts.amap_verify(self.catalog, self.city, name)

    def ask(self, role, task, state, *args):
        if role in ("sights", "planner"):
            state = dict(state, place_requirements=facts.prompt(self.catalog, self.excluded))
            task += "\n活动必须遵守 place_requirements 的候选库、去重及留白要求。"
        hints = self.recall.context(role) if self.recall else {}
        if hints:
            task += (
                "\nuser_profile 是过去的旅行偏好，仅作默认参考。优先遵循本次要求、预算、日期保护和当前行程。"
                "在可改日期的餐食说明中落实素食、辣度等忌口，说明需向餐厅确认，不能只写鸳鸯锅。"
                "在预算允许时落实住宿档次，摄影偏好可用原景点的拍摄时段体现。不要添加无关活动，不在摘要复述画像。"
            )
            state = dict(state, user_profile=hints)
        return self.model.ask(NAMES[role], task, state, *args)

    @staticmethod
    def generation_roles(trip):
        return [role for role in SPECIALISTS if role != "hotel" or trip["duration"] > 1]

    def analyze(self, state):
        self.report("needs", "active", "识别出行需求和修改范围")
        revise = "revision" in state
        result = self.ask("needs", ROUTING if revise else NEEDS, state)
        brief = domain.text(result.get("brief"), 300, "需求摘要")
        roles = result.get("specialists") if revise else self.generation_roles(state["trip"])
        if not isinstance(roles, list) or not all(
            isinstance(k, str) and k in SPECIALISTS for k in roles
        ):
            raise BadAnswer("专业分工格式错误")
        selected = set(roles)
        if state["trip"]["duration"] == 1 or state.get("revision", {}).get("keep_lodging"):
            selected.discard("hotel")
        self.report("needs", "done", brief)
        return brief, [k for k in SPECIALISTS if k in selected]

    def consult(self, role, state):
        city = self.city
        self.report(role, "active", "整理专业建议")
        task = (
            SPECIALISTS[role]
            + """
逐日预报在 weather_guide 中，无需再次查询。不得推荐 closed_venues 中闭馆期内的场馆。
budget_guide 仅为全员分项预算参考，优先满足本次要求。城际票价与市内交通单独估算。
可选工具只查询必要的公开地名或类别，同批最多两次。地点与营业信息需复核。
只写与本专业有关的建议，不给全程总价。每个旅行日约40字，只输出 {"advice":"..."}。"""
        )
        # Merchant searches need the actual stops, dates and meal times in the completed draft.
        schemas = [] if role in ("food", "hotel") else city.schemas(role)
        try:
            result = self.ask(
                role, task, state, schemas, lambda name, args: city.call(role, name, args)
            )
            advice = domain.text(result.get("advice"), 1600, "专业建议")
        except ValueError:
            # An optional specialist missing a suggestion must not discard the other parallel results.
            self.report(role, "warning", "专业建议格式异常，规划师将直接依据原始要求处理")
            return ""
        self.report(role, "done", advice[:90])
        return advice

    def prepare(self, state):
        trip = state["trip"]
        revise = "revision" in state
        self.city = tools.CityTools(
            trip["destination"], self.report, enabled=self.model.model != "demo"
        )
        self.fares = fares.FareBook(self, state)
        self.catalog = facts.context(
            trip["destination"],
            None if revise else trip["duration"],
            state["sparse_policy"],
            provider=self.city,
        )
        if self.catalog["places"] and self.catalog["places"][0]["id"].startswith("osm:"):
            # AMap city search and GCJ-02 coordinates cannot bind these WGS84 candidates.
            self.city.key = ""
        self.excluded = set()
        if revise:
            if not self.catalog["places"]:
                raise facts.CoverageError(trip["destination"], 0, trip["duration"])
            for day in state["current_days"]:
                if day["day"] in state["revision"]["allowed_days"]:
                    continue
                for item in day["activities"]:
                    try:
                        self.excluded.add(facts.resolve(self.catalog, item["place"])["id"])
                    except ValueError:
                        # Unknown historical entries are flagged in the final evidence ledger.
                        continue
        self.report("supervisor", "active", "正在准备局部修改" if revise else "开始规划全程")
        self.report("venues", "done", f"核对到 {len(self.catalog['places'])} 个本市候选地点")
        if self.memory:
            self.recall = self.memory.recall(
                trip, state["revision"]["instruction"] if revise else ""
            )
            self.report("memory", "done", f"本次参考 {len(self.recall.hints)} 条历史偏好")
        if self.city.issue:
            self.report("venues", "warning", self.city.issue)

    def announce(self, roles):
        self.report(
            "supervisor",
            "done",
            "分派给" + "、".join(NAMES[r] for r in roles) if roles else "直接调整现有日程",
        )

    def draft(self, context):
        self.report(
            "planner",
            "active",
            "根据审查意见重新安排" if "feedback" in context else "合并专业建议和天气安排",
        )
        task = PLAN + (REVISE if "revision" in context else GENERATE)
        if constraints.full_board(context["trip"], context.get("revision", {})):
            task += "\n本次每个输出日必须恰有早餐、午餐、晚餐三项，包括出发日和回程日。"
        if "feedback" in context:
            task += "\n请修正 feedback.issue。输出顶层结构必须与当前任务一致。"
        return self.ask("planner", task, context)

    def audit(self, context):
        self.report("reviewer", "active", "独立复核出行要求、时间和天气衔接")
        task = AUDIT
        if self.catalog["policy"] == "relaxed":
            task += "\n用户明确同意在候选不足时留白，free_time 是合法休息安排，不要要求增补景点。"
        audit = self.ask("reviewer", task, context)
        note = domain.text(audit.get("note"), 450, "审查意见")
        if audit.get("ok") is not True:
            raise BadAnswer(note)
        self.report("reviewer", "done", note)

    def finish(self, state):
        revise = "revision" in state
        result = state["proposal"].copy()
        if self.recall and self.recall.candidates:
            count = len(self.recall.candidates)
            if revise:
                # The browser will commit only after the user accepts this proposal.
                result["memory_preview"] = self.recall.preview()
                self.report("memory", "done", f"识别到 {count} 条长期偏好，等待确认")
            else:
                try:
                    self.memory.commit_generation(self.recall)
                    self.report("memory", "done", f"已保存 {count} 条长期偏好")
                except (Conflict, Unavailable) as exc:
                    result["memory_warning"] = str(exc)
                    self.report("memory", "warning", str(exc))
        self.report("supervisor", "done", "修改建议待确认" if revise else "行程已通过审查")
        return dict(
            result,
            model=self.model.model,
            calls=self.model.calls,
            elapsed_s=round(monotonic() - self.started, 3),
            amap_usage=dict(self.city.counts),
            fare_usage=dict(self.fares.stats),
            sparse_policy=self.catalog["policy"],
            evidence=facts.evidence(
                result["days"],
                self.catalog,
                state["trip"]["party_size"],
                result["checks"]["estimated_cost"],
            ),
            usage=self.model.usage if isinstance(getattr(self.model, "usage", None), dict) else {},
            trace=self.trace,
            weather=state["weather"],
            weather_guide=state["weather_guide"],
            outdoor_places=state["outdoor_places"],
        )

    def run(self, data, revise=False):
        self.started = monotonic()
        trip_data = data.get("trip") if revise else data
        trip = domain.read_trip(trip_data, existing=revise)
        state = {
            "trip": trip,
            "closed_venues": venues.notices(trip),
            "sparse_policy": trip_data.get("sparse_policy", "strict"),
        }
        if revise:
            state["current_days"] = domain.normalize(trip_data.get("days"), trip["duration"])
            state["revision"] = domain.scope(data, trip)
            state["previous_total"] = domain.total(state["current_days"])
            limits = state["revision"]
            constraints.check_locked_visits(state["current_days"], limits)
            limits["pinned_places"] = constraints.pinned_places(
                state["current_days"], limits["instruction"]
            )
            state["timing_only"] = constraints.time_revision(state) and self.model.model != "demo"
        try:
            return WORKFLOW.invoke(
                state, context=self, config={"max_concurrency": 4, "recursion_limit": 36}
            )["result"]
        except BadAnswer as exc:
            raise GatewayError("模型输出异常，请重试：" + str(exc)) from None


WORKFLOW = build_workflow(Supervisor, SPECIALISTS)
