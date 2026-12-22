#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知了项目 - 配置模板
用法: 复制本文件为 config.py (可选; 也可直接复用仓库里的 config.py)
     cp config.example.py config.py   (Windows: copy config.example.py config.py)
     config.py 已被 .gitignore 排除, 不会被提交

API Key 不落明文到源码, 按下面任一方式提供:
  1) 设置环境变量 ZHIPU_API_KEY
  2) 在项目根目录创建 .env 文件(参见 .env.example, 已被 .gitignore 排除)
"""
import os
from pathlib import Path


def _load_dotenv():
    """可选: 从项目根目录 .env 读取本地密钥(已有环境变量优先)"""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


_load_dotenv()

# 智谱开放平台 (免费注册: https://open.bigmodel.cn)
# 获取: 登录后右上角头像 → API Keys → 复制
ZHIPU_API_KEY = os.environ.get("ZHIPU_API_KEY", "").strip()
ZHIPU_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

# 模型配置(分级路由 + 降级链)
MODELS = {
    "flagship": "glm-4-flash-250414",   # 主力：制度/复杂生成（免费）
    "vision": "glm-4.6v-flash",         # 视觉：图表/扫描件（免费, 多模态RAG规划中）
    "light": "glm-4-flash-250414",      # 轻量：分类/路由（免费）
}
# 降级链: 主力模型 429/超时时按序尝试(建议加一个不同模型作为退路)
FALLBACK_CHAIN = ["glm-4-flash-250414"]

# 外部 LLM 端点(OpenAI 兼容, 可选; text2sql 等需更强模型的场景)
# 三个值都走环境变量, 不落明文
DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-v4.1-flash")


def get_model(role: str = "flagship") -> str:
    """统一模型入口: 所有模块从这里拿模型名, 禁止硬编码"""
    return MODELS.get(role, MODELS["flagship"])

# 路径
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS_DIR = os.path.join(BASE, "corpus")
DATA_DIR = os.path.join(BASE, "data")
EVAL_DIR = os.path.join(BASE, "eval")
DB_PATH = os.path.join(DATA_DIR, "biz.db")
