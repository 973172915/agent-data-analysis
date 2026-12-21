#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一 LLM 调用入口: 模型配置收拢 + 429/超时自动降级"""
import time
from zhipuai import ZhipuAI
from config import ZHIPU_API_KEY, ZHIPU_BASE_URL, MODELS, FALLBACK_CHAIN, get_model

_client = ZhipuAI(api_key=ZHIPU_API_KEY, base_url=ZHIPU_BASE_URL)

def chat(messages, role="flagship", temperature=0.3, tools=None, max_retries=2):
    """带降级的 chat 调用: 主模型失败(429/超时) → 降级链逐个尝试"""
    # 友好校验: key 未填时给清晰提示(避免 httpx 对非 ASCII/空 key 的晦涩 header 编码报错)
    if not ZHIPU_API_KEY or any(ord(c) > 127 for c in ZHIPU_API_KEY):
        raise ValueError(
            "智谱 API Key 未配置或含非 ASCII 字符。"
            "请编辑 scripts/config.py(复制自 config.example.py), 填入有效的 ZHIPU_API_KEY, "
            "或设置环境变量 ZHIPU_API_KEY。获取: https://open.bigmodel.cn"
        )
    chain = [get_model(role)] + [m for m in FALLBACK_CHAIN if m != get_model(role)]
    last_err = None
    for model in chain:
        for attempt in range(max_retries):
            try:
                kwargs = {"model": model, "messages": messages, "temperature": temperature}
                if tools:
                    kwargs["tools"] = tools
                return _client.chat.completions.create(**kwargs)
            except Exception as e:
                last_err = e
                estr = str(e)
                if "429" in estr or "1305" in estr or "timeout" in estr.lower():
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise  # 非限流错误直接抛
    raise last_err
