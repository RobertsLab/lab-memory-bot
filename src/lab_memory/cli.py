"""Typer CLI for Roberts Lab Memory Bot."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from lab_memory.agent.query_agent import ask_lab_memory
from lab_memory.config import get_settings
from lab_memory.db import get_conn, get_db_stats
from lab_memory.ingest.pipeline import run_ingestion
from lab_memory.mcp_server import run_mcp_stdio
from lab_memory.slack_bot import run_slack_bot
from lab_memory.triage import (
    build_issue_triage_comment,
    post_github_issue_comment,
    watch_and_triage_issues,
)

app = typer.Typer(help="Roberts Lab Memory Bot CLI")
console = Console()


@app.command()
def ingest(
    repo: str | None = typer.Option(None, help="Only sync one repo (e.g. RobertsLab/resources)."),
    batch: bool = typer.Option(
        False, "--batch", help="Use Anthropic Batch API for contextual enrichment (best for backfills)."
    ),
    skip_enrich: bool = typer.Option(
        False, "--skip-enrich", help="Skip Claude contextualization (fast local-only index test)."
    ),
    limit: int | None = typer.Option(
        None, help="Limit number of docs per source (handy for smoke tests)."
    ),
) -> None:
    """Sync configured GitHub repos & issues, contextualize with Claude, and index into Postgres."""
    run_ingestion(
        repo_filter=repo,
        use_batch=batch,
        skip_enrich=skip_enrich,
        limit_per_source=limit,
    )


@app.command()
def ask(question: str = typer.Argument(..., help="Question to ask Roberts Lab memory.")) -> None:
    """Ask the Roberts Lab Memory Agent a question from the terminal."""
    resp = ask_lab_memory(question, interface="cli")
    console.print(Markdown(resp.answer))
    console.print(
        f"\n[dim]Model: {resp.model} | Tool calls: {resp.tool_calls} | Latency: {resp.latency_ms}ms[/dim]"
    )


@app.command()
def stats() -> None:
    """Show indexed document counts and date ranges."""
    cfg = get_settings()
    with get_conn(cfg) as conn:
        data = get_db_stats(conn)

    table = Table(title="Roberts Lab Memory Index")
    table.add_column("Source", style="cyan")
    table.add_column("Type", style="magenta")
    table.add_column("Docs", justify="right", style="green")
    table.add_column("Date Range")

    for row in data["sources"]:
        date_range = f"{row['earliest_date'] or '?'} → {row['latest_date'] or '?'}"
        table.add_row(row["source_key"], row["source_type"], str(row["doc_count"]), date_range)

    console.print(table)
    console.print(
        f"Total chunks: [bold]{data['total_chunks']}[/] | Logged queries: [bold]{data['total_queries']}[/]"
    )


@app.command()
def mcp() -> None:
    """Run the MCP server over stdio (for Claude Code / IDE integration)."""
    run_mcp_stdio()


@app.command()
def slack() -> None:
    """Run the Slack Socket Mode bot (genefish.slack.com)."""
    run_slack_bot()


@app.command("triage-issue")
def triage_issue_cmd(
    repo: str = typer.Option(..., help="GitHub repo, e.g. RobertsLab/resources"),
    issue_number: int = typer.Option(..., help="GitHub issue number"),
    title: str = typer.Option(..., help="Issue title"),
    body: str = typer.Option("", help="Issue body"),
    post: bool = typer.Option(False, "--post", help="Actually post the comment to GitHub"),
) -> None:
    """Generate (and optionally post) a 'Related Lab Memory' comment for a GitHub Issue."""
    cfg = get_settings()
    comment_md, _ = build_issue_triage_comment(
        repo=repo, issue_number=issue_number, title=title, body=body, settings=cfg
    )
    console.print(Markdown(comment_md))
    if post:
        res = post_github_issue_comment(
            repo=repo,
            issue_number=issue_number,
            comment_md=comment_md,
            github_token=cfg.github_token,
        )
        console.print(f"[green]Posted comment:[/] {res.get('html_url')}")


@app.command("watch-issues")
def watch_issues_cmd(
    repo: str = typer.Option("RobertsLab/resources", help="GitHub repo to watch for new issues."),
    since_minutes: int = typer.Option(
        60, help="Only triage open issues created within the last N minutes."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Generate comments locally without posting to GitHub."
    ),
) -> None:
    """Poll GitHub for newly opened issues and post a 'Related Lab Memory' comment."""
    results = watch_and_triage_issues(
        repo=repo,
        since_minutes=since_minutes,
        dry_run=dry_run,
    )
    if not results:
        console.print(f"[dim]No new untriaged issues in {repo} (last {since_minutes}m).[/dim]")
        return
    for item in results:
        status = "DRY-RUN" if item["dry_run"] else f"POSTED -> {item['posted_url']}"
        console.print(f"[bold green]#{item['issue_number']}[/] {item['title']} ({status})")
        if item["dry_run"]:
            console.print(Markdown(item["comment_md"]))
