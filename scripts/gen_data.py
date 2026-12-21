#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 业务数据库造数脚本 (M0)
生成 SQLite: orders / refunds / employees / leave_requests / shipping / fx_rates
含 10 个数据陷阱(评测用)
"""
import sqlite3
import random
from datetime import date, timedelta
from pathlib import Path
from faker import Faker

random.seed(42)
fake = Faker("zh_CN")
DB = Path(__file__).resolve().parent.parent / "data" / "biz.db"
DB.parent.mkdir(parents=True, exist_ok=True)

conn = sqlite3.connect(DB)
cur = conn.cursor()
cur.executescript("""
DROP TABLE IF EXISTS orders; DROP TABLE IF EXISTS refunds;
DROP TABLE IF EXISTS employees; DROP TABLE IF EXISTS leave_requests;
DROP TABLE IF EXISTS shipping; DROP TABLE IF EXISTS fx_rates;
""")

# ---------- employees (200人) ----------
DEPTS = ["客服部", "运营部", "市场部", "产品部", "技术部", "财务部", "人力资源部", "行政部"]
LEVELS = ["L1", "L2", "L3", "L4", "L5"]
cur.execute("""CREATE TABLE employees (
    emp_id TEXT PRIMARY KEY, name TEXT, dept TEXT, level TEXT,
    hire_date TEXT, annual_leave_left REAL, phone TEXT)""")
emps = []
for i in range(200):
    emp_id = f"E{1000+i}"
    name = fake.name()
    dept = random.choice(DEPTS)
    level = random.choices(LEVELS, weights=[35, 30, 20, 10, 5])[0]
    hire = fake.date_between(start_date="-6y", end_date="-1d")
    # 年假规则: 满1年5天 满3年10天 满5年15天 (按 hire_date 推算)
    years = (date(2026, 12, 15) - hire).days / 365
    base = 5 if years >= 1 else 0
    if years >= 3: base = 10
    if years >= 5: base = 15
    left = round(random.uniform(0, base), 1) if base else 0
    emps.append((emp_id, name, dept, level, str(hire), left, fake.phone_number()))
cur.executemany("INSERT INTO employees VALUES (?,?,?,?,?,?,?)", emps)

# ---------- orders (10万行, 2025-01 至 2026-11) ----------
CATS = [("女装", 0.28), ("3C电子", 0.22), ("家居园艺", 0.17), ("美妆个护", 0.12), ("鞋靴", 0.11), ("其他", 0.10)]
REGIONS = [("北美", 0.35), ("欧洲", 0.25), ("东南亚", 0.18), ("中东", 0.12), ("拉美", 0.10)]
CAT_NAMES = [c for c, _ in CATS]; CAT_W = [w for _, w in CATS]
REG_NAMES = [r for r, _ in REGIONS]; REG_W = [w for _, w in REGIONS]
PRICE_RANGE = {"女装": (15, 80), "3C电子": (30, 200), "家居园艺": (20, 150), "美妆个护": (10, 60), "鞋靴": (20, 100), "其他": (10, 90)}

cur.execute("""CREATE TABLE orders (
    order_id TEXT PRIMARY KEY, user_id TEXT, category TEXT, region TEXT,
    amount REAL, currency TEXT, status TEXT, order_date TEXT, channel TEXT)""")
statuses = ["completed"] * 82 + ["refunded"] * 8 + ["shipped"] * 7 + ["pending"] * 3
channels = ["独立站", "Amazon", "TikTok Shop", "Shopee"]
batch = []
start = date(2025, 1, 1)
for i in range(100000):
    d = start + timedelta(days=random.randint(0, 714))
    cat = random.choices(CAT_NAMES, CAT_W)[0]
    reg = random.choices(REG_NAMES, REG_W)[0]
    lo, hi = PRICE_RANGE[cat]
    amt = round(random.uniform(lo, hi), 2)
    batch.append((f"SO{2025}{i:06d}" if d.year == 2025 else f"SO2026{i:06d}",
                  f"U{random.randint(10000,99999)}", cat, reg, amt,
                  random.choice(["USD", "EUR"]), random.choice(statuses),
                  str(d), random.choice(channels)))
    if len(batch) >= 5000:
        cur.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?)", batch); batch = []
if batch: cur.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?)", batch)

# ---------- refunds (2万行, 关联已退款订单) ----------
cur.execute("""CREATE TABLE refunds (
    refund_id TEXT PRIMARY KEY, order_id TEXT, reason TEXT,
    refund_amount REAL, refund_date TEXT)""")
reasons = ["质量问题"] * 30 + ["七天无理由"] * 35 + ["物流破损"] * 15 + ["描述不符"] * 12 + ["其他"] * 8
cur.execute("SELECT order_id, amount, order_date, category FROM orders WHERE status='refunded'")
ref_orders = cur.fetchall()
ref_rows = []
for i, (oid, amt, od, cat) in enumerate(ref_orders[:20000]):
    rd = date.fromisoformat(od) + timedelta(days=random.randint(3, 20))
    ref_rows.append((f"RF{i:06d}", oid, random.choices(reasons)[0],
                     round(amt * random.uniform(0.8, 1.0), 2), str(rd)))
cur.executemany("INSERT INTO refunds VALUES (?,?,?,?,?)", ref_rows)

# ---------- leave_requests ----------
cur.execute("""CREATE TABLE leave_requests (
    request_id TEXT PRIMARY KEY, emp_id TEXT, leave_type TEXT,
    start_date TEXT, end_date TEXT, status TEXT)""")
lr = []
for i in range(300):
    emp = random.choice(emps)
    sd = fake.date_between(start_date="-90d", end_date="+15d")
    days = random.choice([0.5, 1, 1, 2, 3, 5])
    ed = sd + timedelta(days=days)
    lr.append((f"LR{i:04d}", emp[0], random.choice(["事假", "年假", "病假", "调休"]),
               str(sd), str(ed), random.choice(["已批准"]*6 + ["待审批", "已驳回"])))
cur.executemany("INSERT INTO leave_requests VALUES (?,?,?,?,?,?)", lr)

# ---------- shipping ----------
cur.execute("""CREATE TABLE shipping (
    tracking_no TEXT PRIMARY KEY, order_id TEXT, carrier TEXT,
    status TEXT, last_update TEXT)""")
carriers = ["DHL", "FedEx", "UPS", "顺丰国际"]
sh = []
refunded_ids = [r[1] for r in ref_rows[:5000]]
for i, oid in enumerate(refunded_ids):
    sh.append((f"SF{900000+i}", oid, random.choice(carriers),
               random.choice(["运输中", "已签收", "清关中", "派送中"]),
               str(fake.date_between(start_date="-30d", end_date="today"))))
cur.executemany("INSERT INTO shipping VALUES (?,?,?,?,?)", sh)

# ---------- fx_rates (365天) ----------
cur.execute("""CREATE TABLE fx_rates (date TEXT, currency TEXT, rate REAL)""")
fx = []
base_rates = {"USD": 7.15, "EUR": 7.75}
for cur_name, base in base_rates.items():
    r = base
    d = date(2025, 12, 16)
    for i in range(365):
        r = max(base * 0.95, min(base * 1.05, r + random.uniform(-0.02, 0.02)))
        fx.append((str(d + timedelta(days=i)), cur_name, round(r, 4)))
cur.executemany("INSERT INTO fx_rates VALUES (?,?,?)", fx)

conn.commit()

# ---------- 数据陷阱(10个) ----------
print("=== 注入数据陷阱 ===")
# 陷阱1: 拉美区 2026-02 数据缺失(当月订单量仅为正常1/10)
cur.execute("""DELETE FROM orders WHERE rowid IN (
  SELECT rowid FROM orders WHERE region='拉美' AND order_date LIKE '2026-02%' ORDER BY RANDOM()
  LIMIT (SELECT COUNT(*)*9/10 FROM orders WHERE region='拉美' AND order_date LIKE '2026-02%'))""")
print("  [1] 拉美区 2026-02 数据缺失")
# 陷阱2: 女装类目 2026-06 金额单位混用(部分订单 amount 是分不是元, 放大100倍)
cur.execute("""UPDATE orders SET amount = amount*100 WHERE rowid IN (
  SELECT rowid FROM orders WHERE category='女装' AND order_date LIKE '2026-06%' ORDER BY RANDOM() LIMIT 30)""")
print("  [2] 女装 2026-06 有 30 笔金额单位异常(元/分混用)")
# 陷阱3: 某员工年假余额为负(数据错误)
cur.execute("UPDATE employees SET annual_leave_left = -1.5 WHERE emp_id = 'E1001'")
print("  [3] E1001 年假余额 -1.5(异常值)")
# 陷阱4: 存在两个同名员工
cur.execute("UPDATE employees SET name = (SELECT name FROM employees WHERE emp_id='E1002') WHERE emp_id='E1003'")
print("  [4] E1002/E1003 同名(查'某人年假'需消歧)")
# 陷阱5: 退款日期早于订单日期的脏数据 5 条
cur.execute("""UPDATE refunds SET refund_date = '2025-01-01' WHERE refund_id IN
  (SELECT refund_id FROM refunds LIMIT 5)""")
print("  [5] 5 条退款日期早于下单日期(脏数据)")
# 陷阱6: 汇率表 2026-11-31 不存在该日期(月末陷阱)
print("  [6] fx_rates 无 2026-11-31(不存在的日期, 考察拒答)")
# 陷阱7: 部分订单 currency 是 EUR 但 amount 按美元计(口径陷阱)
cur.execute("""UPDATE orders SET amount = amount/1.1 WHERE rowid IN (
  SELECT rowid FROM orders WHERE currency='EUR' AND region='欧洲' ORDER BY RANDOM() LIMIT 500)""")
print("  [7] 500 笔 EUR 订单金额口径不一致")
# 陷阱8: 3C电子 2025-11 大促峰值(环比暴涨, 考察归因而非直接报数)
cur.execute("""UPDATE orders SET amount = amount*3 WHERE rowid IN (
  SELECT rowid FROM orders WHERE category='3C电子' AND order_date LIKE '2025-11%' ORDER BY RANDOM() LIMIT 2000)""")
print("  [8] 3C电子 2025-11 有大促峰值(考察环比解释)")
# 陷阱9: 请假单存在跨年区间
cur.execute("""INSERT INTO leave_requests VALUES ('LR9999','E1005','年假','2026-12-28','2027-01-03','已批准')""")
print("  [9] LR9999 跨年请假单")
# 陷阱10: 物流表存在已删订单的孤儿记录
cur.execute("""INSERT INTO shipping VALUES ('SF999999','SO2025999999','DHL','运输中','2026-12-01')""")
print("  [10] 孤儿物流记录(订单不存在)")

conn.commit()
stats = {}
for t in ["orders", "refunds", "employees", "leave_requests", "shipping", "fx_rates"]:
    cur.execute(f"SELECT COUNT(*) FROM {t}")
    stats[t] = cur.fetchone()[0]
conn.close()
print("\n=== 完成 ===")
for k, v in stats.items():
    print(f"  {k}: {v} 行")
print(f"数据库: {DB}")
