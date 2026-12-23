"""Travel vocabulary, conservative Chinese extraction and role-specific recall."""

import re
import unicodedata

# The same fixed vocabulary is used for automatic writes, manual edits and model context.
# Each key is a separate preference so a change to one interest preserves the others.
FIELDS = {
    "pace": ("行程节奏", ("慢节奏", "适中", "紧凑"), ("sights", "transport", "food")),
    "morning": ("出发时间", ("不早起", "喜欢早起"), ("sights", "transport", "food", "hotel")),
    "walking": ("步行", ("少走路", "喜欢步行"), ("sights", "transport", "hotel")),
    "spice": ("辣度", ("不吃辣", "微辣", "喜欢吃辣"), ("food",)),
    "diet": ("饮食", ("素食", "纯素"), ("food", "hotel")),
    "seafood": ("海鲜", ("不吃海鲜", "喜欢海鲜"), ("food",)),
    "hotel": (
        "住宿",
        ("民宿", "经济型酒店", "三星级酒店", "四星级酒店", "五星级酒店", "青旅"),
        ("hotel",),
    ),
    "local": (
        "市内交通",
        ("地铁", "公交", "公共交通", "打车", "自驾"),
        ("transport", "hotel", "sights"),
    ),
    "intercity": ("城际交通", ("高铁", "火车", "飞机"), ("transport",)),
}
TOPICS = {
    "museum": ("博物馆", "博物馆|看展|博物院"),
    "nature": ("自然风光", "自然风光|自然景观|山水风光"),
    "photo": ("摄影", "摄影|拍照"),
    "citywalk": ("Citywalk", "citywalk|城市漫步"),
    "shopping": ("购物", "购物|逛街"),
    "cuisine": ("美食", "美食|探店"),
    "history": ("历史人文", "历史人文|人文历史|古迹"),
}
for key, (label, _) in TOPICS.items():
    FIELDS[key] = (
        label,
        ("喜欢", "不喜欢"),
        ("sights", "food") if key == "cuisine" else ("sights",),
    )

TEMPORARY = re.compile(
    r"下雨|下雪|雨天|雪天|高温|大风|雷暴|暴雨|雾天|天气|天冷|天热|"
    r"这[回几天]|本[次趟轮]|这(?:一)?[次趟]|这段时间|临时|只限|[今明昨后]天|今晚|这周|周[一二三四五六日末]|"
    r"第\s*[\d一二三四五六七八九十]+\s*[天日晚]|首日|末日|最后一天|\d+月\d+日|\d{4}-\d\d-\d\d"
)
OTHER = re.compile(
    r"朋友|同伴|同行|家人|孩子|小孩|宝宝|老人|爸|妈|父母|妻子|丈夫|女友|男友|同事|他们|她|他"
)
HABIT = re.compile(r"平时|平常|一向|一直|通常|习惯|每次|长期|以后|今后|记住|常常|一般|每逢")
LIKE = re.compile(r"喜欢|偏好|爱好?|钟爱|首选|优先|倾向|更愿意")
NEGATIVE = re.compile(
    r"不(?:太|再|怎么)?(?:喜欢|爱|想|要|偏好|坐|住|去|逛)|不考虑|别去|讨厌|避免|拒绝"
)
IGNORE = re.compile(
    r"不(?:要|用)?记住|别记|不(?:要|用)保存|假如|如果|假设|例如|比如|是否|不是|并非|曾经|以前|不代表"
)
HOUR = re.compile(
    r"(?:早上|上午|每天)?(\d{1,2}|十一|十二|十|[六七八九])(?:点(?:钟)?(半|\d{1,2}分?)?|:(\d\d))"
    r"(?:以|之)?后(?:再|才)?(?:出门|出发|动身|开始)"
)
MENTIONS = {
    "pace": r"节奏|紧凑|宽松|松弛|轻松|特种兵|赶路|赶行程|慢游",
    "morning": r"早起|起早|晚起|出发|出门|动身|起床|睡懒觉",
    "walking": r"步行|走路|徒步|少走",
    "spice": r"辣|清淡",
    "diet": r"素食|吃素|纯素|吃肉|荤食|荤菜",
    "seafood": r"海鲜|海产品",
    # Counting nights or including a hotel in the budget does not set a hotel class.
    "hotel": (
        r"民宿|青旅|[三四五345]星|旅舍|经济型|豪华|舒适型|快捷酒店|精品酒店|高档|连锁酒店|"
        r"(?:住宿|酒店|宾馆)(?:标准|档次|星级|不变|保持|照旧|随意|不限|便宜|从简|越便宜)|"
        r"(?:不住|不要|保留|不换|别换|不改|换家|换个|不安排|无需|便宜的?)(?:酒店|住宿|宾馆)"
    ),
    "local": r"地铁|公交|公共交通|打车|自驾|出租车|网约车",
    "intercity": r"高铁|火车|飞机|航班",
    **{key: pattern for key, (_, pattern) in TOPICS.items()},
}


def valid(key, value):
    if not isinstance(key, str) or key not in FIELDS or not isinstance(value, str):
        return False
    return value in FIELDS[key][1] or (
        key == "morning" and bool(re.fullmatch(r"(?:0[4-9]|1[0-2]):[0-5]\d 后出发", value))
    )


def normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower())


def departure(part):
    match = HOUR.search(part)
    if not match:
        return None
    hour, point, minute = match.groups()
    hour = {"六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}.get(hour, hour)
    minute = minute or ("30" if point == "半" else (point or "0").rstrip("分"))
    value = f"{int(hour):02d}:{int(minute):02d} 后出发"
    return value if valid("morning", value) else None


def detect(part, habitual):
    """Yield only normalized facts. A single activity request is not a travel habit."""
    negative = NEGATIVE.search(part)
    like = LIKE.search(part)
    if re.search("不吃辣|不能吃辣|吃不了辣|不爱吃辣|不喜欢吃辣|忌辣|(?<!不)怕辣", part):
        yield "spice", "不吃辣"
    elif not negative and "微辣" in part and (habitual or like or "只吃" in part):
        yield "spice", "微辣"
    elif not negative and re.search("喜欢吃辣|爱吃辣|无辣不欢|嗜辣", part):
        yield "spice", "喜欢吃辣"
    if re.search("不吃海鲜|不喜欢吃海鲜|忌海鲜", part):
        yield "seafood", "不吃海鲜"
    elif not negative and re.search("(喜欢|爱)吃?海鲜", part):
        yield "seafood", "喜欢海鲜"
    if re.search(r"不(?:喜欢|爱|想)?(?:太)?早起|不喜欢起早|习惯晚起|(?<!不)喜欢睡懒觉", part):
        yield "morning", "不早起"
    if re.search("不喜欢走路|不爱走路|走不了太远|不能久走|不喜欢步行", part):
        yield "walking", "少走路"
    for key, (_, pattern) in TOPICS.items():
        for match in re.finditer(pattern, part):
            prefix = part[: match.start()]
            if NEGATIVE.search(prefix):
                if re.search(r"(?:不(?:太|再)?喜欢|讨厌|不爱)(?:逛|去|看)?$", prefix):
                    yield key, "不喜欢"
            elif LIKE.search(prefix) or (habitual and re.search(r"逛|参观|记住|摄影|拍照", part)):
                yield key, "喜欢"
    if negative or re.search(r"不(?:会|能|太|再|常|适合|习惯|愿意|打算|方便)|别安排|别选", part):
        return
    if re.search(r"纯素食者|只吃纯素|我是纯素|严格素食", part):
        yield "diet", "纯素"
    elif re.search(r"(?<!不)吃素|素食者|素食主义", part):
        yield "diet", "素食"
    time = departure(part)
    if time and (habitual or like or "每天" in part):
        yield "morning", time
    if not (habitual or like or re.search(r"我(?:是|都|只)|每天", part)):
        return
    if re.search("(喜欢|习惯|爱)早起", part):
        yield "morning", "喜欢早起"
    if re.search("慢节奏|节奏慢|节奏舒缓|慢游|轻松|不赶行程", part):
        yield "pace", "慢节奏"
    elif re.search("快节奏|紧凑|特种兵", part):
        yield "pace", "紧凑"
    if re.search("少走路|少步行|减少步行", part):
        yield "walking", "少走路"
    elif re.search("喜欢步行|爱走路|喜欢走路", part):
        yield "walking", "喜欢步行"
    part = re.sub("([345])星", lambda m: "三四五"[int(m[1]) - 3] + "星", part)
    part = re.sub("([三四五])星(?:级)?(?:酒店|宾馆)?", r"\1星级酒店", part)
    for key in ("hotel", "local", "intercity"):
        for option in FIELDS[key][1]:
            if option in part:
                yield key, option


def extract(text):
    if not isinstance(text, str) or len(text) > 300:
        raise ValueError("偏好描述应在 300 字以内")
    found = {}
    for sentence in re.split(r"[。!！;；\n]", text):
        sentence = normalize(sentence)
        if "?" in sentence or IGNORE.search(sentence):
            continue
        temporary = other = False
        for part in re.split(r"[,]|但是|不过", sentence):
            habitual = bool(HABIT.search(part))
            if habitual:
                temporary = False
            if part.startswith(("我", "本人")):
                other = False
            temporary = temporary or bool(TEMPORARY.search(part))
            other = other or bool(OTHER.search(part))
            if temporary or other:
                continue
            for key, value in detect(part, habitual):
                found.setdefault(key, set()).add(value)
    # Conflicting statements are left for the user to resolve in the profile.
    return {key: next(iter(values)) for key, values in found.items() if len(values) == 1}


def retrieve(items, trip, instruction):
    """Suppress old defaults when the active trip mentions the same subject."""
    request = normalize("。".join([trip["preferences"], trip["custom_requirements"], instruction]))
    return {
        key: item["value"]
        for key, item in items.items()
        if not re.search(MENTIONS[key], request)
        and not (key == "hotel" and trip["duration"] == 1)
        and not (key == "intercity" and trip["origin"] == trip["destination"])
    }


def for_role(hints, role):
    return {
        FIELDS[key][0]: value
        for key, value in hints.items()
        if role in ("needs", "planner", "reviewer") or role in FIELDS[key][2]
    }
