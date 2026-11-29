#!/usr/bin/env bash
# Forced command for the GitHub Actions deploy key on the vault host (ahmedia.ai droplet).
# In ~ahmedia/.ssh/authorized_keys:
#   restrict,command="/home/ahmedia/obsidian-vaults/llm-wiki/scripts/deploy.sh" ssh-ed25519 AAAA... llm-wiki-deploy
# Whatever the workflow sends, this only fast-forwards the droplet's checkout to origin/main,
# so n8n workflows run current scripts without pulling themselves. wiki/ is git-ignored
# (Obsidian Sync owns it), so this never touches vault content.
set -euo pipefail
cd "$HOME/obsidian-vaults/llm-wiki"
git fetch -q origin main
# Refuse a wiki_tool.py that doesn't compile: n8n workflows call it on every run.
git show origin/main:scripts/wiki_tool.py | python3 -c 'import sys; compile(sys.stdin.read(), "wiki_tool.py", "exec")'
git merge -q --ff-only origin/main
git log -1 --format='deployed %h %s'
