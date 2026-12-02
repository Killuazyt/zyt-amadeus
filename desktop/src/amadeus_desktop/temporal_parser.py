"""Deterministic, provider-free parsing for explicit one-shot time commitments."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PySide6.QtCore import QTimeZone

from amadeus_desktop.storage_models import TemporalCommitmentKind

MAX_CONTENT_CHARS = 500
MAX_FUTURE_DAYS = 5 * 366

_ZH_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_WEEKDAYS = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
_ZH_FOLLOWUP = re.compile(
    r"(?:(?:到时|到时候)\s*(?:再)?\s*(?:问问我|问我)|记得\s*(?:问问我|问我))",
    re.IGNORECASE,
)
_ZH_REMINDER = re.compile(r"提醒我|记得提醒我?|(?:到时|到时候)\s*(?:叫我|提醒我)")
_EN_FOLLOWUP = re.compile(r"\b(?:check\s+in\s+with\s+me|ask\s+me)\b", re.IGNORECASE)
_EN_REMINDER = re.compile(r"\bremind\s+me\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TemporalParseResult:
    matched: bool
    kind: TemporalCommitmentKind | None = None
    content: str = ""
    due_at_utc: datetime | None = None
    original_local_time: str | None = None
    timezone_name: str | None = None
    utc_offset_minutes: int | None = None
    issue: str | None = None

    @property
    def resolved(self) -> bool:
        return self.matched and self.due_at_utc is not None and self.issue is None


def parse_temporal_intent(text: str, *, now: datetime | None = None) -> TemporalParseResult:
    """Parse only explicit reminder/follow-up commands and never infer ordinary events."""

    raw = " ".join(str(text).strip().split())
    if not raw:
        return TemporalParseResult(False)
    intent_match, kind = _intent(raw)
    if intent_match is None or kind is None:
        return TemporalParseResult(False)

    zone = now.tzinfo if now is not None and now.tzinfo is not None else _system_zone()
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = resolve_system_wall_time(current)
    if current is None or zone is None:
        return TemporalParseResult(True, kind, raw[:MAX_CONTENT_CHARS], issue="unknown_timezone")
    due, consumed, issue = _parse_due(raw, current)
    if issue == "missing_time" and not consumed and intent_match.group().casefold() == "ask me":
        return TemporalParseResult(False)
    content = _content_without_tokens(raw, (intent_match.span(), *consumed))
    if not content:
        content = "到时提醒我" if kind is TemporalCommitmentKind.REMINDER else "到时问问我"
    content = content[:MAX_CONTENT_CHARS]
    if due is None:
        return TemporalParseResult(True, kind, content, issue=issue or "missing_time")
    if due.astimezone(UTC) <= current.astimezone(UTC):
        return TemporalParseResult(True, kind, content, issue="past_time")
    if due - current > timedelta(days=MAX_FUTURE_DAYS):
        return TemporalParseResult(True, kind, content, issue="too_far")
    offset = due.utcoffset()
    return TemporalParseResult(
        True,
        kind,
        content,
        due.astimezone(UTC),
        due.isoformat(timespec="seconds"),
        getattr(zone, "key", None) or due.tzname() or "local",
        None if offset is None else round(offset.total_seconds() / 60),
        None,
    )


def is_reminder_list_command(text: str) -> bool:
    normalized = " ".join(str(text).strip().casefold().split())
    return normalized in {"查看提醒", "我的提醒", "提醒列表", "show reminders", "my reminders"}


def is_reminder_cancel_command(text: str) -> bool:
    normalized = " ".join(str(text).strip().casefold().split())
    return normalized in {"取消提醒", "管理提醒", "cancel reminder", "manage reminders"}


def _intent(text: str) -> tuple[re.Match[str] | None, TemporalCommitmentKind | None]:
    candidates: list[tuple[int, re.Match[str], TemporalCommitmentKind]] = []
    for pattern, kind in (
        (_ZH_FOLLOWUP, TemporalCommitmentKind.SCHEDULED_FOLLOWUP),
        (_EN_FOLLOWUP, TemporalCommitmentKind.SCHEDULED_FOLLOWUP),
        (_ZH_REMINDER, TemporalCommitmentKind.REMINDER),
        (_EN_REMINDER, TemporalCommitmentKind.REMINDER),
    ):
        match = pattern.search(text)
        if match is not None:
            candidates.append((match.start(), match, kind))
    if not candidates:
        return None, None
    _position, match, kind = min(candidates, key=lambda item: item[0])
    before = text[: match.start()].strip()
    if re.search(r"(?:不要|不必|不用|别|没有|没|他|她)$", before) or re.search(
        r"\b(?:don't|do not|never|didn't|did not|did|does|he|she|they|i|we)\s*$",
        before,
        re.I,
    ):
        return None, None
    return match, kind


def _parse_due(
    text: str,
    now: datetime,
) -> tuple[datetime | None, tuple[tuple[int, int], ...], str | None]:
    if re.search(r"每天|每周|每月|每年|\bevery\s+\w+|\b(?:daily|weekly|monthly)\b", text, re.I):
        return None, (), "recurring_time"
    relatives = list(
        re.finditer(
            r"(?:(?P<prefix>\bin)\s+|在\s*)?"
            r"(?<!\d)(?P<n>\d{1,4}|[零〇一二两三四五六七八九十百]+)\s*"
            r"(?P<u>分钟|分|小时|天|minutes?|mins?|hours?|hrs?|days?)"
            r"(?:\s*(?P<suffix>后|later\b|from now\b))?",
            text,
            re.IGNORECASE,
        )
    )
    relatives = [match for match in relatives if match["prefix"] or match["suffix"]]
    if len(relatives) > 1:
        return None, (), "ambiguous_time"
    if relatives:
        relative = relatives[0]
        remainder = text[: relative.start()] + " " + text[relative.end() :]
        if _date_component(remainder, now)[1] or _time_component(remainder)[1]:
            return None, (), "ambiguous_time"
        amount = _number(relative.group("n"))
        if amount <= 0:
            return None, (relative.span(),), "invalid_time"
        unit = relative.group("u").casefold()
        if unit in {"分钟", "分", "minute", "minutes", "min", "mins"}:
            delta = timedelta(minutes=amount)
        elif unit in {"小时", "hour", "hours", "hr", "hrs"}:
            delta = timedelta(hours=amount)
        else:
            delta = timedelta(days=amount)
        due = (now.astimezone(UTC) + delta).astimezone(now.tzinfo)
        return due, (relative.span(),), None

    date_value, date_span, date_explicit, date_issue = _date_component(text, now)
    time_value, time_span, time_issue = _time_component(text)
    spans = tuple(span for span in (date_span, time_span) if span is not None)
    if date_issue or time_issue:
        return None, spans, date_issue or time_issue
    if date_span:
        remainder = text[: date_span[0]] + " " + text[date_span[1] :]
        if _date_component(remainder, now)[1]:
            return None, spans, "ambiguous_time"
    if time_value is None:
        return None, spans, "missing_time"
    if date_value is None:
        date_value = now.date()
    wall = datetime.combine(date_value, time_value)
    if (
        wall <= now.replace(tzinfo=None)
        and date_explicit
        and _is_yearless_month_day(text, date_span)
    ):
        for year in range(wall.year + 1, wall.year + 6):
            try:
                wall = wall.replace(year=year)
            except ValueError:
                continue
            break
        else:
            return None, spans, "invalid_date"
    elif not date_explicit and wall <= now.replace(tzinfo=None):
        wall += timedelta(days=1)
    candidate, issue = _localized_datetime(wall, now.tzinfo)
    return candidate, spans, issue


def _date_component(
    text: str,
    now: datetime,
) -> tuple[date | None, tuple[int, int] | None, bool, str | None]:
    lowered = text.casefold()
    relative_days = (
        ("day after tomorrow", 2),
        ("tomorrow", 1),
        ("today", 0),
        ("后天", 2),
        ("明天", 1),
        ("今天", 0),
        ("今晚", 0),
    )
    for token, days in relative_days:
        index = lowered.find(token)
        if index >= 0:
            return now.date() + timedelta(days=days), (index, index + len(token)), True, None

    next_week = re.search(r"下周\s*([一二三四五六日天])", text)
    if next_week is not None:
        start = now.date() + timedelta(days=(7 - now.weekday()))
        return start + timedelta(days=_WEEKDAYS[next_week.group(1)]), next_week.span(), True, None
    english_next = re.search(
        r"\bnext\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        lowered,
    )
    if english_next is not None:
        start = now.date() + timedelta(days=(7 - now.weekday()))
        return (
            start + timedelta(days=_WEEKDAYS[english_next.group(1)]),
            english_next.span(),
            True,
            None,
        )
    weekday = re.search(r"(?:周|星期)\s*([一二三四五六日天])", text)
    if weekday is not None:
        target = _WEEKDAYS[weekday.group(1)]
        days = (target - now.weekday()) % 7
        return now.date() + timedelta(days=days), weekday.span(), True, None

    full = re.search(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text)
    if full is None:
        full = re.search(r"(?<!\d)(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日?", text)
    if full is not None:
        try:
            return (
                datetime(int(full.group(1)), int(full.group(2)), int(full.group(3))).date(),
                full.span(),
                True,
                None,
            )
        except ValueError:
            return None, full.span(), True, "invalid_date"
    month_day = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text)
    if month_day is None:
        month_day = re.search(r"(?<!\d)(\d{1,2})[-/](\d{1,2})(?![-/\d])", text)
    if month_day is not None:
        month, day = int(month_day.group(1)), int(month_day.group(2))
        for year in range(now.year, now.year + 6):
            try:
                value = datetime(year, month, day).date()
            except ValueError:
                continue
            if value >= now.date():
                return value, month_day.span(), True, None
        return None, month_day.span(), True, "invalid_date"
    return None, None, False, None


def _time_component(
    text: str,
) -> tuple[time | None, tuple[int, int] | None, str | None]:
    candidates: list[tuple[time, tuple[int, int]]] = []
    clock_pattern = re.compile(
        r"(?<!\d)(?:(?:(上午|下午|晚上|今晚|中午|凌晨)\s*|at\s+)?"
        r"([01]?\d|2[0-3]):([0-5]\d)(?!\d)\s*(am\b|pm\b)?"
        r"|(?:at\s+)?(1[0-2]|0?[1-9])\s*(am\b|pm\b))",
        re.IGNORECASE,
    )
    for match in clock_pattern.finditer(text):
        hour = int(match[2] or match[5])
        period = match[4] or match[6]
        if period:
            if not 1 <= hour <= 12:
                return None, match.span(), "invalid_time"
            hour = hour % 12 + (12 if period.casefold() == "pm" else 0)
        elif match[1]:
            hour = _chinese_hour(hour, match[1])
        candidates.append((time(hour, int(match[3] or 0)), match.span()))
    zh_pattern = re.compile(
        r"(?:(上午|下午|晚上|今晚|中午|凌晨)\s*)?"
        r"(\d{1,2}|[零〇一二两三四五六七八九十]+)\s*[点时]"
        r"\s*(半|\d{1,2}\s*分?|[零〇一二两三四五六七八九十]+\s*分)?"
    )
    for match in zh_pattern.finditer(text):
        hour = _number(match.group(2))
        minute_token = (match.group(3) or "").replace("分", "").strip()
        minute = 30 if minute_token == "半" else _number(minute_token)
        period = match.group(1) or ""
        hour = _chinese_hour(hour, period)
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            return None, match.span(), "invalid_time"
        candidates.append((time(hour, minute), match.span()))
    unique = {(candidate.isoformat(), span) for candidate, span in candidates}
    if not unique:
        return None, None, None
    distinct_times = {candidate.isoformat() for candidate, _span in candidates}
    if len(distinct_times) > 1:
        return (
            None,
            min((span for _value, span in candidates), key=lambda span: span[0]),
            "ambiguous_time",
        )
    candidate, span = min(candidates, key=lambda item: item[1][0])
    return candidate, span, None


def _chinese_hour(hour: int, period: str) -> int:
    if (period in {"下午", "晚上", "今晚"} and hour < 12) or (period == "中午" and hour < 11):
        return hour + 12
    return 0 if period == "凌晨" and hour == 12 else hour


def _content_without_tokens(text: str, spans: tuple[tuple[int, int], ...]) -> str:
    chars = list(text)
    for start, end in spans:
        for index in range(max(0, start), min(len(chars), end)):
            chars[index] = " "
    value = " ".join("".join(chars).split()).strip("，。,.!?！？:：;；- ")
    return value


def _is_yearless_month_day(
    text: str,
    span: tuple[int, int] | None,
) -> bool:
    if span is None:
        return False
    token = text[span[0] : span[1]].strip()
    return ("月" in token and "年" not in token) or (
        re.fullmatch(r"\d{1,2}[-/]\d{1,2}", token) is not None
    )


def _system_zone() -> ZoneInfo | None:
    try:
        return ZoneInfo(bytes(QTimeZone.systemTimeZoneId()).decode("ascii"))
    except (UnicodeError, ValueError, ZoneInfoNotFoundError):
        return None


def resolve_system_wall_time(wall: datetime) -> datetime | None:
    """Map a local editor value to one instant, rejecting skipped or repeated times."""
    return _localized_datetime(wall, _system_zone())[0]


def _localized_datetime(
    wall_time: datetime, zone: tzinfo | None
) -> tuple[datetime | None, str | None]:
    """Reject nonexistent or duplicated DST wall times instead of guessing a fold."""

    if zone is None:
        return None, "invalid_time"
    candidates = (
        wall_time.replace(tzinfo=zone, fold=0),
        wall_time.replace(tzinfo=zone, fold=1),
    )
    valid = tuple(
        candidate
        for candidate in candidates
        if candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == wall_time
    )
    if not valid:
        return None, "invalid_time"
    if len({candidate.utcoffset() for candidate in valid}) > 1:
        return None, "ambiguous_time"
    return valid[0], None


def _number(token: str) -> int:
    if token.isdigit():
        return int(token)
    if "百" in token:
        head, _sep, tail = token.partition("百")
        return (_ZH_DIGITS.get(head, 1) * 100) + _number(tail or "零")
    if "十" in token:
        head, _sep, tail = token.partition("十")
        return (_ZH_DIGITS.get(head, 1) * 10) + _ZH_DIGITS.get(tail, 0)
    value = 0
    for character in token:
        value = (value * 10) + _ZH_DIGITS.get(character, 0)
    return value
