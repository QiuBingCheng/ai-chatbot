"""評測判分邏輯本身的測試（不需要 chatbot / 模型）：.venv/Scripts/python -m unittest discover -s tools/eval"""

import json
import unittest

from run_eval import judge

HL = {"items": [{"reason": "WAIT_LOT", "pct": 36.7}, {"reason": "WAC", "pct": 2.9}]}
CASE = {"expect": {"tools": ["find_hidden_loss"], "args": {"tool_id": "LAM-KIYO-02"},
                   "pick": {"tool": "find_hidden_loss", "from": "items", "by": "pct", "mode": "max", "label": "reason"}}}


def call(args=None, result=HL):
    return {"name": "find_hidden_loss", "arguments": args or {"tool_id": "LAM-KIYO-02"}, "result": json.dumps(result)}


class JudgeTest(unittest.TestCase):
    def test_faithful_answer_passes(self):
        self.assertEqual(judge(CASE, "最大的是等貨（WAIT_LOT），佔 36.7%。", [call()], 0.5), [])

    def test_alias_is_accepted(self):
        self.assertEqual(judge(CASE, "主要是等貨，約 36.7%", [call()], 0.5), [])

    def test_wrong_pick_fails(self):
        self.assertTrue(judge(CASE, "最大的是 WAC，佔 2.9%。", [call()], 0.5))

    def test_fabricated_number_fails(self):
        fails = judge(CASE, "最大的是 WAIT_LOT，佔 41.5%。", [call()], 0.5)
        self.assertTrue(any("沒有出現在工具回傳" in f for f in fails))

    def test_wrong_args_fails(self):
        self.assertTrue(judge(CASE, "WAIT_LOT 36.7%", [call({"tool_id": "LAM-KIYO-01"})], 0.5))

    def test_no_tool_call_fails(self):
        self.assertTrue(judge(CASE, "WAIT_LOT 36.7%", [], 0.5))

    def test_no_tools_case(self):
        case = {"expect": {"no_tools": True}}
        self.assertEqual(judge(case, "你好", [], 0.5), [])
        self.assertTrue(judge(case, "你好", [call()], 0.5))


if __name__ == "__main__":
    unittest.main()
