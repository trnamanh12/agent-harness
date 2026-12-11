---
name: topic-research
triggers: research, topic, investigate, compare, web, summarize
description: Structured workflow for researching a topic via web_search, fetch_url, and write_file with inline citations.
---

# Topic Research Workflow

1. Call `search_tools` with `"web"` or `""` to activate `web_search`, `fetch_url`, and `write_file`.
2. Run 2-4 focused `web_search` queries (in parallel when distinct) to gather primary sources and key perspectives.
3. Call `fetch_url` on the highest-signal source URLs when snippets are insufficient to verify claims.
4. Synthesize findings with clear headings and inline source URLs. If requested or helpful, save the report to a markdown file in `--cwd` using `write_file`.
5. Do not run `pytest` or `ruff` unless the task modifies code.
