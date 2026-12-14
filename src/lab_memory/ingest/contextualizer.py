"""Anthropic Contextual Retrieval + structured lab metadata extraction.

Supports both:
- Synchronous prompt-cached mode (fast for incremental updates / small runs)
- Anthropic Batch API mode (ideal for full historical backfills of sams-notebook & issues)
"""

from __future__ import annotations

import json
import time
from typing import Any

import anthropic

from lab_memory.ingest.chunker import TextChunk
from lab_memory.ingest.github_sync import IngestedDocument

CONTEXT_SYSTEM_PROMPT = """You are indexing the University of Washington Roberts Lab open-science archive
(marine genomics, environmental epigenetics, shellfish/coral/fish biology, bioinformatics on klone/raven/gannet).

Given a full source document and a single chunk from it, write a concise 2-3 sentence contextual header
that situates the chunk within the whole document for search retrieval.
Always include when relevant:
- Who did the work and when (date)
- Organism / species (scientific or common name)
- Bioinformatics tool, assay, or protocol
- Compute server or storage location (klone, raven, gannet, mox)
- Whether an issue/experiment succeeded, failed, or was superseded

Return ONLY the 2-3 sentence contextual header text, with no preamble."""

METADATA_SYSTEM_PROMPT = """Extract structured Roberts Lab metadata from this document as valid JSON with keys:
- "species": list of organisms/species mentioned (e.g. ["Crassostrea gigas", "Pacific oyster"])
- "tools": list of bioinformatics/software tools (e.g. ["Bismark", "HISAT2", "Quarto", "SLURM"])
- "servers": list of lab/UW servers mentioned (subset of ["klone", "raven", "gannet", "mox", "hyak"])
- "assays": list of lab/sequencing assays (e.g. ["WGBS", "RNA-seq", "resazurin", "DNA methylation"])
- "gannet_urls": list of any gannet.fish.washington.edu URLs or paths mentioned
- "status": one of "solved", "open", "protocol", "note", "deprecated"

Return ONLY valid JSON."""


def _truncate_doc(text: str, max_chars: int = 32000) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n\n...[truncated for context window]..."


def _parse_json_safe(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


class ClaudeContextualizer:
    def __init__(self, api_key: str, model: str = "claude-haiku-4-5-20251001") -> None:
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    def enrich_document_sync(
        self, doc: IngestedDocument, chunks: list[TextChunk]
    ) -> tuple[dict[str, Any], list[str]]:
        """Synchronously extract doc metadata and contextual headers using prompt caching."""
        doc_block = (
            f"Source: {doc.source_key} ({doc.source_type})\n"
            f"Title: {doc.title}\n"
            f"Author: {doc.author or 'unknown'}\n"
            f"Date: {doc.doc_date.isoformat() if doc.doc_date else 'unknown'}\n"
            f"URL: {doc.url}\n\n"
            f"<document>\n{_truncate_doc(doc.raw_content)}\n</document>"
        )

        # 1. Extract structured document metadata (caches the document block)
        meta_resp = self.client.messages.create(
            model=self.model,
            max_tokens=400,
            system=METADATA_SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": doc_block,
                            "cache_control": {"type": "ephemeral"},
                        },
                        {"type": "text", "text": "Extract the JSON metadata for this document."},
                    ],
                }
            ],
        )
        extracted_meta = _parse_json_safe(meta_resp.content[0].text)

        # 2. Generate contextual header per chunk (reuses cached doc_block!)
        headers: list[str] = []
        for ch in chunks:
            ch_resp = self.client.messages.create(
                model=self.model,
                max_tokens=180,
                system=CONTEXT_SYSTEM_PROMPT,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": doc_block,
                                "cache_control": {"type": "ephemeral"},
                            },
                            {
                                "type": "text",
                                "text": (
                                    f"Heading path: {ch.heading_path or '(top)'}\n"
                                    f"<chunk>\n{ch.chunk_text}\n</chunk>\n\n"
                                    "Write the 2-3 sentence contextual header."
                                ),
                            },
                        ],
                    }
                ],
            )
            headers.append(ch_resp.content[0].text.strip())

        return extracted_meta, headers

    def enrich_many_batch(
        self,
        doc_chunks: list[tuple[IngestedDocument, list[TextChunk]]],
        poll_interval_sec: int = 10,
    ) -> dict[str, tuple[dict[str, Any], list[str]]]:
        """Submit all metadata + chunk contextualization jobs via Anthropic Batch API."""
        requests: list[dict[str, Any]] = []
        key_map: dict[str, tuple[str, str, int]] = {}  # custom_id -> (doc_uid, kind, chunk_idx)

        for d_idx, (doc, chunks) in enumerate(doc_chunks):
            doc_uid = f"{doc.source_key}::{doc.external_id}"
            doc_block = (
                f"Source: {doc.source_key} ({doc.source_type})\n"
                f"Title: {doc.title}\n"
                f"Author: {doc.author or 'unknown'}\n"
                f"Date: {doc.doc_date.isoformat() if doc.doc_date else 'unknown'}\n"
                f"URL: {doc.url}\n\n"
                f"<document>\n{_truncate_doc(doc.raw_content)}\n</document>"
            )

            meta_cid = f"d{d_idx}_meta"
            key_map[meta_cid] = (doc_uid, "meta", -1)
            requests.append(
                {
                    "custom_id": meta_cid,
                    "params": {
                        "model": self.model,
                        "max_tokens": 400,
                        "system": METADATA_SYSTEM_PROMPT,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": doc_block,
                                        "cache_control": {"type": "ephemeral"},
                                    },
                                    {
                                        "type": "text",
                                        "text": "Extract the JSON metadata for this document.",
                                    },
                                ],
                            }
                        ],
                    },
                }
            )

            for ch in chunks:
                ch_cid = f"d{d_idx}_c{ch.chunk_index}"
                key_map[ch_cid] = (doc_uid, "chunk", ch.chunk_index)
                requests.append(
                    {
                        "custom_id": ch_cid,
                        "params": {
                            "model": self.model,
                            "max_tokens": 180,
                            "system": CONTEXT_SYSTEM_PROMPT,
                            "messages": [
                                {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": doc_block,
                                            "cache_control": {"type": "ephemeral"},
                                        },
                                        {
                                            "type": "text",
                                            "text": (
                                                f"Heading path: {ch.heading_path or '(top)'}\n"
                                                f"<chunk>\n{ch.chunk_text}\n</chunk>\n\n"
                                                "Write the 2-3 sentence contextual header."
                                            ),
                                        },
                                    ],
                                }
                            ],
                        },
                    }
                )

        if not requests:
            return {}

        batch = self.client.messages.batches.create(requests=requests)

        while batch.processing_status != "ended":
            time.sleep(poll_interval_sec)
            batch = self.client.messages.batches.retrieve(batch.id)

        meta_by_doc: dict[str, dict[str, Any]] = {}
        headers_by_doc: dict[str, dict[int, str]] = {}

        for result in self.client.messages.batches.results(batch.id):
            cid = result.custom_id
            if cid not in key_map or result.result.type != "succeeded":
                continue
            doc_uid, kind, ch_idx = key_map[cid]
            text = result.result.message.content[0].text.strip()
            if kind == "meta":
                meta_by_doc[doc_uid] = _parse_json_safe(text)
            else:
                headers_by_doc.setdefault(doc_uid, {})[ch_idx] = text

        output: dict[str, tuple[dict[str, Any], list[str]]] = {}
        for doc, chunks in doc_chunks:
            doc_uid = f"{doc.source_key}::{doc.external_id}"
            doc_meta = meta_by_doc.get(doc_uid, {})
            ch_map = headers_by_doc.get(doc_uid, {})
            ordered_headers = [ch_map.get(ch.chunk_index, "") for ch in chunks]
            output[doc_uid] = (doc_meta, ordered_headers)

        return output
