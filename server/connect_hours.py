"""Astrologers' usual weekly hours: validation, storage shape, and the short card label.

Stored on ac_astrologer.hours as JSON:
    {"tz": "Asia/Kolkata", "days": {"mon": [["19:00", "22:00"]], "sat": [["10:00", "13:00"]]}}

A range whose end is not after its start runs past midnight ("22:00"-"01:00").
That overnight window belongs to the start day and spills into the next morning,
so Monday 13:00-02:00 covers Monday afternoon and Tuesday before 02:00.
The customer card shows the hours converted to the customer's own time zone
when the app sends it (?tz=America/New_York), otherwise in the astrologer's zone.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EN_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HI_DAYS = ("सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि")
DEFAULT_TZ = "Asia/Kolkata"
MAX_RANGES = 3
MAX_GROUPS = 3
# HH:MM, and HH:MM:SS from some phone time inputs. Seconds are stored as HH:MM.
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.\d+)?)?$")
# Short names people expect where the tz database only has a numeric one.
_ABBR = {"Asia/Kolkata": "IST", "Asia/Calcutta": "IST", "Asia/Kathmandu": "NPT", "Asia/Dhaka": "BST",
         "Asia/Karachi": "PKT", "Asia/Dubai": "GST", "Asia/Singapore": "SGT"}


class HoursError(ValueError):
    pass


def zone(name: str | None) -> ZoneInfo | None:
    name = (name or "").strip()
    if not name or len(name) > 64 or ".." in name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - any unknown or malformed name
        return None


def _minutes(value: str) -> int:
    match = _TIME.match(str(value or "").strip())
    if not match:
        raise HoursError("bad_time")
    return int(match.group(1)) * 60 + int(match.group(2))


def _hhmm(value: str) -> str:
    minutes = _minutes(value)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def empty() -> dict:
    return {"tz": DEFAULT_TZ, "days": {}}


def normalize(raw) -> dict:
    """Validate what the dashboard sent. Raises HoursError with a short code."""
    if raw is None:
        return empty()
    if not isinstance(raw, dict):
        raise HoursError("bad_hours")
    tz = str(raw.get("tz") or DEFAULT_TZ).strip()
    if zone(tz) is None:
        raise HoursError("bad_timezone")
    days_in = raw.get("days") or {}
    if not isinstance(days_in, dict):
        raise HoursError("bad_hours")
    days: dict[str, list[list[str]]] = {}
    for key, ranges in days_in.items():
        if key not in DAYS:
            raise HoursError("bad_day")
        if not isinstance(ranges, list) or len(ranges) > MAX_RANGES:
            raise HoursError("bad_hours")
        clean = []
        for item in ranges:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise HoursError("bad_hours")
            start, end = _minutes(item[0]), _minutes(item[1])
            if start == end:
                raise HoursError("bad_range")
            # end < start is overnight, not an error: 13:00-02:00 runs past midnight.
            clean.append([_hhmm(item[0]), _hhmm(item[1])])
        clean.sort(key=lambda r: _minutes(r[0]))
        if clean:
            days[key] = clean
    return {"tz": tz, "days": {k: days[k] for k in DAYS if k in days}}


def load(text: str | None) -> dict:
    """Whatever is stored, as a dict. Bad or missing data reads as no hours."""
    if not text:
        return empty()
    try:
        return normalize(json.loads(text))
    except (ValueError, TypeError, HoursError):
        return empty()


def dump(hours: dict) -> str:
    return json.dumps(hours, separators=(",", ":"))


def _abbr(tz: ZoneInfo, name: str, moment: datetime) -> str:
    if name in _ABBR:
        return _ABBR[name]
    short = moment.astimezone(tz).tzname() or name
    if short[:1] in "+-":
        sign, digits = short[0], short[1:]
        hours, minutes = digits[:2], digits[2:]
        return "GMT" + sign + str(int(hours)) + (":" + minutes if minutes and minutes != "00" else "")
    return short


def _clock(minutes: int) -> tuple[str, str]:
    minutes %= 1440
    hour, minute = divmod(minutes, 60)
    meridiem = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return (str(hour12) if minute == 0 else f"{hour12}:{minute:02d}"), meridiem


def _range_label(start: int, end: int) -> str:
    a, am = _clock(start)
    b, bm = _clock(end)
    if am == bm and (end - start) % 1440 < 720 and end > start:
        return f"{a}–{b} {bm}"
    return f"{a} {am}–{b} {bm}"


def _day_names(indexes: list[int], names: tuple[str, ...]) -> str:
    runs: list[list[int]] = []
    for i in sorted(indexes):
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    parts = []
    for run in runs:
        if len(run) >= 2:
            parts.append(names[run[0]] + "–" + names[run[-1]])
        else:
            parts.extend(names[i] for i in run)
    return ", ".join(parts)


def _local_week(hours: dict, viewer: ZoneInfo, moment: datetime) -> dict[int, list[tuple[int, int]]]:
    """Map each weekday (0 = Monday, in the viewer's zone) to its (start, end) minutes."""
    source = zone(hours.get("tz")) or ZoneInfo(DEFAULT_TZ)
    here = moment.astimezone(source)
    monday = (here - timedelta(days=here.weekday())).date()
    out: dict[int, list[tuple[int, int]]] = {}
    for index, key in enumerate(DAYS):
        for start_s, end_s in hours.get("days", {}).get(key, []):
            start, end = _minutes(start_s), _minutes(end_s)
            day = monday + timedelta(days=index)
            begin = datetime.combine(day, time(start // 60, start % 60), tzinfo=source)
            length = (end - start) % 1440 or 1440
            finish = begin + timedelta(minutes=length)
            local_begin, local_finish = begin.astimezone(viewer), finish.astimezone(viewer)
            first = local_begin.hour * 60 + local_begin.minute
            last = local_finish.hour * 60 + local_finish.minute
            out.setdefault(local_begin.weekday(), []).append((first, last))
    for ranges in out.values():
        ranges.sort()
    return out


def _covers_range(start: int, end: int, minutes: int, *, spill: bool) -> bool:
    """True when `minutes` falls in [start, end). Overnight ranges wrap past midnight.

    spill=False: the clock time is on the day the range starts.
    spill=True: the clock time is on the following morning.
    """
    if start < end:
        return (not spill) and start <= minutes < end
    if spill:
        return minutes < end
    return minutes >= start


def covers(hours: dict | None, moment: datetime | None = None) -> bool:
    """Whether `moment` falls inside the astrologer's usual hours, including overnight spill."""
    hours = hours or empty()
    if not hours.get("days"):
        return False
    source = zone(hours.get("tz")) or ZoneInfo(DEFAULT_TZ)
    local = (moment or datetime.now(timezone.utc)).astimezone(source)
    minutes = local.hour * 60 + local.minute
    today = DAYS[local.weekday()]
    yesterday = DAYS[(local.weekday() - 1) % 7]
    for start_s, end_s in hours.get("days", {}).get(today, []):
        if _covers_range(_minutes(start_s), _minutes(end_s), minutes, spill=False):
            return True
    for start_s, end_s in hours.get("days", {}).get(yesterday, []):
        if _covers_range(_minutes(start_s), _minutes(end_s), minutes, spill=True):
            return True
    return False


def summary(hours: dict | None, viewer_tz: str | None = None, moment: datetime | None = None) -> dict:
    """{"en": "Usually online Mon–Fri 7–10 PM IST", "hi": "...", "tz": "IST"}, or empty strings."""
    hours = hours or empty()
    if not hours.get("days"):
        return {"en": "", "hi": "", "tz": ""}
    moment = moment or datetime.now(timezone.utc)
    viewer_name = viewer_tz if zone(viewer_tz) else (hours.get("tz") or DEFAULT_TZ)
    viewer = zone(viewer_name) or ZoneInfo(DEFAULT_TZ)
    week = _local_week(hours, viewer, moment)
    groups: dict[tuple, list[int]] = {}
    for day, ranges in week.items():
        groups.setdefault(tuple(ranges), []).append(day)
    ordered = sorted(groups.items(), key=lambda kv: min(kv[1]))
    abbr = _abbr(viewer, viewer_name, moment)

    def text(names: tuple[str, ...]) -> str:
        parts = [_day_names(days, names) + " " + " & ".join(_range_label(s, e) for s, e in ranges)
                 for ranges, days in ordered[:MAX_GROUPS]]
        more = "…" if len(ordered) > MAX_GROUPS else ""
        return ", ".join(parts) + more + " " + abbr

    return {"en": "Usually online " + text(EN_DAYS), "hi": "आमतौर पर ऑनलाइन " + text(HI_DAYS), "tz": abbr}
