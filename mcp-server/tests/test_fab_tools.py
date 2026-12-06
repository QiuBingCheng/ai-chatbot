"""MCP 機台工具的單元測試。

不重算公式，而是驗證兩類事實：
  1. 資料裡「刻意埋好的情境」（見 docs/10 的答案卷）工具有沒有找出來
  2. 不管資料怎麼變都必須成立的不變式（百分比加總、總時間、範圍、錯誤訊息）

在容器內執行（需要 mcp 套件與 data/fab.db）：
    docker compose run --rm --no-deps -v ./mcp-server/tests:/app/tests mcp-server python -m unittest tests.test_fab_tools -v
"""

import unittest

import server as s

START, END = "2026-11-28 00:00", "2026-12-05 00:00"
WEEK_MIN = 7 * 24 * 60


class PlantedScenarios(unittest.TestCase):
    """答案卷：每台機台被埋入的主要問題。"""

    def top_loss(self, tool):
        return s.find_hidden_loss(tool, START, END)["items"][0]["reason"]

    def test_kiyo02_starved_of_lots(self):
        self.assertEqual(self.top_loss("LAM-KIYO-02"), "WAIT_LOT")

    def test_flex01_speed_loss(self):
        self.assertEqual(self.top_loss("LAM-FLEX-01"), "SPEED_LOSS")

    def test_flex02_frequent_wac(self):
        self.assertEqual(self.top_loss("LAM-FLEX-02"), "WAC")

    def test_flex01_pm4_is_busiest_chamber(self):
        units = s.get_unit_utilization("LAM-FLEX-01", START, END)["units"]
        pms = {u: v["busy_pct"] for u, v in units.items() if u.startswith("PM")}
        self.assertEqual(max(pms, key=pms.get), "PM4")

    def test_flex03_is_the_bottleneck_and_kiyo02_the_laziest(self):
        rows = s.compare_equipment(START, END)["tools"]
        by_util = sorted(rows, key=lambda r: r["utilization_pct"])
        self.assertEqual(by_util[0]["tool_id"], "LAM-KIYO-02")
        self.assertEqual(by_util[-1]["tool_id"], "LAM-FLEX-03")

    def test_compare_is_sorted_ascending(self):
        utils = [r["utilization_pct"] for r in s.compare_equipment(START, END)["tools"]]
        self.assertEqual(utils, sorted(utils))


class Invariants(unittest.TestCase):
    def test_breakdown_adds_up(self):
        r = s.get_state_breakdown("LAM-KIYO-01", START, END)
        self.assertEqual(r["total_minutes"], WEEK_MIN)
        self.assertAlmostEqual(sum(v["pct"] for v in r["by_state"].values()), 100, delta=0.3)
        self.assertTrue(0 <= r["utilization_pct"] <= 100)

    def test_utilization_matches_run_share(self):
        r = s.get_state_breakdown("LAM-KIYO-01", START, END)
        self.assertEqual(r["utilization_pct"], r["by_state"]["RUN"]["pct"])

    def test_unit_busy_pct_in_range(self):
        for u, v in s.get_unit_utilization("LAM-FLEX-02", START, END)["units"].items():
            self.assertTrue(0 <= v["busy_pct"] <= 100, u)

    def test_window_is_clipped_to_data_range(self):
        r = s.get_state_breakdown("LAM-KIYO-01", "2026-11-01 00:00", "2027-01-01 00:00")
        self.assertEqual(r["total_minutes"], WEEK_MIN)

    def test_sub_window_total_minutes(self):
        r = s.get_state_breakdown("LAM-KIYO-01", "2026-12-03 09:00", "2026-12-03 11:00")
        self.assertEqual(r["total_minutes"], 120)

    def test_tool_status_has_valid_state(self):
        r = s.get_tool_status("LAM-KIYO-01", "2026-12-03 09:00")
        self.assertIn(r["state"], {"RUN", "STANDBY", "ENGINEERING", "PM", "DOWN"})

    def test_unit_timeline_limits_events(self):
        r = s.get_unit_timeline("LAM-FLEX-01", "PM3", START, END, max_events=5)
        self.assertEqual(r["shown"], 5)
        self.assertGreater(r["total_events"], 5)

    def test_list_equipment(self):
        rows = s.list_equipment()
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["data_to"], END)


class Errors(unittest.TestCase):
    def test_unknown_tool_lists_available(self):
        with self.assertRaisesRegex(ValueError, "可用機台"):
            s.get_state_breakdown("LAM-XX-99", START, END)

    def test_out_of_range(self):
        with self.assertRaisesRegex(ValueError, "超出資料範圍"):
            s.get_state_breakdown("LAM-KIYO-01", "2026-01-01 00:00", "2026-01-02 00:00")

    def test_end_before_start(self):
        with self.assertRaises(ValueError):
            s.get_state_breakdown("LAM-KIYO-01", END, START)

    def test_bad_time_format(self):
        with self.assertRaisesRegex(ValueError, "格式"):
            s.get_state_breakdown("LAM-KIYO-01", "昨天", END)

    def test_unknown_unit(self):
        with self.assertRaisesRegex(ValueError, "可用單元"):
            s.get_unit_timeline("LAM-KIYO-01", "PM9", START, END)


if __name__ == "__main__":
    unittest.main()
