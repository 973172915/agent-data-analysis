#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M1 文档处理管道
链路: Markdown 解析 → 按标题分块(超长二次切512/overlap64) → 本地 bge-small-zh  Embedding → Chroma 入库
设计决策: ①标题层级切分 ②本地 bge-small-zh-v1.5(零成本, 512维) ③表格整块保留 ④元数据溯源
"""
import os
import re
import time
import requests
import chromadb
from pathlib import Path

# ---------- 配置 ----------
BASE = Path(__file__).resolve().parent.parent
CORPUS = BASE / "corpus"
DB_DIR = BASE / "data" / "chroma"
COLLECTION = "zhiliao_kb"

MAX_TOKEN = 512          # 块上限(按字符近似, 中文1字≈1token)
OVERLAP = 64             # 二次切分重叠
MIN_CHUNK = 30           # 短于此并入上一块

# ---------- Embedding: 本地 bge-small-zh-v1.5 (零成本, CPU 可跑) ----------
EMBED_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
EMBED_DIM = 512
_st_model = None


def get_st_model():
    global _st_model
    if _st_model is None:
        from sentence_transformers import SentenceTransformer
        print(f"加载本地 Embedding 模型: {EMBED_MODEL_NAME} (首次运行需下载约100MB)...")
        _st_model = SentenceTransformer(EMBED_MODEL_NAME)
    return _st_model


def embed_batch(texts: list, retry=3):
    """本地批量 embedding, 无需 API"""
    return get_st_model().encode(texts, normalize_embeddings=True).tolist()
def split_by_heading(text: str):
    """按 Markdown ## 标题切分, 保留标题行; 返回 [(section_title, content)]"""
    lines = text.split("\n")
    sections, cur_title, cur = [], "", []
    for ln in lines:
        m = re.match(r"^(#{1,3})\s+(.*)", ln)
        if m and len(m.group(1)) <= 3:  # #/##/### 都作为切分点
            if cur:
                sections.append((cur_title, "\n".join(cur).strip()))
            cur_title, cur = m.group(2).strip(), [ln]
        else:
            cur.append(ln)
    if cur:
        sections.append((cur_title, "\n".join(cur).strip()))
    return [s for s in sections if s[1]]


def has_table(part: str) -> bool:
    return "|" in part and "---" in part


def second_split(content: str, max_len=MAX_TOKEN, overlap=OVERLAP):
    """超长节二次切分; 表格块(连续|行)不切断"""
    if len(content) <= max_len:
        return [content]
    lines = content.split("\n")
    chunks, buf, buf_len, in_table = [], [], 0, False
    table_buf = []
    for ln in lines:
        is_table_line = ln.strip().startswith("|")
        ln_len = len(ln) + 1
        if is_table_line:
            table_buf.append(ln)
            continue
        if table_buf:  # 表格结束, 整块输出
            tbl = "\n".join(table_buf)
            if buf_len + len(tbl) > max_len and buf:
                chunks.append("\n".join(buf)); buf, buf_len = [], 0
            buf.append(tbl); buf_len += len(tbl)
            table_buf = []
        if buf_len + ln_len > max_len and buf:
            chunks.append("\n".join(buf))
            # overlap: 取尾部若干行
            tail, tl = [], 0
            for l in reversed(buf):
                if tl + len(l) > overlap: break
                tail.insert(0, l); tl += len(l)
            buf, buf_len = tail, tl
        buf.append(ln); buf_len += ln_len
    if table_buf:
        buf.append("\n".join(table_buf))
    if buf:
        chunks.append("\n".join(buf))
    return [c for c in chunks if c.strip()]


def chunk_doc(path: Path, category: str):
    """单文档 → [{text, meta}]"""
    text = path.read_text(encoding="utf-8")
    doc_name = path.stem
    chunks = []
    for title, content in split_by_heading(text):
        parts = second_split(content)
        for j, part in enumerate(parts):
            part = part.strip()
            if len(part) < MIN_CHUNK and chunks:
                chunks[-1]["text"] += "\n" + part  # 短块并入
                continue
            # 组装带标题前缀的文本(提升检索召回)
            prefix = f"【{doc_name} · {title}】\n" if title else f"【{doc_name}】\n"
            chunks.append({
                "text": prefix + part,
                "meta": {"source": doc_name, "section": title, "category": category},
            })
    return chunks


# ---------- 主流程 ----------
def main():
    cats = {"01_公司制度": "制度", "02_产品手册": "产品", "03_业务SOP": "SOP",
            "04_培训材料": "培训", "05_行业报告": "行业"}
    all_chunks = []
    for sub, cat in cats.items():
        d = CORPUS / sub
        if not d.exists(): continue
        for f in sorted(d.glob("*.md")):
            cs = chunk_doc(f, cat)
            all_chunks.extend(cs)
            print(f"  {f.name}: {len(cs)} 块")
    print(f"\n总块数: {len(all_chunks)}")

    # 表格完整性统计(质检)
    tbl_chunks = sum(1 for c in all_chunks if has_table(c["text"]))
    broken_tbl = sum(1 for c in all_chunks
                     if c["text"].count("|") > 0 and c["text"].count("|") % 2 == 1
                     and "---" not in c["text"])
    lens = [len(c["text"]) for c in all_chunks]
    print(f"含表格块: {tbl_chunks} | 长度 min/avg/max: {min(lens)}/{sum(lens)//len(lens)}/{max(lens)}")

    # 入库
    client = chromadb.PersistentClient(path=str(DB_DIR))
    col = client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})
    B = 32
    for i in range(0, len(all_chunks), B):
        batch = all_chunks[i:i+B]
        embs = embed_batch([c["text"] for c in batch])
        col.upsert(
            ids=[f"c{i+j}" for j in range(len(batch))],
            documents=[c["text"] for c in batch],
            metadatas=[c["meta"] for c in batch],
            embeddings=embs,
        )
        print(f"  入库 {i+len(batch)}/{len(all_chunks)}")
    print(f"\n✅ Chroma 入库完成: {DB_DIR} (collection={COLLECTION}, 共 {col.count()} 条)")


if __name__ == "__main__":
    main()
