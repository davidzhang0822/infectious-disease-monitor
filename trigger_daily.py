#!/usr/bin/env python3
"""00:00 触发每日采集工作流，并等待运行完成（失败自动重试一次）。

用法：
  python3 trigger_daily.py            # 触发 daily-monitor.yml（main），等待并验证
  python3 trigger_daily.py --force    # 强制运行（忽略今日已采集的跳过判断，用于重跑）
  python3 trigger_daily.py --no-wait  # 只触发并打印运行链接，不等待完成

成功条件：运行 conclusion == success；失败会重试（默认共 2 次）。
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
DEFAULT_REPO = "davidzhang0822/infectious-disease-monitor"
DEFAULT_WORKFLOW = "daily-monitor.yml"
RUN_FIELDS = "databaseId,event,status,conclusion,createdAt,startedAt,updatedAt,url"


def gh(args, timeout=45):
    proc = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "gh 命令失败").strip()[:800])
    return proc.stdout


def fmt_ts(iso):
    if not iso:
        return "-"
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S")


def list_dispatch_runs(repo, workflow):
    raw = gh(["run", "list", "--repo", repo, "--workflow", workflow,
              "--event", "workflow_dispatch", "--limit", "10", "--json", RUN_FIELDS])
    return json.loads(raw)


def find_new_run(repo, workflow, old_ids, timeout_seconds=90):
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        runs = list_dispatch_runs(repo, workflow)
        fresh = [r for r in runs if str(r.get("databaseId")) not in old_ids]
        if fresh:
            fresh.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
            return fresh[0]
        time.sleep(3)
    raise TimeoutError("触发后 90 秒内未在 Actions 列表中发现新运行")


def wait_run(repo, run_id, timeout_minutes=25):
    deadline = time.time() + timeout_minutes * 60
    last_state = None
    while time.time() < deadline:
        raw = gh(["run", "view", str(run_id), "--repo", repo, "--json",
                  "status,conclusion,createdAt,startedAt,updatedAt,url,event"])
        run = json.loads(raw)
        state = f"{run.get('status')}/{run.get('conclusion') or '-'}"
        if state != last_state:
            print(f"[wait] run {run_id} {state} updated={fmt_ts(run.get('updatedAt'))}", flush=True)
            last_state = state
        if run.get("status") == "completed":
            return run
        time.sleep(10)
    raise TimeoutError(f"等待运行 {run_id} 超时（{timeout_minutes} 分钟）")


def main():
    parser = argparse.ArgumentParser(description="触发并等待每日监测工作流")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--workflow", default=DEFAULT_WORKFLOW)
    parser.add_argument("--force", action="store_true", help="传 force=true 强制重跑")
    parser.add_argument("--no-wait", action="store_true", help="只触发，不等待完成")
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--run-timeout-minutes", type=int, default=25)
    args = parser.parse_args()

    for attempt in range(1, max(1, args.attempts) + 1):
        try:
            old_ids = {str(r.get("databaseId")) for r in list_dispatch_runs(args.repo, args.workflow)}
            cmd = ["workflow", "run", args.workflow, "--repo", args.repo, "--ref", "main"]
            if args.force:
                cmd += ["-f", "force=true"]
            gh(cmd)
            print(f"[trigger] 第 {attempt}/{args.attempts} 次已提交 workflow_dispatch "
                  f"({datetime.now(BJ):%Y-%m-%d %H:%M:%S} 北京时间)", flush=True)
            run = find_new_run(args.repo, args.workflow, old_ids)
            print(f"[trigger] 新运行已创建: {run.get('url')} "
                  f"(created={fmt_ts(run.get('createdAt'))})", flush=True)
            if args.no_wait:
                print(json.dumps({"triggered": True, "run_url": run.get("url"),
                                  "databaseId": run.get("databaseId")}, ensure_ascii=False))
                return 0
            result = wait_run(args.repo, run["databaseId"], args.run_timeout_minutes)
            print(f"[result] conclusion={result.get('conclusion')} "
                  f"started={fmt_ts(result.get('startedAt'))} "
                  f"finished={fmt_ts(result.get('updatedAt'))} url={result.get('url')}", flush=True)
            if result.get("conclusion") == "success":
                print(json.dumps({
                    "triggered": True,
                    "conclusion": "success",
                    "run_url": result.get("url"),
                    "started_at": fmt_ts(result.get("startedAt")),
                    "finished_at": fmt_ts(result.get("updatedAt")),
                }, ensure_ascii=False))
                return 0
            print(f"[retry] 运行结论为 {result.get('conclusion')}，准备重试", file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"[error] 第 {attempt}/{args.attempts} 次触发/等待失败: {exc}", file=sys.stderr, flush=True)
        if attempt < args.attempts:
            time.sleep(5)

    print("[failed] 无法确认每日采集工作流成功完成", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
