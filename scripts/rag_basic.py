#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M2 基础 RAG
链路: 问题 → bge 编码 → Chroma top5 → 拼 prompt → GLM 生成带引用答案
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

import chromadb
from sentence_transformers import SentenceTransformer
from zhipuai import ZhipuAI
from config import ZHIPU_API_KEY, ZHIPU_BASE_URL

EMBED_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
TOP_K = 5

_st = None
_chroma = None
_llm = None


def get_st():
    global _st
    if _st is None:
        from sentence_transformers import SentenceTransformer
        _st = SentenceTransformer(EMBED_MODEL_NAME)
    return _st


def get_col():
    global _chroma
    if _chroma is None:
        c = chromadb.PersistentClient(path=str(Path(__file__).parent.parent / "data" / "chroma"))
        _chroma = c.get_collection("zhiliao_kb")
    return _chroma


def get_llm():
    global _llm
    if _llm is None:
        _llm = ZhipuAI(api_key=ZHIPU_API_KEY, base_url=ZHIPU_BASE_URL)
    return _llm


def retrieve(query: str, top_k=TOP_K):
    emb = get_st().encode([query], normalize_embeddings=True).tolist()
    r = get_col().query(query_embeddings=emb, n_results=top_k)
    hits = []
    for doc, meta, dist in zip(r["documents"][0], r["metadatas"][0], r["distances"][0]):
        hits.append({"text": doc, "meta": meta, "dist": round(dist, 3)})
    return hits


SYSTEM_PROMPT = """你是公司智能知识库助手「知了」。根据提供的参考资料回答员工问题。

规则:
1. 只依据参考资料回答,不编造资料中没有的信息
2. 答案末尾标注来源,格式:[来源: 文档名]
3. 如果参考资料不足以回答,明确说"知识库中未找到相关信息",不要猜测
4. 涉及数字/金额/天数必须与资料完全一致
5. 回答简洁,先给结论再给细节"""

GEN_PROMPT = """参考资料:
{context}

员工问题: {question}

请回答:"""


def answer(question: str, top_k=TOP_K):
    hits = retrieve(question, top_k)
    context = "\n\n".join(
        f"[片段{i+1}] 来源:{h['meta']['source']} 章节:{h['meta']['section']}\n{h['text']}"
        for i, h in enumerate(hits))
    resp = get_llm().chat.completions.create(
        model="glm-4-flash-250414",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": GEN_PROMPT.format(context=context, question=question)},
        ],
        temperature=0.3,
    )
    return {
        "answer": resp.choices[0].message.content,
        "hits": hits,
        "tokens": {"in": resp.usage.prompt_tokens, "out": resp.usage.completion_tokens},
    }


if __name__ == "__main__":
    q = input("问题> ") if len(sys.argv) < 2 else sys.argv[1]
    r = answer(q)
    print("\n=== 答案 ===")
    print(r["answer"])
    print("\n=== 检索片段 ===")
    for h in r["hits"]:
        print(f"  [{h['dist']}] {h['meta']['source']} · {h['meta']['section']}")
    print(f"\ntokens: {r['tokens']}")
