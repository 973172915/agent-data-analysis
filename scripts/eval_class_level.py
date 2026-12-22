#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据题类级评测: 30 题全量走真实路径 answer_dispatch(含日期注入), 量类级通过率
区别于 eval_data.py(走 run_agent 绕过路由) —— 这里打在真实执行路径上
"""
import sys, os, json, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

OUTDIR = os.path.join(os.path.dirname(__file__), "..", "eval")
EVAL = os.path.join(OUTDIR, "data_questions.jsonl")


def load():
    return [json.loads(l) for l in open(EVAL, encoding="utf-8") if l.strip()]


def judge(q, answer, trace=None):
    """复用 eval_data 修正后的判定口径(数字比对修正 + 陷阱语义判定)"""
    from eval_data import judge_answer
    return bool(judge_answer(q, answer, trace=trace).get("correct"))


def main():
    from server import answer_dispatch
    qs = load()
    results = []
    t0 = time.time()
    for i, q in enumerate(qs, 1):
        try:
            r = answer_dispatch(q["question"], f"classify{i}")
            ans = r["answer"]
            trace = r.get("trace", [])
            tools = [t.get("tool") for t in trace if isinstance(t, dict) and t.get("tool")]
        except Exception as e:
            ans, tools, trace = f"ERR {type(e).__name__}: {e}", [], []
        ok = judge(q, ans, trace)
        results.append({"id": q["id"], "difficulty": q["difficulty"],
                        "question": q["question"], "answer": ans, "ok": ok, "tools": tools})
        print(f"[{i}/{len(qs)}] {'✓' if ok else '✗'} {q['id']}({q['difficulty']}) tools={tools}", flush=True)
        time.sleep(0.3)

    # 类级统计
    from collections import defaultdict
    by = defaultdict(lambda: [0, 0])
    for r in results:
        by[r["difficulty"]][0] += r["ok"]
        by[r["difficulty"]][1] += 1
    total_ok = sum(r["ok"] for r in results)
    print("\n===== 类级通过率(真实路径 answer_dispatch) =====")
    for d in sorted(by):
        o, n = by[d]
        print(f"  {d}: {o}/{n} = {round(o/n*100)}%")
    print(f"  总计: {total_ok}/{len(results)} = {round(total_ok/len(results)*100)}%")
    print(f"  耗时 {round(time.time()-t0)}s")

    out = os.path.join(OUTDIR, "data_class_level.json")
    json.dump({"results": results}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"明细: {out}")


if __name__ == "__main__":
    main()
