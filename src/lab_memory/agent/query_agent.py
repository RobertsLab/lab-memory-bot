"""Agentic Claude query loop with hybrid retrieval tools, temporal awareness, and strict citations."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from lab_memory.agent.retrieval import hybrid_search, list_recent_documents, read_full_document
from lab_memory.config import Settings, get_settings
from lab_memory.db import get_conn, log_query

SYSTEM_PROMPT = """You are the Roberts Lab Memory Bot for the University of Washington School of Aquatic and Fishery Sciences (SAFS) Roberts Lab.

Your job is to answer questions about Roberts Lab protocols, bioinformatics pipelines, server usage (klone, raven, gannet, legacy mox), lab notebooks (such as sams-notebook), GitHub issues, and research history.

STRICT RULES:
1. ALWAYS use your search tools before answering. Never guess lab paths, SLURM flags, protocols, or file locations from memory.
2. When a search snippet looks relevant but incomplete (e.g., a command, script, or issue resolution), call `read_full_document` to verify the exact details.
3. EVERY factual claim, command, path, or protocol MUST include a clickable markdown citation with its date, e.g. [Title (2025-03-12)](https://github.com/...).
4. BE TEMPORALLY AWARE: Lab infrastructure changes over time (e.g., legacy Mox -> Hyak Klone; older Jekyll notebooks -> Quarto). If older and newer docs conflict, highlight the most recent practice first and note what was superseded.
5. If the archive does not contain an answer, say so clearly and suggest where in RobertsLab/resources or Slack (`genefish.slack.com`) the user might ask.
"""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_lab_memory",
        "description": (
            "Hybrid full-text + semantic search across Roberts Lab handbook, lab notebooks, "
            "and GitHub issues. Use specific bioinformatics terms, species names, or server names."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query string."},
                "top_k": {
                    "type": "integer",
                    "description": "Number of chunks to return (default 8, max 15).",
                    "default": 8,
                },
                "source_key": {
                    "type": "string",
                    "description": "Optional repo filter, e.g. 'RobertsLab/resources' or 'sams-notebook'.",
                },
                "source_type": {
                    "type": "string",
                    "enum": ["handbook", "notebook", "issue", "discussion", "repo_doc"],
                    "description": "Optional document type filter.",
                },
                "server": {
                    "type": "string",
                    "description": "Optional server filter: klone, raven, gannet, mox.",
                },
                "after_date": {
                    "type": "string",
                    "description": "Optional ISO date filter (YYYY-MM-DD) for recent results.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_full_document",
        "description": (
            "Read the full markdown/text of a specific document by its document_id from search results. "
            "Use this to verify exact SLURM scripts, commands, gannet URLs, or full issue discussions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "document_id": {
                    "type": "integer",
                    "description": "The document_id returned by search_lab_memory or list_recent_documents.",
                }
            },
            "required": ["document_id"],
        },
    },
    {
        "name": "list_recent_documents",
        "description": "List the most recently dated documents in the lab archive.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source_key": {"type": "string"},
                "source_type": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
]

URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")


@dataclass
class AgentResponse:
    answer: str
    cited_urls: list[str] = field(default_factory=list)
    tool_calls: int = 0
    latency_ms: int = 0
    model: str = ""


def ask_lab_memory(
    question: str,
    *,
    settings: Settings | None = None,
    interface: str = "cli",
    max_turns: int = 6,
    extra_instructions: str = "",
) -> AgentResponse:
    """Run an agentic Claude tool-use loop over the Roberts Lab Postgres memory store."""
    cfg = settings or get_settings()
    if not cfg.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set.")

    client = anthropic.Anthropic(api_key=cfg.anthropic_api_key)
    t0 = time.monotonic()
    tool_call_count = 0

    system_blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": SYSTEM_PROMPT + (f"\n\n{extra_instructions}" if extra_instructions else ""),
            "cache_control": {"type": "ephemeral"},
        }
    ]
    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    final_text = ""

    with get_conn(cfg) as conn:
        for _ in range(max_turns):
            resp = client.messages.create(
                model=cfg.claude_query_model,
                max_tokens=2048,
                system=system_blocks,
                tools=TOOLS,
                messages=messages,
            )

            assistant_blocks = resp.content
            messages.append({"role": "assistant", "content": assistant_blocks})

            tool_uses = [b for b in assistant_blocks if b.type == "tool_use"]
            if not tool_uses:
                final_text = "\n".join(
                    b.text for b in assistant_blocks if b.type == "text"
                ).strip()
                break

            tool_results: list[dict[str, Any]] = []
            for tu in tool_uses:
                tool_call_count += 1
                args = tu.input or {}
                if tu.name == "search_lab_memory":
                    result = hybrid_search(
                        conn,
                        query=str(args.get("query", "")),
                        top_k=min(int(args.get("top_k", 8)), 15),
                        source_key=args.get("source_key"),
                        source_type=args.get("source_type"),
                        server=args.get("server"),
                        after_date=args.get("after_date"),
                        embedding_model=cfg.embedding_model,
                    )
                elif tu.name == "read_full_document":
                    result = read_full_document(conn, int(args["document_id"]))
                elif tu.name == "list_recent_documents":
                    result = list_recent_documents(
                        conn,
                        source_key=args.get("source_key"),
                        source_type=args.get("source_type"),
                        limit=min(int(args.get("limit", 10)), 25),
                    )
                else:
                    result = {"error": f"Unknown tool: {tu.name}"}

                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": json.dumps(result, default=str),
                    }
                )

            messages.append({"role": "user", "content": tool_results})

        latency_ms = int((time.monotonic() - t0) * 1000)
        cited_urls = sorted(set(URL_RE.findall(final_text)))

        try:
            log_query(
                conn,
                interface=interface,
                question=question,
                answer=final_text,
                cited_urls=cited_urls,
                model=cfg.claude_query_model,
                latency_ms=latency_ms,
            )
        except Exception:
            pass

    return AgentResponse(
        answer=final_text,
        cited_urls=cited_urls,
        tool_calls=tool_call_count,
        latency_ms=latency_ms,
        model=cfg.claude_query_model,
    )
