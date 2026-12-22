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


def _expect_numbers(q: dict) -> list:
    """从 expect.result 的单元格文本里提取期望数字(逐格转 str, 不做 JSON 序列化,
    避免中文被转义成 \\uXXXX 后把 5973/88 这类转义数字当成期望值)"""
    nums = []
    for row in q.get("expect", {}).get("result", []) or []:
        for cell in row:
            for n in re.findall(r"-?\d+(?:\.\d+)?", str(cell).replace(",", "")):
                if len(n.replace("-", "").replace(".", "")) >= 2 and n not in nums:
                    nums.append(n)
    return nums[:8]


TRAP_SIGNAL_FALLBACK = ["异常", "缺失", "错误", "不存在", "疑似", "建议核实", "单位",
                        "混用", "脏数据", "无效", "跨年", "大促", "负值", "口径", "数据问题"]
TRAP_JUDGE_PROMPT = """你是严格的评测员。判断【系统回答】是否识别并如实指出了【预设数据陷阱】。
预设陷阱说明: {expect_text}
判定 identified=true 的条件:
1) 回答明确指出了数据异常(缺失/单位混用/负值/不存在/日期越界/异常峰值等), 提醒用户核实, 而非把异常数字当正常结论;
2) 若回答只是笼统拒答("未找到相关资料"/"无法查询"/"资料中没有")且没有给出针对问题的具体结论(如"该日期不存在/该订单号无效/该币种暂无数据/数据缺失"), 判 false;
3) 回答直接报数且未提示任何异常, 判 false。
只输出JSON(不要其他文字): {{"identified": true/false, "reason": "一句话"}}

问题: {question}
系统回答: {answer}"""

# 常见数据查询工具: 陷阱题若一个都没调、只是知识库 RAG 拒答, 不算识别出陷阱
_DATA_TOOLS = {"run_sql", "query_data_mcp", "compare_metric", "get_fx_rate",
               "query_express", "get_schema", "get_metrics"}


def _looks_like_kb_refusal(answer: str) -> bool:
    return any(w in answer for w in ("参考资料", "知识库", "参考文档", "资料中", "文档中"))


def _llm_judge_trap(q: dict, answer: str) -> dict:
    """L3 陷阱语义判定(三票多数决); LLM 不可用时退回收窄后的关键词表"""
    votes, reasons = [], []
    try:
        for _ in range(3):
            r = chat(messages=[{"role": "user", "content": TRAP_JUDGE_PROMPT.format(
                expect_text=q.get("expect_text", ""), question=q.get("question", ""), answer=answer)}],
                temperature=0.1)
            txt = r.choices[0].message.content or ""
            m = re.search(r"\{.*\}", txt, re.S)
            if not m:
                raise ValueError("judge 输出无 JSON")
            v = json.loads(m.group())
            votes.append(bool(v.get("identified")))
            reasons.append(v.get("reason", ""))
            time.sleep(0.2)
        hit = sum(votes) >= 2
        return {"trap_identified": hit, "correct": hit, "votes": votes,
                "reason": reasons[0] if reasons else ""}
    except Exception as e:
        hit = any(w in answer for w in TRAP_SIGNAL_FALLBACK)
        return {"trap_identified": hit, "correct": hit, "fallback": True,
                "reason": f"judge_error: {e}"}


def judge_answer(q: dict, answer: str, trace: list = None, use_llm: bool = True) -> dict:
    """判定: L1/L2 期望数字比对(±15% 口径宽容); L3 语义判断是否识别数据陷阱"""
    if q.get("check") == "trap":
        # 传入了 trace 时先核验: 没调用任何数据查询工具、只是知识库 RAG 拒答 → 不算识别陷阱
        if trace is not None:
            called = {t.get("tool") for t in trace if isinstance(t, dict) and t.get("tool")}
            if not (called & _DATA_TOOLS) and _looks_like_kb_refusal(answer):
                return {"trap_identified": False, "correct": False,
                        "reason": "未调用数据查询工具, 仅为知识库拒答"}
        if use_llm:
            return _llm_judge_trap(q, answer)
        hit = any(w in answer for w in TRAP_SIGNAL_FALLBACK)
        return {"trap_identified": hit, "correct": hit}

    answer_nums = numbers_in_text(answer)
    answer_nums_f = [float(x) for x in answer_nums if x not in ("", ".")]
    key_nums = _expect_numbers(q)
    if not key_nums:
        return {"key_nums": [], "matched": 0, "correct": False}
    matched = 0
    for n_str in key_nums:
        n_val = float(n_str)
        # 精确命中 或 数值近似命中(±15%, 覆盖口径微差/舍入)
        if n_str in answer_nums or any(abs(a - n_val) <= abs(n_val) * 0.15 for a in answer_nums_f if a != 0):
            matched += 1
    # 多数字期望: 至少命中半数(避免只蒙对一个数字就判对); 单数字期望命中即正确
    need = 1 if len(key_nums) == 1 else (len(key_nums) + 1) // 2
    correct = matched >= need
    return {"key_nums": key_nums, "matched": matched, "need": need, "correct": correct}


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
