"""Markdown/Quarto frontmatter parser and heading-aware chunker."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import yaml

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
DATE_PREFIX_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


@dataclass
class ParsedMarkdown:
    title: str
    body: str
    author: str | None = None
    doc_date: date | None = None
    frontmatter: dict[str, Any] = field(default_factory=dict)


@dataclass
class TextChunk:
    chunk_index: int
    heading_path: str
    chunk_text: str


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    text = str(value).strip()
    m = DATE_PREFIX_RE.search(text)
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None


def parse_markdown_document(
    raw_text: str,
    fallback_path: str = "",
    default_author: str | None = None,
) -> ParsedMarkdown:
    """Extract YAML frontmatter (Quarto/Jekyll) and normalize title/date/author."""
    frontmatter: dict[str, Any] = {}
    body = raw_text

    m = FRONTMATTER_RE.match(raw_text)
    if m:
        try:
            loaded = yaml.safe_load(m.group(1))
            if isinstance(loaded, dict):
                frontmatter = loaded
        except yaml.YAMLError:
            frontmatter = {}
        body = raw_text[m.end() :]

    # Title priority: frontmatter title -> first H1 -> filename
    title = str(frontmatter.get("title") or "").strip()
    if not title:
        for line in body.splitlines():
            hm = HEADING_RE.match(line.strip())
            if hm and len(hm.group(1)) == 1:
                title = hm.group(2).strip()
                break
    if not title:
        title = fallback_path.rsplit("/", 1)[-1] or "Untitled"

    # Author
    author_raw = frontmatter.get("author")
    if isinstance(author_raw, list) and author_raw:
        author = ", ".join(str(a) for a in author_raw)
    elif author_raw:
        author = str(author_raw).strip()
    else:
        author = default_author

    # Date priority: frontmatter date -> date in file path (common in sams-notebook posts/)
    doc_date = _parse_date(frontmatter.get("date")) or _parse_date(fallback_path)

    return ParsedMarkdown(
        title=title,
        body=body.strip(),
        author=author,
        doc_date=doc_date,
        frontmatter=frontmatter,
    )


def chunk_markdown(
    text: str,
    *,
    target_chars: int = 1800,
    overlap_chars: int = 200,
    max_chunks: int = 80,
) -> list[TextChunk]:
    """Split markdown into heading-aware chunks while keeping fenced code blocks intact."""
    if not text.strip():
        return []

    sections: list[tuple[str, str]] = []
    heading_stack: list[tuple[int, str]] = []
    buf: list[str] = []
    in_code_fence = False

    def flush_section() -> None:
        content = "\n".join(buf).strip()
        # Skip standalone heading-only blocks (parent headings are preserved in heading_path)
        non_heading_lines = [
            ln for ln in buf if ln.strip() and not HEADING_RE.match(ln.strip())
        ]
        if content and non_heading_lines:
            path = " > ".join(h for _, h in heading_stack)
            sections.append((path, content))
        buf.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_fence = not in_code_fence
            buf.append(line)
            continue

        if not in_code_fence:
            hm = HEADING_RE.match(stripped)
            if hm:
                flush_section()
                level = len(hm.group(1))
                heading_text = hm.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, heading_text))
                buf.append(line)
                continue

        buf.append(line)

    flush_section()

    chunks: list[TextChunk] = []
    idx = 0

    for heading_path, sec_text in sections:
        if len(sec_text) <= target_chars:
            chunks.append(TextChunk(chunk_index=idx, heading_path=heading_path, chunk_text=sec_text))
            idx += 1
        else:
            # Split long sections on paragraph boundaries with overlap
            paragraphs = sec_text.split("\n\n")
            current = ""
            for para in paragraphs:
                if current and len(current) + len(para) + 2 > target_chars:
                    chunks.append(
                        TextChunk(
                            chunk_index=idx,
                            heading_path=heading_path,
                            chunk_text=current.strip(),
                        )
                    )
                    idx += 1
                    tail = current[-overlap_chars:] if overlap_chars > 0 else ""
                    current = f"{tail}\n\n{para}".strip()
                else:
                    current = f"{current}\n\n{para}".strip() if current else para

            if current.strip():
                chunks.append(
                    TextChunk(
                        chunk_index=idx,
                        heading_path=heading_path,
                        chunk_text=current.strip(),
                    )
                )
                idx += 1

        if idx >= max_chunks:
            break

    return chunks[:max_chunks]
