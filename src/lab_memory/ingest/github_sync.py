"""Sync RobertsLab GitHub repositories (git shallow clone/pull) and GitHub Issues."""

from __future__ import annotations

import fnmatch
import hashlib
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from lab_memory.ingest.chunker import parse_markdown_document


@dataclass
class SourceRepoConfig:
    repo: str
    source_type: str
    branch: str = "main"
    default_author: str | None = None
    web_base_url: str | None = None
    include_globs: list[str] = field(default_factory=lambda: ["**/*.md", "**/*.qmd"])
    exclude_globs: list[str] = field(default_factory=list)
    ingest_issues: bool = False
    ingest_discussions: bool = False


@dataclass
class IngestedDocument:
    source_key: str
    source_type: str
    external_id: str
    title: str
    url: str
    author: str | None
    doc_date: date | None
    updated_at: datetime | None
    content_hash: str
    raw_content: str
    metadata: dict[str, Any] = field(default_factory=dict)


def load_sources_config(path: Path) -> list[SourceRepoConfig]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [SourceRepoConfig(**item) for item in data.get("repos", [])]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def sync_git_repo(repo: str, branch: str, cache_dir: Path) -> tuple[Path, str]:
    """Shallow-clone or fast-forward pull a GitHub repo and return (local_path, head_sha)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_name = repo.replace("/", "__")
    local_dir = cache_dir / safe_name
    clone_url = f"https://github.com/{repo}.git"

    if not (local_dir / ".git").exists():
        subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", branch, clone_url, str(local_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        subprocess.run(
            ["git", "-C", str(local_dir), "fetch", "--depth", "1", "origin", branch],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(local_dir), "reset", "--hard", f"origin/{branch}"],
            check=True,
            capture_output=True,
            text=True,
        )

    sha = subprocess.check_output(
        ["git", "-C", str(local_dir), "rev-parse", "HEAD"], text=True
    ).strip()
    return local_dir, sha


def _glob_matches(rel_path: str, pattern: str) -> bool:
    """Match POSIX paths against glob patterns where `**/` matches zero or more directories."""
    if fnmatch.fnmatch(rel_path, pattern):
        return True
    # fnmatch requires a literal '/' for '**/', so collapse '**/' to also match direct children
    collapsed = pattern
    while "**/" in collapsed:
        collapsed = collapsed.replace("**/", "", 1)
        if fnmatch.fnmatch(rel_path, collapsed):
            return True
    return False


def _matches_any(rel_path: str, patterns: list[str]) -> bool:
    return any(_glob_matches(rel_path, pat) for pat in patterns)


def collect_repo_documents(
    src: SourceRepoConfig,
    local_dir: Path,
    *,
    limit: int | None = None,
) -> list[IngestedDocument]:
    """Walk a cloned repo and yield markdown/Quarto documents matching include/exclude globs."""
    docs: list[IngestedDocument] = []
    all_files = sorted(p for p in local_dir.rglob("*") if p.is_file())

    for file_path in all_files:
        rel = file_path.relative_to(local_dir).as_posix()
        if rel.startswith(".git/"):
            continue
        if not _matches_any(rel, src.include_globs):
            continue
        if src.exclude_globs and _matches_any(rel, src.exclude_globs):
            continue

        try:
            raw_text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        if len(raw_text.strip()) < 40:
            continue

        parsed = parse_markdown_document(
            raw_text, fallback_path=rel, default_author=src.default_author
        )
        github_url = f"https://github.com/{src.repo}/blob/{src.branch}/{rel}"

        docs.append(
            IngestedDocument(
                source_key=src.repo,
                source_type=src.source_type,
                external_id=rel,
                title=parsed.title,
                url=github_url,
                author=parsed.author,
                doc_date=parsed.doc_date,
                updated_at=datetime.fromtimestamp(file_path.stat().st_mtime),
                content_hash=sha256_text(raw_text),
                raw_content=raw_text,
                metadata={
                    "repo": src.repo,
                    "path": rel,
                    "frontmatter_tags": parsed.frontmatter.get("categories")
                    or parsed.frontmatter.get("tags")
                    or [],
                },
            )
        )
        if limit and len(docs) >= limit:
            break

    return docs


def fetch_github_issues(
    repo: str,
    *,
    github_token: str = "",
    since_iso: str | None = None,
    max_issues: int = 500,
) -> list[IngestedDocument]:
    """Fetch GitHub Issues (excluding PRs) and their comments via REST API."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    docs: list[IngestedDocument] = []
    page = 1

    with httpx.Client(headers=headers, timeout=30.0) as client:
        while len(docs) < max_issues:
            params: dict[str, Any] = {
                "state": "all",
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
                "page": page,
            }
            if since_iso:
                params["since"] = since_iso

            resp = client.get(f"https://api.github.com/repos/{repo}/issues", params=params)
            resp.raise_for_status()
            items = resp.json()
            if not items:
                break

            for item in items:
                if "pull_request" in item:
                    continue

                number = item["number"]
                title = item.get("title") or f"Issue #{number}"
                author = (item.get("user") or {}).get("login")
                state = item.get("state", "open")
                labels = [lbl["name"] for lbl in item.get("labels", [])]
                created_at = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
                updated_at = datetime.fromisoformat(item["updated_at"].replace("Z", "+00:00"))
                body = item.get("body") or ""

                comments_md: list[str] = []
                if item.get("comments", 0) > 0:
                    c_resp = client.get(item["comments_url"], params={"per_page": 100})
                    if c_resp.status_code == 200:
                        for c in c_resp.json():
                            c_author = (c.get("user") or {}).get("login", "unknown")
                            c_date = (c.get("created_at") or "")[:10]
                            c_body = c.get("body") or ""
                            comments_md.append(f"### Comment by @{c_author} ({c_date})\n{c_body}")

                full_md = (
                    f"# Issue #{number}: {title}\n"
                    f"- State: {state}\n"
                    f"- Author: @{author}\n"
                    f"- Created: {created_at.date().isoformat()}\n"
                    f"- Labels: {', '.join(labels) if labels else 'none'}\n\n"
                    f"## Description\n{body}\n\n"
                    + ("\n\n".join(comments_md) if comments_md else "")
                )

                docs.append(
                    IngestedDocument(
                        source_key=repo,
                        source_type="issue",
                        external_id=f"issue#{number}",
                        title=f"#{number}: {title}",
                        url=item["html_url"],
                        author=author,
                        doc_date=created_at.date(),
                        updated_at=updated_at,
                        content_hash=sha256_text(full_md),
                        raw_content=full_md,
                        metadata={
                            "repo": repo,
                            "issue_number": number,
                            "state": state,
                            "labels": labels,
                        },
                    )
                )
                if len(docs) >= max_issues:
                    break

            if len(items) < 100:
                break
            page += 1

    return docs
