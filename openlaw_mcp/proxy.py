"""Proxy to A2AJ for courts and legislation not in the local database."""

from __future__ import annotations

import json
import httpx

A2AJ_BASE = "https://mcp.a2aj.ca"
A2AJ_MCP = f"{A2AJ_BASE}/mcp"
TIMEOUT = 30.0


async def call_a2aj(tool_name: str, arguments: dict) -> dict:
    """Call an A2AJ MCP tool via Streamable HTTP transport."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        # Initialize session
        init_resp = await client.post(
            A2AJ_MCP,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "openlaw-mcp", "version": "1.0.0"},
                },
            },
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )

        session_id = init_resp.headers.get("mcp-session-id", "")

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session_id:
            headers["mcp-session-id"] = session_id

        # Send initialized notification
        await client.post(
            A2AJ_MCP,
            json={
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
            headers=headers,
        )

        # Call the tool
        call_resp = await client.post(
            A2AJ_MCP,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": arguments,
                },
            },
            headers=headers,
        )

        # Parse response — may be SSE or direct JSON
        content_type = call_resp.headers.get("content-type", "")

        if "text/event-stream" in content_type:
            for line in call_resp.text.splitlines():
                if line.startswith("data:"):
                    data = json.loads(line[5:].strip())
                    if "result" in data:
                        return data["result"]
            return {"error": "No result in SSE stream"}
        else:
            data = call_resp.json()
            if "result" in data:
                return data["result"]
            return data


def _unwrap(data):
    """A2AJ wraps results in {"results": [...]} — unwrap to a bare list."""
    if isinstance(data, dict) and "results" in data:
        return data["results"]
    return data


async def a2aj_coverage(doc_type: str = "cases") -> list[dict]:
    result = await call_a2aj("coverage", {"doc_type": doc_type})
    content = result.get("content", [])
    if content and isinstance(content[0], dict) and "text" in content[0]:
        parsed = json.loads(content[0]["text"])
        parsed = _unwrap(parsed)
        return parsed if isinstance(parsed, list) else []
    return content if isinstance(content, list) else []


async def a2aj_fetch(citation: str, doc_type: str = "cases",
                     output_language: str = "en",
                     start_char: int = 0, end_char: int = -1) -> dict | None:
    result = await call_a2aj("fetch_document", {
        "citation": citation,
        "doc_type": doc_type,
        "output_language": output_language,
        "start_char": start_char,
        "end_char": end_char,
    })
    content = result.get("content", [])
    if content and isinstance(content[0], dict) and "text" in content[0]:
        parsed = json.loads(content[0]["text"])
        parsed = _unwrap(parsed)
        return parsed if isinstance(parsed, dict) else (parsed[0] if isinstance(parsed, list) and parsed else None)
    return None


async def a2aj_search(query: str, **kwargs) -> list[dict]:
    args = {"query": query}
    args.update(kwargs)
    result = await call_a2aj("search_legal_documents", args)
    content = result.get("content", [])
    if content and isinstance(content[0], dict) and "text" in content[0]:
        parsed = json.loads(content[0]["text"])
        parsed = _unwrap(parsed)
        return parsed if isinstance(parsed, list) else []
    return content if isinstance(content, list) else []
