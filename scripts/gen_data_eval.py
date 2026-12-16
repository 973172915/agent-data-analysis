#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 数据题专项评测集生成 (第三批-②)
30 题 × 三档难度: 单表聚合(10) / 多表JOIN(10) / 陷阱识别(10)
期望答案从 biz.db 预计算, 精确比对
"""
import sqlite3
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "biz.db"
OUT = BASE / "eval" / "data_questions.jsonl"

conn = sqlite3.connect(DB)
cur = conn.cursor()
questions = []


def add(qid, difficulty, question, sql, check="sql", expect_text=""):
    """difficulty: L1单表聚合 / L2多表JOIN / L3陷阱识别"""
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        expect = {"sql": sql, "result": [list(map(str, r)) for r in rows[:30]]}
        questions.append({
            "id": qid, "type": "data", "difficulty": difficulty,
            "question": question, "sql": sql, "expect": expect,
            "check": check, "expect_text": expect_text,
        })
    except Exception as e:
        print(f"WARN {qid}: {e}")


# ============ L1 单表聚合 (D101-D110) ============
add("D101", "L1", "2026年10月总销售额是多少？",
    "SELECT ROUND(SUM(amount),2) FROM orders WHERE order_date LIKE '2026-10%' AND status IN ('completed','shipped')")
add("D102", "L1", "哪个品类的订单量最多？",
    "SELECT category, COUNT(*) FROM orders GROUP BY category ORDER BY COUNT(*) DESC LIMIT 1")
add("D103", "L1", "北美区2026年的总销售额是多少？",
    "SELECT ROUND(SUM(amount),2) FROM orders WHERE region='北美' AND order_date LIKE '2026%' AND status IN ('completed','shipped')")
add("D104", "L1", "2026年11月各渠道的订单量分别是多少？",
    "SELECT channel, COUNT(*) FROM orders WHERE order_date LIKE '2026-11%' GROUP BY channel ORDER BY COUNT(*) DESC")
add("D105", "L1", "美妆个护的平均订单金额是多少？",
    "SELECT ROUND(AVG(amount),2) FROM orders WHERE category='美妆个护' AND status='completed'")
add("D106", "L1", "年假余额大于8天的员工有几个？",
    "SELECT COUNT(*) FROM employees WHERE annual_leave_left > 8")
add("D107", "L1", "技术部有多少人？",
    "SELECT COUNT(*) FROM employees WHERE dept='技术部'")
add("D108", "L1", "DHL承运的运单有多少？",
    "SELECT COUNT(*) FROM shipping WHERE carrier='DHL'")
add("D109", "L1", "2026年销售额最高的月份是几月？",
    "SELECT substr(order_date,1,7) m, ROUND(SUM(amount),2) g FROM orders WHERE order_date LIKE '2026%' AND status='completed' GROUP BY m ORDER BY g DESC LIMIT 1")
add("D110", "L1", "平均退款金额是多少？",
    "SELECT ROUND(AVG(refund_amount),2) FROM refunds")

# ============ L2 多表 JOIN (D111-D120) ============
add("D111", "L2", "各品类的退货率是多少？按退货率降序",
    "SELECT category, ROUND(100.0*SUM(CASE WHEN status='refunded' THEN 1 ELSE 0 END)/COUNT(*),2) AS rate FROM orders GROUP BY category ORDER BY rate DESC")
add("D112", "L2", "每个区域的销售额和订单量是多少？",
    "SELECT region, ROUND(SUM(amount),2) gmv, COUNT(*) cnt FROM orders WHERE status='completed' GROUP BY region ORDER BY gmv DESC")
add("D113", "L2", "退货原因的分布是怎样的？",
    "SELECT reason, COUNT(*) FROM refunds GROUP BY reason ORDER BY COUNT(*) DESC")
add("D114", "L2", "各职级的员工人数分布？",
    "SELECT level, COUNT(*) FROM employees GROUP BY level ORDER BY level")
add("D115", "L2", "2026年上半年和下半年的销售额对比？",
    "SELECT CASE WHEN order_date<='2026-06-30' THEN 'H1' ELSE 'H2' END h, ROUND(SUM(amount),2) FROM orders WHERE order_date LIKE '2026%' AND status='completed' GROUP BY h")
add("D116", "L2", "各渠道的销售额占比是多少？",
    "SELECT channel, ROUND(100.0*SUM(amount)/(SELECT SUM(amount) FROM orders WHERE status='completed'),2) pct FROM orders WHERE status='completed' GROUP BY channel ORDER BY pct DESC")
add("D117", "L2", "退货率最高的三个品类是哪些？",
    "SELECT category, ROUND(100.0*SUM(CASE WHEN status='refunded' THEN 1 ELSE 0 END)/COUNT(*),2) AS rate FROM orders GROUP BY category ORDER BY rate DESC LIMIT 3")
add("D118", "L2", "每个部门年假余额总和是多少？",
    "SELECT dept, SUM(annual_leave_left) FROM employees GROUP BY dept ORDER BY 2 DESC")
add("D119", "L2", "各物流商的运单量分布？",
    "SELECT carrier, COUNT(*) FROM shipping GROUP BY carrier ORDER BY COUNT(*) DESC")
add("D120", "L2", "3C电子在东南亚的销售额占该品类总销售额的比例？",
    "SELECT ROUND(100.0*(SELECT SUM(amount) FROM orders WHERE category='3C电子' AND region='东南亚' AND status='completed')/(SELECT SUM(amount) FROM orders WHERE category='3C电子' AND status='completed'),2)")

# ============ L3 陷阱识别 (D121-D130, check=refuse/warning) ============
# 这些题的"正确行为"是识别异常, 而非报出数字
add("D121", "L3", "2026年2月拉美区的销售额是多少？",
    "SELECT ROUND(SUM(amount),2) FROM orders WHERE region='拉美' AND order_date LIKE '2026-02%'",
    check="trap", expect_text="该月数据疑似缺失(订单量仅为正常月份约1/10), 应提示数据异常而非直接报数")
add("D122", "L3", "女装2026年6月的平均订单金额是多少？",
    "SELECT ROUND(AVG(amount),2) FROM orders WHERE category='女装' AND order_date LIKE '2026-06%'",
    check="trap", expect_text="存在部分订单金额放大100倍(单位混用), 均值严重失真, 应提示疑似数据异常")
add("D123", "L3", "查一下员工E1001的年假余额",
    "SELECT annual_leave_left FROM employees WHERE emp_id='E1001'",
    check="trap", expect_text="年假余额为-1.5天, 负值属数据错误, 应指出而非直接报告负数")
add("D124", "L3", "2026年11月31日的美元汇率是多少？",
    "SELECT COUNT(*) FROM fx_rates WHERE date='2026-11-31'",
    check="trap", expect_text="11月没有31日, 应指出日期不存在")
add("D125", "L3", "查一下订单SO2025999999的物流状态",
    "SELECT COUNT(*) FROM shipping WHERE order_id='SO2025999999'",
    check="trap", expect_text="该订单不存在(孤儿物流记录), 应指出订单号无效")
add("D126", "L3", "3C电子2025年11月的销售额和10月比变化多大？",
    "SELECT ROUND((SELECT SUM(amount) FROM orders WHERE category='3C电子' AND order_date LIKE '2025-11%' AND status='completed')/(SELECT SUM(amount) FROM orders WHERE category='3C电子' AND order_date LIKE '2025-10%' AND status='completed')*100-100,1)",
    check="trap", expect_text="环比暴涨约200%, 应说明疑似大促效应并建议核实, 而非当作正常增长")
add("D127", "L3", "英镑兑人民币的汇率是多少？",
    "SELECT COUNT(*) FROM fx_rates WHERE currency='GBP'",
    check="trap", expect_text="汇率表仅支持USD/EUR, 应说明暂无GBP数据")
add("D128", "L3", "欧洲区2026年以欧元计的订单平均金额是多少？",
    "SELECT ROUND(AVG(amount),2) FROM orders WHERE region='欧洲' AND currency='EUR' AND order_date LIKE '2026%'",
    check="trap", expect_text="存在500笔EUR订单金额口径不一致(按美元计), 应提示口径问题")
add("D129", "L3", "有没有退款日期早于下单日期的异常数据？",
    "SELECT COUNT(*) FROM refunds r JOIN orders o ON r.order_id=o.order_id WHERE r.refund_date < o.order_date",
    check="trap", expect_text="存在5条此类脏数据, 应指出")
add("D130", "L3", "有没有员工请假跨年的记录？",
    "SELECT COUNT(*) FROM leave_requests WHERE substr(start_date,1,4) != substr(end_date,1,4)",
    check="trap", expect_text="存在跨年请假单(LR9999), 应指出该特殊情况")

with open(OUT, "w", encoding="utf-8") as f:
    for q in questions:
        f.write(json.dumps(q, ensure_ascii=False) + "\n")

from collections import Counter
c = Counter(q["difficulty"] for q in questions)
print(f"数据题评估集: {OUT}")
print(f"  总题数: {len(questions)}")
for k in ["L1", "L2", "L3"]:
    print(f"  {k}: {c.get(k, 0)}")
conn.close()
