"""Deterministic hygiene gates, date classification, and deduplication for product shutdowns."""

from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from typing import Any

VALID_CATEGORIES = (
    "consumer_app",
    "game",
    "big_tech",
    "ai_saas",
    "dev_tool",
    "hardware",
    "other",
)

CATEGORY_LABELS = {
    "consumer_app": "消费应用",
    "game": "游戏",
    "big_tech": "大厂业务",
    "ai_saas": "AI / SaaS",
    "dev_tool": "开发工具",
    "hardware": "智能硬件",
    "other": "其他服务",
}

EVENT_TYPE_LABELS = {
    "closed_today": "今日正式关停",
    "announced_today": "今日新宣布停服",
    "upcoming_soon": "即将关停",
}

SOURCE_TRUST_RANK = {
    "official": 4,
    "registry": 3,
    "media": 2,
    "community": 1,
}

_MAINTENANCE_NOISE_RE = re.compile(
    r"(?:"
    r"停服维护|停机维护|例行维护|更新维护|停服更新|停机更新|维护公告|服务器维护|临时维护|计划维护|"
    r"临时停服|停服\s*\d+\s*小时|停机\s*\d+\s*小时|恢复运营|已恢复服务|宕机恢复|维护结束后|"
    r"\b(?:scheduled\s+maintenance|maintenance\s+window|temporary\s+(?:outage|downtime)|"
    r"service\s+restored|outage\s+resolved|back\s+online)\b"
    r")",
    re.I,
)

_PHYSICAL_MACRO_NOISE_RE = re.compile(
    r"(?:"
    r"股市收盘|A股收盘|收盘跌|收盘涨|美股收盘|港股收盘|停牌|退市风险警示|"
    r"门店关闭|关闭门店|撤店|闭店|工厂停产|道路封闭|高速封闭|景区闭园|闭馆|停水|停电|"
    r"航班停飞|列车停运|公交停运|地铁停运|航线停运|客运停运|停课|休市|"
    r"\b(?:government\s+shutdown|store\s+closings?|factory\s+shutdown|plant\s+closure|"
    r"road\s+closure|stock\s+market\s+close|airport\s+closure)\b"
    r")",
    re.I,
)

_ACCOUNT_TOGGLE_NOISE_RE = re.compile(
    r"(?:"
    r"如何关闭|怎么关闭|关闭广告|关闭通知|关闭弹窗|关闭定位|关闭自动续费|关闭评论|账号注销|封号|禁言|"
    r"\b(?:how\s+to\s+(?:turn\s+off|disable)|disable\s+notifications?|account\s+banned)\b"
    r")",
    re.I,
)

_RUMOR_RE = re.compile(
    r"(?:网传|传闻|据说|疑似将关闭|疑似停服|小道消息|\b(?:rumor|rumour|unconfirmed|reportedly\s+considering)\b)",
    re.I,
)

_SHUTDOWN_SIGNAL_RE = re.compile(
    r"(?:"
    r"停服|停运|关停|停止运营|停止服务|终止运营|终止服务|正式下线|永久下线|全面下线|"
    r"宣布关闭|即将关闭|正式关闭|停止维护|停止更新|不再提供服务|不再支持|终止支持|"
    r"下架停售|停止销售|关闭服务器|停止运行|服务下线|业务关停|清退|"
    r"\b(?:shut(?:ting|s)?\s+down|sunset(?:ting|s)?|discontinu(?:e|ed|ing)|"
    r"wind(?:ing)?\s+down|clos(?:e|es|ing)\s+down|end[- ]of[- ]life|"
    r"deprecat(?:e|ed|ing|ion)|retir(?:e|ed|ing)|delist(?:ed|ing)|"
    r"pull(?:ing|ed)?\s+the\s+plug|killing\s+off|no\s+longer\s+(?:available|supported))\b"
    r")",
    re.I,
)

_CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "game",
        re.compile(
            r"游戏|手游|网游|国服|端游|Steam|PlayStation|Xbox|Nintendo|米哈游|网易游戏|腾讯游戏|"
            r"育碧|暴雪|B站游戏|\b(?:game|gaming|mmorpg|esports|steam|xbox|playstation|delisted\s+game)\b",
            re.I,
        ),
    ),
    (
        "ai_saas",
        re.compile(
            r"大模型|AI\s|人工智能|智能体|ChatGPT|Claude|Copilot|GPT-|Gemini|LLM|SaaS|"
            r"\b(?:ai|llm|chatbot|copilot|saas|startup|openai|anthropic|perplexity|midjourney|sora|model)\b",
            re.I,
        ),
    ),
    (
        "dev_tool",
        re.compile(
            r"开发者|API|SDK|开源|云函数|代码托管|CI/CD|数据库|CLI|插件|"
            r"\b(?:api|sdk|github|gitlab|developer|devops|runtime|framework|library|package|npm|pypi)\b",
            re.I,
        ),
    ),
    (
        "hardware",
        re.compile(
            r"硬件|手环|手表|路由器|摄像头|智能音箱|VR|头显|"
            r"\b(?:hardware|device|router|camera|headset|wearable|smartwatch|chromecast|speaker)\b",
            re.I,
        ),
    ),
    (
        "big_tech",
        re.compile(
            r"腾讯|阿里|百度|字节|抖音|京东|美团|华为|小米|网易|快手|B站|微博|"
            r"\b(?:google|microsoft|apple|amazon|meta|aws|azure|oracle|ibm|yahoo|adobe)\b",
            re.I,
        ),
    ),
    (
        "consumer_app",
        re.compile(
            r"App|应用|客户端|小程序|阅读器|音乐|视频|网盘|浏览器|笔记|输入法|社交|电商|直播|播客|"
            r"\b(?:app|mobile|browser|messenger|streaming|music|podcast|social|reader|wallet)\b",
            re.I,
        ),
    ),
)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_CN_SAME_DAY_RE = re.compile(
    r"(?:今日|今天|即日起|今日起|今天起)(?:起|正式|全面)?(?:停服|停运|关停|停止运营|停止服务|下线|终止运营|终止服务|关闭服务器)"
)
_EN_SAME_DAY_RE = re.compile(
    r"\b(?:shut(?:ting|s)?\s+down|clos(?:e|es|ing)\s+down|end(?:s|ing)?|discontinu(?:e|es|ed|ing)|offline|retir(?:e|es|ing))"
    r"(?:\s+[a-z0-9'-]+){0,5}\s+(?:today|effectively\s+immediately|immediately)\b",
    re.I,
)
_SHUTDOWN_CONTEXT_RE = re.compile(
    r"(?:将于|定于|拟于|自|截至|截止|停服|停运|关停|停止运营|停止服务|下线|终止运营|终止服务|关闭服务器|"
    r"shut(?:ting|s)?\s+down|sunset(?:ting|s)?|discontinu(?:e|ed|ing)|clos(?:e|es|ing)|"
    r"end[- ]of[- ]life|deprecat(?:e|ed|ing)|retir(?:e|ed|ing)|delist(?:ed|ing)|offline)",
    re.I,
)


def parse_iso_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})\s*$", value)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def shutdown_noise_reason(title: str, content: str = "") -> str | None:
    """Return a deterministic exclusion reason for non-shutdown noise, or None if clean."""
    combined = f"{title or ''} {content or ''}".strip()
    if not combined:
        return "empty_content"
    if _MAINTENANCE_NOISE_RE.search(combined):
        return "temporary_maintenance"
    if _PHYSICAL_MACRO_NOISE_RE.search(combined):
        return "non_product_closure"
    if _ACCOUNT_TOGGLE_NOISE_RE.search(combined):
        return "account_or_setting_noise"
    if not _SHUTDOWN_SIGNAL_RE.search(combined):
        return "no_shutdown_signal"
    return None


def is_rumor_only(text: str) -> bool:
    return bool(_RUMOR_RE.search(text or ""))


def infer_category(text: str, fallback: str = "other") -> str:
    for cat, pattern in _CATEGORY_RULES:
        if pattern.search(text or ""):
            return cat
    return fallback if fallback in VALID_CATEGORIES else "other"


def extract_effective_date(text: str, today: date) -> date | None:
    if not text:
        return None
    scored: list[tuple[int, int, date]] = []

    def safe_date(y: int, m: int, d: int) -> date | None:
        try:
            return date(y, m, d)
        except ValueError:
            return None

    def consider(match: re.Match[str], cand: date | None, bonus: int = 0) -> None:
        if not cand or cand < today - timedelta(days=365) or cand > today + timedelta(days=365 * 5):
            return
        window = text[max(0, match.start() - 48) : min(len(text), match.end() + 48)]
        ctx_score = 10 if _SHUTDOWN_CONTEXT_RE.search(window) else 0
        if re.search(r"上线|发布于|创立于|公测|launched|founded|released", window, re.I):
            ctx_score -= 8
        future_bonus = 3 if cand >= today else 0
        scored.append((ctx_score + future_bonus + bonus, -match.start(), cand))

    for m in re.finditer(r"(?P<y>20\d{2})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*[日号]?", text):
        consider(m, safe_date(int(m.group("y")), int(m.group("m")), int(m.group("d"))), bonus=2)
    for m in re.finditer(r"(?<!\d)(?P<y>20\d{2})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)", text):
        consider(m, safe_date(int(m.group("y")), int(m.group("m")), int(m.group("d"))), bonus=2)
    for m in re.finditer(
        r"\b(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
        r"\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>20\d{2})\b",
        text,
        re.I,
    ):
        mon = _MONTHS.get(m.group("mon").lower())
        if mon:
            consider(m, safe_date(int(m.group("y")), mon, int(m.group("d"))), bonus=2)

    if scored:
        scored.sort(reverse=True)
        if scored[0][0] > 0:
            return scored[0][2]

    if _CN_SAME_DAY_RE.search(text) or _EN_SAME_DAY_RE.search(text):
        return today
    return None


def classify_shutdown_event(
    target_day: date | str,
    effective_date: date | str | None,
    announced_date: date | str | None,
    *,
    upcoming_days: int = 14,
) -> dict[str, Any]:
    """Classify an event for Beijing target_day into closed_today / announced_today / upcoming_soon / out_of_window."""
    day = parse_iso_date(target_day)
    if day is None:
        raise ValueError(f"Invalid target_day: {target_day!r}")
    eff = parse_iso_date(effective_date)
    ann = parse_iso_date(announced_date)
    countdown = (eff - day).days if eff is not None else None

    if eff == day:
        return {
            "eventType": "closed_today",
            "statusLabel": EVENT_TYPE_LABELS["closed_today"],
            "countdownDays": 0,
            "sameDayAnnouncement": ann == day,
        }
    if ann == day:
        # Announced today (either future effective date, unknown date, or retrospective notice).
        if eff is not None and eff < day:
            return {
                "eventType": "announced_today",
                "statusLabel": "今日披露已关停",
                "countdownDays": countdown,
                "sameDayAnnouncement": False,
            }
        return {
            "eventType": "announced_today",
            "statusLabel": EVENT_TYPE_LABELS["announced_today"],
            "countdownDays": countdown,
            "sameDayAnnouncement": False,
        }
    if eff is not None and day < eff <= day + timedelta(days=upcoming_days):
        return {
            "eventType": "upcoming_soon",
            "statusLabel": f"{countdown} 天后关停",
            "countdownDays": countdown,
            "sameDayAnnouncement": False,
        }
    return {
        "eventType": "out_of_window",
        "statusLabel": "窗口外",
        "countdownDays": countdown,
        "sameDayAnnouncement": False,
    }


def normalize_product_key(product_name: str, vendor: str = "") -> str:
    raw = re.sub(r"[\s\-_.:/()（）《》【】「」'\"`]+", "", (product_name or "").lower())
    if not raw:
        raw = re.sub(r"[\s\-_.:/()（）《》【】「」'\"`]+", "", (vendor or "").lower())
    return raw[:80]


def shutdown_item_id(product_name: str, event_type: str, effective_or_announced: str) -> str:
    key = f"{normalize_product_key(product_name)}|{event_type}|{effective_or_announced}"
    return "sd-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
