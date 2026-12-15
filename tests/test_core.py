"""Unit tests for Roberts Lab Memory Bot Phase 1."""

from datetime import date
from pathlib import Path

from lab_memory.agent.retrieval import compute_rrf_scores
from lab_memory.ingest.chunker import chunk_markdown, parse_markdown_document
from lab_memory.ingest.github_sync import load_sources_config


def test_parse_quarto_frontmatter_and_fallback_date():
    doc = """---
title: "Bismark Alignment on Klone"
author: Sam White
date: 2025-03-14
categories: [epigenetics, klone]
---

# Ignored H1 because frontmatter has title

Some content about *Crassostrea gigas*.
"""
    parsed = parse_markdown_document(doc, fallback_path="posts/2025/2025-03-14-bismark/index.qmd")
    assert parsed.title == "Bismark Alignment on Klone"
    assert parsed.author == "Sam White"
    assert parsed.doc_date == date(2025, 3, 14)
    assert "epigenetics" in parsed.frontmatter["categories"]


def test_parse_date_from_path_when_no_frontmatter():
    doc = "# RNA Extraction Notes\n\nExtracted 12 oyster samples on raven."
    parsed = parse_markdown_document(
        doc,
        fallback_path="_posts/2024-11-02-rna-extraction.md",
        default_author="Sam White",
    )
    assert parsed.title == "RNA Extraction Notes"
    assert parsed.author == "Sam White"
    assert parsed.doc_date == date(2024, 11, 2)


def test_chunk_markdown_preserves_code_block_comments():
    md = """# Pipeline

## SLURM Script

```bash
#!/bin/bash
#SBATCH --account=srlab
# This comment is NOT a markdown heading
bismark --genome /gscratch/srlab/genomes reads.fq
```

## Results

Mapping efficiency was 64.2%.
"""
    chunks = chunk_markdown(md, target_chars=1200)
    assert len(chunks) == 2
    assert chunks[0].heading_path == "Pipeline > SLURM Script"
    assert "#SBATCH --account=srlab" in chunks[0].chunk_text
    assert chunks[1].heading_path == "Pipeline > Results"


def test_rrf_fusion_boosts_items_in_both_lists():
    fts = [10, 20, 30]
    vec = [20, 40, 10]
    scores = compute_rrf_scores(fts, vec, k=60)
    # 10 and 20 appear in both lists so they must outrank 30 and 40
    assert scores[20] > scores[30]
    assert scores[10] > scores[40]


def test_sources_yaml_valid():
    cfg_path = Path(__file__).resolve().parents[1] / "sources.yaml"
    repos = load_sources_config(cfg_path)
    repo_names = {r.repo for r in repos}
    assert "RobertsLab/resources" in repo_names
    assert "RobertsLab/sams-notebook" in repo_names


def test_slack_mrkdwn_and_mention_strip():
    from lab_memory.slack_bot import markdown_to_slack_mrkdwn, strip_bot_mention

    assert strip_bot_mention("<@U0123ABCD> How do I use klone?") == "How do I use klone?"
    md = "## Answer\nSee **Klone Guide** at [Handbook](https://robertslab.github.io/resources)."
    out = markdown_to_slack_mrkdwn(md)
    assert "*Answer*" in out
    assert "*Klone Guide*" in out
    assert "<https://robertslab.github.io/resources|Handbook>" in out


def test_glob_matches_zero_or_more_directories():
    from lab_memory.ingest.github_sync import _matches_any

    patterns = ["docs/**/*.md", "docs/**/*.qmd", "README.md"]
    assert _matches_any("docs/Computing-Hardware.md", patterns)
    assert _matches_any("docs/sub/nested/Page.md", patterns)
    assert _matches_any("README.md", patterns)
    assert not _matches_any("other/Computing-Hardware.md", patterns)
