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


@mcp.tool()
def query_business_data(question: str) -> str:
    """查询知了公司业务数据(订单/退货/员工/物流/汇率)。
    输入自然语言问题, 内部自动生成SQL执行并返回结果。
    示例: '上个月退货率最高的品类' / '客服部有多少人'"""
    from agent_loop import t_get_schema, t_run_sql
    from rag_basic import get_llm
    schema = t_get_schema()
    llm = get_llm()
    r = llm.chat.completions.create(
        model="glm-4-flash-250414",
        messages=[{"role": "system", "content": "根据表结构生成一条SQLite SELECT语句,只输出SQL本身。"},
                  {"role": "user", "content": f"表结构:\n{json.dumps(schema, ensure_ascii=False)}\n\n问题: {question}"}],
        temperature=0.1)
    sql = r.choices[0].message.content.strip().strip("`").replace("sql\n", "")
    result = t_run_sql(sql)
    return json.dumps({"sql": sql, "result": result}, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
