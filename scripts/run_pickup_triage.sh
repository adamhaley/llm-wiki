#!/usr/bin/env bash
# Daily triage: works through wiki/PICKUP.md and sweeps wiki/todo.md and the open plans with
# the vault agent. PICKUP items get done, planned or asked about; the to-do and plan sweeps only
# ever shrink the lists (close what the vault shows is done, merge duplicates, ask about the rest). Run by the n8n
# workflow "LLM Wiki Pickup Triage" before the daily digest; see WIKI_SCHEMA.md > Pickup Triage (n8n).
#
# Prints "skip: ..." when there's nothing to do; otherwise the vault agent's output, the open
# to-do and plan counts before and after, and the questions asked today. Exit codes are
# run_vault_agent.sh's (75: it was busy).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PICKUP_MIN_AGE_MINUTES="${PICKUP_MIN_AGE_MINUTES:-10}"
TODO_SWEEP_MAX_QUESTIONS="${TODO_SWEEP_MAX_QUESTIONS:-5}"
# The sweep reads session logs and plans for ~100 items; give it longer than a Telegram task.
export VAULT_AGENT_TIMEOUT="${VAULT_AGENT_TIMEOUT:-25m}"
cd "$REPO_DIR"

for list in wiki/PICKUP.md wiki/todo.md; do
  if [[ -n "$(find "$list" -mmin "-$PICKUP_MIN_AGE_MINUTES" 2>/dev/null)" ]]; then
    echo "skip: $(basename "$list") was edited in the last $PICKUP_MIN_AGE_MINUTES minutes"
    exit 0
  fi
done

# Items waiting on Adam's answer are left alone, so only run when something can move.
movable() {
  python3 scripts/wiki_tool.py pickup --file "$1" |
    python3 -c 'import json, sys; print(sum(1 for i in json.load(sys.stdin) if not i["open_questions"]))'
}
open_todos() {
  python3 scripts/wiki_tool.py pickup --file todo | python3 -c 'import json, sys; print(len(json.load(sys.stdin)))'
}
# Open plans as the digest counts them (planned, ready, in-progress).
open_plans() {
  python3 scripts/wiki_tool.py digest |
    python3 -c 'import json, sys; print(sum(len(p["plans"]) for p in json.load(sys.stdin)["projects"]))'
}
PICKUP_MOVABLE="$(movable pickup)"
TODO_MOVABLE="$(movable todo)"
PLANS_BEFORE="$(open_plans)"
if [[ "$PICKUP_MOVABLE" -eq 0 && "$TODO_MOVABLE" -eq 0 && "$PLANS_BEFORE" -eq 0 ]]; then
  echo "skip: no pickup items, to-dos or open plans to act on"
  exit 0
fi

TODAY="$(date +%Y-%m-%d)"
TODOS_BEFORE="$(open_todos)"
INSTRUCTION="Daily triage, three parts. Do them in order; give parts 2 and 3 the rest of your time."

if [[ "$PICKUP_MOVABLE" -gt 0 ]]; then
  read -r -d '' PART1 <<TRIAGE || true
Part 1: pickup. Work through the unchecked items in wiki/PICKUP.md (see WIKI_SCHEMA.md for the list's conventions). Run python3 scripts/wiki_tool.py pickup to see them with any open questions.

For each unchecked item, in order:
- If it has a ❓ question with no "A:" answer under it, leave it alone: Adam hasn't answered yet.
- If you can finish it entirely inside the vault (wiki/ notes, plans, to-dos), do it, then change "- [ ]" to "- [x]" and add an indented line under it: "  - Done $TODAY by the pickup agent: <what you did, one line>".
- If it needs anything outside the vault (code in a repo, a server, money, sending anything), don't attempt it. Write a plan in the right project's plans/ folder if the item is clear enough, link it in an indented line under the item, and leave the item unchecked. Give the plan status planned, never ready: only Adam sets ready, which hands it to the coding agent.
- If it needs a decision or information only Adam has, leave it unchecked and add one indented line under it: "  - ❓ (agent, $TODAY): <one short, specific question>". One question per item, answerable in a few words from a phone.
- If an "A:" line answers an earlier question, act on the answer as above.
- If an indented plain bullet under a checked item looks like a separate task Adam meant as its own checkbox, ask about it with a ❓ line under the checked item rather than acting on it.

Edit only the items' own lines and the lines under them; keep Adam's wording.
TRIAGE
  INSTRUCTION="$INSTRUCTION

$PART1"
else
  INSTRUCTION="$INSTRUCTION

Part 1: pickup. Nothing to do today; skip it."
fi

if [[ "$TODO_MOVABLE" -gt 0 ]]; then
  read -r -d '' PART2 <<SWEEP || true
Part 2: to-do sweep. Shrink wiki/todo.md. Adam's open to-dos keep growing; this sweep exists to bring the count down, so it must never raise it. Run python3 scripts/wiki_tool.py pickup --file todo to see the open items with any open questions.

Hard rules:
- Never add a to-do, never create a plan or any other note, and never set a plan's status to anything but done. In particular never set ready: that hands a plan to the coding agent, and only Adam does that.
- Never close an item just because it looks old or unimportant. Close it only on evidence in the vault, on Adam's answer, or under the cold prospect rule below.
- Leave alone any item with a ❓ question that has no "A:" answer under it.
- Keep Adam's wording. Edit only the items' own lines and the lines under them (plus a prospect's existing entry, under the cold prospect rule).

For each open item:
- Done already: if a session log (wiki/projects/*/session-logs/), a plan marked done, wiki/todo-archive.md or another note shows the work was finished, close it with python3 scripts/wiki_tool.py todo check --match "<unique substring>" --note "done per <link to the evidence>". If the evidence is a finished plan still marked open, also run python3 scripts/wiki_tool.py plan set-status ... --status done.
- Duplicate: if two items ask for the same thing, keep the clearer one, fold any detail only the other has into the kept item's line, and close the other with --note "merged into: <first words of the kept item>".
- Cold prospect: if the item is about contacting one business or person who hasn't replied or booked (a call, a bounced email, a follow-up), it belongs in the campaign's prospect list, not here. Don't ask about it. Make sure that list, in the project's folder, has the item's details (add any that are missing to the prospect's existing entry), then close the item with --note "cold prospect: kept in <link to the list>". If the prospect isn't in any list, leave the item open. Someone who replied or booked is a real lead: leave their item alone. So is a campaign's own single dated item, e.g. "call batch 1 on 2027-01-05".
- Vault-only and small: if the item can be finished entirely inside wiki/ in a few minutes (no code, server, money, phone or message), do it and close it with a note saying what you did.
- Answered: if an "A:" line answers an earlier question, act on it. Done, drop or similar: close it with --note "Adam: <answer>". Keep: leave the item open and don't ask about it again. Anything else: apply it to the item, editing its line if the answer changes the task.
- Unsure: if an item looks finished, obsolete, past its date or no longer worth doing, but the vault doesn't prove it, add one indented line under it: "  - ❓ (agent, $TODAY): <short question>". Make it answerable in a word or two from a phone, e.g. "Done, drop or keep?". Ask at most $TODO_SWEEP_MAX_QUESTIONS questions in this run; pick the items most likely to close.
- Everything else (real work for Adam or for a coding session): leave it as it is.
SWEEP
  INSTRUCTION="$INSTRUCTION

$PART2"
fi

if [[ "$PLANS_BEFORE" -gt 0 ]]; then
  read -r -d '' PART3 <<PLANS || true
Part 3: plan sweep. Open plans (status planned, ready or in-progress, in wiki/projects/*/plans/ and type: plan pages in wiki/pages/) pile up after the work is finished elsewhere, e.g. a pull request merged in GitHub or a session that never marked the plan done. Run python3 scripts/wiki_tool.py digest to list them.

- Done already: if the plan's own body, a session log, a closed to-do or another note shows all of its work was finished, run python3 scripts/wiki_tool.py plan set-status --project <slug> --plan <the plan's file name without .md> --status done --note "<what shows it, with a link>". If it says the plan has no Status line, run it again without --note. For a plan in wiki/pages/, change its frontmatter status to done.
- Maybe done: if it looks finished but the vault doesn't prove every step, don't change it. List it in your summary (at most 5) so Adam can confirm with "vault mark <plan> done".
- Never set any other status, and never touch a plan's body beyond the Status line. In particular never set ready: that hands a plan to the coding agent, and only Adam does that. A plan that is ready stays ready unless it is already done.
PLANS
  INSTRUCTION="$INSTRUCTION

$PART3"
fi

INSTRUCTION="$INSTRUCTION

Your summary: one line per pickup item you touched, then one line per to-do you closed or merged (first few words and why), then one line per plan you marked done, then up to 5 plans that may be done, then the number of questions you asked."

STATUS=0
"$SCRIPT_DIR/run_vault_agent.sh" "$(printf "%s" "$INSTRUCTION" | base64 | tr -d '\n')" || STATUS=$?

printf "\nOpen to-dos: %s -> %s\nOpen plans: %s -> %s\n" "$TODOS_BEFORE" "$(open_todos)" "$PLANS_BEFORE" "$(open_plans)"

QUESTIONS="$(for list in pickup todo; do python3 scripts/wiki_tool.py pickup --file "$list"; done | TODAY="$TODAY" python3 -c '
import json, os, sys
for line in sys.stdin:
    for item in json.loads(line):
        for q in item["open_questions"]:
            if q["asked"] == os.environ["TODAY"]:
                print("❓ " + q["question"] + "\n   (" + item["text"][:80] + ")")')"
if [[ -n "$QUESTIONS" ]]; then
  printf "\nQuestions for you (answer with an \"A:\" line under them in PICKUP.md or todo.md, or send vault answer ...):\n%s\n" "$QUESTIONS"
fi
exit "$STATUS"
