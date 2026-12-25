#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M4 服务层
FastAPI + SSE 流式 + trace 日志落盘 + token 成本统计 + 简单/复杂路由降本
启动: uvicorn server:app --port 8000
接口:
  POST /v1/chat/completions   OpenAI 兼容(非流式)
  GET  /v1/chat/stream?msg=   SSE 流式
  GET  /stats                 成本统计
  GET  /trace/{session_id}    会话 trace
"""
import json
import re
import time
import uuid
import sqlite3
import logging
import threading
from pathlib import Path
from datetime import datetime
from fastapi import FastAPI
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_loop import run_agent
from agentic_rag import agentic_answer
from rag_basic import retrieve, get_col
from llm import chat as llm_chat
from config import ZHIPU_API_KEY, ZHIPU_BASE_URL

app = FastAPI(title="知了 Agent API", version="1.0")

# 图表静态服务: data/charts/ 下的 PNG 可通过 /charts/xxx.png 访问
# 注意: fresh clone 后 data/charts 不存在, 而 StaticFiles 在构造时就会 raise,
#       必须 mount 前显式创建(parents=True), 否则 import server 直接失败
from fastapi.staticfiles import StaticFiles
_charts_dir = Path(__file__).parent.parent / "data" / "charts"
_charts_dir.mkdir(parents=True, exist_ok=True)
app.mount("/charts", StaticFiles(directory=str(_charts_dir)), name="charts")

# ---------- trace 与成本存储 (SQLite) ----------
TRACE_DB = Path(__file__).parent.parent / "data" / "trace.db"
_conn = sqlite3.connect(TRACE_DB, check_same_thread=False)
_conn.executescript("""
CREATE TABLE IF NOT EXISTS traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT, ts TEXT, route TEXT, question TEXT,
    steps INTEGER, tokens_in INTEGER, tokens_out INTEGER,
    latency_ms INTEGER, answer TEXT, trace_json TEXT
);
CREATE TABLE IF NOT EXISTS daily_cost (
    day TEXT PRIMARY KEY, calls INTEGER, tokens_in INTEGER, tokens_out INTEGER
);
""")

_conn_lock = threading.Lock()   # sqlite 单连接跨线程共享, 必须串行化事务

def _safe_trace_json(trace, limit=8000):
    """把 trace 序列化成保证合法 JSON 的字符串(超长时先瘦身 rows 再截断包装)"""
    s = json.dumps(trace, ensure_ascii=False)
    if len(s) <= limit:
        return s
    slim = []
    for t in trace:
        if isinstance(t, dict):
            t2 = dict(t)
            r = t2.get("result")
            if isinstance(r, dict) and isinstance(r.get("rows"), list) and len(r["rows"]) > 5:
                r2 = dict(r)
                r2["rows_omitted"] = len(r["rows"]) - 5
                r2["rows"] = r["rows"][:5]
                t2["result"] = r2
            slim.append(t2)
        else:
            slim.append(t)
    s2 = json.dumps(slim, ensure_ascii=False)
    if len(s2) <= limit:
        return s2
    return json.dumps({"truncated": True, "preview": s2[:max(0, limit - 120)]}, ensure_ascii=False)


def log_trace(session_id, route, question, steps, tin, tout, latency, answer, trace):
    ts = datetime.now().isoformat(timespec="seconds")
    trace_json = _safe_trace_json(trace)
    with _conn_lock:
        _conn.execute("INSERT INTO traces(session_id,ts,route,question,steps,tokens_in,tokens_out,latency_ms,answer,trace_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (session_id, ts, route, question, steps, tin, tout, latency, answer[:2000], trace_json))
        _conn.execute("""INSERT INTO daily_cost(day,calls,tokens_in,tokens_out) VALUES(?,?,?,?)
                         ON CONFLICT(day) DO UPDATE SET calls=calls+1, tokens_in=tokens_in+?, tokens_out=tokens_out+?""",
                      (ts[:10], 1, tin, tout, tin, tout))
        _conn.commit()

# ---------- 短期会话记忆 (F10) ----------
# 设计: 每 session 保留最近 MAX_TURNS 轮 (user/assistant 对), 超出丢弃最旧的
# 不存工具调用中间过程(太长), 只存问答对 —— 兼顾指代理解与 token 预算
MEMORY_DB = Path(__file__).parent.parent / "data" / "memory.db"
_mconn = sqlite3.connect(MEMORY_DB, check_same_thread=False)
_mconn.executescript("""
CREATE TABLE IF NOT EXISTS session_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT, role TEXT, content TEXT, ts TEXT
);
CREATE INDEX IF NOT EXISTS idx_mem_sid ON session_memory(session_id, id);
""")
MAX_TURNS = 6  # 保留最近 6 轮
_mem_lock = threading.Lock()   # memory.db 单连接跨线程共享, 写操作需串行

def mem_load(session_id: str):
    """加载某会话的近期历史 → [{role, content}]"""
    with _mem_lock:
        rows = _mconn.execute(
            "SELECT role, content FROM (SELECT role, content, id FROM session_memory WHERE session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (session_id, MAX_TURNS * 2)).fetchall()
    return [{"role": r[0], "content": r[1]} for r in rows]

def mem_save(session_id: str, question: str, answer: str):
    ts = datetime.now().isoformat(timespec="seconds")
    with _mem_lock:
        _mconn.execute("INSERT INTO session_memory(session_id,role,content,ts) VALUES(?,?,?,?)",
                       (session_id, "user", question[:1000], ts))
        _mconn.execute("INSERT INTO session_memory(session_id,role,content,ts) VALUES(?,?,?,?)",
                       (session_id, "assistant", answer[:2000], ts))
        _mconn.commit()

def mem_history_block(session_id: str) -> str:
    """把历史拼成文本块注入 prompt (Agent 链路用, 比逐条 message 省 token)"""
    hist = mem_load(session_id)
    if not hist:
        return ""
    lines = [f"用户: {h['content'][:200]}" if h["role"] == "user"
             else f"助手: {h['content'][:300]}" for h in hist]
    return "【近期对话(供理解指代,如'那二月份呢')】\n" + "\n".join(lines) + "\n"

# ---------- 成本单价 (GLM 免费档按 0 计, 但保留结构便于切换付费模型) ----------
PRICE = {"glm-4-flash-250414": {"in": 0.0, "out": 0.0}}  # 元/百万token

def cost_of(tin, tout):
    p = PRICE["glm-4-flash-250414"]
    return round((tin * p["in"] + tout * p["out"]) / 1e6, 6)

# ---------- 路由: 简单题走单轮, 复杂题走 Agentic (降本) ----------
COMPLEX_HINTS = ["为什么", "区别", "对比", "流程是什么", "哪些", "怎么办", "如何", "标准", "规定"]

# 数据路由信号分两档(修路由歧义: 原来单看"多少/标准/平均"会把知识/制度题误判成 data)
STRONG_DATA = ["销售额", "退货率", "gmv", "订单量", "客单价", "销量", "环比", "同比",
               "增长率", "排名", "top", "图表", "报表", "趋势", "冠军"]  # 注: "报告"易误伤知识题(如"培训报告要求"), 不入强信号
WEAK_DATA = ["多少", "几个", "平均", "统计", "汇总", "总额"]
# 知识/制度信号: 答案在知识库(政策/流程/标准), 出现时否决弱数据信号。
# 刻意不含领域名词(年假/事假/订单等) —— 否则会误伤"年假余额有多少"这类 data 题。
KNOWLEDGE_HINTS = ["标准", "规定", "政策", "流程", "制度", "规则", "条例", "怎么办",
                   "补贴", "报销", "多少天", "几天", "多久"]

# 事务办理信号(问题在知识库之外, 必须进全工具 Agent 调 submit_leave/query_express/get_fx_rate)
TXN_STRONG = ["请假", "请个假", "查快递", "查一下快递", "查下快递", "快递到哪", "快递单号",
              "运单号", "物流单号", "查汇率", "汇率", "兑人民币", "换汇"]
TXN_ACTION_RE = re.compile(r"(帮我|我要|我想|麻烦)?请.{0,8}(事假|病假|年假|调休|婚假|产假|丧假)")
TXN_APPLY_RE = re.compile(r"(事假|病假|年假|调休|婚假|产假|丧假).{0,6}(申请|提交|办理|批准)")
# 制度/流程类提问即使含"请假/汇率"也不走事务办理(应查知识库)
TXN_KNOWLEDGE_GUARD = ["流程", "制度", "规定", "政策", "规则", "标准", "细则", "办法",
                       "条件", "扣", "怎么算", "几天", "多久"]


def is_transaction(q: str) -> bool:
    """是否为事务办理类请求(请假/查快递/查汇率), 且不是制度知识提问"""
    if any(g in q for g in TXN_KNOWLEDGE_GUARD):
        return False
    if any(h in q for h in TXN_STRONG):
        return True
    return bool(TXN_ACTION_RE.search(q) or TXN_APPLY_RE.search(q))


def route_question(q: str) -> str:
    """轻量路由: 事务办理 → transaction; 数据分析信号 → data; 复杂知识问题 → agentic; 否则 simple
    data 判定: 强数据信号直接判; 弱信号(多少/平均等, 知识题也常用)仅在无知识/制度信号时判"""
    if is_transaction(q):
        return "transaction"
    ql = q.lower()
    has_strong = any(h in ql for h in STRONG_DATA)
    has_weak = any(h in ql for h in WEAK_DATA)
    has_knowledge = any(h in q for h in KNOWLEDGE_HINTS)
    # data: 强信号直接判; 弱信号仅在无知识/制度信号时判(避免"报销标准是多少"误判)
    if has_strong or (has_weak and not has_knowledge):
        return "data"
    # 以下 agentic/simple 逻辑保持原样
    if any(h in q for h in COMPLEX_HINTS) or len(q) > 40:
        return "agentic"
    return "simple"

def answer_simple(q: str):
    """单轮 RAG(基线链路, 1/3 成本)"""
    hits = retrieve(q, 5)
    context = "\n\n".join(f"[片段{i+1}] {h['text']}" for i, h in enumerate(hits))
    r = llm_chat(
        messages=[{"role": "system", "content": "你是公司知识库助手。只依据参考资料回答,末尾标注[来源: 文档名];资料不足明确说未找到。"},
                  {"role": "user", "content": f"参考资料:\n{context}\n\n问题: {q}"}],
        temperature=0.3)
    return {"answer": r.choices[0].message.content,
            "tokens": {"in": r.usage.prompt_tokens, "out": r.usage.completion_tokens},
            "steps": 1, "trace": [{"node": "simple_rag"}]}

# ---------- Standalone Question 重写 (多轮 RAG 标准解法) ----------
# 每轮把"历史+当前问题"改写成独立完整问题再检索, 解决指代/省略导致的检索偏移
REWRITE_Q_PROMPT = """根据对话历史,把用户的最新问题改写成一个**独立、完整、不依赖上下文**的问题。
要求:
1. 补全指代(如"那""它"换成具体对象)和省略(如"满10年呢"补全为"入职满10年年假有几天")
2. 只输出改写后的问题本身,不要解释
3. 如果最新问题本身已独立完整,原样输出

对话历史:
{history}

最新问题: {question}

改写后的问题:"""


def standalone_rewrite(session_id: str, question: str) -> str:
    """LLM 将历史+问题改写为独立问题; 无历史时原样返回"""
    hist = mem_load(session_id)
    if not hist:
        return question
    history = "\n".join(f"{'用户' if h['role']=='user' else '助手'}: {h['content'][:200]}" for h in hist)
    try:
        r = llm_chat(
            messages=[{"role": "user", "content": REWRITE_Q_PROMPT.format(history=history, question=question)}],
            temperature=0.1)
        rq = r.choices[0].message.content.strip().strip('"').split("\n")[0][:80]
        return rq or question
    except Exception:
        return question  # 重写失败降级为原问题


def answer_dispatch(q: str, session_id: str = "default"):
    """三路分发: 数据分析→run_agent(全工具); 知识→agentic_rag/simple
    检索链路: standalone 重写 → 干净检索; 生成链路: 带历史(指代) + 拒答降级"""
    # 当前日期: 运行时从权威源 datetime.now() 动态取, 不硬编码(避免过期)。
    # 必须注入 —— 否则模型调完 get_current_date 后仍把过去的月份当"未来"而放弃调 run_sql(实测根因)。
    _today = datetime.now().strftime("%Y-%m-%d")
    _METRICS_BRIEF = f"""
【当前日期】{_today} (相对时间如"上个月/最近30天"据此换算为绝对日期)
【指标口径(必须遵守)】
- 销售额/GMV = SUM(amount) WHERE status IN ('completed','shipped')，不含 pending/refunded
- 客单价 = SUM(amount)/COUNT(DISTINCT user_id)；平均订单金额 = AVG(amount)，两者不同
- 退货率 = 退货订单数/总订单数×100%
- 金额单位为元；日期格式 YYYY-MM-DD
- 若查询结果异常(空值/缺失/单位混用/负值/日期越界等), 必须向用户明确提示并建议核实, 不得直接报数
"""
    history = mem_history_block(session_id)
    # ① Standalone 重写: 历史中的"那/它/满10年呢" → 独立完整问题
    sq = standalone_rewrite(session_id, q)
    # 路由统一用改写后的 sq 判定: 指代式追问("那11月呢")只有改写后("2026年11月总销售额")才看得出是 data。
    # 无历史时 sq==q, 行为不变。
    route = route_question(sq)
    # 数据/事务链路 → 走全工具 Agent
    if route in ("data", "transaction"):
        if route == "data":
            # glm-4-flash 对纯疑问句式(如"各品类销售额是多少")会当闲聊拒绝调工具,
            # 包装成动作指令后稳定触发(实测 A/B: 裸问题 0/5 触发, 包装后稳定触发)
            # 口径注入: 必须拼在 user 侧 —— 拼 SYSTEM 侧会使长 prompt 触发模型放弃工具调用(A/B 实测)
            action_q = f"帮我用工具查询: {sq}\n\n{_METRICS_BRIEF}"
        else:
            # 事务办理(请假/快递/汇率): 包装成动作指令, 附带日期与两步确认约束
            action_q = (f"请使用合适的工具处理用户的请求: {sq}\n\n"
                        f"【当前日期】{_today}\n"
                        f"【办理规则】请假是写操作分两步: 先调用 submit_leave 拟单并把详情展示给用户, "
                        f"得到用户明确确认后才能调用 confirm_leave 提交, 不得自行确认; "
                        f"查物流调用 query_express(需运单号), 查汇率调用 get_fx_rate。")
        r = run_agent(action_q, verbose=False)
        return {"answer": r["answer"], "tokens": r.get("tokens", {"in": 0, "out": 0}),
                "steps": r["steps"], "route": route,
                "trace": r["trace"] + [{"node": "standalone_rewrite", "rewritten": sq}]}
    if route == "agentic":
        r = agentic_answer(sq, verbose=False)
        tokens = {"in": r.get("tokens_in", 0), "out": r.get("tokens_out", 0)}
        # ② 拒答降级: 库里真没有时, 用宽泛背景 + 历史再答一次(外推+标注不确定)
        if history and ("未找到" in r["answer"] or "未提及" in r["answer"]):
            r = agentic_answer(history + "\n当前问题: " + q +
                               "\n(若资料无直接答案,基于最相关已有规定说明现状,并明确指出无规定建议咨询HR)",
                               verbose=False)
            tokens["in"] += r.get("tokens_in", 0)
            tokens["out"] += r.get("tokens_out", 0)
        return {"answer": r["answer"], "tokens": tokens,
                "steps": r["round_no"] + 2, "route": route,
                "trace": r["trace"] + [{"node": "standalone_rewrite", "rewritten": sq}]}
    r = answer_simple(sq)
    if history and ("未找到" in r["answer"] or "未提及" in r["answer"]):
        r2 = answer_simple(history + "\n当前问题: " + q +
                           "\n(若资料无直接答案,基于最相关已有规定说明现状,并明确指出无规定建议咨询HR)")
        if "未找到" not in r2["answer"]:
            r = r2
    return {**r, "route": route}

# ---------- SSE 流式 ----------
def sse_gen(question: str, session_id: str):
    t0 = time.time()
    # 统一路由来源: answer_dispatch 内部会用改写后问题(standalone)再判路由并随结果返回。
    # 这里不再用原始 question 预判(否则"那11月呢"会被判 simple 而跳过 trace, 与实际执行的 data 链路不一致)。
    try:
        r = answer_dispatch(question, session_id)
    except Exception:
        # 生成器内异常若直接抛出, 前端 EventSource 只能看到连接中断; 显式推送 error 事件
        logging.exception(f"[{session_id}] 流式回答失败, question={question!r}")
        yield f"data: {json.dumps({'type':'error','message':'处理失败, 请稍后重试或查看服务端日志'}, ensure_ascii=False)}\n\n"
        return
    route = r.get("route", "simple")
    yield f"data: {json.dumps({'type':'route','route':route}, ensure_ascii=False)}\n\n"
    if route != "simple":
        # 非 simple 链路(agentic/data/transaction): 推送执行过程 trace + 图表
        for t in r.get("trace", []):
            if not isinstance(t, dict):
                continue
            # agent_loop 的 trace 用 tool 字段, agentic_rag 用 node 字段, 兼容两者
            label = t.get("node") or (f"tool:{t.get('tool')}" if t.get("tool") else "step")
            yield f"data: {json.dumps({'type':'trace','node':label}, ensure_ascii=False)}\n\n"
            # plot_chart 成功后立即推送图表 URL, 前端可内嵌显示
            if t.get("tool") == "plot_chart" and isinstance(t.get("result"), dict):
                cp = t["result"].get("chart_path", "")
                if cp:
                    fname = Path(cp).name
                    yield f"data: {json.dumps({'type':'chart','url':f'/charts/{fname}'}, ensure_ascii=False)}\n\n"
    for chunk in _split_stream(r["answer"]):
        yield f"data: {json.dumps({'type':'delta','content':chunk}, ensure_ascii=False)}\n\n"
        time.sleep(0.02)
    tin, tout = r["tokens"].get("in", 0), r["tokens"].get("out", 0)
    steps, trace = r["steps"], r["trace"]
    latency = int((time.time() - t0) * 1000)
    try:
        mem_save(session_id, question, r["answer"])   # 写入短期记忆
        log_trace(session_id, route, question, steps, tin, tout, latency, r["answer"], trace)
    except Exception:
        logging.exception(f"[{session_id}] trace/记忆落盘失败")
    yield f"data: {json.dumps({'type':'done','steps':steps,'latency_ms':latency}, ensure_ascii=False)}\n\n"

def _split_stream(text, n=6):
    for i in range(0, len(text), n):
        yield text[i:i+n]

# ---------- 接口 ----------
class ChatReq(BaseModel):
    message: Optional[str] = None
    messages: Optional[list] = None   # OpenAI 兼容(evalscope): [{"role":..,"content":..}, ...]
    session_id: Optional[str] = None
    stream: bool = False

@app.post("/v1/chat/completions")
def chat(req: ChatReq):
    sid = req.session_id or str(uuid.uuid4())[:8]
    t0 = time.time()

    # ---- OpenAI 兼容模式(evalscope / 任意 OpenAI 客户端): 发 messages, 返回 choices/usage ----
    if req.messages:
        user_q = next((m.get("content") for m in reversed(req.messages) if m.get("role") == "user"),
                      req.messages[-1].get("content", "") if req.messages else "")
        try:
            r = answer_dispatch(user_q or "", sid)
        except Exception:
            logging.exception(f"[{sid}] chat 处理失败, question={user_q!r}")
            return JSONResponse(status_code=500,
                                content={"error": "处理失败, 请查看服务端日志"})
        latency = int((time.time() - t0) * 1000)
        mem_save(sid, user_q, r["answer"])
        tok = r.get("tokens", {"in": 0, "out": 0})
        return {
            "id": f"chatcmpl-{sid}", "object": "chat.completion", "created": int(t0),
            "model": "zhiliao-agent",
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": r["answer"]},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": tok["in"], "completion_tokens": tok["out"],
                      "total_tokens": tok["in"] + tok["out"]},
            "session_id": sid, "route": r.get("route", "simple"),
        }

    # ---- 旧 web 格式: 发 message(单数) ----
    try:
        r = answer_dispatch(req.message, sid)
    except Exception:
        # 让错误可见: 记录完整堆栈(不吞), 并给客户端显式失败信号(非伪装成功)
        logging.exception(f"[{sid}] chat 处理失败, question={req.message!r}")
        return JSONResponse(
            status_code=500,
            content={"session_id": sid, "success": False,
                     "error": "处理失败, 请查看服务端日志",
                     "detail": "内部错误(见服务端 traceback)"},
        )
    latency = int((time.time() - t0) * 1000)
    actual_route = r.get("route", route_question(req.message))   # 记录实际执行链路(含改写后路由)
    mem_save(sid, req.message, r["answer"])   # 写入短期记忆
    log_trace(sid, actual_route, req.message, r["steps"],
              r["tokens"]["in"], r["tokens"]["out"], latency, r["answer"], r["trace"])
    return {"session_id": sid, "success": True, "answer": r["answer"], "steps": r["steps"],
            "route": actual_route,
            "tokens": r["tokens"], "cost_yuan": cost_of(r["tokens"]["in"], r["tokens"]["out"])}

@app.get("/memory/{session_id}")
def get_memory(session_id: str):
    """查看某会话的短期记忆(调试用)"""
    return {"session_id": session_id, "history": mem_load(session_id),
            "max_turns": MAX_TURNS}

@app.get("/v1/chat/stream")
def chat_stream(msg: str, session_id: Optional[str] = None):
    sid = session_id or str(uuid.uuid4())[:8]
    return StreamingResponse(sse_gen(msg, sid), media_type="text/event-stream",
                             headers={"X-Session-Id": sid})

@app.get("/")
def index():
    from fastapi.responses import HTMLResponse
    return HTMLResponse(Path(__file__).parent.joinpath("web.html").read_text(encoding="utf-8"))

@app.get("/api/documents")
def list_documents():
    """知识库文档清单(侧边栏用): 按分类分组, 含块数统计"""
    col = get_col()   # 复用全局单例集合, 避免每次请求新建 PersistentClient
    # 从元数据聚合: source → category, chunks
    docs = {}
    got = col.get(include=["metadatas"])
    for m in got["metadatas"]:
        src = m["source"]
        if src not in docs:
            docs[src] = {"source": src, "category": m["category"], "chunks": 0}
        docs[src]["chunks"] += 1
    by_cat = {}
    for d in docs.values():
        by_cat.setdefault(d["category"], []).append(d)
    for cat in by_cat:
        by_cat[cat].sort(key=lambda x: x["source"])
    return {"categories": by_cat, "total_docs": len(docs), "total_chunks": col.count()}

@app.get("/api/document/{name}")
def get_document(name: str):
    """查看单篇文档原文(GitHub 风格 Markdown 渲染: 表格/代码块/列表完整支持)"""
    from fastapi.responses import HTMLResponse
    corpus = Path(__file__).parent.parent / "corpus"
    for f in corpus.rglob("*.md"):
        if f.stem == name:
            content = f.read_text(encoding="utf-8")
            import json as _json
            # 交给前端 marked.js 渲染(iframe 内加载 CDN), 原文经 JSON 传递避免转义问题
            payload = _json.dumps({"name": name, "content": content}, ensure_ascii=False)
            return HTMLResponse(
                "<!DOCTYPE html><html><head><meta charset='utf-8'><title>" + name + "</title>"
                "<script src='https://cdn.jsdelivr.net/npm/marked/marked.min.js'></script>"
                "<style>"
                "body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;max-width:860px;margin:0 auto;padding:32px 28px;line-height:1.85;color:#1e293b;font-size:14.5px}"
                "h1{color:#4f46e5;font-size:22px;border-bottom:2px solid #eef2ff;padding-bottom:10px}"
                "h2{font-size:18px;border-bottom:1px solid #e2e8f0;padding-bottom:8px;margin-top:32px}"
                "h3{font-size:15.5px;margin-top:24px}"
                "table{border-collapse:collapse;width:100%;margin:14px 0;font-size:13.5px;box-shadow:0 1px 3px rgba(0,0,0,.06)}"
                "th{background:#4f46e5;color:#fff;font-weight:600;padding:9px 14px;text-align:left;border:1px solid #4338ca}"
                "td{padding:8px 14px;border:1px solid #e2e8f0}"
                "tr:nth-child(even) td{background:#f8fafc}"
                "tr:hover td{background:#eef2ff}"
                "blockquote{border-left:4px solid #4f46e5;background:#eef2ff;margin:12px 0;padding:10px 16px;color:#4338ca;border-radius:0 8px 8px 0}"
                "code{background:#f1f5f9;padding:2px 6px;border-radius:4px;font-size:13px;color:#be185d}"
                "li{margin:5px 0}"
                "hr{border:none;border-top:1px solid #e2e8f0;margin:24px 0}"
                "</style></head><body><div id='content'>渲染中…</div>"
                "<script>const doc=" + payload + ";"
                "document.getElementById('content').innerHTML=marked.parse(doc.content);</script>"
                "</body></html>")
    return JSONResponse({"error": "文档不存在"}, status_code=404)

@app.get("/stats")
def stats():
    with _conn_lock:
        rows = _conn.execute("SELECT * FROM daily_cost ORDER BY day DESC LIMIT 7").fetchall()
        total = _conn.execute("SELECT COUNT(*), SUM(tokens_in), SUM(tokens_out) FROM traces").fetchone()
        routes = _conn.execute("SELECT route, COUNT(*) FROM traces GROUP BY route").fetchall()
    return {"last7days": [{"day": r[0], "calls": r[1], "tokens_in": r[2], "tokens_out": r[3],
                           "cost_yuan": cost_of(r[2], r[3])} for r in rows],
            "total": {"calls": total[0], "tokens_in": total[1], "tokens_out": total[2]},
            "routes": {r[0]: r[1] for r in routes}}

def _loads_trace(raw):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {"truncated": True, "raw": str(raw)[:500]}

@app.get("/trace/{session_id}")
def get_trace(session_id: str):
    with _conn_lock:
        rows = _conn.execute("SELECT ts,route,question,steps,latency_ms,trace_json FROM traces WHERE session_id=? ORDER BY id",
                             (session_id,)).fetchall()
    return {"session_id": session_id, "turns": [
        {"ts": r[0], "route": r[1], "question": r[2], "steps": r[3], "latency_ms": r[4],
         "trace": _loads_trace(r[5])} for r in rows]}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
