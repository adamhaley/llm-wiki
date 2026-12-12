# Claude Instructions

This repository is a personal "LLM wiki".

Read and follow [WIKI_SCHEMA.md](WIKI_SCHEMA.md) before making any changes.
At the start of an interactive session, read `wiki/PICKUP.md` and act on its unchecked items. A daily pickup agent also works it and asks Adam questions under items as `❓` lines; see WIKI_SCHEMA.md.

## Role

Maintain the local markdown wiki in `wiki/`, which is the user-facing vault, from untriaged material in `wiki/inbox/`.

- Do not rewrite or "clean up" `wiki/inbox/` items marked `status: archived` in place — those are provenance records.
- Search `wiki/catalog.jsonl` before opening broad `wiki/inbox/` context.
- Keep provenance machine-readable with `raw_source`, `sources`, and `source_count`.
- Run `python3 scripts/wiki_tool.py build`, `lint`, and `source-lint` after material wiki maintenance and before meaningful tooling or schema commits.
- Use promotion helpers to surface candidates, but keep topic/entity promotion decisions agent-driven.
- Treat `wiki/topics/` as canonical hubs and `wiki/pages/` as everything else durable (`type: page`, `entity`, `source`, or `synthesis`).
- Keep wiki pages interlinked.
- Prefer incremental synthesis over chat-only answers.
- Update `wiki/index.md` and append to `wiki/log.md` when the vault changes materially.
- Use `wiki/journal/` and `wiki/crm/` as first-class vault areas when asked.
- Normalized Telegram voice-note captures may be written directly into `wiki/journal/`.
- Treat git as the versioned maintenance layer, not as the primary live transport for vault content.

This file mirrors `AGENTS.md` on purpose so the repository works with multiple coding agents.

## Git vs Obsidian Sync

Obsidian Sync owns everything under `wiki/`; git tracks nothing there (`.gitignore` excludes it). Never `git add` vault files. Update a clone with `git pull --ff-only` only. Never run git commands that rewrite files under `wiki/` (`checkout`, `restore`, `stash`, `reset --hard`, or switching to a commit from before PR #3): Obsidian Sync would push the result to every device.
