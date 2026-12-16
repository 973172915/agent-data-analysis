#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M3a Agent Loop（裸写版，不用框架）
组成: 工具注册表 + Agent Loop 引擎 + 意图路由 + 三场景工具
铁律: 模型只输出调用意图, 执行权在应用层; 步数熔断双保险
"""
import json
import sqlite3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rag_basic import retrieve, get_llm, get_st
from zhipuai import ZhipuAI

DB = Path(__file__).parent.parent / "data" / "biz.db"
MAX_STEPS = 10

# ============ 工具注册表 ============
# 每个工具: name / description(给模型看) / parameters(JSON Schema) / handler(应用层执行)

def t_search_kb(query: str, top_k: int = 5):
    """知识库语义检索"""
    hits = retrieve(query, min(top_k, 8))
    return {"results": [
        {"source": h["meta"]["source"], "section": h["meta"]["section"],
         "distance": h["dist"], "text": h["text"][:600]} for h in hits]}


def t_get_schema():
    """返回业务库表结构(给模型看的地图)"""
    return {"tables": {
        "orders": "订单表: order_id,user_id,category(品类),region(区域:北美/欧洲/东南亚/中东/拉美),amount(金额),currency,status(completed/refunded/shipped/pending),order_date(YYYY-MM-DD),channel(渠道)",
        "refunds": "退货表: refund_id,order_id,reason(退货原因),refund_amount,refund_date",
        "employees": "员工表: emp_id,name,dept,level(L1-L5),hire_date,annual_leave_left(年假余额),phone",
        "leave_requests": "请假单: request_id,emp_id,leave_type(事假/年假/病假/调休),start_date,end_date,status",
        "shipping": "物流表: tracking_no,order_id,carrier,status,last_update",
        "fx_rates": "汇率表: date,currency(USD/EUR),rate(兑人民币)",
    }}


def t_run_sql(sql: str):
    """执行只读 SQL(护栏: 仅 SELECT + 行数上限 + 超时), 并自动做结果自检"""
    from analysis_tools import run_sql_guarded, validate_result
    result = run_sql_guarded(sql)
    if "error" in result:
        return result
    # 自动自检: 把质量告警一并返回给模型
    v = validate_result(result.get("columns"), result.get("rows") or [])
    result["quality"] = v
    return result


def t_submit_leave(emp_name: str, leave_type: str, start_date: str, end_date: str, reason: str = ""):
    """提交请假单(写操作, 需人工确认后才真正执行)"""
    return {"status": "待确认", "msg": f"请假单已拟好: {emp_name} {leave_type} {start_date}至{end_date} 事由:{reason or '未填写'}。请用户确认后提交。", "need_confirm": True}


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
        cur = conn.execute("SELECT rate FROM fx_rates WHERE currency=? AND date=?", (currency.upper(), date))
    else:
        cur = conn.execute("SELECT rate,date FROM fx_rates WHERE currency=? ORDER BY date DESC LIMIT 1", (currency.upper(),))
    row = cur.fetchone(); conn.close()
    if not row:
        return {"error": f"暂无 {currency} 的汇率数据"}
    return {"currency": currency.upper(), "rate": row[0]}


def t_get_metrics():
    """指标口径字典"""
    from analysis_tools import t_get_metrics
    return t_get_metrics()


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
        "desc": "为员工提交请假单。这是写操作,调用后需要用户确认才会真正提交",
        "params": {"type": "object", "properties": {
            "emp_name": {"type": "string"}, "leave_type": {"type": "string", "description": "事假/年假/病假/调休"},
            "start_date": {"type": "string"}, "end_date": {"type": "string"},
            "reason": {"type": "string"}},
            "required": ["emp_name", "leave_type", "start_date", "end_date"]},
        "handler": t_submit_leave,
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

# ============ Agent Loop ============
SYSTEM = """你是公司智能助手「知了」。你可以使用以下工具帮助员工:
- 知识类问题(制度/流程/产品/FAQ) → search_kb
- 业务数据(订单/退货/员工/物流/汇率) → get_schema 了解表结构后 run_sql
- 办事(请假/查快递/查汇率) → 对应工具

规则:
1. 数据问题必须先 get_schema 再写 SQL, 不要向用户索要表结构——你有 get_schema 工具
1.5. 对指标口径不确定时(客单价/退货率/GMV等), 先 get_metrics 查口径字典, 严格按标准口径写SQL; 数据库有已知数据质量问题(见字典 data_quality_notes), 涉及时主动说明
2. run_sql 返回的 quality.warnings 非空时, 必须在回答中向用户说明数据异常, 不得直接引用可疑数字
3. 数据分析/对比/排名类问题, 拿到结果后主动用 plot_chart 生成图表
4. 凡涉及两期对比(环比/同比/变化), 必须用 compare_metric 工具(代码级异常判定), 不要手写两条SQL自己算; compare_metric 返回 warning 时必须向用户说明疑似数据异常, 不得当作正常波动引用
5. run_sql 报错时,根据错误信息修正 SQL 重试(最多3次)
5. 知识库查不到就明确说未找到,不编造; 数据异常(缺失/负数)要指出
6. submit_leave 是写操作,拟好后必须请用户确认,不要自行提交
7. 最终回答: 知识类标注[来源: 文档名]; 数据类给出数字和简要说明; 有图表时给出图表路径
8. 工具调用失败2次后换思路,不要死磕同一个方法"""


def run_agent(question: str, max_steps=MAX_STEPS, verbose=True):
    llm = get_llm()
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": question},
    ]
    trace = []
    for step in range(1, max_steps + 1):
        resp = llm.chat.completions.create(
            model="glm-4-flash-250414", messages=messages,
            tools=TOOLS_SCHEMA, temperature=0.3,
        )
        msg = resp.choices[0].message
        # 终止条件1: 模型不再调用工具 → 认为完成
        if not msg.tool_calls:
            trace.append({"step": step, "action": "final_answer"})
            if verbose:
                print(f"[step {step}] 最终回答")
            return {"answer": msg.content, "trace": trace, "steps": step,
                    "tokens": {"in": resp.usage.prompt_tokens, "out": resp.usage.completion_tokens}}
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
            "trace": trace, "steps": max_steps, "aborted": True}


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else input("问题> ")
    r = run_agent(q)
    print("\n===== 回答 =====")
    print(r["answer"])
    print(f"\n(共 {r['steps']} 步, tokens: {r['tokens']})")
