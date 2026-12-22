#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MCP 客户端封装: 让知了 Agent 通过 MCP 协议消费工具(而非进程内直调)
架构意义: Agent 与工具实现解耦 —— 工具可以是任何语言/任何机器上的 MCP Server
用法:
    mc = MCPToolBridge("http://127.0.0.1:9000/mcp")
    mc.connect()                        # initialize 握手
    result = mc.call("search_knowledge_base", {"query": "年假", "top_k": 3})
"""
import json
import requests
import threading


class MCPToolBridge:
    """轻量 MCP Streamable HTTP 客户端(线程安全, session 失效自动重连)"""

    def __init__(self, url: str):
        self.url = url
        self.session_id = None
        self._lock = threading.RLock()
        self._initialized = False
        self._tools_cache = None

    def _reset(self):
        self.session_id = None
        self._initialized = False
        self._tools_cache = None

    def _post(self, payload: dict):
        """发一次 JSON-RPC 请求, 返回 (data, status_code); 解析失败返回 (None, status)"""
        h = {"Content-Type": "application/json; charset=utf-8",
             "Accept": "application/json, text/event-stream"}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        r = requests.post(self.url, headers=h, json=payload, timeout=60)
        r.encoding = "utf-8"
        sid = r.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        data = None
        ctype = (r.headers.get("content-type") or "").lower()
        if "text/event-stream" in ctype:
            for line in r.text.split("\n"):
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    break
        else:
            # 直接 JSON 响应(非 SSE); 解析失败再退回按 SSE 行解析
            try:
                data = r.json()
            except ValueError:
                for line in r.text.split("\n"):
                    if line.startswith("data: "):
                        data = json.loads(line[6:])
                        break
        return data, r.status_code

    def _send(self, payload: dict) -> dict:
        data, status = self._post(payload)
        if data is None:
            raise RuntimeError(f"MCP 响应解析失败(status={status}): 会话可能已失效")
        if "error" in data:
            raise RuntimeError(f"MCP 错误: {data['error']}")
        return data

    def _rpc(self, payload: dict) -> dict:
        """单次 RPC; 若失败(如服务重启/会话过期), 重新 initialize 后重试一次"""
        with self._lock:
            try:
                return self._send(payload)
            except Exception:
                # initialize 自身失败、或是通知类消息(无 id, 服务端可返回空响应)时不重连, 避免递归
                if payload.get("method") == "initialize" or "id" not in payload:
                    raise
                self._reset()
                self.connect()
                return self._send(payload)

    def connect(self):
        """initialize 握手(幂等)"""
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self._rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                  "clientInfo": {"name": "zhiliao-agent", "version": "1.0"}}})
            try:
                # 通知无 id, 服务端通常返回 202 空响应, 直接发不解析结果
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except Exception:
                pass
            self._initialized = True

    def list_tools(self) -> list:
        self.connect()
        if self._tools_cache is None:
            d = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self._tools_cache = d["result"]["tools"]
        return self._tools_cache

    def call(self, name: str, arguments: dict) -> str:
        """调用 MCP 工具, 返回文本结果"""
        self.connect()
        d = self._rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}})
        content = d["result"].get("content", [])
        return "\n".join(c.get("text", "") for c in content if c.get("type") == "text")

    def as_function(self, mcp_name: str, description: str, parameters: dict):
        """把 MCP 工具包装成知了 Agent 的 TOOLS handler 格式"""
        def handler(**kwargs):
            raw = self.call(mcp_name, kwargs)
            # 尝试解析 JSON, 失败则原样返回文本
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return {"result": raw}
        return {"desc": f"[via MCP] {description}", "params": parameters, "handler": handler}


# 单例: 默认连本地 9000
_default = None

def get_bridge() -> MCPToolBridge:
    global _default
    if _default is None:
        _default = MCPToolBridge("http://127.0.0.1:9000/mcp")
    return _default


if __name__ == "__main__":
    b = get_bridge()
    print("工具列表:", [t["name"] for t in b.list_tools()])
    r = b.call("search_knowledge_base", {"query": "年假有几天", "top_k": 1})
    print("调用结果:", r[:150])
