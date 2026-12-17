"""Slack Socket Mode bot for genefish.slack.com (no public port needed on raven)."""

from __future__ import annotations

import logging
import re

from slack_bolt import App
from slack_bolt.adapter.socket_mode.websocket_client import SocketModeHandler

from lab_memory.agent.query_agent import ask_lab_memory
from lab_memory.config import Settings, get_settings

logger = logging.getLogger(__name__)

MENTION_RE = re.compile(r"<@[A-Z0-9]+>\s*")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\)]+)\)")
MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)


def strip_bot_mention(text: str) -> str:
    return MENTION_RE.sub("", text or "").strip()


def markdown_to_slack_mrkdwn(text: str) -> str:
    """Convert standard Markdown links/bold/headings into Slack mrkdwn."""
    out = MD_LINK_RE.sub(r"<\2|\1>", text)
    out = MD_HEADING_RE.sub(r"*\1*", out)
    out = MD_BOLD_RE.sub(r"*\1*", out)
    return out


def _split_slack_message(text: str, max_len: int = 3800) -> list[str]:
    if len(text) <= max_len:
        return [text]
    parts: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        cut = remaining.rfind("\n\n", 0, max_len)
        if cut == -1:
            cut = remaining.rfind("\n", 0, max_len)
        if cut == -1:
            cut = max_len
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def _handle_question(question: str, *, channel: str, thread_ts: str, client, cfg: Settings) -> None:
    if not question:
        client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text="Ask me anything about Roberts Lab protocols, `klone`/`raven`/`gannet`, `sams-notebook`, or `RobertsLab/resources`!",
        )
        return

    placeholder = client.chat_postMessage(
        channel=channel,
        thread_ts=thread_ts,
        text=":mag: Searching Roberts Lab memory...",
    )
    placeholder_ts = placeholder["ts"]

    try:
        resp = ask_lab_memory(question, settings=cfg, interface="slack")
        formatted = markdown_to_slack_mrkdwn(resp.answer)
        footer = f"\n\n_Roberts Lab Memory Bot · {resp.tool_calls} lookups · {resp.latency_ms / 1000:.1f}s_"
        chunks = _split_slack_message(formatted + footer)

        client.chat_update(channel=channel, ts=placeholder_ts, text=chunks[0])
        for extra in chunks[1:]:
            client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=extra)
    except Exception as exc:
        logger.exception("Error answering Slack question")
        client.chat_update(
            channel=channel,
            ts=placeholder_ts,
            text=f":warning: Sorry, I hit an error searching lab memory: `{type(exc).__name__}: {exc}`",
        )


def run_slack_bot(settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    if not cfg.slack_bot_token or not cfg.slack_app_token:
        raise RuntimeError(
            "Both SLACK_BOT_TOKEN (xoxb-...) and SLACK_APP_TOKEN (xapp-...) must be set in .env"
        )

    app = App(token=cfg.slack_bot_token)

    @app.event("app_mention")
    def on_mention(event, client) -> None:
        question = strip_bot_mention(event.get("text", ""))
        thread_ts = event.get("thread_ts") or event["ts"]
        _handle_question(
            question,
            channel=event["channel"],
            thread_ts=thread_ts,
            client=client,
            cfg=cfg,
        )

    @app.event("message")
    def on_dm(event, client) -> None:
        # Only respond to direct messages from humans (ignore bot messages & edits)
        if event.get("channel_type") != "im":
            return
        if event.get("bot_id") or event.get("subtype"):
            return
        question = (event.get("text") or "").strip()
        thread_ts = event.get("thread_ts") or event["ts"]
        _handle_question(
            question,
            channel=event["channel"],
            thread_ts=thread_ts,
            client=client,
            cfg=cfg,
        )

    handler = SocketModeHandler(app, cfg.slack_app_token, ping_interval=15)
    handler.start()
