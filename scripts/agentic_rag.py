#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M3b Agentic RAG (LangGraph 版)
升级点(对照 M2 基线的 8 个 badcase):
  1. 检索质量自查 + 查询改写重查 (CRAG) → 修 K08/K25(排序类)
  2. 多步检索(先背景后细节/跨文档聚合)   → 修 K04/K15/K21/K36(跨文档类)
  3. Prompt 强化(明确能/不能+数字逐字)   → 修 K02/K17(表述类)
架构: LangGraph StateGraph
  retrieve → judge → (good) generate
                  → (bad) rewrite → retrieve(循环, 最多2次)
"""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from typing import TypedDict, Annotated
from langgraph.graph import StateGraph, END
from rag_basic import retrieve, get_st
from llm import chat as llm_chat
from zhipuai import ZhipuAI

MAX_REWRITE = 2  # 改写重查上限(熔断)


# ---------- State 定义 ----------
class KBState(TypedDict):
    question: str          # 原始问题
    queries: list          # 已用过的查询词(防重复)
    hits: list             # 当前检索结果
    round_no: int          # 检索轮次
    judge: dict            # 质量自查结论
    context: str           # 最终拼装的上下文
    answer: str            # 最终答案
    trace: list            # 执行轨迹
    tokens_in: int         # 累计输入 token
    tokens_out: int        # 累计输出 token


def _usage(resp):
    """从 LLM 响应中取 (in, out) tokens, 缺失时按 0 计"""
    u = getattr(resp, "usage", None)
    if u is None:
        return 0, 0
    return (getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0)




# ---------- 节点 1: 检索 ----------
def node_retrieve(state: KBState) -> dict:
    q = state["queries"][-1]
    hits = retrieve(q, top_k=8)  # top_k 5→8 (基线报告的兜底优化)
    return {"hits": hits, "round_no": state.get("round_no", 0) + 1,
            "trace": state.get("trace", []) + [{"node": "retrieve", "query": q,
                                                "top1": hits[0]["meta"]["source"] if hits else None}]}


# ---------- 节点 2: 检索质量自查 (CRAG 核心) ----------
JUDGE_PROMPT = """你是检索质量评审员。判断【检索结果】能否回答【问题】。
输出JSON(不要其他文字): {{\"sufficient\": true/false, \"reason\": \"一句话\", \"missing\": \"缺什么信息(若不充分)\"}}

判定"充分"的标准: 检索结果中存在能直接回答问题的具体内容(数字/条款/步骤)。
判定"不充分"的常见情况: 只有相关标题没有具体内容、缺少问题问的某个方面、内容与问题错位。

问题: {q}
检索结果(摘要):
{docs}"""


def node_judge(state: KBState) -> dict:
    docs = "\n".join(f"[{i+1}] {h['meta']['source']}·{h['meta']['section']}: {h['text'][:150]}"
                     for i, h in enumerate(state["hits"]))
    r = llm_chat(
        messages=[{"role": "user", "content": JUDGE_PROMPT.format(q=state["question"], docs=docs)}],
        temperature=0.1)
    tin, tout = _usage(r)
    txt = r.choices[0].message.content
    import re
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        judge = json.loads(m.group()) if m else {"sufficient": True, "reason": "parse_fail_fallback"}
    except (json.JSONDecodeError, AttributeError):
        judge = {"sufficient": True, "reason": "parse_fail_fallback"}
    return {"judge": judge, "trace": state["trace"] + [{"node": "judge", **judge}],
            "tokens_in": state.get("tokens_in", 0) + tin,
            "tokens_out": state.get("tokens_out", 0) + tout}


# ---------- 节点 3: 查询改写 ----------
REWRITE_PROMPT = """原问题: {q}
已尝试的查询: {used}
检索不足原因: {reason}

请生成一个不同的检索查询词,要求:
1. 换角度表述(同义词/上位词/拆解子问题)
2. 与已尝试的查询明显不同
3. 只输出查询词本身,不要解释

新查询:"""


def node_rewrite(state: KBState) -> dict:
    r = llm_chat(
        messages=[{"role": "user", "content": REWRITE_PROMPT.format(
            q=state["question"], used=state["queries"],
            reason=state["judge"].get("missing", state["judge"].get("reason", "")))}],
        temperature=0.7)
    new_q = r.choices[0].message.content.strip().strip('"').split("\n")[0][:60]
    tin, tout = _usage(r)
    return {"queries": state["queries"] + [new_q],
            "trace": state["trace"] + [{"node": "rewrite", "new_query": new_q}],
            "tokens_in": state.get("tokens_in", 0) + tin,
            "tokens_out": state.get("tokens_out", 0) + tout}


# ---------- 节点 4: 生成(强化版 prompt) ----------
GEN_PROMPT = """参考资料:
{context}

员工问题: {question}

回答规则:
1. 只依据参考资料;资料不足以回答某一方面时,明确说"该方面资料中未提及"
2. 数字/金额/天数必须与资料逐字一致,禁止四舍五入或估算
3. 是非题必须先明确回答"可以/不可以",再给依据
4. 若多条资料涉及同一主题(如不同文档的不同规定),要分别列出并标注各自来源
5. 末尾标注 [来源: 文档名],多个来源都标"""


def node_generate(state: KBState) -> dict:
    context = "\n\n".join(
        f"[片段{i+1}] 来源:{h['meta']['source']} 章节:{h['meta']['section']}\n{h['text']}"
        for i, h in enumerate(state["hits"]))
    r = llm_chat(
        messages=[
            {"role": "system", "content": "你是公司知识库助手「知了」。严格依据参考资料回答,不编造。"},
            {"role": "user", "content": GEN_PROMPT.format(context=context, question=state["question"])},
        ],
        temperature=0.3)
    tin, tout = _usage(r)
    return {"answer": r.choices[0].message.content,
            "trace": state["trace"] + [{"node": "generate"}],
            "tokens_in": state.get("tokens_in", 0) + tin,
            "tokens_out": state.get("tokens_out", 0) + tout}


# ---------- 路由函数 ----------
def route_after_judge(state: KBState):
    if state["judge"].get("sufficient") or state["round_no"] >= 1 + MAX_REWRITE:
        return "generate"          # 质量够 或 改写次数用完 → 生成(用手头最好的资料)
    return "rewrite"               # 不够 → 改写重查


# ---------- 组图 ----------
def build_graph():
    g = StateGraph(KBState)
    g.add_node("retrieve", node_retrieve)
    g.add_node("judge", node_judge)
    g.add_node("rewrite", node_rewrite)
    g.add_node("generate", node_generate)
    g.set_entry_point("retrieve")
    g.add_edge("retrieve", "judge")
    g.add_conditional_edges("judge", route_after_judge, {"generate": "generate", "rewrite": "rewrite"})
    g.add_edge("rewrite", "retrieve")     # 改写后回到检索 → 循环
    g.add_edge("generate", END)
    return g.compile()


app = build_graph()


def agentic_answer(question: str, verbose=True):
    init = {"question": question, "queries": [question], "round_no": 0, "trace": [],
            "tokens_in": 0, "tokens_out": 0}
    final = app.invoke(init)
    if verbose:
        for t in final["trace"]:
            print(f"  [{t['node']}]", {k: v for k, v in t.items() if k != 'node'})
    return final


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else "出差回来最晚什么时候提交报销？"
    print(f"问题: {q}\n")
    final = agentic_answer(q)
    print("\n===== 回答 =====")
    print(final["answer"])
