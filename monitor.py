#!/usr/bin/env python3
"""
传染病公文多源每日监测脚本

数据源（自动发现，无需手动注册）：
  传染病公文组
    国家疾控局 ndcpa.gov.cn     防控方案、通知公告、政策解读
    中国疾控中心 chinacdc.cn    疫情月报、新冠月报、呼吸道哨点周报
    国家流感中心 ivdc.chinacdc.cn  流感周报、监测数据
    海关总署 customs.gov.cn      口岸疫情防控公告（Playwright 绕过 WAF）
    国家卫健委 nhc.gov.cn        诊疗方案、法定传染病目录调整（Playwright 绕过 WAF）

  标准与方法组
    市场监管总局·食品抽检司      检验检测方法发布/废止公告、立项征集
    市场监管总局·计量司          计量标准制修订通知公告
    市场监管总局·食品检验方法库  BJS/KJ 检验方法标准库
    国家计量技术规范全文公开系统 JJG 规范上线/被代替/废止动态
    国家食品安全风险评估中心      食品安全国家标准制修订动态

  新增源：在 sources/ 下新建继承 BaseSource 的模块并定义 key 即可自动生效。

用法:
    python3 monitor.py                 # 全源检测，生成日报
    python3 monitor.py --init          # 强制重建基线（清空全部已见记录后重新收录）
    python3 monitor.py --baseline      # 只刷新基线，不产生"新增"记录
    python3 monitor.py --source ndcpa  # 只检测指定源

新增判定与基线
--------------
- 新增源首次出现时自动建立基线：条目写入已见记录，但不计入"新增"，
  避免新接入的源在首日把几百条历史条目全部推上"最新更新"栏目。
- --baseline：所有源都只更新基线，不产生任何新增记录，也不改写
  "最新更新"栏目（用于手工重建基线或源结构变化后的静默刷新）。
- --init：强制重建基线，所有源的已见记录清空后按本次抓取结果重新收录，
  并把"最新更新"栏目标记为"系统初始化"。
"""

import os
import re
import json
import sys
from datetime import datetime, date, timezone, timedelta
from pathlib import Path

import requests

SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
REPORT_DIR = SCRIPT_DIR / "reports"
REPORT_DIR.mkdir(exist_ok=True)

from sources import SeenStore, detect_new, BaseSource
import importlib
import pkgutil


# ---- 自动数据源发现 ----
# 新增数据源：只需在 sources/ 下新建一个继承 BaseSource 且定义 key 的模块，
# 重启/重新运行即自动生效，无需修改本文件。
def discover_sources():
    """扫描 sources 包，自动加载所有 BaseSource 子类"""
    found = {}
    package = __import__("sources", fromlist=["__path__"])
    for _, modname, _ in pkgutil.iter_modules(package.__path__):
        # 跳过包初始化与纯工具模块
        if modname in ("__init__", "browser"):
            continue
        try:
            module = importlib.import_module(f"sources.{modname}")
        except Exception as e:
            print(f"  [警告] 加载源模块失败 sources.{modname}: {e}")
            continue
        for name in dir(module):
            obj = getattr(module, name)
            if (isinstance(obj, type)
                    and issubclass(obj, BaseSource)
                    and obj is not BaseSource
                    and getattr(obj, "key", None)):
                found[obj.key] = obj()
    return dict(sorted(found.items()))


ALL_SOURCES = discover_sources()


def run_monitor(sources: dict, init_mode: bool = False, baseline_mode: bool = False):
    """执行多源监测

    参数
    ----
    init_mode     : --init，强制重建基线（清空全部已见记录后重新收录）
    baseline_mode : --baseline，只刷新基线，不产生新增记录

    新源自动基线
    ------------
    某个 key 第一次出现在 all_items.json 中时，它的所有条目都属于"历史存量"，
    不应作为"新增"推送到栏目。此时条目照常写入 ids/items 建立基线，但不会
    进入 all_new —— 否则新接入的源首日就会把几百条历史条目全部刷屏。
    """
    store = SeenStore(DATA_DIR)
    all_data = store.load()
    all_new = {}

    # 记录哪些源是本次运行前就存在的（用于判定"新源首次出现"）
    known_keys = set(all_data.keys())

    # --init：强制重建基线，清空全部已见记录
    if init_mode:
        print("  [初始化] 清空全部已见记录，按本次抓取结果重建基线")
        all_data = {}
        known_keys = set()  # 初始化时所有源都视为"首次出现"，不产生新增

    # 初始化每个源
    for key in sources:
        src_data = all_data.get(key, {"ids": set(), "items": []})
        if isinstance(src_data["ids"], list):
            src_data["ids"] = set(src_data["ids"])
        all_data[key] = src_data

    # 逐个抓取
    for key, source in sources.items():
        print(f"\n{'='*50}")
        print(f"  [{source.name}] {source.key}")
        print(f"{'='*50}")

        try:
            items = source.fetch_items()
        except Exception as e:
            print(f"  [错误] 抓取失败: {e}")
            continue

        if not items:
            print(f"  未抓取到任何条目（可能被WAF拦截或页面结构变化）")
            continue

        print(f"  共获取 {len(items)} 条，最新3条:")
        for item in items[:3]:
            print(f"    [{item.get('date', '?')}] {item['title'][:60]}")

        is_new_source = key not in known_keys

        # 检测新增
        new_items = detect_new(all_data, key, items)

        if not new_items:
            print(f"  [无新增]")
            continue

        # 基线模式 / 新源首次出现：只建立基线，不报新增
        if baseline_mode or is_new_source:
            if baseline_mode:
                reason = "基线模式"
            elif init_mode:
                reason = "初始化重建基线"
            else:
                reason = "新源首次出现，自动建立基线"
            print(f"  [基线] 收录 {len(new_items)} 条（{reason}，不计入新增）")
            continue

        print(f"  [新增] {len(new_items)} 条")
        all_new[key] = new_items

    # 保存
    store.save(all_data)

    # 生成报告
    report_path = generate_report(all_new, all_data)
    return all_new, report_path


def generate_report(all_new: dict, all_data: dict) -> Path:
    """生成多源日报"""
    today_str = date.today().isoformat()
    report_path = REPORT_DIR / f"report_{today_str}.md"

    total_new = sum(len(v) for v in all_new.values())

    lines = [
        "# 传染病公文多源监测日报",
        "",
        f"**日期**: {today_str}",
        f"**监测时间**: {datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')} (北京时间)",
        f"**监测源数**: {len(ALL_SOURCES)}",
        f"**新增总计**: {total_new} 条",
        "",
        "---",
        "",
    ]

    if all_new:
        lines.append("## 新增内容")
        lines.append("")
        for key, items in all_new.items():
            src = ALL_SOURCES.get(key)
            src_name = src.name if src else key
            lines.append(f"### {src_name} ({len(items)}条)")
            lines.append("")
            for item in items:
                lines.append(f"- **[{item['title']}]({item['url']})**")
                lines.append(f"  - 来源: {item.get('source_name', '')} / {item.get('category', '')}")
                lines.append(f"  - 日期: {item.get('date', '未知')}")
                lines.append("")
    else:
        lines.append("## 今日无新增")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("## 各源最新动态")
    lines.append("")

    for key, src_data in all_data.items():
        src = ALL_SOURCES.get(key)
        src_name = src.name if src else key
        items = src_data.get("items", [])
        if items:
            lines.append(f"### {src_name}（最近{min(3, len(items))}条）")
            lines.append("")
            for item in items[:3]:
                date_str = item.get("date", "?")
                title = item["title"][:60]
                lines.append(f"| {date_str} | [{title}]({item['url']}) |")
            lines.append("")

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    return report_path


def _parse_beijing(s: str):
    """从 'YYYY-MM-DD HH:MM (北京时间)' 解析出带 UTC+8 时区的 datetime，失败返回 None"""
    if not s:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", s)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(
            tzinfo=timezone(timedelta(hours=8)))
    except ValueError:
        return None


def _run_metadata(today: str, now_str: str, new_count: int, today_count: int) -> dict:
    """记录本次运行状态，供 07:00 推送脚本判断“今天是否已采集、新增多少”。"""
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if run_id and repo else ""
    return {
        "date": today,
        "at": now_str,
        "new_count": new_count,
        "today_count": today_count,
        "trigger": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "run_id": run_id,
        "run_url": run_url,
    }


def _merge_latest_items(old_items: list, new_items: list) -> list:
    """同一北京时间日内合并新增批次，按 URL+标题去重，避免第二次运行覆盖掉第一批。"""
    merged = []
    seen = set()
    for it in list(new_items) + list(old_items):
        key = (it.get("url", ""), it.get("title", ""), it.get("source_key", ""))
        if key in seen:
            continue
        seen.add(key)
        merged.append(it)
    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    return merged


def save_latest_updates(new_items: dict, init_mode: bool):
    """保存本次运行新增的条目，供站点“最新更新”栏目和 07:00 飞书推送使用。

    规则：
    - 本次有新增：写入本次新批次；若当天已有批次，则按 URL+标题合并，绝不丢当天早先的批次。
    - 本次无新增：保留上一批内容用于站点展示（粘性，超过 3 天则清空栏目）；
      但绝不把当天已有新增覆盖成 0 条。
    - last_run 记录本次运行状态（date/new_count/today_count/trigger/run_id/run_url），
      07:00 读取时据此区分“今天采集成功且无新增”和“今天尚未采集/采集失败”。
    """
    latest_path = DATA_DIR / "latest_updates.json"
    now_bj = datetime.now(timezone(timedelta(hours=8)))
    today = now_bj.strftime("%Y-%m-%d")
    now_str = now_bj.strftime("%Y-%m-%d %H:%M (北京时间)")

    old = {}
    try:
        if latest_path.exists():
            loaded = json.loads(latest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                old = loaded
    except Exception as e:
        print(f"  [警告] 读取旧 latest_updates.json 失败，按空记录处理: {e}")

    old_items = old.get("items") if isinstance(old.get("items"), list) else []
    old_last = old.get("last_run") if isinstance(old.get("last_run"), dict) else {}
    old_date = old_last.get("date", "")
    if not old_date:
        old_dt = _parse_beijing(old.get("updated_at", ""))
        old_date = old_dt.strftime("%Y-%m-%d") if old_dt else ""

    if init_mode:
        payload = {
            "updated_at": now_str,
            "is_init": True,
            "count": 0,
            "items": [],
            "last_run": _run_metadata(today, now_str, 0, 0),
        }
        latest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("  [最新更新] 初始化完成，栏目已重置")
        return

    flat = []
    for key, items in new_items.items():
        src = ALL_SOURCES.get(key)
        src_name = src.name if src else key
        for it in items:
            flat.append({
                "source_key": key,
                "source_name": it.get("source_name") or src_name,
                "title": it.get("title", ""),
                "date": it.get("date", ""),
                "url": it.get("url", "#"),
                "category": it.get("category", ""),
            })
    flat.sort(key=lambda x: x.get("date", ""), reverse=True)

    if flat:
        # 当天已有批次（today_count>0）时合并；昨天保留下来用于展示的旧批次不混入今天
        if old_date == today:
            old_today_count = old_last.get("today_count")
            if old_today_count is None:
                old_today_count = len(old_items)
            if old_today_count > 0:
                items = _merge_latest_items(old_items, flat)
            else:
                items = flat
        else:
            items = flat
        payload = {
            "updated_at": now_str,
            "is_init": False,
            "count": len(items),
            "items": items,
            "last_run": _run_metadata(today, now_str, len(flat), len(items)),
        }
        latest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  [最新更新] 写入 {len(flat)} 条新增（今日累计 {len(items)} 条）")
        return

    # ---- 本次无新增 ----
    if old_date == today:
        # 当天已跑过：保留当天批次与今日累计数，只刷新 last_run
        old_today_count = old_last.get("today_count")
        if old_today_count is None:
            old_today_count = len(old_items)
        payload = {
            "updated_at": old.get("updated_at") or now_str,
            "is_init": old.get("is_init", False),
            "count": len(old_items),
            "items": old_items,
            "last_run": _run_metadata(today, now_str, 0, int(old_today_count or 0)),
        }
        latest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  [最新更新] 本次无新增；保留今日批次 {len(old_items)} 条，7:00 仍可读取")
        return

    # 昨天或更早：检查旧批次是否还能用于站点展示（3 天窗口）
    old_dt = _parse_beijing(old.get("updated_at", ""))
    if old_items and old_dt and (now_bj - old_dt) < timedelta(days=3):
        payload = {
            "updated_at": old.get("updated_at", ""),
            "is_init": old.get("is_init", False),
            "count": len(old_items),
            "items": old_items,
            "last_run": _run_metadata(today, now_str, 0, 0),
        }
        latest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("  [最新更新] 本次无新增；保留上一批用于站点展示，last_run 标记今日 0 新增")
        return

    payload = {
        "updated_at": now_str,
        "is_init": False,
        "count": 0,
        "items": [],
        "last_run": _run_metadata(today, now_str, 0, 0),
    }
    latest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  [最新更新] 本次无新增；旧批次已超过或不存在 3 天展示窗口，栏目清空")

def main():
    init_mode = "--init" in sys.argv
    baseline_mode = "--baseline" in sys.argv

    # 确定启用哪些源
    active_sources = {}
    source_filter = None
    for i, arg in enumerate(sys.argv):
        if arg == "--source" and i + 1 < len(sys.argv):
            source_filter = sys.argv[i + 1]

    if source_filter:
        if source_filter in ALL_SOURCES:
            active_sources = {source_filter: ALL_SOURCES[source_filter]}
        else:
            print(f"未知数据源: {source_filter}")
            print(f"可用: {', '.join(ALL_SOURCES.keys())}")
            sys.exit(1)
    else:
        active_sources = ALL_SOURCES

    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 传染病公文多源监测启动")
    print(f"  启用数据源: {', '.join(s.name for s in active_sources.values())}")
    mode = "初始化（重建基线）" if init_mode else ("基线模式" if baseline_mode else "日常检测")
    print(f"  模式: {mode}")

    new_items, report_path = run_monitor(active_sources, init_mode, baseline_mode)

    if baseline_mode:
        # 基线模式不改写"最新更新"栏目，保留上一次的真实新增记录
        print("  [最新更新] 基线模式，保留原有栏目内容不变")
    else:
        save_latest_updates(new_items, init_mode)

    print(f"\n{'='*50}")
    print(f"监测完成")
    total = sum(len(v) for v in new_items.values())
    print(f"  新增条目: {total} 条")
    for key, items in new_items.items():
        print(f"    {ALL_SOURCES[key].name}: {len(items)} 条")
    print(f"  报告: {report_path}")


if __name__ == "__main__":
    main()
