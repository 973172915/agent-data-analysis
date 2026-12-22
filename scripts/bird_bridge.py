#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIRD 桥接: 知了的 LLM + SQL 执行层 跑在真实外部库上, 对照 gold SQL 验证
有界实验 —— 不改知了主 agent 的 biz.db 身份, 只复用其 llm.chat + run_sql_guarded(db_path)
用法: python bird_bridge.py [题数]
"""
import sys, os, json, glob, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analysis_tools import run_sql_guarded

# Windows python 的真实路径(不认 /tmp)
BASE = os.getcwd()
if not os.path.isdir(os.path.join(BASE, "dev_data")):
    BASE = os.path.join(BASE, "bird_mini")


def find_db(db_id):
    p = glob.glob(os.path.join(BASE, f"dev_data/**/dev_databases/{db_id}/{db_id}.sqlite"), recursive=True)
    return p[0] if p else None


def read_schema(db_path, max_cols_per_table=12):
    """动态读取陌生库的 schema(表 + 列 + 样本值), 给 LLM 当上下文"""
    import sqlite3
    con = sqlite3.connect(db_path)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    lines = []
    for t in tables:
        cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
        n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        show = ", ".join(cols[:max_cols_per_table]) + ("…" if len(cols) > max_cols_per_table else "")
        lines.append(f"- {t} ({n}行): {show}")
    con.close()
    return "\n".join(lines)


def pick_questions(n):
    f = glob.glob(os.path.join(BASE, "dev_data/**/mini_dev_sqlite.json"), recursive=True)[0]
    return json.load(open(f, encoding="utf-8"))[:n]


def normalize(res):
    """把 SQL 执行结果规整成可比较的形式(排序后的行集合, 忽略列名/类型/顺序)"""
    if "error" in res or res.get("rows") is None:
        return None
    rows = [[str(x).strip() for x in r] for r in res["rows"]]
    return sorted(rows)


def extract_sql(text: str):
    """从 LLM 输出提取 SQL。
    覆盖: ```sql 块 / 裸 ``` 块 / 纯 SQL 文本。
    返回 (sql, None) 或 (None, 原因) —— 提取失败显式暴露, 不带病往下跑。
    (治一类 bug: 对 LLM 输出格式做未验证假设, 失败被下游误导性错误掩盖)"""
    if not text or not text.strip():
        return None, "LLM 返回为空"
    # 1) 优先取 fenced code block 的内容(在两个 ``` 之间, 不是之前)
    m = re.search(r"```(?:sql|sqlite)?\s*\n(.*?)```", text, re.S | re.I)
    if m:
        cand = m.group(1).strip()
        if cand:
            return cand, None
    # 2) 无代码块: 去掉可能的行内 ```sql 前缀, 取剩余
    cand = re.sub(r"```(?:sql|sqlite)?", "", text, flags=re.I).strip()
    # 3) 校验确实是 SQL(以 SELECT/WITH 开头)
    if re.match(r"^\s*(select|with)\b", cand, re.I):
        return cand, None
    return None, f"未能从 LLM 输出提取到 SQL, 原始前80字: {text[:80]!r}"


def main(n=5):
    from llm import chat
    qs = pick_questions(n)
    ok = 0
    for q in qs:
        db_id = q["db_id"]
        db_path = find_db(db_id)
        if not db_path:
            print(f"[{q['question_id']}] 跳过: 找不到库 {db_id}")
            continue
        schema = read_schema(db_path)
        prompt = f"""你是 SQL 专家。根据数据库 schema, 写一条 SQLite 查询回答问题。只输出 SQL 本身, 不要解释。

数据库 schema:
{schema}

问题: {q['question']}
提示: {q.get('evidence','')}

SQL:"""
        r = chat([{"role": "user", "content": prompt}], temperature=0.0)
        sql, ext_err = extract_sql(r.choices[0].message.content or "")
        if sql is None:
            print(f"[{q['question_id']}][{q['difficulty']}] ✗ 提取失败: {ext_err}")
            print(f"    原始: {(r.choices[0].message.content or '')[:120]!r}")
            continue
        # 各自在目标库上执行, 比对结果
        got = normalize(run_sql_guarded(sql, db_path=db_path))
        gold = normalize(run_sql_guarded(q["SQL"], db_path=db_path))
        match = (got is not None and gold is not None and got == gold)
        ok += match
        mark = "✓" if match else "✗"
        print(f"[{q['question_id']}][{q['difficulty']}] {mark} {q['question'][:55]}")
        if not match:
            print(f"    gold: {str(gold)[:90]}")
            print(f"    got : {str(got)[:90]}" + ("" if got is not None else f" (执行错误: {run_sql_guarded(sql, db_path=db_path).get('error')})"))
    print(f"\n===== BIRD 真实库准确率: {ok}/{len(qs)} =====")


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    main(n)
