#!/usr/bin/env python3
"""07:00 飞书推送前的数据读取与状态判断脚本。

直接从 GitHub 远端 main 读取 data/latest_updates.json（不依赖本地是否已 pull），
并结合今天的工作流运行记录，输出 JSON 和退出码：

  退出码 0  status=ok_new         今日采集成功且有新增，items 为当天要推送的条目
  退出码 2  status=ok_no_new      今日采集成功但无新增，items 为空（不要把旧批次当新增推）
  退出码 3  status=not_collected / failed / running / not_run / error
                                   今日采集未完成或失败，不可拿旧数据冒充今日新增

用法：
  python3 daily_status.py
  python3 daily_status.py --repo davidzhang0822/infectious-disease-monitor
"""

import argparse
import base64
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
DEFAULT_REPO = "davidzhang0822/infectious-disease-monitor"
DEFAULT_WORKFLOW = "daily-monitor.yml"
REQUIRED_KEYS = ("source_name", "title", "date", "url", "category")
NON_EMPTY_KEYS = ("source_name", "title", "url")


def gh(args, timeout=45):
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "gh 命令失败").strip()[:800])
    return proc.stdout


def fetch_latest_updates(repo):
    out = gh(["api", "-H", "Cache-Control: no-cache",
              f"repos/{repo}/contents/data/latest_updates.json?ref=main"])
    obj = json.loads(out)
    content = obj.get("content", "")
    if not content:
        raise RuntimeError("contents API 未返回 content 字段")
    return json.loads(base64.b64decode(content).decode("utf-8"))


def fetch_runs(repo, workflow):
    out = gh(["run", "list", "--repo", repo, "--workflow", workflow, "--limit", "20",
              "--json", "databaseId,event,status,conclusion,createdAt,startedAt,updatedAt,url,displayTitle"])
    return json.loads(out)


def to_bj(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(BJ)
    except ValueError:
        return None


def fmt_run(run):
    if not run:
        return None
    return {
        "databaseId": run.get("databaseId"),
        "event": run.get("event"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "createdAt": to_bj(run.get("createdAt")).strftime("%Y-%m-%d %H:%M:%S (北京时间)")
        if to_bj(run.get("createdAt")) else "",
        "startedAt": to_bj(run.get("startedAt")).strftime("%Y-%m-%d %H:%M:%S (北京时间)")
        if to_bj(run.get("startedAt")) else "",
        "updatedAt": to_bj(run.get("updatedAt")).strftime("%Y-%m-%d %H:%M:%S (北京时间)")
        if to_bj(run.get("updatedAt")) else "",
        "url": run.get("url", ""),
    }


def validate_items(items):
    problems, warnings = [], []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            problems.append(f"第 {idx + 1} 条不是对象")
            continue
        label = it.get("title") or f"第 {idx + 1} 条"
        for key in REQUIRED_KEYS:
            if key not in it:
                problems.append(f"{label} 缺少字段 {key}")
        for key in NON_EMPTY_KEYS:
            if not str(it.get(key, "")).strip():
                problems.append(f"{label} 的 {key} 为空")
        for key in ("date", "category"):
            if key in it and not str(it.get(key, "")).strip():
                warnings.append(f"{label} 的 {key} 为空")
    return problems, warnings


def evaluate(latest, runs, now):
    today = now.strftime("%Y-%m-%d")
    last = latest.get("last_run") if isinstance(latest.get("last_run"), dict) else {}
    raw_items = latest.get("items") if isinstance(latest.get("items"), list) else []
    last_date = last.get("date", "")
    inferred = False
    if not last_date:
        # 兼容部署前旧格式：仅凭 updated_at 推断（无法区分“今天跑过但 0 新增”）
        if str(latest.get("updated_at", ""))[:10] == today:
            last_date = today
            inferred = True

    today_count = last.get("today_count")
    if today_count is None:
        today_count = len(raw_items) if last_date == today else 0
    try:
        today_count = int(today_count)
    except (TypeError, ValueError):
        today_count = 0

    today_runs = []
    for run in runs or []:
        dt = to_bj(run.get("createdAt"))
        if dt and dt.strftime("%Y-%m-%d") == today:
            today_runs.append(run)
    today_runs.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    latest_run = today_runs[0] if today_runs else None

    result = {
        "status": "error",
        "today": today,
        "checked_at": now.strftime("%Y-%m-%d %H:%M:%S (北京时间)"),
        "new_count": 0,
        "items": [],
        "last_run": last or None,
        "latest_updates_updated_at": latest.get("updated_at", ""),
        "latest_updates_count": latest.get("count"),
        "latest_run": fmt_run(latest_run),
        "message": "",
        "warnings": [],
    }

    if last_date == today:
        if today_count > 0:
            if not raw_items:
                result.update(status="error", message="last_run 标记今日有新增，但 items 为空")
            elif len(raw_items) != today_count:
                result.update(status="error",
                              message=f"数据不一致：today_count={today_count}，items={len(raw_items)}")
            else:
                problems, warnings = validate_items(raw_items)
                if problems:
                    result.update(status="error", message="新增条目字段校验失败：" + "；".join(problems[:5]))
                else:
                    result.update(status="ok_new", new_count=today_count, items=raw_items,
                                  warnings=warnings,
                                  message=f"今日采集已完成，新增 {today_count} 条")
                    if inferred:
                        result["message"] += "（旧格式数据，按 updated_at 推断）"
        else:
            result.update(status="ok_no_new", new_count=0, items=[],
                          message="今日采集已完成，无新增（不要推送旧的展示批次）")
            if inferred:
                result["message"] += "（旧格式数据，按 updated_at 推断）"
        return result

    # 今天尚未有成功落库的采集记录
    if today_runs:
        run = today_runs[0]
        status = run.get("status", "")
        conclusion = run.get("conclusion", "")
        if status != "completed":
            result.update(status="running",
                          message=f"今日采集工作流仍在 {status}（尚未完成），请勿推送旧数据")
        elif conclusion == "success":
            result.update(status="not_collected",
                          message="今日有工作流成功结束，但 latest_updates.last_run.date 不是今天"
                                  "（可能被今日防重复/兜底截止窗口跳过，或数据提交未生效）")
        else:
            result.update(status="failed",
                          message=f"今日采集工作流失败，结论={conclusion}")
    else:
        result.update(status="not_run", message="今日尚未触发采集工作流")
    return result


def main():
    parser = argparse.ArgumentParser(description="读取今日采集结果并判断能否推送")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--workflow", default=DEFAULT_WORKFLOW)
    args = parser.parse_args()

    now = datetime.now(BJ)
    errors = []
    latest = None
    runs = []
    try:
        latest = fetch_latest_updates(args.repo)
    except Exception as exc:
        errors.append(f"读取 latest_updates.json 失败: {exc}")
    try:
        runs = fetch_runs(args.repo, args.workflow)
    except Exception as exc:
        errors.append(f"读取工作流运行记录失败: {exc}")

    if latest is None:
        result = {
            "status": "error",
            "today": now.strftime("%Y-%m-%d"),
            "checked_at": now.strftime("%Y-%m-%d %H:%M:%S (北京时间)"),
            "new_count": 0,
            "items": [],
            "message": "；".join(errors),
        }
    else:
        result = evaluate(latest, runs, now)
        if errors:
            result["warnings"] = list(result.get("warnings") or []) + errors
            if result["status"] in ("not_run", "not_collected", "failed"):
                result["message"] += "；" + "；".join(errors)

    code = {"ok_new": 0, "ok_no_new": 2}.get(result["status"], 3)
    result["exit_code"] = code
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(code)


if __name__ == "__main__":
    main()
