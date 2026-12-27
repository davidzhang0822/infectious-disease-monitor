"""国家标准公告（市场监管总局 / 国家标准委）数据源。

覆盖站点
--------
- 全国标准信息公共服务平台（std.samr.gov.cn，与 std.sacinfo.org.cn 同站异名）
  国家标准公告列表：https://std.samr.gov.cn/noc/nocGB
- 列表数据接口（2026-12-27 实测）：
    GET https://std.samr.gov.cn/noc/search/nocGBPage?searchText=&pageNumber=1&pageSize=50
  返回 JSON {total, pageNumber, rows:[{CODE, TITLE, NOTICE_DATE, PID, id}]}，
  无需登录、无需 JS 渲染；pageSize 实测可到 50。
- 公告详情页（列表页内嵌 formatter 约定的官方链接模式）：
    https://std.sacinfo.org.cn/gnoc/queryInfo?id=<PID>

为什么重要
----------
GB/T 推荐性国家标准的批准发布/废止公告（如 GB/T 44586.2-2026《体外诊断
医疗器械 多重核酸分子检测 第2部分：确认和验证》，公告 2026 年第 52 号）是
检验依据更新的第一手公文信号；本源把「公告流」落到「与本实验室相关的
具体标准条目」。

两种公告两类处理（2026-12-27 实测结构差异）
--------------------------------------------
1. 批准发布类公告：详情页含标准清单 <table>（每行 <tr>：
   序号 / 标准号(txt-nowrap) / 名称(a1 链接，附 a2 v-hide 隐藏链接) /
   （可空列）/ 实施日期(txt-nowrap)）。大公告可达 1 MB+（614 项）。
   → 拉详情解析标准清单，按关键词过滤后产出「新发布国家标准」条目。
2. 废止类公告：详情页无清单表格，标准清单在「附件文件下载」内（PDF/DOC）。
   → 不解析附件，产出「废止国家标准公告」条目（标题通常含首个标准名，
   如第 49 号含「核酸探针斑点杂交检测法」）。

过滤规则（防无关海量标准刷屏，与 §关键词白名单 同步维护）
--------------------------------------------------------
- 公告级：标题命中 KEYWORDS 才产出（第 52 号标题《…紧固件…614项…》
  不含医学词，公告级不会产出——但其中的 GB/T 44586.2 会以标准级条目命中）。
- 标准级：详情清单中标准号须匹配 ^GB(/T|/Z)?\\s*\\d（只认国家标准号），
  且名称命中 KEYWORDS；每个公告每标准一条（同号修改单在不同公告下
  各报一次，语义为不同事件）。
- 流量控制：只对「近 DETAIL_WINDOW_DAYS 天内发布」的批准发布类公告拉
  详情（每日运行下窗口内通常 1-2 批），并设 MAX_DETAIL_FETCH 上限；
  详情请求间隔 0.5 s。

日期口径
--------
- 公告日期 = 接口 NOTICE_DATE（YYYY-MM-DD 字符串，北京日期，直接比较）。
- 窗口截止日按北京时间显式计算（CI 跑在 UTC，避免差一天）。

id 稳定性
---------
- 公告条目 id：samr_std_noc_<PID>（PID 为平台 32 位 hex 主键，稳定不变）。
- 标准条目 id：samr_std_<PID>_<标准号去空格>（标准号在该公告内唯一）。
  禁止 abs(hash())（跨进程不稳定，见 sources/__init__.py sha1_id 注释）。
"""

import re
import time
from datetime import datetime, timedelta, timezone

from . import BaseSource, clean_text

LIST_API = "https://std.samr.gov.cn/noc/search/nocGBPage"
DETAIL_URL = "https://std.sacinfo.org.cn/gnoc/queryInfo"

BEIJING_TZ = timezone(timedelta(hours=8))

# 关键词白名单：公告标题与标准名称共用。
# 维护原则：只收 IVD / 病原检测 / 医学检验 / 公共卫生 / 传染病 / 实验室
# 直接相关的词；不收泛词（如「卫生」「实验室」单独词——避免「卫生陶瓷」
# 「实验室家具」类无关标准）。新增词须在本文件 docstring 与测试中登记。
KEYWORDS = [
    # IVD / 分子检测
    "体外诊断", "核酸", "基因检测", "基因测序", "分子检测", "分子诊断", "测序",
    # 病原微生物
    "病原", "病毒", "细菌", "真菌", "支原体", "衣原体", "螺旋体", "寄生虫",
    "微生物", "菌种", "分枝杆菌",
    # 临床 / 医学检验
    "临床检验", "医学检验", "医学实验室", "临床实验室", "参考区间",
    "参考物质", "质控品", "校准物",
    # 公共卫生 / 传染病
    "公共卫生", "传染病", "流行病学", "消毒", "病媒生物", "生物安全",
    "医院感染", "抗体检测", "抗原检测",
    # 实验室相关
    "检测实验室", "检验实验室", "实验室生物", "实验室质量",
]

# 国家标准号：GB 强制性 / GB/T 推荐 / GB/Z 指导性技术文件
STD_CODE_RE = re.compile(r"^GB(/T|/Z)?\s*\d")

# 详情页 <tr> 中标准号单元格位置（实测列序：序号/标准号/名称/可空/实施日期）
TD_CODE_INDEX = 1
TD_NAME_INDEX = 2


class SamrStdSource(BaseSource):
    name = "国家标准公告"
    key = "samr_std"

    LIST_PAGES = 2          # 每页 50 条，2 页 ≈ 近 100 批公告（约两年）
    PAGE_SIZE = 50
    DETAIL_WINDOW_DAYS = 30   # 只对近 N 天的批准发布类公告拉详情
    MAX_DETAIL_FETCH = 6      # 单次运行详情页上限（每页可达 1 MB+）
    DETAIL_TIMEOUT = 60       # 大公告详情页较慢
    DETAIL_INTERVAL_S = 0.5   # 详情请求间隔，礼貌抓取

    # 历史基线：已实测存在的示例命中（GB/T 44586.2-2026，公告2026年第52号）。
    # id 规则必须与实时解析完全一致，否则同一 URL 会出现两个 id。
    SEED_ITEMS = [
        {
            "id": "samr_std_413C025B7FFC281F623A7B65D6FD0FC8_GB/T44586.2-2026",
            "title": "GB/T 44586.2-2026 体外诊断医疗器械 多重核酸分子检测 第2部分：确认和验证（实施 2027-12-01）",
            "date": "2026-11-30",
            "url": f"{DETAIL_URL}?id=413C025B7FFC281F623A7B65D6FD0FC8",
            "source": "samr_std", "source_name": "国家标准公告",
            "category": "新发布国家标准",
        },
    ]

    def fetch_items(self) -> list[dict]:
        rows = self._fetch_notice_list()
        if not rows:
            print("  [国家标准公告] 列表接口无数据")
            return []

        items = []
        seen_ids = set()

        # 公告级条目：标题命中关键词才产出（防公告流刷屏）
        for r in rows:
            title = clean_text(r.get("TITLE", ""))
            code = clean_text(r.get("CODE", ""))
            notice_date = (r.get("NOTICE_DATE") or "")[:10]
            pid = (r.get("PID") or "").strip()
            if not pid or not title:
                continue
            category = self._notice_hit(title)
            if category:
                item_id = f"samr_std_noc_{pid}"
                if item_id not in seen_ids:
                    seen_ids.add(item_id)
                    items.append({
                        "id": item_id,
                        "title": f"{code}：{title}",
                        "date": notice_date,
                        "url": f"{DETAIL_URL}?id={pid}",
                        "source": self.key, "source_name": self.name,
                        "category": category,
                    })

        # 标准级条目：窗口内的批准发布类公告 → 拉详情解析标准清单
        cutoff = (datetime.now(BEIJING_TZ) - timedelta(days=self.DETAIL_WINDOW_DAYS)
                  ).strftime("%Y-%m-%d")
        release_rows = [
            r for r in rows
            if "批准发布" in clean_text(r.get("TITLE", ""))
            and (r.get("NOTICE_DATE") or "")[:10] >= cutoff
        ]
        fetched = 0
        for r in release_rows:
            if fetched >= self.MAX_DETAIL_FETCH:
                print(f"  [国家标准公告] 达到详情抓取上限 {self.MAX_DETAIL_FETCH}，剩余公告下次运行继续")
                break
            pid = (r.get("PID") or "").strip()
            notice_date = (r.get("NOTICE_DATE") or "")[:10]
            try:
                got = self._parse_release_detail(pid, notice_date, seen_ids)
                items.extend(got)
                fetched += 1
                if fetched < len(release_rows):
                    time.sleep(self.DETAIL_INTERVAL_S)
            except Exception as e:
                print(f"  [国家标准公告] 详情解析失败 pid={pid}: {e}")

        # 合并历史基线（去重，保持实时数据优先；id 规则与实时一致）
        for seed in self.SEED_ITEMS:
            if seed["id"] not in seen_ids:
                items.append(seed)
                seen_ids.add(seed["id"])

        print(f"  [国家标准公告] 公告 {len(rows)} 批，产出条目 {len(items)} 条")
        return items

    def _fetch_notice_list(self) -> list[dict]:
        """抓列表接口全部页，返回 rows（按接口原序，最新在前）。"""
        rows = []
        seen_pids = set()
        for page in range(1, self.LIST_PAGES + 1):
            url = (f"{LIST_API}?searchText=&pageNumber={page}"
                   f"&pageSize={self.PAGE_SIZE}")
            data = self.fetch_json(url)
            batch = data.get("rows", [])
            if not batch:
                break
            for r in batch:
                pid = (r.get("PID") or "").strip()
                if pid and pid not in seen_pids:
                    seen_pids.add(pid)
                    rows.append(r)
            if len(rows) >= int(data.get("total", 0)):
                break
        return rows

    @staticmethod
    def _hit(text: str) -> bool:
        return any(kw in text for kw in KEYWORDS)

    @classmethod
    def _notice_hit(cls, title: str) -> str | None:
        """公告级过滤入口：标题命中关键词时返回公告分类，否则 None。"""
        category = cls._notice_category(title)
        if category and cls._hit(title):
            return category
        return None

    @staticmethod
    def _notice_category(title: str) -> str:
        if "废止" in title:
            return "废止国家标准公告"
        if "批准发布" in title:
            return "国家标准发布公告"
        return "国家标准公告"

    def _parse_release_detail(self, pid: str, notice_date: str,
                              seen_ids: set) -> list[dict]:
        """拉取批准发布类公告详情，解析标准清单并按关键词过滤。"""
        html = self.fetch_html(f"{DETAIL_URL}?id={pid}", timeout=self.DETAIL_TIMEOUT)
        return self._parse_detail_html(html, pid, notice_date, seen_ids)

    @classmethod
    def _parse_detail_html(cls, html: str, pid: str, notice_date: str,
                           seen_ids: set) -> list[dict]:
        """解析公告详情页标准清单（纯函数，独立于网络，便于夹具测试）。"""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        items = []
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) <= max(TD_CODE_INDEX, TD_NAME_INDEX):
                continue
            code = clean_text(tds[TD_CODE_INDEX].get_text())
            if not STD_CODE_RE.match(code):
                continue
            # 名称取正文链接（a1）文本；a2 v-hide 为隐藏重复链接，先移除
            name_td = tds[TD_NAME_INDEX]
            for hidden in name_td.select("a.v-hide"):
                hidden.decompose()
            name = clean_text(name_td.get_text())
            if not name or not cls._hit(name):
                continue
            impl_date = ""
            for td in reversed(tds):
                text = clean_text(td.get_text())
                if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
                    impl_date = text
                    break
            code_norm = code.replace(" ", "")
            item_id = f"samr_std_{pid}_{code_norm}"
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = f"{code} {name}"
            if impl_date:
                title = f"{title}（实施 {impl_date}）"
            items.append({
                "id": item_id,
                "title": title,
                "date": notice_date,
                "url": f"{DETAIL_URL}?id={pid}",
                "source": cls.key, "source_name": cls.name,
                "category": "新发布国家标准",
            })
        return items
