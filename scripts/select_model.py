#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
主力模型选型评测: 候选模型各跑N次数据题, 统计「真调工具并答对」的比率
根因: glm-4-flash-250414 对 function calling 不稳(调完日期工具就放弃)
目标: 用多次运行通过率选出更稳的主力模型
"""
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from llm import chat

# 数据题(含正确答案锚点, 用于判定答对)
TASKS = [
    {"q": "2026年10月总销售额是多少", "key": "271817"},
    {"q": "客服部有多少人",           "key": "23"},
    {"q": "各品类退货率是多少",        "key": "8"},   # 退货率都是8%左右
]
CANDIDATES = ["glm-4-flash-250414", "glm-4-flash", "glm-4.5-flash"]
RUNS = 3


def run_once(model, question):
    """临时把 model 设为 flagship, 跑一次数据 Agent, 返回 (调了工具, 答对)"""
    config.MODELS["flagship"] = model
    # 重新加载 agent_loop 使其用新模型(它 import 时读 config.get_model)
    for m in list(sys.modules):
        if m in ("agent_loop", "agentic_rag"):
            del sys.modules[m]
    from agent_loop import run_agent
    r = run_agent(f"帮我用工具查询: {question}", verbose=False)
    ans = (r.get("answer") or "").replace(",", "")
    used_tool = any(t.get("tool") for t in r.get("trace", []) if isinstance(t, dict))
    return used_tool, ans


def main():
    # 口径注入(和 server 一致, 排除"没给口径"干扰, 纯测模型工具调用稳定性)
    brief = "【当前日期】2026-12-22\n【指标口径】销售额=SUM(amount) WHERE status IN (completed,shipped)。金额单位元。"
    results = {}
    for model in CANDIDATES:
        tool_ok = ans_ok = 0
        total = len(TASKS) * RUNS
        for task in TASKS:
            for _ in range(RUNS):
                try:
                    used, ans = run_once(model, task["q"] + "\n\n" + brief)
                    tool_ok += used
                    ans_ok += (task["key"] in ans)
                except Exception as e:
                    print(f"    ERR {model} {task['q'][:15]}: {type(e).__name__} {str(e)[:40]}")
                time.sleep(0.5)
        results[model] = {"tool_rate": round(tool_ok / total * 100), "ans_rate": round(ans_ok / total * 100), "n": total}
        print(f"{model}: 调工具 {tool_ok}/{total} ({results[model]['tool_rate']}%) | 答对 {ans_ok}/{total} ({results[model]['ans_rate']}%)")

    print("\n===== 选型结论(按调工具通过率降序) =====")
    for m, r in sorted(results.items(), key=lambda x: -x[1]["tool_rate"]):
        print(f"  {m}: 调工具 {r['tool_rate']}% | 答对 {r['ans_rate']}%")
    out = os.path.join(os.path.dirname(__file__), "..", "eval", "model_selection.json")
    json.dump(results, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n明细: {out}")


if __name__ == "__main__":
    main()
