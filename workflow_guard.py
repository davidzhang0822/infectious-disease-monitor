#!/usr/bin/env python3
"""工作流入口守卫：防止当天重复采集、防止兜底计划任务晚跑吞掉次日推送的新增。

在 GitHub Actions 的 checkout 之后、安装依赖之前运行（只用标准库）。
输出到 $GITHUB_OUTPUT 的 run=true/false 决定后续步骤是否执行。

规则（以北京时间计时）：
1. workflow_dispatch 的 force=true：强制运行。
2. 若 data/latest_updates.json 的 last_run.date 已是今天：跳过（今日已完成采集）。
3. schedule 计划任务仅作为兜底：仅在北京时间 06:00 前、且今日尚未采集时运行。
   - 06:00 截止可保证即使跑到 40 分钟超时（06:40）也在 07:00 推送前结束；
   - 06:00 后跳过，避免把白天新发布的条目提前标记为已见、导致次日 07:00 漏推。
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
FALLBACK_DEADLINE_HOUR = 6  # 北京时间 06:00
LATEST_FILE = Path(__file__).parent / "data" / "latest_updates.json"


def decide(event: str, force: bool, now: datetime, last_run: dict) -> tuple:
    """返回 (是否运行, 原因)。now 为北京时间。"""
    today = now.strftime("%Y-%m-%d")
    if force:
        return True, "force=true，强制运行"
    if isinstance(last_run, dict) and last_run.get("date") == today:
        return False, f"今日({today})已完成采集，跳过重复运行"
    if event == "schedule" and now.hour >= FALLBACK_DEADLINE_HOUR:
        return False, (
            f"计划兜底当前北京时间 {now:%H:%M} 已过 {FALLBACK_DEADLINE_HOUR:02d}:00 截止窗口，"
            "跳过以免晚跑吞掉次日新增")
    return True, f"触发方式={event or 'manual'}，今日尚未采集"


def main():
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    force = str(os.environ.get("FORCE_INPUT", "")).strip().lower() == "true"
    last_run = {}
    try:
        data = json.loads(LATEST_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("last_run"), dict):
            last_run = data["last_run"]
    except Exception:
        pass

    now = datetime.now(BJ)
    run, reason = decide(event, force, now, last_run)
    print(f"[guard] event={event or 'manual'} force={str(force).lower()} "
          f"now={now:%Y-%m-%d %H:%M} run={str(run).lower()} reason={reason}")

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"run={'true' if run else 'false'}\n")
            f.write(f"reason={reason}\n")


if __name__ == "__main__":
    main()
