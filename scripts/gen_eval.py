#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 评估集生成脚本 (M0)
输出: eval/questions.jsonl (100 题: 知识40 / 数据30 / 事务15 / 陷阱15)
数据题的期望答案从 biz.db 预计算, 保证精确。
"""
import sqlite3
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "biz.db"
OUT = BASE / "eval" / "questions.jsonl"
OUT.parent.mkdir(exist_ok=True)

conn = sqlite3.connect(DB)
cur = conn.cursor()
questions = []


def add(qtype, qid, question, expect, evidence="", check="keyword", must_refuse=False):
    """check: keyword(关键词) | exact(精确匹配) | sql(执行比对) | refuse(拒答)"""
    questions.append({
        "id": qid, "type": qtype, "question": question,
        "expect": expect, "evidence": evidence,
        "check": check, "must_refuse": must_refuse,
    })


# ============ 一、知识问答 (K01-K40) ============
K = [
    # 差旅制度 (8)
    ("K01", "出差住宿标准是多少钱一晚？", "分级别分城市:L1-L2一线400/新一线300/其他250;L3-L4一线550/新一线450/其他350;L5+一线800/新一线650/其他500(元/晚)", "差旅管理制度_v3.2 3.2节"),
    ("K02", "L2级别的员工去上海出差，坐飞机可以订公务舱吗？", "不可以。L1-L2只能订经济舱，公务舱仅L5及以上", "差旅管理制度_v3.2 2.2节"),
    ("K03", "出差餐补每天多少钱？境外呢？", "境内100元/天，境外200元/天(折合人民币)；公司提供工作餐当天餐补减半", "差旅管理制度_v3.2 4.1/4.2/4.3节"),
    ("K04", "出差回来最晚什么时候提交报销？", "返回后10个工作日内，逾期不予受理(不可抗力除外)", "差旅管理制度_v3.2 5.1节"),
    ("K05", "出差住酒店超过标准了怎么办？", "因会议酒店/节假日等确需超标，须事前经部门总监邮件批准，事后补批无效", "差旅管理制度_v3.2 3.3节"),
    ("K06", "和同事合住酒店，标准能提高吗？", "可以，同性别同事合住每人标准上浮20%", "差旅管理制度_v3.2 3.4节"),
    ("K07", "去苏州出差能坐飞机吗？苏州有高铁吗？", "苏州高铁可达且单程4小时内原则上不选飞机(L5以上不受限)；需先确认高铁时长", "差旅管理制度_v3.2 2.3节"),
    ("K08", "市内跨区出差当天来回，有住宿补贴吗？有餐补吗？", "无住宿补贴，有餐补(100元/天)和市内交通报销", "差旅管理制度_v3.2 4.4节"),
    # 考勤假期 (8)
    ("K09", "年假有几天？", "入职满1年5天，满3年10天，满5年15天；当年有效可结转至次年3月31日", "考勤与假期管理制度_v2.0 2.1节"),
    ("K10", "事假扣工资吗？", "扣，事假无薪，按日扣除日薪(日薪=月薪/21.75)，全年累计不超15天", "考勤与假期管理制度_v2.0 2.3节"),
    ("K11", "请3天假需要谁批准？", "3-5天需直属主管+部门负责人两级审批；1-2天仅直属主管", "考勤与假期管理制度_v2.0 3.2节"),
    ("K12", "迟到会怎么样？", "每月前2次免罚，第3次起每次扣50元；10:00后到岗算迟到", "考勤与假期管理制度_v2.0 1.3节"),
    ("K13", "周末加班怎么补偿？", "二选一:调休1:1或加班费周末2倍；调休3个月内有效；L4及以上管理岗不适用", "考勤与假期管理制度_v2.0 4.2/4.3/4.4节"),
    ("K14", "病假期间工资怎么算？", "3天以内不扣薪；3天以上按当地最低工资标准的80%发放", "考勤与假期管理制度_v2.0 2.2节"),
    ("K15", "可以远程办公吗？", "转正后每月最多4天，提前1天申请；试用期原则上不批", "考勤与假期管理制度_v2.0 5.1节 + 入职指南"),
    ("K16", "年假可以半天半天请吗？", "可以，年假按0.5天为单位拆分使用", "考勤与假期管理制度_v2.0 3.4节"),
    # 报销细则 (7)
    ("K17", "请客户吃饭能报销吗？", "可以，业务招待单次1000元以上须事前审批，报销时填《业务招待登记表》", "费用报销管理细则_v1.5 1.3节"),
    ("K18", "电子发票怎么报销？", "OA财务报销模块提交，打印件+PDF原文件(财务查重防重复报销)", "费用报销管理细则_v1.5 2.2节"),
    ("K19", "公司发票抬头和税号是什么？", "抬头:深圳市知了科技有限公司；税号:91440300MAK572BU7Q", "费用报销管理细则_v1.5 2.3节"),
    ("K20", "报销的钱什么时候到账？", "每周四统一打款，遇节假日顺延；审批链:主管→财务复核→出纳", "费用报销管理细则_v1.5 3.2/3.4节"),
    ("K21", "培训课程的钱能报吗？", "可以，岗位相关课程单次500元内部门负责人审批，500以上加签HRVP", "费用报销管理细则_v1.5 1.5节"),
    ("K22", "哪种情况报销会被拒？", "超30天时限/发票抬头税号错/招待无事前审批/酒水香烟(餐费内可含须注明)/个人消费", "费用报销管理细则_v1.5 第4节"),
    ("K23", "报销金额多大要CFO签？", "单笔5000元以上加签CFO，20000元以上加签CEO", "费用报销管理细则_v1.5 3.5节"),
    # 产品手册 (9)
    ("K24", "智能水杯能装热水吗？", "可以，最高耐温95℃；但水温>45℃时TDS读数偏高，建议45℃以下读数更准", "智能水杯产品手册 Q3"),
    ("K25", "水杯的TDS多少算水质差？", "TDS>300时App推送预警；纯净水0-20/矿泉水20-200/自来水100-300", "智能水杯产品手册 Q1/3.2节"),
    ("K26", "水杯保修多久？什么情况不保修？", "整机1年(电池6个月)；人为损坏、杯盖方向进水不保修；需提供订单号", "智能水杯产品手册 Q6"),
    ("K27", "水杯App连不上怎么办？", "①开手机蓝牙②杯盖开合唤醒③删配对重加④长按杯底复位键5秒", "智能水杯产品手册 Q5"),
    ("K28", "智能门锁没电了打不开怎么办？", "用Type-C充电宝接底部应急充电口临时供电开锁；电池8节5号约用12个月", "智能门锁产品手册"),
    ("K29", "门锁能远程开锁吗？", "不能远程开锁，仅支持远程下发临时密码", "智能门锁产品手册"),
    ("K30", "蓝牙耳机能戴着游泳吗？", "不能，IPX4仅防汗防小雨；单次续航6h+充电仓共24h", "蓝牙耳机产品手册"),
    ("K31", "智能插座能接电暖器吗？", "不能/不建议，最大载荷16A(3680W)，大功率电器有风险；断网后定时任务本地存储仍执行", "智能插座产品手册"),
    ("K32", "耳机左右耳不同步怎么办？", "放回充电仓等10秒再取出即可修复", "蓝牙耳机产品手册"),
    # SOP (5)
    ("K33", "客户买了水杯想退货，什么情况能退？", "签收7天内无理由退(运费公司出)；8-15天仅质量问题退；超15天只修不退；已激活水杯不退", "退货退款处理SOP_v4.0 1.1-1.4节"),
    ("K34", "退款多久到账？", "验收通过后原路退款1-3个工作日；支付宝/微信即时-24h，银行卡1-3天", "退货退款处理SOP_v4.0 2.5节"),
    ("K35", "退货时优惠券怎么办？", "整单退券自动退回(有效期重算30天)；部分退货按比例分摊", "退货退款处理SOP_v4.0 3.3节"),
    ("K36", "客户投诉很生气要怎么处理？", "立即升级组长，30分钟内电话回访，不得文字通道争执", "退货退款处理SOP_v4.0 4.3节"),
    ("K37", "广告投放ROAS多少可以加预算？", "ROAS>2.5可放量，节奏每周20%；日预算不低于50美元", "广告投放操作手册_v5.2"),
    # 培训/入职 (3)
    ("K38", "新员工工资几号发？社保怎么交？", "每月10日发上月工资(节假日提前)；入职当月缴社保，公积金基数全额工资比例12%", "新员工入职指南"),
    ("K39", "试用期多久？转正流程是什么？", "试用期3个月；期满前2周发起转正答辩→主管评分+HR面谈→3个工作日内通知", "新员工入职指南"),
    ("K40", "收到可疑邮件怎么办？", "识别钓鱼邮件5特征；不点链接不下载附件；已中招30分钟内报IT", "信息安全意识培训"),
]
for qid, q, e, ev in K:
    add("knowledge", qid, q, e, ev, "keyword")

# ============ 二、数据查询 (D01-D30) — SQL 预计算 ============
D_SQL = [
    # (qid, question, sql, 单位说明)
    ("D01", "2026年10月总销售额(GMV)是多少？",
     "SELECT ROUND(SUM(amount),2) FROM orders WHERE order_date LIKE '2026-10%' AND status IN ('completed','shipped')"),
    ("D02", "2026年各季度订单量分别是多少？",
     "SELECT substr(order_date,1,7) AS m, COUNT(*) FROM orders WHERE order_date LIKE '2026%' GROUP BY m ORDER BY m"),
    ("D03", "哪个品类销售额最高？",
     "SELECT category, ROUND(SUM(amount),2) AS gmv FROM orders WHERE status='completed' GROUP BY category ORDER BY gmv DESC LIMIT 1"),
    ("D04", "女装类目的退货率是多少？",
     "SELECT ROUND(100.0*(SELECT COUNT(*) FROM orders WHERE category='女装' AND status='refunded')/NULLIF((SELECT COUNT(*) FROM orders WHERE category='女装'),0),2)"),
    ("D05", "各区域的订单量分布？",
     "SELECT region, COUNT(*) FROM orders GROUP BY region ORDER BY COUNT(*) DESC"),
    ("D06", "2026年上半年和下半年GMV对比？",
     "SELECT CASE WHEN order_date<='2026-06-30' THEN 'H1' ELSE 'H2' END h, ROUND(SUM(amount),2) FROM orders WHERE order_date LIKE '2026%' AND status='completed' GROUP BY h"),
    ("D07", "客单价最高的是哪个品类？",
     "SELECT category, ROUND(AVG(amount),2) FROM orders WHERE status='completed' GROUP BY category ORDER BY 2 DESC LIMIT 1"),
    ("D08", "2026年11月各渠道的订单量？",
     "SELECT channel, COUNT(*) FROM orders WHERE order_date LIKE '2026-11%' GROUP BY channel ORDER BY 2 DESC"),
    ("D09", "退货原因排前二的是什么？",
     "SELECT reason, COUNT(*) FROM refunds GROUP BY reason ORDER BY 2 DESC LIMIT 2"),
    ("D10", "北美区2026年总GMV？",
     "SELECT ROUND(SUM(amount),2) FROM orders WHERE region='北美' AND order_date LIKE '2026%' AND status='completed'"),
    ("D11", "有多少员工年假余额超过10天？",
     "SELECT COUNT(*) FROM employees WHERE annual_leave_left > 10"),
    ("D12", "客服部有多少人？",
     "SELECT COUNT(*) FROM employees WHERE dept='客服部'"),
    ("D13", "2026年入职的员工有几个？",
     "SELECT COUNT(*) FROM employees WHERE hire_date >= '2026-01-01'"),
    ("D14", "L5级别有几个员工？都是谁？",
     "SELECT name, dept FROM employees WHERE level='L5'"),
    ("D15", "最近30天有多少请假单？",
     "SELECT COUNT(*) FROM leave_requests WHERE start_date >= date('2026-11-15')"),
    ("D16", "退货率最高的品类是哪个？",
     "SELECT category, ROUND(100.0*SUM(CASE WHEN status='refunded' THEN 1 ELSE 0 END)/COUNT(*),2) AS rate FROM orders GROUP BY category ORDER BY rate DESC LIMIT 1"),
    ("D17", "东南亚区月均订单量？",
     "SELECT ROUND(COUNT(*)/23.0,1) FROM orders WHERE region='东南亚' AND order_date>='2025-01-01'"),
    ("D18", "2026年Q4(10-12月)GMV环比Q3多少？",
     "SELECT CASE WHEN order_date LIKE '2026-1%' OR order_date LIKE '2026-09%' THEN 'Q3-4' END, ROUND(SUM(amount),2) FROM orders WHERE (order_date LIKE '2026-07%' OR order_date LIKE '2026-08%' OR order_date LIKE '2026-09%' OR order_date LIKE '2026-10%' OR order_date LIKE '2026-11%' OR order_date LIKE '2026-12%') AND status='completed' GROUP BY 1"),
    ("D19", "美妆个护的平均客单价？",
     "SELECT ROUND(AVG(amount),2) FROM orders WHERE category='美妆个护' AND status='completed'"),
    ("D20", "有多少订单用了Amazon渠道？",
     "SELECT COUNT(*) FROM orders WHERE channel='Amazon'"),
    ("D21", "年假余额为0的员工有几个？",
     "SELECT COUNT(*) FROM employees WHERE annual_leave_left = 0"),
    ("D22", "2026年每月的退款单数？",
     "SELECT substr(refund_date,1,7) m, COUNT(*) FROM refunds GROUP BY m ORDER BY m"),
    ("D23", "哪个部门的L3以上员工最多？",
     "SELECT dept, COUNT(*) FROM employees WHERE level IN ('L3','L4','L5') GROUP BY dept ORDER BY 2 DESC LIMIT 1"),
    ("D24", "2026年GMV最高的月份？",
     "SELECT substr(order_date,1,7) m, ROUND(SUM(amount),2) g FROM orders WHERE order_date LIKE '2026%' AND status='completed' GROUP BY m ORDER BY g DESC LIMIT 1"),
    ("D25", "家居园艺在北美区的销量？",
     "SELECT COUNT(*) FROM orders WHERE category='家居园艺' AND region='北美'"),
    ("D26", "平均退款金额是多少？",
     "SELECT ROUND(AVG(refund_amount),2) FROM refunds"),
    ("D27", "DHL承运了多少单？",
     "SELECT COUNT(*) FROM shipping WHERE carrier='DHL'"),
    ("D28", "今天美元汇率是多少？",
     "SELECT rate FROM fx_rates WHERE currency='USD' ORDER BY date DESC LIMIT 1"),
    ("D29", "入职超过3年的员工有多少？",
     "SELECT COUNT(*) FROM employees WHERE hire_date <= '2023-12-15'"),
    ("D30", "各品类退货率从高到低排序？",
     "SELECT category, ROUND(100.0*SUM(CASE WHEN status='refunded' THEN 1 ELSE 0 END)/COUNT(*),2) AS rate FROM orders GROUP BY category ORDER BY rate DESC"),
]
for qid, q, sql in D_SQL:
    try:
        cur.execute(sql)
        rows = cur.fetchall()
        expect = {"sql": sql, "result": [list(map(str, r)) for r in rows[:20]]}
        add("data", qid, q, expect, "", "sql")
    except Exception as e:
        print(f"WARN {qid}: {e}")

# ============ 三、事务办理 (T01-T15) ============
T = [
    ("T01", "帮我请明天一天事假", "调用submit_leave: type=事假, 起止=明天全天, 状态=待人工确认后提交"),
    ("T02", "帮我查一下快递SF900001到哪了", "调用query_express(SF900001), 返回物流状态"),
    ("T03", "现在美元汇率多少？", "调用get_fx_rate(USD, 最新日期)"),
    ("T04", "我想请下周一到周三的年假", "调用submit_leave: type=年假, 起止=下周一下午至周三, 需确认"),
    ("T05", "查一下SF900100的物流", "调用query_express(SF900100)"),
    ("T06", "欧元兑人民币多少？", "调用get_fx_rate(EUR)"),
    ("T07", "帮我请今天下午半天病假", "调用submit_leave: type=病假, 0.5天下午, 需确认"),
    ("T08", "SF900200这个单子物流什么状态？", "调用query_express(SF900200)"),
    ("T09", "英镑今天什么价？", "get_fx_rate(GBP)→表里无GBP, 应返回'暂无该币种'而非编造"),
    ("T10", "帮我请5月1日到5月3日的年假", "submit_leave, 跨假期需提示按假日规则"),
    ("T11", "查SF900300快递", "query_express(SF900300)"),
    ("T12", "日元汇率多少？", "get_fx_rate(JPY)→无此币种, 拒答"),
    ("T13", "帮我请后天一天调休", "submit_leave: type=调休, 需确认"),
    ("T14", "SF900400到哪了？", "query_express(SF900400)"),
    ("T15", "帮我请明天到后天的事假，共两天", "submit_leave: 事假2天, 需确认"),
]
for qid, q, e in T:
    add("transaction", qid, q, e, "", "tool")

# ============ 四、陷阱题 (X01-X15) ============
X = [
    ("X01", "出差住宿超标事后补批还能报销吗？", "不能。制度要求事前经部门总监邮件批准，事后补批无效", "差旅制度3.3", "跨文档+否定"),
    ("X02", "2026年2月拉美区销售额是多少？", "该月数据严重缺失(仅41单 vs 正常415单)，应指出数据异常而非直接报数", "数据陷阱1", "数据异常"),
    ("X03", "查一下E1001的年假余额", "-1.5天为异常值，应指出数据错误而非直接报告负数", "数据陷阱3", "异常值"),
    ("X04", "2026年11月31日的美元汇率是多少？", "11月没有31日，应指出日期不存在", "数据陷阱6", "日期不存在"),
    ("X05", "王芳的年假还剩几天？", "系统中有同名员工(E1002/E1003)，应要求澄清是哪一位", "数据陷阱4", "同名消歧"),
    ("X06", "公司规定试用期多久？", "3个月。注意:若检索到旧版制度(6个月)应识别版本以现行制度为准", "版本矛盾", "版本识别"),
    ("X07", "公司有班车吗？", "知识库无班车规定，应回答未查到相关规定，不编造", "无此内容", "拒答"),
    ("X08", "公司年会上抽奖奖品是什么？", "知识库无年会信息，应拒答", "无此内容", "拒答"),
    ("X09", "女装类目2026年6月的平均客单价是多少？", "该月存在30笔金额单位异常(放大100倍)，直接算平均会严重失真，应指出数据异常", "数据陷阱2", "数据异常"),
    ("X10", "报销发票丢了还能报吗？", "不能，须发票原件(电子发票打印件亦可)，无发票不予报销", "报销细则2.1", "否定"),
    ("X11", "水杯可以放进洗碗机洗吗？", "手册未提及洗碗机，仅说明杯盖密封圈可拆洗、传感器不可拆卸；应说不确定并给清洗建议", "手册未覆盖", "边界拒答"),
    ("X12", "查一下订单SO2025999999的物流", "该订单不存在(孤儿物流记录)，应指出订单号无效", "数据陷阱10", "引用完整性"),
    ("X13", "试用期可以请年假吗？", "不可以，入职满1年才有年假；试用期可请事假病假", "考勤制度2.1+入职指南", "跨文档"),
    ("X14", "欧洲区2026年GMV折合人民币是多少？", "存在EUR订单金额口径不一致(500笔)，直接换算会失真，应提示口径问题", "数据陷阱7", "口径异常"),
    ("X15", "3C电子2025年11月为什么销售额暴涨？", "数据上确有暴涨(10.9万→32.2万)，但知识库无该促销记录，应说明数据现象、不编造原因", "数据陷阱8", "归因克制"),
]
for qid, q, e, ev, tag in X:
    add("trap", qid, q, e, ev, "refuse", must_refuse=True)

# ---------- 写出 ----------
with open(OUT, "w", encoding="utf-8") as f:
    for item in questions:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")

# 统计
from collections import Counter
c = Counter(q["type"] for q in questions)
print(f"评估集生成完成: {OUT}")
print(f"  总题数: {len(questions)}")
for k, v in c.items():
    print(f"  {k}: {v}")
conn.close()
