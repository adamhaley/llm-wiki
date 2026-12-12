#!/usr/bin/env bash
# Daily pickup triage: works through wiki/PICKUP.md with the vault agent, doing what it can
# and asking about the rest. Run by the n8n workflow "LLM Wiki Pickup Triage" before the daily
# digest; see WIKI_SCHEMA.md > Pickup Triage (n8n).
#
# Prints "skip: ..." when there's nothing to do; otherwise the vault agent's output followed
# by the questions asked today. Exit codes are run_vault_agent.sh's (75: it was busy).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PICKUP_MIN_AGE_MINUTES="${PICKUP_MIN_AGE_MINUTES:-10}"
cd "$REPO_DIR"

if [[ -n "$(find wiki/PICKUP.md -mmin "-$PICKUP_MIN_AGE_MINUTES" 2>/dev/null)" ]]; then
  echo "skip: PICKUP.md was edited in the last $PICKUP_MIN_AGE_MINUTES minutes"
  exit 0
fi

# Items waiting on Adam's answer are left alone, so only run when something can move.
ACTIONABLE="$(python3 scripts/wiki_tool.py pickup |
  python3 -c 'import json, sys; print(sum(1 for i in json.load(sys.stdin) if not i["open_questions"]))')"
if [[ "$ACTIONABLE" -eq 0 ]]; then
  echo "skip: no pickup items to act on"
  exit 0
fi

TODAY="$(date +%Y-%m-%d)"
read -r -d '' INSTRUCTION <<TRIAGE || true
Daily pickup triage. Work through the unchecked items in wiki/PICKUP.md (see WIKI_SCHEMA.md for the list's conventions). Run python3 scripts/wiki_tool.py pickup to see them with any open questions.

For each unchecked item, in order:
- If it has a ❓ question with no "A:" answer under it, leave it alone: Adam hasn't answered yet.
- If you can finish it entirely inside the vault (wiki/ notes, plans, to-dos), do it, then change "- [ ]" to "- [x]" and add an indented line under it: "  - Done $TODAY by the pickup agent: <what you did, one line>".
- If it needs anything outside the vault (code in a repo, a server, money, sending anything), don't attempt it. Write a plan in the right project's plans/ folder if the item is clear enough, link it in an indented line under the item, and leave the item unchecked.
- If it needs a decision or information only Adam has, leave it unchecked and add one indented line under it: "  - ❓ (agent, $TODAY): <one short, specific question>". One question per item, answerable in a few words from a phone.
- If an "A:" line answers an earlier question, act on the answer as above.
- If an indented plain bullet under a checked item looks like a separate task Adam meant as its own checkbox, ask about it with a ❓ line under the checked item rather than acting on it.

Edit only the items' own lines and the lines under them; keep Adam's wording. Your summary: one line per item you touched.
TRIAGE

STATUS=0
"$SCRIPT_DIR/run_vault_agent.sh" "$(printf "%s" "$INSTRUCTION" | base64 | tr -d '\n')" || STATUS=$?

QUESTIONS="$(python3 scripts/wiki_tool.py pickup | TODAY="$TODAY" python3 -c '
import json, os, sys
for item in json.load(sys.stdin):
    for q in item["open_questions"]:
        if q["asked"] == os.environ["TODAY"]:
            print("❓ " + q["question"] + "\n   (" + item["text"][:80] + ")")')"
if [[ -n "$QUESTIONS" ]]; then
  printf "\nQuestions for you (answer with an \"A:\" line under them in PICKUP.md, or send vault answer ...):\n%s\n" "$QUESTIONS"
fi
exit "$STATUS"
