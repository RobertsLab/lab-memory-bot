# Roberts Lab Memory Bot (Phase 1 — `raven` Deployment)

An open-science institutional memory bot for the UW SAFS Roberts Lab (`RobertsLab/resources`, `RobertsLab/sams-notebook`, and expandable to all `RobertsLab` repos).

Built around **Anthropic Contextual Retrieval** (Batch API + Prompt Caching), **Postgres + `pgvector` hybrid search** (BM25 full-text + local `BAAI/bge-base-en-v1.5` embeddings), an **agentic Claude query loop** with strict date/URL citations, an **MCP server** for Claude Code/IDEs, and a **GitHub Issue auto-triage workflow**.

---

## Quick Start on `raven`

### 1. Clone & configure
```bash
git clone <your-repo-url> lab-memory-bot
cd lab-memory-bot
cp .env.example .env
# Edit .env and set ANTHROPIC_API_KEY, GITHUB_TOKEN, POSTGRES_PASSWORD, LAB_MEMORY_API_KEY
```

### 2. Start Postgres (`pgvector`) + Bot API
```bash
docker compose up -d --build
```

Verify health:
```bash
curl http://127.0.0.1:8088/health
# {"status":"ok"}
```

### 3. Run initial ingestion

**Smoke test first** (5 docs per source, synchronous prompt-cached enrichment):
```bash
docker compose exec bot lab-memory ingest --limit 5
```

**Full Phase 1 backfill** (`RobertsLab/resources` handbook + issues + `RobertsLab/sams-notebook`) using the **Anthropic Batch API**:
```bash
docker compose exec bot lab-memory ingest --batch
```

Check index stats:
```bash
docker compose exec bot lab-memory stats
```

### 4. Ask a question from the CLI
```bash
docker compose exec bot lab-memory ask "What Bismark settings and Klone SLURM parameters did we use for Pacific oyster WGBS?"
```

---

## Nightly Incremental Sync on `raven`

Add a single cron entry on `raven` (`crontab -e`) so new notebook posts and GitHub issues are indexed automatically every night at 2:00 AM (unchanged files are skipped via SHA-256 hash):

```cron
0 2 * * * cd /path/to/lab-memory-bot && docker compose exec -T bot lab-memory ingest >> /var/log/lab-memory-ingest.log 2>&1
```

---

## Connect as an MCP Server (Claude Code / IDE)

Lab members SSH'd into `raven` (or running locally with a tunnel to `raven`'s Postgres) can register the MCP server so their coding agent can search `RobertsLab` memory directly:

```json
{
  "mcpServers": {
    "roberts-lab-memory": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/lab-memory-bot/docker-compose.yml", "exec", "-i", "bot", "lab-memory", "mcp"]
    }
  }
}
```

Available MCP tools:
- `search_lab_memory(query, top_k, source_key, source_type, server, after_date)`
- `read_lab_document(document_id)`
- `list_recent_lab_docs(source_key, source_type, limit)`
- `ask_roberts_lab(question)`

---

## GitHub Issue Auto-Triage (`RobertsLab/resources`)

Copy [.github/workflows/issue-triage.yml](.github/workflows/issue-triage.yml) into `RobertsLab/resources/.github/workflows/` and set two repository secrets:
- `LAB_MEMORY_URL`: Public HTTPS endpoint reaching `raven:8088` (e.g., via UW reverse proxy or Tailscale Funnel)
- `LAB_MEMORY_API_KEY`: Matches `LAB_MEMORY_API_KEY` in `raven`'s `.env`

Whenever a new Issue is opened, the bot posts a collapsed **"Related Lab Memory"** comment linking the closest past issues, notebook entries, and handbook pages.

---

## Adding More Repos (Phase 2 Ready)

Edit [sources.yaml](sources.yaml) to add student Quarto notebooks or active project repos (`RobertsLab/project-lake-trout`, `RobertsLab/manchester-hardening`, etc.) and re-run `lab-memory ingest --batch`.
