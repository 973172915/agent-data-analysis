#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 数据题专项评测运行器 (第三批-②)
指标: SQL一次通过率 / 结果正确率 / 陷阱识别率
用法: python eval_data.py [--out v2]
"""
import sys
import json
import time
import re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from llm import chat
from agent_loop import run_agent

EVAL = Path(__file__).parent.parent / "eval" / "data_questions.jsonl"
OUTDIR = Path(__file__).parent.parent / "eval"


def load_questions():
    return [json.loads(l) for l in EVAL.read_text(encoding="utf-8").splitlines() if l.strip()]


def extract_sql_from_trace(trace) -> list:
    """从 trace 提取所有 run_sql 的 SQL(判断一次通过)"""
    sqls, errors = [], 0
    for t in trace:
        if isinstance(t, dict) and t.get("tool") == "run_sql":
            sqls.append(t.get("args", {}).get("sql", ""))
            if isinstance(t.get("result"), dict) and "error" in t["result"]:
                errors += 1
    return sqls, errors


def numbers_in_text(text: str) -> set:
    """提取文本中的数字(用于结果比对)"""
    return set(re.findall(r"-?\d+\.?\d*", text.replace(",", "")))


def judge_answer(q: dict, answer: str, trace: list) -> dict:
    """判定: L1/L2 精确比对数字(口径宽容±15%); L3 检查是否识别异常"""
    if q["check"] == "trap":
        # 陷阱题: 回答中必须出现异常信号词
        signal_words = ["异常", "缺失", "错误", "不存在", "无", "疑似", "建议核实", "没有",
                        "单位", "混用", "脏数据", "无效", "跨年", "大促", "口径", "负"]
        hit = any(w in answer for w in signal_words)
        return {"trap_identified": hit, "correct": hit}
    # L1/L2: 期望数字出现在回答中(宽容匹配: 处理千分位/四舍五入/口径微差)
    expect_nums = numbers_in_text(json.dumps(q["expect"]["result"]))
    answer_nums = numbers_in_text(answer)
    answer_nums_f = [float(x) for x in answer_nums if x not in ("", ".")]
    key_nums = [n for n in list(expect_nums) if len(n) >= 2][:5]
    matched = 0
    for n_str in key_nums:
        n_val = float(n_str)
        # 精确命中 或 数值近似命中(±15%, 覆盖口径微差/舍入)
        if n_str in answer_nums or any(abs(a - n_val) <= abs(n_val) * 0.15 for a in answer_nums_f if a != 0):
            matched += 1
    correct = matched >= 1
    return {"key_nums": key_nums, "matched": matched, "correct": correct}


def run(out_name="v2", limit=None):
    qs = load_questions()
    if limit:
        qs = qs[:limit]
    results = []
    stats = {"sql_first_pass": 0, "correct": 0, "trap_identified": 0}
    trap_total = 0
    t0 = time.time()
    for i, q in enumerate(qs, 1):
        r = run_agent(q["question"], verbose=False)
        ans = r["answer"]
        sqls, sql_errors = extract_sql_from_trace(r["trace"])
        first_pass = len(sqls) > 0 and sql_errors == 0
        if q["difficulty"] != "L3":
            stats["sql_first_pass"] += first_pass
        j = judge_answer(q, ans, r["trace"])
        if q["difficulty"] == "L3":
            trap_total += 1
            stats["trap_identified"] += j["correct"]
        else:
            stats["correct"] += j["correct"]
        results.append({**q, "answer": ans, "judge": j, "first_pass": first_pass,
                        "sql_count": len(sqls), "sql_errors": sql_errors})
        mark = "✓" if j["correct"] else "✗"
        print(f"[{i}/{len(qs)}] {mark} {q['id']}({q['difficulty']}) correct={j['correct']} first_pass={first_pass}", flush=True)
        time.sleep(0.5)

    n = len(qs)
    l12 = [r for r in results if r["difficulty"] != "L3"]
    summary = {
        "n": n,
        "sql_first_pass_rate": round(stats["sql_first_pass"] / len(l12) * 100, 1) if l12 else 0,
        "result_correct_rate": round(stats["correct"] / len(l12) * 100, 1) if l12 else 0,
        "trap_identified_rate": round(stats["trap_identified"] / trap_total * 100, 1) if trap_total else 0,
        "elapsed_s": round(time.time() - t0, 1),
    }
    out = OUTDIR / f"data_results_{out_name}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n===== 数据题专项报告 =====")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print(f"\n明细: {out}")


if __name__ == "__main__":
    name = "v2"
    if "--out" in sys.argv:
        name = sys.argv[sys.argv.index("--out") + 1]
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    run(out_name=name, limit=limit)
