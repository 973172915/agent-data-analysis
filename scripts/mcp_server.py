#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - M5 MCP Server
把知识库检索封装为 MCP 工具, 任何 MCP 客户端(如 Claude Desktop)都能调用
运行: python mcp_server.py  (stdio 模式)
"""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("zhiliao-kb")


@mcp.tool()
def search_knowledge_base(query: str, top_k: int = 5) -> str:
    """在知了公司知识库中语义检索。知识库覆盖: 公司制度(差旅/考勤/报销/采购等)、
    产品手册(智能水杯/门锁/耳机等9款)、业务SOP(退货/物流/投放等)、培训材料、行业报告。
    返回带来源标注的相关文档片段。适用于回答'公司规定是什么/产品参数/流程怎么办'类问题。"""
    from rag_basic import retrieve
    hits = retrieve(query, min(top_k, 8))
    if not hits:
        return json.dumps({"results": [], "note": "未检索到相关内容"}, ensure_ascii=False)
    return json.dumps({"results": [
        {"source": h["meta"]["source"], "section": h["meta"]["section"],
         "relevance": round(1 - h["dist"], 3), "text": h["text"][:500]}
        for h in hits]}, ensure_ascii=False)


def _extract_sql(text: str) -> str:
    """从 LLM 输出中稳健提取 SQL(兼容 ```sql 代码块 / 裸 SQL / 解释文字前缀)"""
    import re
    t = text or ""
    m = re.search(r"```(?:sql|sqlite)?\s*(.*?)```", t, re.S | re.I)
    cand = m.group(1) if m else t.replace("```", "")
    cand = cand.strip()
    m2 = re.search(r"\b(select|with)\b.*", cand, re.S | re.I)
    if m2:
        cand = m2.group(0)
    elif not re.match(r"^\s*(select|with)\b", cand, re.I):
        return ""
    return cand.strip().rstrip(";").strip()


@mcp.tool()
def query_business_data(question: str) -> str:
    """查询知了公司业务数据(订单/退货/员工/物流/汇率)。
    输入自然语言问题, 内部自动生成SQL执行并返回结果。
    示例: '上个月退货率最高的品类' / '客服部有多少人'"""
    from agent_loop import t_get_schema, t_run_sql
    from llm import chat
    from datetime import datetime
    schema = t_get_schema()
    today = datetime.now().strftime("%Y-%m-%d")
    r = chat(
        messages=[{"role": "system", "content": f"根据表结构生成一条SQLite SELECT语句(支持WITH),只输出SQL本身。当前日期: {today}。"},
                  {"role": "user", "content": f"表结构:\n{json.dumps(schema, ensure_ascii=False)}\n\n问题: {question}"}],
        temperature=0.1)
    sql = _extract_sql(r.choices[0].message.content)
    if not sql:
        return json.dumps({"error": "SQL 生成失败(模型未输出可执行语句)", "question": question}, ensure_ascii=False)
    result = t_run_sql(sql)
    return json.dumps({"sql": sql, "result": result}, ensure_ascii=False)


@mcp.tool()
def analyze_data(question: str) -> str:
    """对知了公司业务数据做完整分析: 输入自然语言问题(如'各品类退货率排名'/'上月销售额环比'),
    内部自动完成: SQL生成→执行→结果自检→环比异常判定→图表生成。
    返回带数字、质量告警和图表路径的结构化分析结果。"""
    from agent_loop import run_agent
    r = run_agent(f"帮我用工具查询并分析: {question}", verbose=False)
    return json.dumps({"question": question, "answer": r["answer"], "steps": r["steps"]},
                      ensure_ascii=False)

if __name__ == "__main__":
    import sys
    # 用法: python mcp_server.py            → stdio (Claude Desktop 等本地客户端)
    #       python mcp_server.py --http     → streamable-http (Web/远程客户端, 端口 9000)
    if "--http" in sys.argv:
        # streamable-http: 浏览器/Web 应用可通过 http://127.0.0.1:9000/mcp 连接
        mcp.run(transport="streamable-http", host="127.0.0.1", port=9000)
    else:
        mcp.run(transport="stdio")
