#!/usr/bin/env python3
"""只选择日进展的日期，不收集会话、不写 world。

work_calendar 默认 cn；weekdays 保留周一至周五，忽略中国节假日。
--date 指定的补写日期直接采用。普通运行返回今天与待检查的上一个工作日；
date 为 null 时整次跳过，previous_workday 仍须由 Agent 检查是否已经写过。
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sys
from urllib.request import urlopen


CALENDAR_URL = "https://calendar.example.com/static/holiday-cn/{year}.json"


def load_calendar(year: int) -> dict[date, bool]:
    url = CALENDAR_URL.format(year=year)
    try:
        with urlopen(url, timeout=20) as response:
            data = json.loads(response.read())
    except OSError as exc:
        raise OSError(f"{year} 年日历读取失败（{url}）：{exc}") from exc
    if data.get("year") != year or not isinstance(data.get("days"), list):
        raise ValueError(f"{year} 年日历的 year 或 days 不正确")
    overrides = {}
    for entry in data["days"]:
        day = date.fromisoformat(entry["date"])
        off = entry["isOffDay"]
        if day.year != year or type(off) is not bool:
            raise ValueError(f"{year} 年日历的 date 或 isOffDay 不正确")
        overrides[day] = not off
    return overrides


def select_dates(today: date, calendar: str = "cn", requested_date: date | None = None) -> dict:
    if requested_date is not None:
        return {"calendar": "explicit", "date": requested_date.isoformat(), "previous_workday": None}
    if calendar not in ("cn", "weekdays"):
        raise ValueError('work_calendar 只接受 "cn" 或 "weekdays"')
    years: dict[int, dict[date, bool]] = {}

    def is_workday(day: date) -> bool:
        if calendar == "weekdays":
            return day.weekday() < 5
        if day.year not in years:
            years[day.year] = load_calendar(day.year)
        return years[day.year].get(day, day.weekday() < 5)

    if not is_workday(today):
        return {"calendar": calendar, "date": None, "previous_workday": None}
    previous = today - timedelta(days=1)
    while not is_workday(previous):
        previous -= timedelta(days=1)
    return {"calendar": calendar, "date": today.isoformat(), "previous_workday": previous.isoformat()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, help="明确指定的日期，YYYY-MM-DD；不按日历跳过")
    parser.add_argument("--config", type=Path, default=Path.home() / ".tkos-world" / "daily.json")
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        plan = select_dates(date.today(), config.get("work_calendar", "cn"), args.date)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"日进展日期选择失败：{exc}；本次停止，不收集、不写入。", file=sys.stderr)
        return 2
    print(json.dumps(plan, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
