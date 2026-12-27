"""samr_std（国家标准公告源）单元测试。

夹具取自 2026-12-27 对 std.samr.gov.cn / std.sacinfo.org.cn 的实测响应片段
（公告2026年第52号批准发布、第49号废止、列表接口 JSON 字段结构），只含
公开公告信息。全部测试不联网。

运行：python3 -m unittest tests.test_samr_std -v
"""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sources.samr_std import (  # noqa: E402
    KEYWORDS,
    STD_CODE_RE,
    SamrStdSource,
)

# ── 夹具：列表接口 JSON（实测字段名与取值结构） ──────────────────────
LIST_ROWS = json.loads(r'''
[
 {"CODE": "2026年第52号",
  "TITLE": "关于批准发布《紧固件 开槽锥端紧定螺钉》等614项推荐性国家标准和1项推荐性\r\n国家标准修改单的公告",
  "NOTICE_DATE": "2026-11-30",
  "PID": "413C025B7FFC281F623A7B65D6FD0FC8",
  "id": "60F0482C7AFACCE9E06397BE0A0ADE25"},
 {"CODE": "2026年第49号",
  "TITLE": "关于废止《白斑综合征（WSD）诊断规程\r\n第1部分：核酸探针斑点杂交检测法》等\r\n8项推荐性国家标准的公告",
  "NOTICE_DATE": "2026-11-30",
  "PID": "8BD60164E20DF11500BDE6E49575438D",
  "id": "61B5ADA56B764EACE06397BE0A0A0881"},
 {"CODE": "2026年第21号",
  "TITLE": "关于批准发布《工程机械 高速缓冲阀》等150项推荐性国家标准的公告",
  "NOTICE_DATE": "2026-06-20",
  "PID": "AAAATESTPID0001",
  "id": "x1"}
]
''')

# ── 夹具：批准发布公告详情页 <table> 片段（实测列序与 a2 v-hide 结构） ──
DETAIL_HTML = """
<table>
 <tr><td>397</td><td class="txt-nowrap">GB/T 12766-2026</td><td>
   <a href="javascript:;" class="a1" onclick="showDetail(this,event)"
      data-param="{buzStdProjectId:1,isAmd:'n'}">紧固件 开槽锥端紧定螺钉</a>
   <a class="a2 v-hide" href="/gnoc/queryItemInfoPlat?projectId=1&amp;type=GB_INFO">紧固件 开槽锥端紧定螺钉</a>
 </td><td></td><td class="txt-nowrap">2027-06-01</td></tr>
 <tr><td>398</td><td class="txt-nowrap">GB/T 44586.2-2026</td><td>
   <a href="javascript:;" class="a1" onclick="showDetail(this,event)"
      data-param="{buzStdProjectId:1017094,isAmd:'n'}">
   体外诊断医疗器械 多重核酸分子检测 第2部分：确认和验证
   </a>
   <a class="a2 v-hide" href="/gnoc/queryItemInfoPlat?projectId=1017094&amp;type=GB_INFO">
   体外诊断医疗器械 多重核酸分子检测 第2部分：确认和验证
   </a>
 </td><td></td><td class="txt-nowrap">2027-12-01</td></tr>
 <tr><td>399</td><td class="txt-nowrap">GB/Z 367-2026</td><td>
   <a href="javascript:;" class="a1">医学实验室 ISO 15189在病理学中的应用指南</a>
 </td><td></td><td class="txt-nowrap">2026-11-30</td></tr>
 <tr><td colspan="2">公告基本信息</td><td>2026年第52号</td></tr>
</table>
"""

PID_52 = "413C025B7FFC281F623A7B65D6FD0FC8"


class TestStdCodeRegex(unittest.TestCase):
    def test_gb_family_recognized(self):
        for code in ("GB 2763-2021", "GB/T 44586.2-2026", "GB/Z 367-2026"):
            self.assertRegex(code, STD_CODE_RE)

    def test_non_gb_rejected(self):
        for code in ("", "公告基本信息", "YY/T 0456-2023", "附件文件下载"):
            self.assertIsNone(STD_CODE_RE.match(code), code)


class TestKeywordRules(unittest.TestCase):
    def test_gb44586_hit(self):
        name = "体外诊断医疗器械 多重核酸分子检测 第2部分：确认和验证"
        self.assertTrue(SamrStdSource._hit(name))

    def test_fixture_kws_cover_target(self):
        # 关键词白名单必须保证验收标准 GB/T 44586.2-2026 可命中
        self.assertIn("体外诊断", KEYWORDS)
        self.assertIn("核酸", KEYWORDS)

    def test_generic_terms_not_in_whitelist(self):
        # 防无关标准刷屏：泛词不得进入白名单
        for bad in ("卫生", "实验室", "检测"):
            self.assertNotIn(bad, KEYWORDS)


class TestParseDetailHtml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = SamrStdSource._parse_detail_html(
            DETAIL_HTML, PID_52, "2026-11-30", set())

    def test_only_keyword_hits(self):
        titles = [it["title"] for it in self.items]
        self.assertEqual(len(self.items), 2)
        self.assertTrue(any("GB/T 44586.2" in t for t in titles))
        self.assertTrue(any("GB/Z 367" in t for t in titles))
        # 紧固件（无关标准）不得产出
        self.assertTrue(all("紧固件" not in t for t in titles))

    def test_hidden_link_text_not_duplicated(self):
        # a2 v-hide 隐藏链接必须移除，名称不得重复
        target = next(it for it in self.items if "44586.2" in it["title"])
        self.assertNotIn("体外诊断医疗器械 多重核酸分子检测 第2部分：确认和验证 体外诊断",
                         target["title"])
        self.assertEqual(target["title"],
                         "GB/T 44586.2-2026 体外诊断医疗器械 多重核酸分子检测 "
                         "第2部分：确认和验证（实施 2027-12-01）")

    def test_id_rule_matches_seed(self):
        # 实时解析 id 必须与 SEED_ITEMS 完全一致（防同 URL 双条目）
        target = next(it for it in self.items if "44586.2" in it["title"])
        self.assertEqual(target["id"], SamrStdSource.SEED_ITEMS[0]["id"])

    def test_dates_and_url(self):
        target = next(it for it in self.items if "44586.2" in it["title"])
        self.assertEqual(target["date"], "2026-11-30")
        self.assertEqual(target["category"], "新发布国家标准")
        self.assertIn(f"id={PID_52}", target["url"])


class TestNoticeItems(unittest.TestCase):
    """公告级条目：标题过滤 + category 判定。"""

    def test_release_notice_title_filtered_out(self):
        # 第52号标题无医学词 → 公告级不产出（其标准由详情级命中）
        src = SamrStdSource()
        self.assertIsNone(src._notice_hit(
            "关于批准发布《紧固件 开槽锥端紧定螺钉》等614项推荐性国家标准和1项"
            "推荐性国家标准修改单的公告"))

    def test_recall_notice_hits(self):
        src = SamrStdSource()
        got = src._notice_hit(
            "关于废止《白斑综合征（WSD）诊断规程 第1部分：核酸探针斑点杂交检测法》"
            "等8项推荐性国家标准的公告")
        self.assertEqual(got, "废止国家标准公告")


if __name__ == "__main__":
    unittest.main()
