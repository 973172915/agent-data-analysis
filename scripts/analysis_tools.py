#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 数据分析工具集 v2 (第一批: 可信分析最小闭环)
- validate_result: 结果自检(行数/空值/量纲/负值/异常值)
- plot_chart: matplotlib 图表生成
- run_sql 强化: 行数上限 + 超时 + 耗时统计
"""
import json
import re
import sqlite3
import signal
import threading
from pathlib import Path
from datetime import datetime

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "biz.db"
CHARTS = BASE / "data" / "charts"
CHARTS.mkdir(parents=True, exist_ok=True)

MAX_ROWS = 1000        # 单次查询返回上限
SQL_TIMEOUT_S = 5      # 查询超时


# ============ run_sql 强化版 ============
def fix_sql_dialect(sql: str) -> str:
    """MySQL/PostgreSQL 语法 → SQLite 方言修正(模型常见泄漏)"""
    s = sql.strip().rstrip(';')
    # EXTRACT(YEAR FROM x) → CAST(strftime('%Y', x) AS INTEGER)
    s = re.sub(r"EXTRACT\(YEAR FROM ([^)]+)\)", lambda m: f"CAST(strftime('%Y', {m.group(1)}) AS INTEGER)", s, flags=re.I)
    s = re.sub(r"EXTRACT\(MONTH FROM ([^)]+)\)", lambda m: f"CAST(strftime('%m', {m.group(1)}) AS INTEGER)", s, flags=re.I)
    s = re.sub(r"EXTRACT\(DAY FROM ([^)]+)\)", lambda m: f"CAST(strftime('%d', {m.group(1)}) AS INTEGER)", s, flags=re.I)
    # DATE_FORMAT → strftime 略(按需扩展)
    return s

def run_sql_guarded(sql: str, db_path: str = None):
    """只读 SQL + 行数上限 + 超时 + 耗时
    db_path: 可选, 指定目标 SQLite 文件(默认 biz.db)。用于接入外部真实库(如 BIRD 基准), 向后兼容。"""
    s = fix_sql_dialect(sql)
    forbidden = ["insert", "update", "delete", "drop", "alter", "create",
                 "attach", "pragma", "vacuum", "reindex"]
    low = s.lower()
    if any(k in low for k in forbidden) or not low.startswith("select"):
        return {"error": "安全拦截: 仅允许 SELECT 查询"}
    # 多语句拦截
    if ";" in s and not s.endswith(";"):
        return {"error": "安全拦截: 不允许多条语句"}

    target_db = db_path or DB
    result = {"columns": None, "rows": None, "row_count": 0, "truncated": False, "db": str(target_db)}
    err = {}

    def target():
        try:
            t0 = datetime.now()
            conn = sqlite3.connect(target_db, timeout=SQL_TIMEOUT_S)
            conn.execute("PRAGMA query_only = ON")   # 数据库级只读(双保险)
            cur = conn.execute(s)
            result["columns"] = [d[0] for d in cur.description]
            rows = cur.fetchmany(MAX_ROWS + 1)
            if len(rows) > MAX_ROWS:
                rows = rows[:MAX_ROWS]
                result["truncated"] = True
            result["rows"] = [[str(x) for x in r] for r in rows]
            result["row_count"] = len(rows)
            result["elapsed_ms"] = int((datetime.now() - t0).total_seconds() * 1000)
            conn.close()
        except Exception as e:
            err["error"] = f"SQL执行错误: {e}"

    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join(timeout=SQL_TIMEOUT_S)
    if th.is_alive():
        return {"error": f"查询超时(>{SQL_TIMEOUT_S}s), 请优化SQL(检查是否全表扫描/缺条件)"}
    if "error" in err:
        return {**err, "hint": "请检查表名/列名/语法后重试"}
    return result


# ============ validate_result: 结果自检 ============
def validate_result(columns: list, rows: list, question: str = "") -> dict:
    """对 SQL 结果做质量自检, 返回 {pass, warnings, summary}"""
    warnings = []
    if not rows:
        return {"pass": False, "warnings": ["结果为空: 检查筛选条件是否过严,或该范围确实无数据"],
                "summary": "0 行"}
    n = len(rows)
    ncol = len(columns) if columns else 0

    # 1. 空值率
    null_cells = sum(1 for r in rows for v in r if v in ("None", "null", "", "NULL"))
    null_rate = null_cells / (n * max(ncol, 1))
    if null_rate > 0.3:
        warnings.append(f"空值率 {null_rate:.0%} 偏高, 数据可能缺失")

    # 2. 数值列分析(找异常)
    numeric_cols = []
    for ci, col in enumerate(columns or []):
        vals = []
        ok = True
        for r in rows[:200]:
            try:
                v = float(r[ci])
                vals.append(v)
            except (ValueError, TypeError, IndexError):
                ok = False
                break
        if ok and vals:
            numeric_cols.append((col, ci, vals))

    for col, ci, vals in numeric_cols:
        # 2a. 量纲异常: 某值是中位数的 100 倍以上(单位混用特征)
        sorted_v = sorted(vals)
        median = sorted_v[len(sorted_v) // 2]
        if median and median != 0:
            outliers = [v for v in vals if abs(v) > abs(median) * 100]
            if outliers:
                warnings.append(f"列[{col}]存在极端值(最大{max(outliers):.0f} vs 中位数{median:.0f}), 疑似单位混用(元/分)")
        # 2a+. 均值-中位数偏离检测(右偏严重=少量极端值拉高, 单位混用/大促异常的特征)
        if vals and median:
            avg = sum(vals) / len(vals)
            if avg > median * 2 and avg - median > 10:
                warnings.append(f"列[{col}]均值({avg:.1f})是中位数({median:.1f})的 {avg/median:.1f} 倍, 分布严重右偏, 疑似含异常值(单位混用/脏数据)")
        # 2b. 负值检测(金额类不应为负)
        if any(k in col.lower() for k in ["amount", "price", "gmv", "金额"]):
            negs = [v for v in vals if v < 0]
            if negs:
                warnings.append(f"列[{col}]含 {len(negs)} 个负值, 金额不应为负, 检查口径")
        # 2c. 全零列
        if all(v == 0 for v in vals):
            warnings.append(f"列[{col}]全为 0, 检查筛选条件或该指标是否适用")

    # 3. 行数合理性提示
    if n == 1 and ncol >= 2:
        pass  # 单行聚合结果, 正常
    elif n > 500:
        warnings.append(f"返回 {n} 行原始数据, 建议聚合后再分析(避免上下文爆炸)")

    # 4. 摘要(给模型快速理解结果)
    summary_parts = [f"{n} 行"]
    if numeric_cols:
        col, ci, vals = numeric_cols[0]
        summary_parts.append(f"{col}: min={min(vals):.2f} max={max(vals):.2f} avg={sum(vals)/len(vals):.2f}")
    return {"pass": len(warnings) == 0, "warnings": warnings, "summary": "; ".join(summary_parts)}


# ============ plot_chart: 图表生成 ============
def plot_chart(chart_type: str, title: str, categories: list, values: list, y_label: str = "") -> dict:
    """生成图表 PNG, 返回文件路径. chart_type: bar/line/pie/hbar"""
    try:
        import matplotlib
        matplotlib.use("Agg")  # 无 GUI 后端
        import matplotlib.pyplot as plt
        # 中文字体
        plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
        plt.rcParams["axes.unicode_minus"] = False
    except ImportError:
        return {"error": "未安装 matplotlib: pip install matplotlib"}

    if len(categories) != len(values):
        return {"error": f"categories({len(categories)}) 与 values({len(values)}) 长度不一致"}
    if not categories:
        return {"error": "数据为空"}

    # 数据类型清洗
    try:
        vals = [float(v) for v in values]
    except (ValueError, TypeError):
        return {"error": "values 必须为数字"}

    fig, ax = plt.subplots(figsize=(8, 5), dpi=110)
    fname = f"chart_{datetime.now().strftime('%H%M%S')}_{abs(hash(title)) % 10000}.png"
    fpath = CHARTS / fname

    ct = chart_type.lower()
    if ct == "bar":
        ax.bar(categories, vals, color="#2563eb", alpha=0.85)
        ax.set_ylabel(y_label)
        plt.xticks(rotation=20, ha="right")
    elif ct == "hbar":  # 横向条形图(品类名长时更清晰)
        ypos = range(len(categories))
        ax.barh(ypos, vals, color="#2563eb", alpha=0.85)
        ax.set_yticks(ypos); ax.set_yticklabels(categories)
        ax.invert_yaxis()
        ax.set_xlabel(y_label)
    elif ct == "line":
        ax.plot(categories, vals, marker="o", color="#2563eb", linewidth=2)
        ax.set_ylabel(y_label)
        plt.xticks(rotation=20, ha="right")
        ax.grid(axis="y", alpha=0.3)
    elif ct == "pie":
        ax.pie(vals, labels=categories, autopct="%1.1f%%", startangle=90)
        ax.axis("equal")
    else:
        plt.close(fig)
        return {"error": f"不支持的图型: {chart_type} (支持 bar/hbar/line/pie)"}

    ax.set_title(title, fontsize=13)
    plt.tight_layout()
    plt.savefig(fpath)
    plt.close(fig)
    return {"chart_path": str(fpath), "title": title, "points": len(vals)}


# ============ compare_period: 环比对比 + 代码级异常判定 ============
def compare_metric(sql_current: str, sql_previous: str, metric_name: str = "指标",
                   threshold: float = 0.5) -> dict:
    """执行两期 SQL, 代码计算环比并判定异常(不依赖模型自觉)
    threshold: 环比变化超过此比例(默认50%)判定为疑似异常"""
    cur = run_sql_guarded(sql_current)
    prev = run_sql_guarded(sql_previous)
    if "error" in cur:
        return {"error": f"本期查询失败: {cur['error']}"}
    if "error" in prev:
        return {"error": f"对照期查询失败: {prev['error']}"}

    def first_num(r):
        if r.get("rows") and r["rows"][0]:
            try:
                return float(r["rows"][0][0])
            except (ValueError, TypeError):
                return None
        return None

    v_cur, v_prev = first_num(cur), first_num(prev)
    if v_cur is None or v_prev is None:
        return {"error": "两期结果需为单行单列数值, 请调整SQL为聚合查询",
                "current": v_cur, "previous": v_prev}

    out = {"metric": metric_name, "current": v_cur, "previous": v_prev}
    if v_prev == 0:
        out["change"] = None
        out["warning"] = "对照期基数为 0, 无法计算环比"
        return out
    change = (v_cur - v_prev) / abs(v_prev)
    out["change_pct"] = round(change * 100, 2)
    if abs(change) > threshold:
        out["warning"] = (f"环比变化 {out['change_pct']:+.1f}% 超过阈值({threshold:.0%}), "
                          f"疑似数据异常(单位混用/脏数据/大促效应), 建议核实后再引用")
    else:
        out["normal"] = True
    return out


# ============ 指标字典 ============
def get_metrics_dict() -> str:
    """返回指标字典文本(注入 prompt 用), 统一业务口径"""
    yaml_path = Path(__file__).resolve().parent / "metrics.yaml"
    if not yaml_path.exists():
        return ""
    return yaml_path.read_text(encoding="utf-8")


def t_get_metrics() -> dict:
    """工具入口: 返回指标口径字典"""
    d = get_metrics_dict()
    if not d:
        return {"error": "指标字典文件缺失"}
    return {"metrics_dict": d}


# ============ save_report: 分析报告存档 ============
def save_report(question: str, steps: list, conclusion: str, chart_path: str = "") -> dict:
    """把一次完整分析存档为 Markdown, 返回报告路径"""
    reports_dir = BASE / "data" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now()
    fname = f"report_{ts.strftime('%Y%m%d_%H%M%S')}.md"
    fpath = reports_dir / fname

    lines = [
        f"# 分析报告: {question}",
        f"> 生成时间: {ts.isoformat(timespec='seconds')}",
        "",
        "## 分析过程",
    ]
    for i, s in enumerate(steps, 1):
        lines.append(f"{i}. {s}")
    lines += ["", "## 结论", conclusion]
    if chart_path:
        lines += ["", f"## 图表", f"![chart]({chart_path})"]
    lines += ["", "---", "*由知了 Agent 自动生成, 数字以 SQL 查询结果为准*"]
    fpath.write_text("\n".join(lines), encoding="utf-8")
    return {"report_path": str(fpath), "sections": 3}


if __name__ == "__main__":
    # 自测
    print("--- run_sql_guarded ---")
    r = run_sql_guarded("SELECT category, COUNT(*) c, ROUND(SUM(amount),2) gmv FROM orders WHERE status='refunded' GROUP BY category ORDER BY c DESC")
    print(json.dumps(r, ensure_ascii=False)[:300])
    print("\n--- validate_result ---")
    v = validate_result(r["columns"], r["rows"], "各品类退货单数")
    print(json.dumps(v, ensure_ascii=False))
    print("\n--- plot_chart ---")
    p = plot_chart("hbar", "各品类退货单数", [row[0] for row in r["rows"]],
                   [row[1] for row in r["rows"]], "退货单数")
    print(json.dumps(p, ensure_ascii=False))
