from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from schemas import ActionType


# Если срок в разговоре не назван, применяем внутренний регламент по типу действия.
DEFAULT_HOURS = {
    ActionType.send_proposal: 24,
    ActionType.send_calculation: 24,
    ActionType.callback: 4,
    ActionType.send_contract: 24,
    ActionType.send_documents: 24,
    ActionType.clarify_details: 8,
    ActionType.check_client_documents: 48,
    ActionType.schedule_meeting: 24,
}

WEEKDAYS = {
    "понедельник": 0, "понедельника": 0,
    "вторник": 1, "вторника": 1,
    "среду": 2, "среды": 2,
    "четверг": 3, "четверга": 3,
    "пятницу": 4, "пятницы": 4,
    "субботу": 5, "субботы": 5,
    "воскресенье": 6, "воскресенья": 6,
}


@dataclass(frozen=True)
class DeadlineResult:
    deadline: datetime | None
    source: str
    manual_check_reason: str | None = None


def extract_time(text: str) -> tuple[int, int] | None:
    match = re.search(r"\b(?:до|к|в)?\s*(\d{1,2}):(\d{2})\b", text)
    if not match:
        match = re.search(r"\b(?:до|к|в)\s*(\d{1,2})\s*(?:час(?:а|ов)?|ч\.)\b", text)
        if not match:
            return None
        hour, minute = int(match.group(1)), 0
    else:
        hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError("invalid_time")
    return hour, minute


def at_time(value: datetime, hour: int, minute: int) -> datetime:
    return value.replace(hour=hour, minute=minute, second=0, microsecond=0)


def next_weekday(base: datetime, weekday: int, hour: int, minute: int) -> datetime:
    value = at_time(base + timedelta(days=(weekday - base.weekday()) % 7), hour, minute)
    return value + timedelta(days=7) if value <= base else value


RULES = (
    ("сегодня", lambda d, h, m: at_time(d, h, m)),
    ("завтра", lambda d, h, m: at_time(d + timedelta(days=1), h, m)),
    ("до конца недели", lambda d, h, m: next_weekday(d, 4, h, m)),
)


def resolve_deadline(
    *,
    deadline_text: str,
    action_type: ActionType,
    call_datetime: datetime,
    now: datetime,
    timezone_name: str,
) -> DeadlineResult:
    tz = ZoneInfo(timezone_name)
    call_dt = call_datetime.astimezone(tz) if call_datetime.tzinfo else call_datetime.replace(tzinfo=tz)
    current = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    text = deadline_text.strip().lower().replace("ё", "е")

    if not text:
        hours = DEFAULT_HOURS.get(action_type)
        if hours is None:
            return DeadlineResult(None, "manual_check", "no_deadline_and_no_regulation")
        deadline = call_dt + timedelta(hours=hours)
        return (
            DeadlineResult(deadline, "regulation")
            if deadline > current
            else DeadlineResult(None, "manual_check", "calculated_deadline_already_passed")
        )

    try:
        parsed_time = extract_time(text)
    except ValueError:
        return DeadlineResult(None, "manual_check", "invalid_time")
    # Для названной даты без времени используем конец рабочего дня.
    hour, minute = parsed_time or (18, 0)

    deadline = next(
        (builder(call_dt, hour, minute) for marker, builder in RULES if re.search(rf"\b{re.escape(marker)}\b", text)),
        None,
    )
    if deadline is None:
        deadline = next(
            (next_weekday(call_dt, day, hour, minute) for word, day in WEEKDAYS.items()
             if re.search(rf"\b{word}\b", text)),
            None,
        )
    if deadline is None and parsed_time is not None:
        deadline = at_time(call_dt, hour, minute)

    # Нераспознанный или просроченный срок не подставляем молча — отправляем на ручную проверку.
    if deadline is None:
        return DeadlineResult(None, "manual_check", "deadline_not_recognized")
    if deadline <= current:
        return DeadlineResult(None, "manual_check", "deadline_already_passed")
    return DeadlineResult(deadline, "conversation")
