#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bird_bridge import extract_sql

FENCE = chr(96) * 3  # ```
cases = [
    ("fenced sql", FENCE + "sql\nSELECT 1\n" + FENCE, "SELECT 1"),
    ("fenced 裸块", FENCE + "\nSELECT 2\n" + FENCE, "SELECT 2"),
    ("前后有文字", "好的\n" + FENCE + "sql\nSELECT 3\n" + FENCE + "\n完成", "SELECT 3"),
    ("纯SQL", "SELECT 4", "SELECT 4"),
    ("WITH", "WITH t AS (SELECT 1) SELECT * FROM t", "WITH t AS (SELECT 1) SELECT * FROM t"),
    ("空", "", None),
    ("垃圾", "我不知道", None),
    ("真实LLM样例", FENCE + "sql\nSELECT CustomerID\nFROM yearmonth\nWHERE Segment = 'LAM'\nLIMIT 1;\n" + FENCE, "SELECT CustomerID\nFROM yearmonth\nWHERE Segment = 'LAM'\nLIMIT 1;"),
]
for name, inp, want in cases:
    sql, err = extract_sql(inp)
    if want is None:
        ok = sql is None
    else:
        ok = (sql is not None and sql.strip() == want.strip())
    print(("✓" if ok else "✗"), name, "→", (sql[:45].replace("\n", " ") if sql else err))
