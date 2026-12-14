"""Model Context Protocol (MCP) server for Roberts Lab Memory Bot.

Connect from Claude Code, Cursor, or Antigravity so lab members can search
RobertsLab/resources and sams-notebook directly inside their coding session.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from lab_memory.agent.query_agent import ask_lab_memory
from lab_memory.agent.retrieval import hybrid_search, list_recent_documents, read_full_document
from lab_memory.config import get_settings
from lab_memory.db import get_conn

mcp = MCPServer("roberts-lab-memory")


@mcp.tool()
def search_lab_memory(
    query: str,
    top_k: int = 8,
    source_key: str | None = None,
    source_type: str | None = None,
    server: str | None = None,
    after_date: str | None = None,
) -> str:
    """Hybrid full-text + semantic search across Roberts Lab handbook, notebooks, and GitHub issues."""
    cfg = get_settings()
    with get_conn(cfg) as conn:
        results = hybrid_search(
            conn,
            query=query,
            top_k=min(top_k, 15),
            source_key=source_key,
            source_type=source_type,
            server=server,
            after_date=after_date,
            embedding_model=cfg.embedding_model,
        )
    return json.dumps(results, indent=2, default=str)


@mcp.tool()
def read_lab_document(document_id: int) -> str:
    """Read the full text of a document returned by search_lab_memory."""
    cfg = get_settings()
    with get_conn(cfg) as conn:
        doc = read_full_document(conn, document_id)
    if not doc:
        return json.dumps({"error": f"Document {document_id} not found"})
    return json.dumps(doc, indent=2, default=str)


@mcp.tool()
def list_recent_lab_docs(
    source_key: str | None = None,
    source_type: str | None = None,
    limit: int = 10,
) -> str:
    """List the most recently dated documents indexed from the Roberts Lab archive."""
    cfg = get_settings()
    with get_conn(cfg) as conn:
        rows = list_recent_documents(
            conn, source_key=source_key, source_type=source_type, limit=min(limit, 25)
        )
    return json.dumps(rows, indent=2, default=str)


@mcp.tool()
def ask_roberts_lab(question: str) -> str:
    """Ask the full Claude-powered Roberts Lab Memory Agent a question with verified citations."""
    resp = ask_lab_memory(question, interface="mcp")
    payload: dict[str, Any] = {
        "answer": resp.answer,
        "cited_urls": resp.cited_urls,
        "tool_calls": resp.tool_calls,
        "latency_ms": resp.latency_ms,
    }
    return json.dumps(payload, indent=2)


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_stdio()
