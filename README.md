# Roberts Lab Memory Bot

An open-science institutional memory bot for the UW SAFS Roberts Lab, hosted on `raven`.

Built around **Anthropic Contextual Retrieval** (Batch API + Prompt Caching), **Postgres + `pgvector` hybrid search** (BM25 full-text + local `BAAI/bge-base-en-v1.5` embeddings), an **agentic Claude query loop** with strict date/URL citations, an **MCP server** for Claude Code / Claude Desktop, and **GitHub Issue auto-triage**.

---

## Current Knowledge Base

All indexed sources are defined in **[sources.yaml](sources.yaml)** (the single source of truth). Currently indexed:

| Repository | Type | What Is Indexed | GitHub Issues? |
| :--- | :--- | :--- | :--- |
| **[RobertsLab/resources](https://github.com/RobertsLab/resources)** | Lab Handbook | `docs/**/*.md`, `docs/**/*.qmd`, `README.md` (protocols, onboarding, `klone`/`raven`/`gannet` docs) | **Yes** (issues + comments) |
| **[RobertsLab/sams-notebook](https://github.com/RobertsLab/sams-notebook)** | Lab Notebook | `posts/**/*.qmd`, `posts/**/*.md`, `_posts/**/*.md`, `README.md` | No |
| **[RobertsLab/tusk](https://robertslab.github.io/tusk/)** | Lab Reference / Modules | `**/*.qmd`, `**/*.md` | No |
| **[RobertsLab/current-findings](https://robertslab.github.io/current-findings)** | Research Reports | `**/*.qmd`, `**/*.md`, `**/*.Rmd` | No |
| **[sr320/framework-sentinel](https://sr320.github.io/framework-sentinel/)** | Project Docs | `**/*.qmd`, `**/*.md` | No |
| **[sr320/conditioning-atlas](https://sr320.github.io/conditioning-atlas/)** | Project Docs | `**/*.qmd`, `**/*.md` | No |
| **[sr320/project-cpg-me](https://sr320.github.io/project-cpg-me/)** | Project Docs | `**/*.qmd`, `**/*.md` | No |

To inspect live document counts and date ranges currently in Postgres on `raven`:
```bash
sudo /snap/bin/docker compose exec bot lab-memory stats
```

> **Updated automatically:** A nightly 2:00 AM cron job on `raven` pulls the latest commits and newly updated GitHub issues, skipping unchanged files via SHA-256 hash.

---

## How to Add New Knowledge Sources

Because `sources.yaml` is bind-mounted into the container on `raven`, **you do not need to rebuild Docker** to add new repos or lab notebooks.

### 1. Edit `sources.yaml`
Add an entry under `repos:` in [sources.yaml](sources.yaml):

**Example — adding a RobertsLab project repository:**
```yaml
  - repo: RobertsLab/project-lake-trout
    source_type: repo_doc
    branch: main                          # check whether default branch is main or master
    include_globs: ["**/*.md", "**/*.qmd", "**/*.Rmd"]
    exclude_globs: ["**/_site/**", "**/*_files/**", "**/*_cache/**"]
    ingest_issues: true                   # set true to also index GitHub Issues & comments
```

**Example — adding a lab member's Quarto notebook:**
```yaml
  - repo: <github-username>/<notebook-repo>
    source_type: notebook
    branch: main
    default_author: "Lab Member Name"
    include_globs: ["posts/**/*.qmd", "posts/**/*.md", "_posts/**/*.md", "README.md"]
    exclude_globs: ["**/_site/**", "**/docs/**"]
    ingest_issues: false
```

### 2. Push, pull on `raven`, and backfill via Batch API
```bash
# On raven:
cd /home/shared/16TB_HDD_01/sr320/github/lab-memory-bot
git pull
nohup sudo /snap/bin/docker compose exec -T bot lab-memory ingest --batch > ingest-backfill.log 2>&1 &
tail -f ingest-backfill.log
```
Already-indexed documents are automatically skipped; only the newly added repos are contextualized and embedded. Going forward, the nightly 2:00 AM cron job will keep them synced automatically.

---

## Quick Start on `raven`

### 1. Clone & configure
```bash
git clone https://github.com/RobertsLab/lab-memory-bot.git
cd lab-memory-bot
cp .env.example .env
# Edit .env: set ANTHROPIC_API_KEY, GITHUB_TOKEN, POSTGRES_PASSWORD, LAB_MEMORY_API_KEY
```

### 2. Start Postgres (`pgvector`) + Bot API
```bash
sudo /snap/bin/docker compose up -d --build
curl http://127.0.0.1:8088/health   # {"status":"ok"}
```

### 3. Ingest & test from CLI
```bash
# Quick smoke test (5 docs per source)
sudo /snap/bin/docker compose exec bot lab-memory ingest --limit 5

# Full backfill via Anthropic Batch API
nohup sudo /snap/bin/docker compose exec -T bot lab-memory ingest --batch > ingest-backfill.log 2>&1 &

# Ask a question
sudo /snap/bin/docker compose exec bot lab-memory ask "How do I submit a SLURM job on klone?"
```

---

## Scheduled Automation on `raven` (`sudo crontab -e`)

```cron
# Nightly 2:00 AM incremental sync of sources.yaml repos & issues
0 2 * * * /usr/bin/flock -n /tmp/lab-memory-ingest.lock /bin/bash -c 'cd /home/shared/16TB_HDD_01/sr320/github/lab-memory-bot && echo "=== $(date) ===" >> ingest-nightly.log && /snap/bin/docker compose exec -T bot lab-memory ingest >> ingest-nightly.log 2>&1'

# Every 5 minutes: auto-triage newly opened RobertsLab/resources issues with "Related Lab Memory"
*/5 * * * * /usr/bin/flock -n /tmp/lab-memory-triage.lock /bin/bash -c 'cd /home/shared/16TB_HDD_01/sr320/github/lab-memory-bot && /snap/bin/docker compose exec -T bot lab-memory watch-issues --repo RobertsLab/resources --since-minutes 60 >> triage.log 2>&1'
```

*(You can also dry-run issue triage without posting to GitHub: `sudo /snap/bin/docker compose exec bot lab-memory watch-issues --since-minutes 10080 --dry-run`.)*

---

## Connect as an MCP Server (Claude Code / Claude Desktop)

With a scoped `sudoers.d` rule on `raven` for `lab-memory mcp` and SSH key auth from your laptop:

**Claude Code (global across all projects):**
```bash
claude mcp add --scope user roberts-lab-memory -- \
  ssh <user>@raven.fish.washington.edu \
  sudo /snap/bin/docker compose -f /home/shared/16TB_HDD_01/sr320/github/lab-memory-bot/docker-compose.yml exec -i bot lab-memory mcp
```

**Available MCP tools:**
- `search_lab_memory(query, top_k, source_key, source_type, server, after_date)`
- `read_lab_document(document_id)`
- `list_recent_lab_docs(source_key, source_type, limit)`
- `ask_roberts_lab(question)`
