"""FastAPI service for raven: health, stats, Q&A, and GitHub Issue triage webhook."""

from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from lab_memory.agent.query_agent import ask_lab_memory
from lab_memory.config import Settings, get_settings
from lab_memory.db import get_conn, get_db_stats
from lab_memory.triage import build_issue_triage_comment, post_github_issue_comment

app = FastAPI(title="Roberts Lab Memory Bot", version="0.1.0")


def verify_api_key(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    if not settings.lab_memory_api_key:
        return
    expected = f"Bearer {settings.lab_memory_api_key}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


class AskRequest(BaseModel):
    question: str


class AskResponse(BaseModel):
    answer: str
    cited_urls: list[str]
    tool_calls: int
    latency_ms: int
    model: str


class TriageRequest(BaseModel):
    repo: str
    issue_number: int
    title: str
    body: str = ""
    post_comment: bool = False


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/stats", dependencies=[Depends(verify_api_key)])
def stats(settings: Settings = Depends(get_settings)) -> dict:
    with get_conn(settings) as conn:
        return get_db_stats(conn)


@app.post("/ask", response_model=AskResponse, dependencies=[Depends(verify_api_key)])
def ask(req: AskRequest, settings: Settings = Depends(get_settings)) -> AskResponse:
    resp = ask_lab_memory(req.question, settings=settings, interface="api")
    return AskResponse(
        answer=resp.answer,
        cited_urls=resp.cited_urls,
        tool_calls=resp.tool_calls,
        latency_ms=resp.latency_ms,
        model=resp.model,
    )


@app.post("/triage-issue", dependencies=[Depends(verify_api_key)])
def triage_issue(req: TriageRequest, settings: Settings = Depends(get_settings)) -> dict:
    comment_md, resp = build_issue_triage_comment(
        repo=req.repo,
        issue_number=req.issue_number,
        title=req.title,
        body=req.body,
        settings=settings,
    )
    posted_url = None
    if req.post_comment:
        gh_res = post_github_issue_comment(
            repo=req.repo,
            issue_number=req.issue_number,
            comment_md=comment_md,
            github_token=settings.github_token,
        )
        posted_url = gh_res.get("html_url")

    return {
        "comment_md": comment_md,
        "cited_urls": resp.cited_urls,
        "posted_url": posted_url,
    }
