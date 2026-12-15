#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 评测运行器 (M2)
跑评估集知识题(K01-K40), 输出基线分: 命中@5 / 答案质量(LLM评判) / 引用正确率
用法: python eval_run.py [--out baseline]
"""
import sys
import json
import re
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rag_basic import retrieve, get_llm

EVAL = Path(__file__).parent.parent / "eval" / "questions.jsonl"
OUTDIR = Path(__file__).parent.parent / "eval"


def load_questions(types=("knowledge",)):
    qs = [json.loads(l) for l in EVAL.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [q for q in qs if q["type"] in types]


def llm_judge(question: str, expect: str, answer: str) -> dict:
    """LLM 评判: 答案是否覆盖期望要点 + 是否有编造 (v2: 三票采样降噪声)"""
    prompt = f"""你是严格的评测员。对比【参考答案要点】和【系统回答】,输出JSON(不要其他文字):
{{"covered": true/false, "hallucination": true/false, "reason": "一句话"}}

判定标准:
- covered: 系统回答是否覆盖了参考答案的核心要点(数字/结论必须一致)。注意: 回答只要表达了相同结论即算覆盖,不要求逐字复述;是非题先给明确结论再给依据,结论+依据齐全算覆盖
- hallucination: 系统回答是否包含参考资料之外编造的关键信息

参考答案要点: {expect}
系统回答: {answer}"""
    import json as _json
    votes = []
    try:
        for _ in range(3):  # 三票采样: 单次 LLM 评判噪声大
            r = get_llm().chat.completions.create(
                model="glm-4-flash-250414",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.1,
            )
            txt = r.choices[0].message.content
            m = re.search(r"\{.*\}", txt, re.S)
            votes.append(json.loads(m.group()))
            time.sleep(0.3)
        covered = sum(bool(v.get("covered")) for v in votes) >= 2   # 多数票
        halluc = sum(bool(v.get("hallucination")) for v in votes) >= 2
        reason = votes[0].get("reason", "")
        return {"covered": covered, "hallucination": halluc, "reason": reason, "votes": votes}
    except Exception as e:
        return {"covered": None, "hallucination": None, "reason": f"judge_error: {e}"}


def run(out_name="baseline", limit=None):
    qs = load_questions()
    if limit:
        qs = qs[:limit]
    results = []
    hit5 = covered = halluc = cite_ok = 0
    t0 = time.time()
    for i, q in enumerate(qs, 1):
        # 1) 检索命中: 期望 evidence 的文档名出现在 top5
        hits = retrieve(q["question"], 5)
        ev_doc = q.get("evidence", "").split()[0] if q.get("evidence") else ""
        hit = any(ev_doc and ev_doc.split("_")[0] in h["meta"]["source"] for h in hits)
        hit5 += hit
        # 2) 生成答案
        context = "\n\n".join(f"[片段{i+1}] {h['text']}" for i, h in enumerate(hits))
        try:
            resp = get_llm().chat.completions.create(
                model="glm-4-flash-250414",
                messages=[
                    {"role": "system", "content": "你是公司知识库助手。只依据参考资料回答,末尾标注[来源: 文档名];资料不足就明确说未找到,不编造。"},
                    {"role": "user", "content": f"参考资料:\n{context}\n\n问题: {q['question']}"},
                ],
                temperature=0.3,
            )
            ans = resp.choices[0].message.content
            tin, tout = resp.usage.prompt_tokens, resp.usage.completion_tokens
        except Exception as e:
            ans, tin, tout = f"GEN_ERROR: {e}", 0, 0
        # 3) LLM 评判
        j = llm_judge(q["question"], q["expect"], ans)
        covered += bool(j.get("covered"))
        halluc += bool(j.get("hallucination"))
        # 4) 引用正确: 答案中提到的来源文档 == 期望 evidence 文档
        cite = bool(ev_doc and ev_doc.split("_")[0] in ans)
        cite_ok += cite
        results.append({**q, "answer": ans, "judge": j, "hit5": hit, "cite_ok": cite,
                        "tokens": {"in": tin, "out": tout}})
        mark = "✓" if (hit and j.get("covered") and not j.get("hallucination")) else "✗"
        print(f"[{i}/{len(qs)}] {mark} {q['id']} covered={j.get('covered')} halluc={j.get('hallucination')} hit={hit}")
        time.sleep(0.8)

    n = len(qs)
    summary = {
        "n": n,
        "hit@5": round(hit5 / n * 100, 1),
        "covered_rate": round(covered / n * 100, 1),
        "hallucination_rate": round(halluc / n * 100, 1),
        "cite_correct_rate": round(cite_ok / n * 100, 1),
        "total_tokens_in": sum(r["tokens"]["in"] for r in results),
        "total_tokens_out": sum(r["tokens"]["out"] for r in results),
        "elapsed_s": round(time.time() - t0, 1),
    }
    out = OUTDIR / f"results_{out_name}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n===== 基线报告 =====")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print(f"\n明细: {out}")


if __name__ == "__main__":
    name = "baseline"
    if "--out" in sys.argv:
        name = sys.argv[sys.argv.index("--out") + 1]
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    run(out_name=name, limit=limit)
