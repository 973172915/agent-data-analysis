# 知了 · 企业智能知识库 Agent

> 一个覆盖 **知识问答 / 数据分析 / 事务办理** 三场景的企业级 Agent，从零实现 Agent Loop、Agentic RAG、评测体系与生产级 Harness，并通过 MCP 标准协议对外提供工具。
> **零 API 成本**：GLM 免费档 + 本地 Embedding（bge-small-zh）+ SQLite。

## 核心成果（评测数据说话）

### 知识问答（40 题 knowledge 类评估集）

> 说明：`eval/questions.jsonl` 共 100 题（knowledge 40 / data 30 / transaction 15 / trap 15），
> `eval_run.py` 目前只自动评测 knowledge 40 题；data 30 题由 `eval_data.py` 单独评测；
> transaction / trap 各类 15 题尚未接入自动评测脚本。

| 指标 | M2 基线（单轮 RAG） | M3 Agentic（自查+改写重查） | 变化 |
|---|---|---|---|
| **要点覆盖率** | 80.0% | **85.0%** | +5pp |
| **幻觉率** | 2.5% | **0.0%** | 清零 |
| **引用正确率** | 72.5% | **97.5%** | +25pp |
| 命中@5 | 95.0% | 97.5% | +2.5pp |

### 数据分析（30 题评估集，三档难度）

| 指标 | 数值 | 说明 |
|---|---|---|
| **SQL 一次通过率** | **85.0%** | 首次执行无错误 |
| **结果正确率** | **75.0%** | 关键数字命中（口径宽容匹配） |
| **陷阱识别率** | **80.0%** | 正确识别数据缺失/单位混用/负值/脏数据 |

*评测器: 知识题 LLM-as-judge 三票多数决；数据题 SQL 预计算精确比对（±15% 口径宽容）+ 陷阱题 LLM 语义判定（三票多数决）。
⚠️ 上表数据为评测器修正前（v2-tolerant）的历史结果，修正评测器后尚未全量重跑，重跑命令见文末。*

## 三大场景

```
┌────────────────────────────────────────────────┐
│  用户: "上月退货率最高的三个品类？"                │
│  知了: [get_schema] → [run_sql] → 校验 → 图表     │
│        "鞋靴 9.47% / 美妆 6.68% / 家居 7.66%..." │
├────────────────────────────────────────────────┤
│  用户: "出差住宿标准是多少？"                      │
│  知了: [search_kb] → 分级标准+合住上浮+超标审批     │
│        [来源: 差旅管理制度_v3.2]                  │
├────────────────────────────────────────────────┤
│  用户: "帮我请明天一天事假"                        │
│  知了: [submit_leave] → ⚠️ 人工确认后提交          │
└────────────────────────────────────────────────┘
```

## 架构

```
用户问题
   ↓
┌────────────────────┐
│ 意图路由(三路,轻量)  │
└────────────────────┘
   ├─ data    (销售额/退货率/环比…) → 全工具 Agent
   │      get_schema → run_sql(自检) → compare_metric(环比异常) → plot_chart
   ├─ agentic (复杂知识问题)        → Agentic RAG (LangGraph)
   │      retrieve → judge ─充分→ generate
   │         ↑        └不充分→ rewrite ↺(≤2次)
   └─ simple  (简单知识问题)        → 单轮 RAG (1/3 成本)
   ↓
共享底座: Agent Loop(裸写+SQL泄漏兜底) · 短期记忆(滑动窗口)
        · Standalone Question 重写 · 拒答降级 · SQL 方言修正
        · 只读护栏 · trace 落盘 · token 统计 · 指标口径字典
   ↓
工具层: 进程内函数 或 MCP 标准协议(USE_MCP=1, 与实现解耦)
```

### 关键设计

- **Agent Loop 裸写**（`agent_loop.py`）：模型只输出调用意图，**执行权在应用层**；双终止条件（模型主动完成 + 10 步熔断）；错误信息回填让模型自愈
- **CRAG 检索自查**（`agentic_rag.py`）：LLM 评审员判断检索质量，不充分则改写重查——解决跨文档聚合问题（基线 63% 的 badcase 根因）
- **Standalone Question 重写**：多轮对话先改写成独立问题再检索。踩坑记录：把历史拼进检索 query 会污染向量召回（聊什么偏什么）
- **拒答降级三级设计**：精确回答 → 基于最相关规定外推（标注不确定）→ 诚实拒答（陷阱题拒答率 ≥90%）
- **SQL 只读护栏**：白名单拦截非 SELECT；数据陷阱（缺失/单位混用/异常值）会被指出而非直接报数
- **评测器校准**：单票 LLM-as-judge 噪声导致"假退化"，升级三票多数决——评测器本身也需要评测

## 快速开始

> ⚠️ **安装必读**：`zhipuai` 与 `mcp` 有 pyjwt 版本声明冲突（实测 pyjwt==2.15.1 下两者功能均正常），请用下面的分步安装，不要一行全装。

```bash
# 1. 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate        # Windows (Linux/Mac: source .venv/bin/activate)

# 2. 分步安装依赖(先装其余, 最后装 mcp 绕过 pyjwt 联合解析冲突)
pip install zhipuai sentence-transformers chromadb langgraph langchain-core fastapi uvicorn pydantic requests faker matplotlib
pip install mcp==2.3.0
#    或用 requirements.txt: 先注释掉 mcp 那行后 pip install -r requirements.txt, 再单独 pip install mcp==2.3.0
#    (pip 没有 --exclude 参数, 不能写 pip install -r requirements.txt --exclude mcp)

# 3. 配置 API Key (智谱免费档: open.bigmodel.cn) — 不要把 Key 写进源码
#    方式A: 设置环境变量 ZHIPU_API_KEY
#    方式B: 复制 .env.example 为项目根目录 .env(.gitignore 已排除), 填入 ZHIPU_API_KEY=你的key

# 4. 造数据(语料48篇 + 业务库11万行 + 知识评估集100题 + 数据评估集30题)
cd scripts
python gen_corpus.py       # 需 API Key, 批量生成语料
python gen_data.py         # 业务数据库造数(含数据陷阱)
python gen_eval.py         # 知识题评估集
python gen_data_eval.py    # 数据题评估集

# 5. 入库(M1 文档管道)
python ingest.py

# 6. 启动服务(M4, 含 Web 界面)
python server.py           # http://127.0.0.1:8000
#    可选: MCP 协议模式(工具与实现解耦)
#    另开终端: python mcp_server.py --http   # http://127.0.0.1:9000/mcp
#    再以 USE_MCP=1 python server.py 启动, Agent 即通过 MCP 消费工具

# 7. 跑评测(复现对比报告)
python eval_run.py --out baseline        # 知识题(基线)
python eval_data.py --out v2             # 数据题
```

## 项目结构

```
zhiliao/
├── corpus/               # 48 篇自造语料(制度/产品/SOP/培训/报告, 含评测陷阱)
├── data/
│   ├── biz.db            # 业务数据库(11.4万行, 含10个数据陷阱)
│   ├── chroma/           # 向量库(600块, bge-small-zh 512维)
│   ├── trace.db          # trace 日志
│   └── memory.db         # 短期会话记忆
├── eval/
│   ├── questions.jsonl   # 100 题评估集
│   ├── results_baseline.json
│   ├── results_agentic.json
│   └── baseline_report.md  # 对比报告(含 badcase 归因)
└── scripts/
    ├── config.py         # API 配置(只读环境变量/.env, 不含明文 key)
    ├── gen_corpus.py     # 语料批量生成
    ├── gen_data.py       # 业务库造数(含陷阱注入)
    ├── gen_eval.py       # 评估集生成
    ├── ingest.py         # M1 文档管道(分块/表格保护/入库)
    ├── rag_basic.py      # M2 基础 RAG
    ├── eval_run.py       # 评测运行器(三票 judge)
    ├── agent_loop.py     # M3a 裸写 Agent Loop + 工具注册表(检索/分析/事务)
    ├── agentic_rag.py    # M3b LangGraph Agentic RAG
    ├── server.py         # M4 FastAPI + SSE + trace + 记忆
    ├── mcp_server.py     # M5 MCP Server(3 tools: search_knowledge_base / query_business_data / analyze_data)
    └── web.html          # Web 界面(Agent 过程可视化)
```

## 技术栈

Python 3.14 · GLM-4-Flash(免费) · LangGraph · Chroma · bge-small-zh(本地) · FastAPI · SSE · SQLite · MCP

## Roadmap

- [ ] 多模态 RAG（GLM-4.6V-Flash 处理扫描件/图表）
- [ ] 长期记忆（用户偏好/事实抽取，跨会话）
- [ ] 路由器升级为小模型分类器（现为规则版）
- [ ] 深度 badcase：3+ 轮跨文档聚合

## 已知限制

- 长尾知识边界（如"满10年年假"）依赖拒答降级外推，非精确回答
- 免费档模型高峰期限流（429），生产需切付费档或加降级链
- 评测 judge 用同源模型，存在自评偏差（已用三票缓解，更优方案是异源模型互评）
- 自动评测覆盖不全：`questions.jsonl` 100 题中 transaction 15 题、trap 15 题暂无自动评测脚本
- 评测器已修正（数字提取不再受 unicode 转义污染 / 陷阱题改 LLM 语义判定 / 引用按 `[来源: xxx]` 校验），
  需重跑 `python eval_run.py --out baseline`、`python eval_data.py --out v2`、`python eval_class_level.py` 刷新报告数字
