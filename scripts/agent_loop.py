#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M3a Agent Loop（裸写版，不用框架）
组成: 工具注册表 + Agent Loop 引擎 + 意图路由 + 三场景工具
铁律: 模型只输出调用意图, 执行权在应用层; 步数熔断双保险
"""
import json
import re
import sqlite3
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rag_basic import retrieve, get_st
from llm import chat as llm_chat
from zhipuai import ZhipuAI

DB = Path(__file__).parent.parent / "data" / "biz.db"
MAX_STEPS = 10

# ---- 活动库上下文(方案一: 多数据源) ----
# None = 默认 biz.db(原有行为, 逐字保留); 设为路径 = 外部库(如 BIRD 真实库)
# 用 threading.local 隔离, 避免 biz 支路和外部库支路在并发下互相污染
_ctx = threading.local()

def set_active_db(path):
    _ctx.active = path

def get_active_db():
    return getattr(_ctx, "active", None)

# ============ 工具注册表 ============
# 每个工具: name / description(给模型看) / parameters(JSON Schema) / handler(应用层执行)

def t_search_kb(query: str, top_k: int = 5):
    """知识库语义检索"""
    hits = retrieve(query, min(top_k, 8))
    return {"results": [
        {"source": h["meta"]["source"], "section": h["meta"]["section"],
         "distance": h["dist"], "text": h["text"][:600]} for h in hits]}


def t_get_schema():
    """返回活动库的表结构(给模型看的地图)。
    约束: active=biz(None) 时逐字返回原人工中文描述(不降级为动态读);
          active=外部库时动态读该库真实 schema, 并标注无业务语义层。"""
    act = get_active_db()
    if not act:
        return {"tables": {
            "orders": "订单表: order_id,user_id,category(品类),region(区域:北美/欧洲/东南亚/中东/拉美),amount(金额),currency,status(completed/refunded/shipped/pending),order_date(YYYY-MM-DD),channel(渠道)",
            "refunds": "退货表: refund_id,order_id,reason(退货原因),refund_amount,refund_date",
            "employees": "员工表: emp_id,name,dept,level(L1-L5),hire_date,annual_leave_left(年假余额),phone",
            "leave_requests": "请假单: request_id,emp_id,leave_type(事假/年假/病假/调休),start_date,end_date,status",
            "shipping": "物流表: tracking_no,order_id,carrier,status,last_update",
            "fx_rates": "汇率表: date,currency(USD/EUR),rate(兑人民币)",
        }}
    # 外部库: 动态读真实 schema
    import sqlite3
    con = sqlite3.connect(act)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    out = {}
    for t in tables:
        tq = str(t).replace('"', '""')   # 表名内双引号转义, 避免拼 SQL 语法错误
        cols = [c[1] for c in con.execute(f'PRAGMA table_info("{tq}")')]
        n = con.execute(f'SELECT COUNT(*) FROM "{tq}"').fetchone()[0]
        out[t] = f"{t} ({n}行): " + ", ".join(cols)
    con.close()
    return {"tables": out, "note": "外部库(无业务语义层/指标字典, 列名为原始字段名)"}


def t_run_sql(sql: str):
    """执行只读 SQL(护栏: 仅 SELECT + 行数上限 + 超时), 并自动做结果自检。
    目标库 = 活动库(外部) 或 默认 biz.db。"""
    from analysis_tools import run_sql_guarded, validate_result
    result = run_sql_guarded(sql, db_path=get_active_db())
    if "error" in result:
        return result
    # 自动自检: 把质量告警一并返回给模型
    v = validate_result(result.get("columns"), result.get("rows") or [])
    result["quality"] = v
    return result


LEAVE_TYPES = ("事假", "年假", "病假", "调休")
# 待确认请假单草稿: confirm_token -> draft(仅在用户明确确认后才真正落库)
_PENDING_LEAVES = {}
_PENDING_LOCK = threading.Lock()


def t_submit_leave(emp_name: str, leave_type: str, start_date: str, end_date: str, reason: str = ""):
    """第一步(写操作拟单): 校验参数并生成待确认草稿, 返回 confirm_token, 不写库。
    用户确认后必须再由模型调用 confirm_leave(token) 才真正提交。"""
    leave_type = (leave_type or "").strip()
    if leave_type not in LEAVE_TYPES:
        return {"error": f"请假类型需为 {'/'.join(LEAVE_TYPES)} 之一, 收到: {leave_type}"}
    try:
        sd = datetime.strptime((start_date or "").strip(), "%Y-%m-%d").date()
        ed = datetime.strptime((end_date or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return {"error": "日期格式需为 YYYY-MM-DD, 例如 2026-12-23"}
    if ed < sd:
        return {"error": "结束日期不能早于开始日期"}
    key = (emp_name or "").strip()
    if not key:
        return {"error": "缺少员工姓名或工号"}
    conn = sqlite3.connect(get_active_db() or DB)
    try:
        rows = conn.execute(
            "SELECT emp_id,name,dept FROM employees WHERE name=? OR emp_id=?", (key, key)).fetchall()
    finally:
        conn.close()
    if not rows:
        return {"error": f"未找到员工「{key}」, 请确认姓名或工号(姓名需与员工表一致)"}
    if len(rows) > 1:
        cands = [{"emp_id": r[0], "name": r[1], "dept": r[2]} for r in rows]
        return {"error": f"存在多位同名员工「{key}」, 请提供工号", "candidates": cands}
    emp_id, name, dept = rows[0]
    token = uuid.uuid4().hex[:8]
    days = (ed - sd).days + 1
    with _PENDING_LOCK:
        if len(_PENDING_LEAVES) > 500:   # 防止草稿无限堆积
            _PENDING_LEAVES.pop(next(iter(_PENDING_LEAVES)))
        _PENDING_LEAVES[token] = {
            "emp_id": emp_id, "emp_name": name, "dept": dept, "leave_type": leave_type,
            "start_date": sd.isoformat(), "end_date": ed.isoformat(),
            "days": days, "reason": (reason or "").strip(),
        }
    return {"status": "待确认", "need_confirm": True, "confirm_token": token,
            "emp_id": emp_id, "emp_name": name, "dept": dept, "leave_type": leave_type,
            "start_date": sd.isoformat(), "end_date": ed.isoformat(), "days": days,
            "reason": (reason or "未填写"),
            "msg": (f"已拟好请假单(尚未提交): {name}({emp_id}, {dept}) {leave_type} "
                    f"{sd.isoformat()} 至 {ed.isoformat()} 共{days}天, 事由:{reason or '未填写'}。"
                    f"必须先向用户展示并得到明确确认, 再调用 confirm_leave(confirm_token='{token}') 提交。")}


def t_confirm_leave(confirm_token: str):
    """第二步(写操作提交): 校验 confirm_token 后真正写入 leave_requests(状态=待审批)。"""
    token = (confirm_token or "").strip()
    with _PENDING_LOCK:
        draft = _PENDING_LEAVES.pop(token, None)
    if not draft:
        return {"error": "确认单不存在或已提交/已失效, 请重新调用 submit_leave 拟单并让用户确认"}
    conn = sqlite3.connect(get_active_db() or DB, timeout=5)
    try:
        with conn:
            last = conn.execute("SELECT request_id FROM leave_requests ORDER BY request_id DESC LIMIT 1").fetchone()
            if last and str(last[0]).startswith("LR") and str(last[0])[2:].isdigit():
                rid = f"LR{int(str(last[0])[2:]) + 1:04d}"
            else:
                rid = f"LR{uuid.uuid4().int % 100000:05d}"
            conn.execute(
                "INSERT INTO leave_requests(request_id,emp_id,leave_type,start_date,end_date,status) "
                "VALUES(?,?,?,?,?,'待审批')",
                (rid, draft["emp_id"], draft["leave_type"], draft["start_date"], draft["end_date"]))
    except sqlite3.Error as e:
        return {"error": f"请假单写入失败: {e}"}
    finally:
        conn.close()
    return {"status": "已提交", "request_id": rid, "emp_id": draft["emp_id"],
            "emp_name": draft["emp_name"], "leave_type": draft["leave_type"],
            "start_date": draft["start_date"], "end_date": draft["end_date"],
            "days": draft["days"], "reason": draft["reason"] or "未填写",
            "msg": (f"请假单已提交: {rid} {draft['emp_name']}({draft['emp_id']}) "
                    f"{draft['leave_type']} {draft['start_date']} 至 {draft['end_date']}, 状态: 待审批")}


def t_query_express(tracking_no: str):
    conn = sqlite3.connect(DB)
    cur = conn.execute("SELECT carrier,status,last_update FROM shipping WHERE tracking_no=?", (tracking_no,))
    row = cur.fetchone(); conn.close()
    if not row:
        return {"error": f"未找到运单 {tracking_no}"}
    return {"tracking_no": tracking_no, "carrier": row[0], "status": row[1], "last_update": row[2]}


def t_get_fx_rate(currency: str, date: str = ""):
    conn = sqlite3.connect(DB)
    if date:
        cur = conn.execute("SELECT rate,date FROM fx_rates WHERE currency=? AND date=?", (currency.upper(), date))
    else:
        cur = conn.execute("SELECT rate,date FROM fx_rates WHERE currency=? ORDER BY date DESC LIMIT 1", (currency.upper(),))
    row = cur.fetchone(); conn.close()
    if not row:
        return {"error": f"暂无 {currency}{(' ' + date) if date else ''} 的汇率数据"}
    return {"currency": currency.upper(), "rate": row[0], "date": row[1]}


def t_get_metrics():
    """指标口径字典"""
    from analysis_tools import t_get_metrics
    return t_get_metrics()


def t_get_current_date():
    """当前日期(相对时间换算用)"""
    from datetime import datetime
    now = datetime.now()
    return {"date": now.strftime("%Y-%m-%d"), "weekday": now.strftime("%A"),
            "month": now.strftime("%Y-%m"), "iso": now.isoformat(timespec="seconds")}

def t_save_report(question: str, steps: list, conclusion: str, chart_path: str = ""):
    """分析报告存档"""
    from analysis_tools import save_report
    return save_report(question, steps, conclusion, chart_path)


def t_compare_metric(sql_current: str, sql_previous: str, metric_name: str = "指标"):
    """两期对比 + 代码级环比异常判定"""
    from analysis_tools import compare_metric
    return compare_metric(sql_current, sql_previous, metric_name)


def t_plot_chart(chart_type: str, title: str, categories: list, values: list, y_label: str = ""):
    """生成图表 PNG"""
    from analysis_tools import plot_chart
    return plot_chart(chart_type, title, categories, values, y_label)


TOOLS = {
    "search_kb": {
        "desc": "在公司知识库中语义检索制度/产品/SOP/培训文档。适用于: 制度规定、流程、产品参数、FAQ等知识类问题",
        "params": {"type": "object", "properties": {
            "query": {"type": "string", "description": "检索查询词"},
            "top_k": {"type": "integer", "description": "返回条数,默认5"}},
            "required": ["query"]},
        "handler": t_search_kb,
    },
    "get_schema": {
        "desc": "获取业务数据库的表结构说明。在写SQL前必须先调用了解表结构",
        "params": {"type": "object", "properties": {}},
        "handler": t_get_schema,
    },
    "run_sql": {
        "desc": "在业务数据库上执行只读SQL查询(SELECT)。用于查订单/退货/员工/请假/物流/汇率等业务数据。仅支持SELECT。返回结果自动附带质量自检(quality字段): 若warnings非空说明数据可能异常(缺失/单位混用/负值), 必须在回答中向用户说明, 不得直接引用可疑数字",
        "params": {"type": "object", "properties": {
            "sql": {"type": "string", "description": "完整的SQLite SELECT语句"}},
            "required": ["sql"]},
        "handler": t_run_sql,
    },
    "plot_chart": {
        "desc": "生成图表PNG文件。在数据分析类问题中, 当结果适合可视化时(对比/排名/趋势)主动调用。chart_type: bar(柱状)/hbar(横向条形,类目名长时用)/line(趋势)/pie(占比)",
        "params": {"type": "object", "properties": {
            "chart_type": {"type": "string", "description": "bar/hbar/line/pie"},
            "title": {"type": "string", "description": "图表标题"},
            "categories": {"type": "array", "items": {"type": "string"}, "description": "类目轴数据"},
            "values": {"type": "array", "items": {"type": "number"}, "description": "数值轴数据"},
            "y_label": {"type": "string", "description": "数值轴标签"}},
            "required": ["chart_type", "title", "categories", "values"]},
        "handler": t_plot_chart,
    },
    "compare_metric": {
        "desc": "两期指标对比(环比), 代码级自动判定异常: 环比变化超过±50%会返回warning。凡用户问'和上个月比/环比/变化'时必须用此工具而非手写两条SQL。两条SQL都须为单行单列聚合查询",
        "params": {"type": "object", "properties": {
            "sql_current": {"type": "string", "description": "本期聚合SQL(单行单列)"},
            "sql_previous": {"type": "string", "description": "对照期聚合SQL(单行单列)"},
            "metric_name": {"type": "string", "description": "指标名,如'女装平均客单价'"}},
            "required": ["sql_current", "sql_previous"]},
        "handler": t_compare_metric,
    },
    "get_current_date": {
        "desc": "获取今天的日期。凡问题含相对时间(上个月/昨天/本周/最近30天)时必须先调用, 换算成绝对日期再写SQL",
        "params": {"type": "object", "properties": {}},
        "handler": t_get_current_date,
    },
    "get_metrics": {
        "desc": "获取业务指标口径字典(GMV/客单价/退货率等的标准定义和SQL模板)与可用分析维度。写数据SQL前, 若对指标口径不确定(尤其'客单价'与'平均订单金额'的区别), 必须先调用此工具",
        "params": {"type": "object", "properties": {}},
        "handler": t_get_metrics,
    },
    "save_report": {
        "desc": "将本次数据分析的完整过程存档为Markdown报告。当用户要求'导出报告/存档/总结这次分析'时调用",
        "params": {"type": "object", "properties": {
            "question": {"type": "string", "description": "分析的问题"},
            "steps": {"type": "array", "items": {"type": "string"}, "description": "分析步骤列表"},
            "conclusion": {"type": "string", "description": "结论(含关键数字)"},
            "chart_path": {"type": "string", "description": "图表路径,可选"}},
            "required": ["question", "steps", "conclusion"]},
        "handler": t_save_report,
    },
    "submit_leave": {
        "desc": "请假第一步(拟单, 不写库): 按员工姓名或工号、请假类型、起止日期生成待确认请假单并返回 confirm_token。必须先向用户展示内容并等待用户明确确认, 不得自行确认",
        "params": {"type": "object", "properties": {
            "emp_name": {"type": "string", "description": "员工姓名或工号(如 丁帆 / E1000)"},
            "leave_type": {"type": "string", "description": "事假/年假/病假/调休"},
            "start_date": {"type": "string", "description": "YYYY-MM-DD"},
            "end_date": {"type": "string", "description": "YYYY-MM-DD"},
            "reason": {"type": "string", "description": "请假事由,可选"}},
            "required": ["emp_name", "leave_type", "start_date", "end_date"]},
        "handler": t_submit_leave,
    },
    "confirm_leave": {
        "desc": "请假第二步(写操作, 真正写入 leave_requests): 传入 submit_leave 返回的 confirm_token。仅当用户明确回复确认/同意提交后才能调用",
        "params": {"type": "object", "properties": {
            "confirm_token": {"type": "string", "description": "submit_leave 返回的待确认单 token"}},
            "required": ["confirm_token"]},
        "handler": t_confirm_leave,
    },
    "query_express": {
        "desc": "按快递单号查询物流状态",
        "params": {"type": "object", "properties": {
            "tracking_no": {"type": "string"}}, "required": ["tracking_no"]},
        "handler": t_query_express,
    },
    "get_fx_rate": {
        "desc": "查询汇率(支持USD/EUR),可指定日期,默认最新",
        "params": {"type": "object", "properties": {
            "currency": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD,可选"}},
            "required": ["currency"]},
        "handler": t_get_fx_rate,
    },
}

TOOLS_SCHEMA = [{"type": "function", "function": {"name": n, "description": t["desc"], "parameters": t["params"]}}
                for n, t in TOOLS.items()]

# ============ MCP 桥接(可选): 通过 MCP 协议消费远程工具 ============
# 架构意义: Agent 与工具实现解耦 —— 工具可部署在任何语言/任何机器的 MCP Server 上
# 用法: 启动 mcp_server.py --http (9000端口) 后, 设环境变量 USE_MCP=1 生效
import os
USE_MCP = os.environ.get("USE_MCP", "0") == "1"
MCP_ENABLED = False   # 真正桥接成功且本地 run_sql 已移除时为 True(决定 SYSTEM 用哪套工具说明)
if USE_MCP:
    try:
        from mcp_client import get_bridge
        _bridge = get_bridge()
        # 把 MCP 上的工具挂进工具表(覆盖本地版, 走标准协议)
        TOOLS["search_kb"] = _bridge.as_function(
            "search_knowledge_base",
            "在公司知识库中语义检索制度/产品/SOP/培训文档(经 MCP 协议调用远程工具服务)",
            {"type": "object", "properties": {
                "query": {"type": "string", "description": "检索查询词"},
                "top_k": {"type": "integer", "description": "返回条数,默认5"}},
             "required": ["query"]})
        TOOLS["query_data_mcp"] = _bridge.as_function(
            "query_business_data",
            "【推荐的数据查询方式】输入自然语言数据问题(如'客服部有多少人'/'上月退货率'), 内部自动完成SQL生成与执行。比手写 run_sql 更稳, 优先使用",
            {"type": "object", "properties": {
                "question": {"type": "string", "description": "中文数据问题"}},
             "required": ["question"]})
        # MCP 模式下移除本地 run_sql/get_schema, 强制数据查询走 MCP(避免双入口竞争)
        TOOLS.pop("run_sql", None)
        TOOLS.pop("get_schema", None)
        TOOLS_SCHEMA = [{"type": "function", "function": {"name": n, "description": t["desc"], "parameters": t["params"]}}
                        for n, t in TOOLS.items()]
        MCP_ENABLED = True
        print(f"[MCP] 已桥接 {len(TOOLS)} 个工具(本地 run_sql/get_schema 已由 MCP query_data_mcp 替代)")
    except Exception as e:
        print(f"[MCP] 桥接失败, 使用本地工具: {e}")

# ============ Agent Loop ============
# 注意: SYSTEM 必须精简——glm-4-flash 在长 system prompt + 多工具场景下会放弃工具调用
# (实测: 长规则版对数据题直接 text 回答; 精简版稳定调工具)。细则已下沉到各工具 description。
SYSTEM = """你是公司智能助手「知了」。数据问题必须用 run_sql 查询业务库, 禁止凭记忆回答数字, 禁止说"无法提供数据"——你有数据库工具。
业务库表结构(表名/列名必须严格使用以下名称):
- orders(99637行): order_id,user_id,category,region,amount,currency,status,order_date,channel
- refunds(8066行): refund_id,order_id,reason,refund_amount,refund_date
- employees(200行): emp_id,name,dept,level,hire_date,annual_leave_left,phone
- leave_requests(301行): request_id,emp_id,leave_type,start_date,end_date,status
- shipping(5001行): tracking_no,order_id,carrier,status,last_update
- fx_rates(730行): date,currency,rate
run_sql 返回的 quality.warnings 非空时必须向用户说明数据异常。两期对比用 compare_metric, 图表用 plot_chart, 指标口径查 get_metrics。知识/制度/流程问题用 search_kb, 查不到就说未找到。请假是写操作: 先 submit_leave 拟单并向用户展示, 用户明确确认后再 confirm_leave 提交。知识类回答标注[来源: 文档名], 数据类给出数字和图表路径。"""

# MCP 模式专用 SYSTEM: 不再提 run_sql(它已从 TOOLS 移除, 避免模型调用不存在的工具)
SYSTEM_MCP = """你是公司智能助手「知了」。数据问题必须调用 query_data_mcp(入参为自然语言数据问题), 禁止凭记忆回答数字, 禁止说"无法提供数据"——你有数据查询工具。
query_data_mcp 返回的 quality.warnings 非空时必须向用户说明数据异常。知识/制度/流程问题用 search_kb, 查不到就说未找到。请假是写操作: 先 submit_leave 拟单并向用户展示, 用户明确确认后再 confirm_leave 提交。查物流用 query_express, 查汇率用 get_fx_rate。知识类回答标注[来源: 文档名]。"""


# 外部库模式下允许暴露的工具(数据源无关)。
# 刻意排除: submit_leave/query_express/get_fx_rate(内部硬编码读 biz.db, 对外部库会静默查错库)、
#           get_metrics(读 biz 专属 metrics.yaml, 对外部库会错发 biz 语义)。
EXTERNAL_TOOLS = ["get_schema", "run_sql", "get_current_date"]


def run_agent(question: str, max_steps=MAX_STEPS, verbose=True, extra_context: str = "",
              datasource: str = None, llm_fn=None):
    # datasource: None=biz.db(原有行为); 设为 SQLite 路径=外部库(如 BIRD)。
    # llm_fn: None=默认 zhipu llm_chat; 可注入其他 OpenAI 兼容后端(签名 messages/tools/temperature)。
    # 用 try/finally 还原活动库, 避免污染后续调用。
    set_active_db(datasource)
    try:
        return _run_agent_inner(question, max_steps, verbose, extra_context, datasource, llm_fn)
    finally:
        set_active_db(None)


def _run_agent_inner(question, max_steps, verbose, extra_context, datasource, llm_fn=None):
    if llm_fn is None:
        llm_fn = llm_chat
    # 按数据源选工具集: 外部库只暴露数据源无关工具(防止静默读错库/错发语义)
    if datasource:
        tool_schema = [t for t in TOOLS_SCHEMA if t["function"]["name"] in EXTERNAL_TOOLS]
        ds_note = (f"\n【数据源】当前连接的是一个外部 SQLite 数据库(非公司业务库)。"
                   f"只能用 get_schema 查看其真实表结构、用 run_sql 查询、用 get_current_date 取当前日期。"
                   f"没有请假/快递/汇率等业务功能, 也没有现成指标字典, 一切口径以 get_schema 返回的真实字段为准。")
    else:
        tool_schema = TOOLS_SCHEMA
        ds_note = ""
    system_base = SYSTEM_MCP if (MCP_ENABLED and "run_sql" not in TOOLS) else SYSTEM
    messages = [
        {"role": "system", "content": system_base + ds_note + (extra_context or "")},
        {"role": "user", "content": question},
    ]
    trace = []
    tokens = {"in": 0, "out": 0}
    for step in range(1, max_steps + 1):
        resp = llm_fn( messages=messages,
            tools=tool_schema, temperature=0.3,
        )
        u = getattr(resp, "usage", None)
        if u is not None:
            tokens["in"] += getattr(u, "prompt_tokens", 0) or 0
            tokens["out"] += getattr(u, "completion_tokens", 0) or 0
        msg = resp.choices[0].message
        # 终止条件1: 模型不再调用工具 → 认为完成
        if not msg.tool_calls:
            # 兜底: glm-4-flash 偶发把 run_sql 意图"泄漏"为文本而不发 tool_calls
            # 泄漏格式有两种: ①伪造 "run_sql\n{json}" ②```sql 代码块
            # 优先取①(语法正确), 备选②(可能含非 SQLite 语法如 EXTRACT)
            content = msg.content or ""
            leaked_sql = None
            m_fake = re.search(r'run_sql\s*\n?(\{"sql".+?\})', content, re.S)
            if m_fake:
                try:
                    leaked_sql = json.loads(m_fake.group(1)).get("sql")
                except Exception:
                    leaked_sql = None
            if not leaked_sql:
                m_sql = re.search(r"```sql\s*(.+?)\s*```", content, re.S)
                if m_sql:
                    leaked_sql = m_sql.group(1).strip().rstrip(";")
            # MCP 模式下 run_sql 已移除, 不再本地代执行(避免绕过 MCP 双入口竞争)
            if leaked_sql and leaked_sql.lstrip().upper().startswith(("SELECT", "WITH")) and "run_sql" in TOOLS:
                if verbose:
                    print(f"[step {step}] 检测到 SQL 泄漏, 应用层代执行")
                result = t_run_sql(leaked_sql)
                trace.append({"step": step, "tool": "run_sql(泄漏兜底)",
                              "args": {"sql": leaked_sql}, "result": result})
                messages.append({"role": "assistant", "content": content})
                messages.append({"role": "user", "content":
                    f"SQL 已代为执行, 结果: {json.dumps(result, ensure_ascii=False)}\n请基于此结果给出最终回答(含数字与说明), 不要再输出 SQL。"})
                continue
            trace.append({"step": step, "action": "final_answer"})
            if verbose:
                print(f"[step {step}] 最终回答")
            return {"answer": msg.content, "trace": trace, "steps": step, "tokens": tokens}
        # 执行工具(应用层)
        # 注意: SDK 返回 pydantic 对象, 回传时转成 dict
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [{"id": c.id, "type": "function",
                                         "function": {"name": c.function.name,
                                                      "arguments": c.function.arguments}}
                                        for c in msg.tool_calls]})
        for call in msg.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            if verbose:
                print(f"[step {step}] 调用 {name}({json.dumps(args, ensure_ascii=False)[:80]})")
            try:
                result = TOOLS[name]["handler"](**args)
            except Exception as e:
                result = {"error": f"工具执行异常: {e}"}
            trace.append({"step": step, "tool": name, "args": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result, ensure_ascii=False)})
    # 终止条件2: 熔断
    return {"answer": "抱歉,该问题处理步数超出上限,已中止。请尝试简化问题。",
            "trace": trace, "steps": max_steps, "tokens": tokens, "aborted": True}


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else input("问题> ")
    r = run_agent(q)
    print("\n===== 回答 =====")
    print(r["answer"])
    print(f"\n(共 {r['steps']} 步, tokens: {r.get('tokens')})")
