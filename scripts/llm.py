#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一 LLM 调用入口: 模型配置收拢 + 429/超时自动降级"""
import time
from zhipuai import ZhipuAI
from config import ZHIPU_API_KEY, ZHIPU_BASE_URL, MODELS, FALLBACK_CHAIN, get_model

_client = ZhipuAI(api_key=ZHIPU_API_KEY, base_url=ZHIPU_BASE_URL)

def chat(messages, role="flagship", temperature=0.3, tools=None, max_retries=2):
    """带降级的 chat 调用: 主模型失败(429/超时) → 降级链逐个尝试"""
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
