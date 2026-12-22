#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
选项1 有界实验: few-shot 范例能否治「列放错表」的 schema-linking 失败
判据: debit_card_specializing 库, 固定5道测试题, 答对 ≥3/5(之前1/5), 以 gold SQL 执行结果判定
范例取自同库、不在测试集里的题。有界 —— 不建可复用框架, 不跑全部30道。
"""
import sys, os, json, glob
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analysis_tools import run_sql_guarded
from bird_bridge import find_db, read_schema, normalize, extract_sql

# ---- 后端(有界: 只为本实验服务, 不抽通用适配层) ----
# zhipu(默认, 走 llm.chat) 或 deepseek(OpenAI 兼容端点, requests 直调)
# 凭证从 config(环境变量)读, 不落明文
from config import DEEPSEEK_BASE_URL, DEEPSEEK_API_KEY, DEEPSEEK_MODEL


def _norm_toolcalls(tcs):
    """把 deepseek 裸 dict 的 tool_calls 规范化成 run_agent 期望的属性形态(.id/.function.name/.function.arguments)"""
    if not tcs:
        return None
    out = []
    for tc in tcs:
        fn = tc.get("function", {})
        out.append(type("TC", (), {
            "id": tc.get("id", ""),
            "function": type("F", (), {"name": fn.get("name", ""),
                                       "arguments": fn.get("arguments", "{}")})(),
        })())
    return out


_DS_SESSION = None

def _session():
    """复用一个绕过环境代理的 session(trust_env=False), 避免抖动的本地代理拖垮验证"""
    global _DS_SESSION
    if _DS_SESSION is None:
        import requests
        _DS_SESSION = requests.Session()
        _DS_SESSION.trust_env = False   # 关键: 不走 HTTP_PROXY, 直连
    return _DS_SESSION


def ds_chat(messages, tools=None, temperature=0.0):
    """多轮 OpenAI 兼容调用。覆盖 run_agent 消费的全部访问点:
    resp.choices[0].message.{content,tool_calls} / tool_calls[].{id,function.name,function.arguments} / resp.usage.{prompt,completion}_tokens
    messages 可传 list(messages) 或 str(单轮 prompt, 兼容 few-shot 调用方)。"""
    if isinstance(messages, str):
        messages = [{"role": "user", "content": messages}]
    body = {"model": DEEPSEEK_MODEL, "messages": messages, "temperature": temperature, "stream": False}
    if tools:
        body["tools"] = tools
    r = _session().post(DEEPSEEK_BASE_URL,
                        headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                                 "Content-Type": "application/json"},
                        json=body, timeout=180)
    r.raise_for_status()
    d = r.json()
    msg = d["choices"][0]["message"]
    usage = d.get("usage", {})
    message = type("M", (), {
        "content": msg.get("content") or "",
        "tool_calls": _norm_toolcalls(msg.get("tool_calls")),
    })()
    return type("R", (), {
        "choices": [type("C", (), {"message": message})()],
        "usage": type("U", (), {"prompt_tokens": usage.get("prompt_tokens", 0),
                                "completion_tokens": usage.get("completion_tokens", 0)})(),
    })


def get_chat(backend):
    return ds_chat if backend == "deepseek" else (lambda prompt, temperature=0.0: __import__("llm").chat([{"role": "user", "content": prompt}], temperature=temperature))

DB_ID = "debit_card_specializing"
# 固定测试集(含之前失败的 1473)
TEST_IDS = ["1471", "1472", "1473", "1476", "1479"]
# few-shot 范例(同库, 不在测试集)
SHOT_IDS = ["1480", "1490"]


def load_qs():
    f = glob.glob(os.path.join(os.getcwd(), "dev_data/**/mini_dev_sqlite.json"), recursive=True)[0]
    qs = json.load(open(f, encoding="utf-8"))
    return {str(q["question_id"]): q for q in qs if q["db_id"] == DB_ID}


def main(backend="zhipu"):
    chat = get_chat(backend)
    allq = load_qs()
    dbp = find_db(DB_ID)
    schema = read_schema(dbp)

    # few-shot 范例
    shots = []
    for sid in SHOT_IDS:
        q = allq[sid]
        shots.append(f"问题: {q['question']}\n提示: {q.get('evidence','')}\nSQL: {q['SQL']}")
    shot_block = "\n\n".join(shots)

    ok = 0
    for tid in TEST_IDS:
        q = allq[tid]
        prompt = f"""你是 SQL 专家。参考下面同数据库的范例(问题→SQL 的对应关系, 学习表之间怎么 JOIN、列属于哪张表), 再写一条 SQLite 查询回答新问题。只输出 SQL 本身。

数据库 schema:
{schema}

== 范例 ==
{shot_block}

== 新问题 ==
问题: {q['question']}
提示: {q.get('evidence','')}

SQL:"""
        r = chat(prompt)
        sql, ext_err = extract_sql(r.choices[0].message.content or "")
        if sql is None:
            print(f"[{tid}] ✗ 提取失败: {ext_err}")
            continue
        got = normalize(run_sql_guarded(sql, db_path=dbp))
        gold = normalize(run_sql_guarded(q["SQL"], db_path=dbp))
        match = (got is not None and gold is not None and got == gold)
        ok += match
        print(f"[{tid}][{q['difficulty']}] {'✓' if match else '✗'} {q['question'][:50]}")
        if not match:
            print(f"    gold: {str(gold)[:80]}")
            print(f"    got : {str(got)[:80]}" + (f" (err:{run_sql_guarded(sql, db_path=dbp).get('error')})" if got is None else ""))
    print(f"\n===== [{backend}] few-shot 准确率: {ok}/{len(TEST_IDS)} (判据 ≥3/5) =====")


if __name__ == "__main__":
    be = sys.argv[1] if len(sys.argv) > 1 else "zhipu"
    main(be)
