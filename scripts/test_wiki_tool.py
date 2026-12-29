#!/usr/bin/env python3
"""Tests for the agent-facing todo/plan editing commands in wiki_tool.py."""

from __future__ import annotations

import sys
import json
import base64
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wiki_tool  # noqa: E402

TODO = """---
title: Todo
type: todo
updated: 2020-01-01
---

# Todo

- [ ] alpha: first thing
- [x] beta: already done
- [ ] alpha: second thing
- [ ] loose item without a project
"""

PLAN = """---
title: Some plan
type: plan
status: planned
created: 2020-01-01
updated: 2020-01-01
tags:
  - x
---

# Some plan

**Status:** Not started.

Body text that must not change.
"""


class WikiToolEditTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.wiki = root / "wiki"
        (self.wiki / "projects" / "demo" / "plans").mkdir(parents=True)
        self.todo = self.wiki / "todo.md"
        self.todo_archive = self.wiki / "todo-archive.md"
        self.todo.write_text(TODO, encoding="utf-8")
        self.plan = self.wiki / "projects" / "demo" / "plans" / "2020-01-01.md"
        self.plan.write_text(PLAN, encoding="utf-8")
        for name, value in {"ROOT": root, "WIKI_DIR": self.wiki, "TODO_PATH": self.todo, "TODO_ARCHIVE_PATH": self.todo_archive}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str) -> int:
        args = wiki_tool.build_parser().parse_args(list(argv))
        return args.func(args)

    def test_todo_add_lands_after_the_last_item_for_the_same_project(self) -> None:
        self.run_cli("todo", "add", "--text", "alpha: third thing")
        lines = self.todo.read_text().split("\n")
        self.assertEqual(lines[lines.index("- [ ] alpha: second thing") + 1], "- [ ] alpha: third thing")

    def test_todo_add_for_a_new_project_goes_after_the_last_item(self) -> None:
        self.run_cli("todo", "add", "--text", "gamma: brand new")
        self.assertIn("- [ ] loose item without a project\n- [ ] gamma: brand new", self.todo.read_text())

    def test_todo_add_rejects_an_identical_item(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("todo", "add", "--text", "beta: already done")

    def test_todo_add_bumps_the_updated_date(self) -> None:
        self.run_cli("todo", "add", "--text", "gamma: x")
        self.assertIn(f"updated: {wiki_tool.TODAY}", self.todo.read_text())

    def test_todo_check_ticks_exactly_one_item_and_appends_the_note(self) -> None:
        self.run_cli("todo", "check", "--match", "first thing", "--note", "shipped")
        self.assertIn(f"- [x] alpha: first thing — shipped — completed: {wiki_tool.TODAY}", self.todo.read_text())

    def test_todo_archive_moves_only_completed_items_at_least_seven_days_old(self) -> None:
        as_of = date(2026, 10, 11)
        text = TODO + "- [x] old — completed: 2026-10-04\n- [x] recent — completed: 2026-10-05\n"

        remaining, archived, newly_dated = wiki_tool.archive_todo_items(text, as_of)

        self.assertEqual(archived, ["- [x] old — completed: 2026-10-04"])
        self.assertIn("- [x] recent — completed: 2026-10-05", remaining)
        self.assertIn("- [x] beta: already done — completed by: 2026-10-11", remaining)
        self.assertIn("- [ ] alpha: first thing", remaining)
        self.assertEqual(newly_dated, 1)

    def test_todo_archive_moves_undated_completed_items_only_when_requested(self) -> None:
        remaining, archived, newly_dated = wiki_tool.archive_todo_items(TODO, date(2026, 10, 11), include_undated=True)

        self.assertEqual(archived, ["- [x] beta: already done"])
        self.assertIn("- [ ] alpha: first thing", remaining)
        self.assertEqual(newly_dated, 0)

    def test_todo_archive_keeps_manually_checked_item_for_seven_days_after_first_seen(self) -> None:
        first_sweep, archived, _ = wiki_tool.archive_todo_items(TODO, date(2026, 10, 11))
        next_sweep, archived_next, _ = wiki_tool.archive_todo_items(first_sweep, date(2026, 10, 18))

        self.assertEqual(archived, [])
        self.assertEqual(archived_next, ["- [x] beta: already done — completed by: 2026-10-11"])
        self.assertIn("- [ ] alpha: first thing", next_sweep)

    def test_todo_add_keeps_an_items_question_attached_to_it(self) -> None:
        text = self.todo.read_text().replace(
            "- [ ] alpha: second thing\n",
            "- [ ] alpha: second thing\n  - ❓ (agent, 2020-01-01): Still needed?\n  - A: yes\n")
        self.todo.write_text(text, encoding="utf-8")
        self.run_cli("todo", "add", "--text", "alpha: third thing")
        self.assertIn("  - ❓ (agent, 2020-01-01): Still needed?\n  - A: yes\n- [ ] alpha: third thing",
                      self.todo.read_text())

    def test_todo_archive_moves_an_items_indented_lines_with_it(self) -> None:
        text = (TODO + "- [x] old — completed: 2026-10-04\n  - ❓ (agent, 2026-10-01): Done?\n  - A: yes\n"
                "- [ ] open\n  - ❓ (agent, 2026-10-10): Which repo?\n")

        remaining, archived, _ = wiki_tool.archive_todo_items(text, date(2026, 10, 11))

        self.assertEqual(archived, ["- [x] old — completed: 2026-10-04\n  - ❓ (agent, 2026-10-01): Done?\n  - A: yes"])
        self.assertIn("- [ ] open\n  - ❓ (agent, 2026-10-10): Which repo?", remaining)
        self.assertNotIn("Done?", remaining)

    def test_digest_lists_todo_questions_after_pickup_questions(self) -> None:
        (self.wiki / "PICKUP.md").write_text("- [ ] p\n  - ❓ (agent, 2020-01-02): P?\n", encoding="utf-8")
        self.todo.write_text(self.todo.read_text().replace(
            "- [ ] alpha: first thing\n", "- [ ] alpha: first thing\n  - ❓ (agent, 2020-01-03): T?\n"), encoding="utf-8")

        questions = wiki_tool.digest_data(date(2020, 1, 4))["pickup_questions"]

        self.assertEqual([(q["item"], q["question"]) for q in questions], [("p", "P?"), ("alpha: first thing", "T?")])

    def test_todo_archive_command_preserves_open_items_and_original_completed_text(self) -> None:
        self.run_cli("todo", "archive", "--include-undated")

        self.assertNotIn("- [x] beta: already done", self.todo.read_text())
        self.assertIn("- [ ] alpha: first thing", self.todo.read_text())
        self.assertIn("## Archived " + wiki_tool.TODAY, self.todo_archive.read_text())
        self.assertIn("- [x] beta: already done", self.todo_archive.read_text())

    def test_todo_check_refuses_an_ambiguous_match(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("todo", "check", "--match", "alpha:")

    def test_todo_check_refuses_when_nothing_matches(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("todo", "check", "--match", "does not exist")

    def test_todo_check_ignores_already_checked_items(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("todo", "check", "--match", "already done")

    def test_failed_edit_leaves_the_file_untouched(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("todo", "check", "--match", "alpha:")
        self.assertEqual(self.todo.read_text(), TODO)

    def test_plan_set_status_updates_frontmatter_only(self) -> None:
        self.run_cli("plan", "set-status", "--project", "demo", "--date", "2020-01-01", "--status", "done")
        expected = PLAN.replace("status: planned", "status: done").replace(
            "updated: 2020-01-01", f"updated: {wiki_tool.TODAY}"
        )
        self.assertEqual(self.plan.read_text(), expected)

    def test_plan_set_status_note_replaces_the_body_status_line(self) -> None:
        self.run_cli(
            "plan", "set-status", "--project", "demo", "--date", "2020-01-01",
            "--status", "in-progress", "--note", "Started.",
        )
        self.assertIn("**Status:** Started.\n\nBody text that must not change.", self.plan.read_text())

    def tick(self, *items: str) -> None:
        encoded = base64.b64encode(json.dumps(items).encode()).decode()
        self.run_cli("plan", "set-status", "--project", "demo", "--date", "2020-01-01",
                     "--status", "planned", "--tick-b64", encoded)

    def test_plan_set_status_ticks_exactly_the_named_items(self) -> None:
        steps = "- [ ] One → first\n      line two\n- [ ] One\n1. [ ] Numbered\n- [x] Old\n"
        self.plan.write_text(PLAN + steps, encoding="utf-8")
        self.tick("One → first line two", "Numbered", "Old")
        expected = PLAN.replace("updated: 2020-01-01", f"updated: {wiki_tool.TODAY}") + (
            "- [x] One → first\n      line two\n- [ ] One\n1. [x] Numbered\n- [x] Old\n")
        self.assertEqual(self.plan.read_text(encoding="utf-8"), expected)

    def test_plan_items_not_found_exactly_once_stay_open_and_the_status_still_changes(self) -> None:
        self.plan.write_text(PLAN.replace("status: planned", "status: in-progress") + "- [ ] Same\n- [ ] Same\n",
                             encoding="utf-8")
        self.tick("Same", "Reworded")
        self.assertNotIn("[x]", self.plan.read_text())
        self.assertIn("status: planned", self.plan.read_text())

    def test_plan_tick_rejects_bad_input_and_leaves_the_file_untouched(self) -> None:
        for encoded in ("not base64!", base64.b64encode(b'"text"').decode()):
            with self.assertRaises(wiki_tool.WikiError):
                self.run_cli("plan", "set-status", "--project", "demo", "--date", "2020-01-01",
                             "--status", "done", "--tick-b64", encoded)
        self.assertEqual(self.plan.read_text(), PLAN)

    def test_plan_set_status_rejects_an_unknown_status(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            wiki_tool.set_plan_status(PLAN, "finished", None)

    def test_plan_set_status_rejects_a_missing_plan(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("plan", "set-status", "--project", "demo", "--date", "1999-01-01", "--status", "done")


class OrphanCandidatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.wiki = root / "wiki"
        (self.wiki / "pages").mkdir(parents=True)
        for name, value in {"ROOT": root, "WIKI_DIR": self.wiki}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_page(self, slug: str, body: str) -> None:
        (self.wiki / "pages" / f"{slug}.md").write_text(f"---\ntitle: {slug}\ntype: page\n---\n\n{body}\n", encoding="utf-8")

    def test_a_wikilink_counts_as_an_inbound_link(self) -> None:
        self.write_page("target", "Nothing links out from here.")
        self.write_page("source", "See [[Target|the target page]].")
        orphans = {orphan["path"] for orphan in wiki_tool.orphan_candidates()}
        self.assertNotIn("wiki/pages/target.md", orphans)

    def test_a_link_from_a_project_session_log_counts_as_inbound(self) -> None:
        self.write_page("target", "Nothing links out from here.")
        log_dir = self.wiki / "projects" / "demo" / "session-logs"
        log_dir.mkdir(parents=True)
        (log_dir / "2020-01-01.md").write_text("- Wrote [[target]].\n", encoding="utf-8")
        orphans = {orphan["path"] for orphan in wiki_tool.orphan_candidates()}
        self.assertNotIn("wiki/pages/target.md", orphans)


class CrossLinkCandidatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.wiki = root / "wiki"
        (self.wiki / "pages").mkdir(parents=True)
        for name, value in {"ROOT": root, "WIKI_DIR": self.wiki}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.write_page("widget-guide", "Widget Guide", "Target page.")

    def write_page(self, slug: str, title: str, body: str) -> None:
        (self.wiki / "pages" / f"{slug}.md").write_text(f"---\ntitle: {title}\ntype: page\n---\n\n{body}\n", encoding="utf-8")

    def sources(self) -> set[str]:
        return {candidate["source"] for candidate in wiki_tool.cross_link_candidates()}

    def test_a_mention_without_a_link_is_a_candidate(self) -> None:
        self.write_page("plain", "Plain", "Read the Widget Guide today.")
        self.assertEqual(self.sources(), {"wiki/pages/plain.md"})

    def test_a_note_already_linking_to_the_target_is_skipped(self) -> None:
        self.write_page("by-path", "By Path", "Read the Widget Guide ([guide](widget-guide.md)).")
        self.write_page("by-name", "By Name", "Read the Widget Guide, see [[widget-guide]].")
        self.assertEqual(self.sources(), set())


class DeadLinkCandidatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.wiki = root / "wiki"
        (self.wiki / "pages").mkdir(parents=True)
        (self.wiki / "inbox").mkdir()
        for name, value in {"ROOT": root, "WIKI_DIR": self.wiki}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_percent_encoded_link_to_an_existing_file_is_not_dead(self) -> None:
        (self.wiki / "inbox" / "My Clip.md").write_text("clip\n", encoding="utf-8")
        (self.wiki / "pages" / "source.md").write_text(
            "---\ntitle: source\ntype: page\n---\n\n[x](../inbox/My%20Clip.md) and [y](../inbox/Missing%20Clip.md)\n",
            encoding="utf-8",
        )
        targets = [result["target"] for result in wiki_tool.dead_link_candidates()]
        self.assertEqual(targets, ["../inbox/Missing Clip.md"])


class ContentPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.wiki = root / "wiki"
        for folder in wiki_tool.CONTENT_DIRS.values():
            (self.wiki / folder).mkdir(parents=True)
        for name, value in {"ROOT": root, "WIKI_DIR": self.wiki}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str) -> int:
        args = wiki_tool.build_parser().parse_args(list(argv))
        return args.func(args)

    def frontmatter(self, stage: str, slug: str, channel: str = "") -> dict:
        path = wiki_tool.content_path(stage, slug, channel)
        return wiki_tool.parse_frontmatter(path.read_text(encoding="utf-8"))[0]

    def test_content_new_writes_an_idea_at_the_first_status(self) -> None:
        self.run_cli("content", "new", "--slug", "a-real-idea", "--title", "A Real Idea: With Colon")
        frontmatter = self.frontmatter("idea", "a-real-idea")
        self.assertEqual(frontmatter["type"], "idea")
        self.assertEqual(frontmatter["slug"], "a-real-idea")
        self.assertEqual(frontmatter["status"], "raw")
        self.assertEqual(frontmatter["title"], "A Real Idea: With Colon")

    def test_content_new_rejects_a_non_kebab_case_slug(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("content", "new", "--slug", "Not A Slug")

    def test_content_new_refuses_to_overwrite_an_existing_idea(self) -> None:
        self.run_cli("content", "new", "--slug", "taken")
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("content", "new", "--slug", "taken")

    def test_content_promote_requires_the_previous_stage(self) -> None:
        with self.assertRaises(wiki_tool.WikiError):
            self.run_cli("content", "promote", "--slug", "nothing-here", "--to", "draft")

    def test_content_promote_to_draft_advances_the_idea_and_inherits_its_title(self) -> None:
        self.run_cli("content", "new", "--slug", "chain", "--title", "Chain Title", "--project", "demo")
        self.run_cli("content", "promote", "--slug", "chain", "--to", "draft")
        self.assertEqual(self.frontmatter("idea", "chain")["status"], "drafted")
        draft = self.frontmatter("draft", "chain")
        self.assertEqual(draft["title"], "Chain Title")
        self.assertEqual(draft["project"], "demo")
        self.assertEqual(draft["status"], "in-progress")

    def test_content_promote_to_output_uses_the_channel_suffix_and_advances_the_draft(self) -> None:
        self.run_cli("content", "new", "--slug", "fanned")
        self.run_cli("content", "promote", "--slug", "fanned", "--to", "draft")
        self.run_cli("content", "promote", "--slug", "fanned", "--to", "output", "--channel", "x-thread")
        path = wiki_tool.content_path("output", "fanned", "x-thread")
        self.assertTrue(path.exists())
        self.assertEqual(path.name, "fanned--x-thread.md")
        self.assertEqual(self.frontmatter("output", "fanned", "x-thread")["channel"], "x-thread")
        self.assertEqual(self.frontmatter("draft", "fanned")["status"], "ready")

    def test_content_promote_links_the_previous_stage_to_the_new_note_once(self) -> None:
        self.run_cli("content", "new", "--slug", "linked")
        self.run_cli("content", "promote", "--slug", "linked", "--to", "draft")
        self.run_cli("content", "promote", "--slug", "linked", "--to", "output", "--channel", "blog")
        idea = wiki_tool.content_path("idea", "linked").read_text(encoding="utf-8")
        draft = wiki_tool.content_path("draft", "linked").read_text(encoding="utf-8")
        self.assertEqual(idea.count("Draft: [linked](../drafts/linked.md)"), 1)
        self.assertIn("Output: [linked--blog](../output/linked--blog.md)", draft)

    def test_content_promote_never_walks_a_status_backwards(self) -> None:
        self.run_cli("content", "new", "--slug", "shelved-one")
        idea_path = wiki_tool.content_path("idea", "shelved-one")
        idea_path.write_text(
            wiki_tool.set_frontmatter_value(idea_path.read_text(encoding="utf-8"), "status", "shelved"),
            encoding="utf-8",
        )
        self.run_cli("content", "promote", "--slug", "shelved-one", "--to", "draft")
        self.assertEqual(self.frontmatter("idea", "shelved-one")["status"], "shelved")

    def test_content_status_flags_a_draft_with_no_idea(self) -> None:
        wiki_tool.content_path("draft", "orphan").write_text(
            wiki_tool.content_note_text("draft", "orphan", "Orphan"), encoding="utf-8"
        )
        problems = wiki_tool.content_problems(wiki_tool.content_items(), stale_days=30)
        self.assertTrue(any("no idea for slug `orphan`" in problem for problem in problems))

    def write_idea(self, slug: str, status: str, updated: str = wiki_tool.TODAY) -> None:
        text = wiki_tool.content_note_text("idea", slug, slug)
        for key, value in {"status": status, "updated": updated}.items():
            text = wiki_tool.set_frontmatter_value(text, key, value)
        wiki_tool.content_path("idea", slug).write_text(text, encoding="utf-8")

    def test_content_status_flags_a_drafted_idea_with_no_draft(self) -> None:
        self.write_idea("claims-drafted", "drafted")
        problems = wiki_tool.content_problems(wiki_tool.content_items(), stale_days=30)
        self.assertTrue(any("status `drafted` but no draft" in problem for problem in problems))

    def test_content_status_leaves_an_old_raw_idea_alone(self) -> None:
        self.write_idea("banked", "raw", updated="2000-01-01")
        self.assertEqual(wiki_tool.content_problems(wiki_tool.content_items(), stale_days=30), [])

    def test_content_status_flags_an_old_developing_idea_with_no_draft(self) -> None:
        self.write_idea("stalled", "developing", updated="2000-01-01")
        problems = wiki_tool.content_problems(wiki_tool.content_items(), stale_days=30)
        self.assertTrue(any("idle since 2000-01-01" in problem for problem in problems))

    def test_lint_reports_a_content_idea_with_no_frontmatter(self) -> None:
        wiki_tool.content_path("idea", "bare").write_text("# Just a heading\n", encoding="utf-8")
        with self.assertRaisesRegex(wiki_tool.WikiError, "status `\\(missing\\)`"):
            self.run_cli("lint")

    def test_lint_passes_an_idle_developing_idea(self) -> None:
        self.write_idea("stalled", "developing", updated="2000-01-01")
        self.assertEqual(self.run_cli("lint"), 0)

    def test_content_status_accepts_everything_the_commands_produce(self) -> None:
        self.run_cli("content", "new", "--slug", "clean-one")
        self.run_cli("content", "promote", "--slug", "clean-one", "--to", "draft")
        self.run_cli("content", "promote", "--slug", "clean-one", "--to", "output", "--channel", "blog")
        self.assertEqual(wiki_tool.content_problems(wiki_tool.content_items(), stale_days=30), [])


if __name__ == "__main__":
    unittest.main()


class ResearchQueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.research = root / "wiki" / "research"
        self.research.mkdir(parents=True)
        for name, value in {"ROOT": root, "WIKI_DIR": root / "wiki"}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name: str, text: str) -> Path:
        path = self.research / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_pending_picks_up_a_bare_question_and_skips_answered_or_empty_notes(self) -> None:
        self.write("Untitled.md", "What is the best espresso grinder under $300?\n")
        self.write("2020-01-01-old.md", "---\ntype: research\nstatus: done\n---\n\nAnswered.\n")
        self.write("empty.md", "")
        self.assertEqual(wiki_tool.pending_research(0), ["wiki/research/Untitled.md"])

    def test_pending_skips_a_question_still_being_typed(self) -> None:
        self.write("Untitled.md", "What is the")
        self.assertEqual(wiki_tool.pending_research(10), [])

    def test_set_status_adds_frontmatter_to_a_bare_question(self) -> None:
        self.assertTrue(wiki_tool.set_research_status("A question?\n", "in-progress").startswith("---\ntype: research\nstatus: in-progress\n"))

    def test_set_status_replaces_an_existing_status(self) -> None:
        text = wiki_tool.set_research_status("---\ntitle: X\nstatus: queued\n---\n\nQ\n", "failed")
        self.assertEqual(wiki_tool.parse_frontmatter(text)[0]["status"], "failed")

    def test_set_status_rejects_a_file_outside_research(self) -> None:
        args = wiki_tool.build_parser().parse_args(["research", "set-status", "--file", "wiki/todo.md", "--status", "done"])
        with self.assertRaises(wiki_tool.WikiError):
            args.func(args)

    def test_claim_names_a_freely_named_note_from_its_filename(self) -> None:
        self.assertEqual(wiki_tool.research_note_name("Cal.com vs Calendly", "Q"), f"{wiki_tool.TODAY}-cal-com-vs-calendly")

    def test_claim_names_an_untitled_note_from_its_question(self) -> None:
        self.assertEqual(wiki_tool.research_note_name("Untitled 2", "Is Postgres faster than MySQL?\nMore."), f"{wiki_tool.TODAY}-is-postgres-faster-than-mysql")

    def test_claim_keeps_an_already_dated_name(self) -> None:
        self.assertEqual(wiki_tool.research_note_name("2020-01-01-espresso", "Q"), "2020-01-01-espresso")

    def test_claim_renames_without_overwriting_and_marks_in_progress(self) -> None:
        self.write(f"{wiki_tool.TODAY}-a-b.md", "taken")
        self.write("A b.md", "Question?")
        args = wiki_tool.build_parser().parse_args(["research", "claim", "--file", "wiki/research/A b.md"])
        args.func(args)
        claimed = self.research / f"{wiki_tool.TODAY}-a-b-2.md"
        self.assertEqual(wiki_tool.parse_frontmatter(claimed.read_text())[0]["status"], "in-progress")


class DigestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        wiki = root / "wiki"
        (wiki / "projects" / "alpha" / "plans").mkdir(parents=True)
        (wiki / "projects" / "alpha" / "session-logs").mkdir()
        (wiki / "projects" / "alpha" / "session-logs" / "2020-01-05.md").write_text("log", encoding="utf-8")
        (wiki / "projects" / "alpha" / "plans" / "2020-01-01.md").write_text("---\ntitle: Open plan\ntype: plan\nstatus: in-progress\n---\n", encoding="utf-8")
        (wiki / "projects" / "alpha" / "plans" / "2020-01-02.md").write_text("---\ntitle: Done plan\ntype: plan\nstatus: done\n---\n", encoding="utf-8")
        (wiki / "todo.md").write_text("- [ ] alpha: ship it\n- [x] alpha: shipped\n- [ ] no project here\n", encoding="utf-8")
        for name, value in {"ROOT": root, "WIKI_DIR": wiki, "TODO_PATH": wiki / "todo.md"}.items():
            patcher = mock.patch.object(wiki_tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_digest_groups_open_todos_and_plans_by_project(self) -> None:
        digest = wiki_tool.digest_data(date(2020, 1, 6))
        self.assertEqual(
            (digest["projects"][0], digest["unsorted_todos"]),
            ({"slug": "alpha", "last_activity": "2020-01-05", "todos": ["ship it"],
              "plans": [{"title": "Open plan", "status": "in-progress", "path": "projects/alpha/plans/2020-01-01.md"}]},
             ["no project here"]),
        )


class PickupTest(unittest.TestCase):
    def test_items_keep_only_unanswered_agent_questions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "PICKUP.md"
            path.write_text(
                "# Pickup\n\n"
                "- [x] Done thing\n  - ❓ (agent, 2020-01-01): ignored, item is checked\n"
                "- [ ] Answered\n  - ❓ (agent, 2020-01-01): Which repo?\n  - A: ahmedia\n"
                "- [ ] Waiting\n  - a note\n  - ❓ (agent, 2020-01-02): Which month?\n"
                "- [ ] Fresh\n",
                encoding="utf-8",
            )
            self.assertEqual(wiki_tool.pickup_items(path), [
                {"text": "Answered", "open_questions": []},
                {"text": "Waiting", "open_questions": [{"asked": "2020-01-02", "question": "Which month?"}]},
                {"text": "Fresh", "open_questions": []},
            ])


class IndexSummaryTest(unittest.TestCase):
    def test_long_summary_is_cut_at_a_word_with_links_as_text(self) -> None:
        summary = "See [the plan](plans/x.md) and [[notes/y|Y]]. " + "word " * 60
        short = wiki_tool.index_summary(summary)
        self.assertEqual((short[:22], len(short) <= wiki_tool.INDEX_SUMMARY_MAX_CHARS + 1, short[-1]),
                         ("See the plan and Y. wo", True, "…"))

    def test_time_stamp_and_filler_summaries_are_dropped(self) -> None:
        self.assertEqual([wiki_tool.index_summary(s) for s in ("5:42 PM", "lorem ipsum", "Short.")], ["", "", "Short."])

    def test_root_index_lists_journal_entries_as_links_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wiki = Path(tmp)
            note = wiki_tool.Note(path=wiki / "journal" / "2020-01-01.md", rel_path="wiki/journal/2020-01-01.md",
                                  title="2020 01 01", note_type="journal", frontmatter={}, summary="A long day. " * 30)
            with mock.patch.object(wiki_tool, "WIKI_DIR", wiki), \
                    mock.patch.object(wiki_tool, "catalog_dir_key", return_value="journal"):
                wiki_tool.build_root_index([note])
            self.assertIn("- [2020 01 01](journal/2020-01-01.md)\n", (wiki / "index.md").read_text())
