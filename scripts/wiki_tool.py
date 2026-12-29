#!/usr/bin/env python3
"""Deterministic maintenance tooling for the local LLM wiki."""

from __future__ import annotations

import argparse
import base64
import binascii
import difflib
import json
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
WIKI_DIR = ROOT / "wiki"
INBOX_DIR = WIKI_DIR / "inbox"
INBOX_ASSETS_DIR = INBOX_DIR / "assets"
SCHEMA_DIR = ROOT / "Schema"
CATALOG_PATH = WIKI_DIR / "catalog.jsonl"
MANIFEST_PATH = SCHEMA_DIR / "source-manifest.jsonl"
LOG_PATH = WIKI_DIR / "log.md"
TODO_PATH = WIKI_DIR / "todo.md"
TODO_ARCHIVE_PATH = WIKI_DIR / "todo-archive.md"

TODAY = date.today().isoformat()

PLAN_STATUSES = ("planned", "ready", "in-progress", "deferred", "done")
# A project plan file is plans/YYYY-MM-DD.md or plans/YYYY-MM-DD-some-slug.md; its stem is the plan name.
PLAN_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:-[a-z0-9]+(?:-[a-z0-9]+)*)?")
PROJECT_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
# A research note with no status (Adam just typed a question) or `queued` is waiting for the agent.
RESEARCH_STATUSES = ("queued", "in-progress", "done", "failed")

# Folder -> default note type. entity/source/synthesis notes now live inside
# pages/ (see ALLOWED_TYPES) and carry an explicit `type:` frontmatter value
# instead of getting their type from a dedicated folder.
CATALOG_DIRS = {
    "topics": "topic",
    "pages": "page",
    "crm": "crm",
    "journal": "journal",
    "field-reports": "field-report",
    "patterns": "pattern",
    "research": "research",
    "content/ideas": "idea",
    "content/drafts": "draft",
    "content/output": "output",
}
SECTION_LABELS = {
    "topics": "Topics",
    "pages": "Pages",
    "crm": "CRM",
    "journal": "Journal",
    "field-reports": "Field Reports",
    "patterns": "Patterns",
    "research": "Research",
    "content/ideas": "Content: Ideas",
    "content/drafts": "Content: Drafts",
    "content/output": "Content: Output",
}
EMPTY_MESSAGES = {
    "topics": "No topic pages yet.",
    "pages": "No page notes yet.",
    "crm": "No CRM pages yet.",
    "journal": "No journal pages yet.",
    "field-reports": "No field reports yet.",
    "patterns": "No patterns yet.",
    "research": "No research yet.",
    "content/ideas": "No content ideas yet.",
    "content/drafts": "No content drafts yet.",
    "content/output": "No published output yet.",
}
# Closed status sets per content type, so `content status` can rely on them.
# See wiki/content/README.md - extend both together if one is genuinely missing.
CONTENT_STATUSES = {
    "idea": ("raw", "developing", "drafted", "shelved"),
    "draft": ("in-progress", "ready", "shelved"),
    "output": ("scheduled", "published", "shelved"),
}
CONTENT_DIRS = {"idea": "content/ideas", "draft": "content/drafts", "output": "content/output"}
# field-report/pattern/content notes don't carry the full common-frontmatter
# contract (no status/created/updated requirement) - only require what they
# already use. Content notes are checked by `content status` instead.
STRICT_NOTE_TYPES = {"source", "topic", "page", "entity", "synthesis", "crm", "plan"}
ALLOWED_TYPES = {"topic", "page", "crm", "journal", "entity", "source", "synthesis", "plan", "field-report", "pattern", "reference", "takeaway", "idea", "draft", "output", "research"}
SKIP_FILENAMES = {"README.md", "index.md"}
WIKI_ROOT_CORE_FILES = {"PICKUP.md", "index.md", "log.md", "overview.md", "todo.md", "todo-archive.md", "catalog.jsonl"}
STOPWORDS = {
    "a", "about", "after", "all", "also", "am", "an", "and", "any", "are", "as", "at",
    "be", "because", "been", "before", "being", "but", "by", "can", "could", "day", "did",
    "do", "does", "doing", "down", "even", "every", "for", "from", "get", "got", "had",
    "has", "have", "he", "her", "here", "him", "his", "how", "i", "if", "in", "into", "is",
    "it", "its", "itself", "just", "like", "lot", "me", "more", "most", "my", "no", "not",
    "now", "of", "on", "one", "or", "other", "our", "out", "over", "really", "so", "some",
    "still", "than", "that", "the", "their", "them", "then", "there", "these", "they",
    "thing", "this", "those", "through", "to", "today", "up", "very", "was", "we", "well",
    "went", "were", "what", "when", "which", "while", "with", "would", "yesterday", "you",
    "your",
}
PROMOTION_NOTE_TYPES = {"journal", "topic", "page", "entity", "synthesis", "crm", "source"}


class WikiError(Exception):
    """User-facing command failure."""


@dataclass
class Note:
    path: Path
    rel_path: str
    title: str
    note_type: str
    frontmatter: dict[str, Any]
    summary: str


@dataclass
class PromotionCandidate:
    label: str
    count: int
    note_paths: list[str]
    examples: list[str]


def parse_scalar(value: str) -> Any:
    text = value.strip()
    if not text:
        return ""
    if text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    if text.startswith("'") and text.endswith("'"):
        return text[1:-1]
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [part.strip().strip('"').strip("'") for part in inner.split(",")]
    return text


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        return {}, text
    lines = text.splitlines()
    frontmatter: dict[str, Any] = {}
    current_key: str | None = None
    in_frontmatter = True
    body_start = 0

    for index in range(1, len(lines)):
        line = lines[index]
        if line == "---":
            body_start = index + 1
            in_frontmatter = False
            break
        if re.match(r"^[A-Za-z0-9_-]+:\s*", line):
            key, raw_value = line.split(":", 1)
            key = key.strip()
            value = raw_value.strip()
            if value:
                frontmatter[key] = parse_scalar(value)
                current_key = None
            else:
                frontmatter[key] = []
                current_key = key
            continue
        if current_key and re.match(r"^\s*-\s+", line):
            item = re.sub(r"^\s*-\s+", "", line)
            current_value = frontmatter.get(current_key)
            if not isinstance(current_value, list):
                current_value = []
            current_value.append(parse_scalar(item))
            frontmatter[current_key] = current_value
            continue
        if current_key and line.strip():
            frontmatter[current_key] = parse_scalar(line.strip())
            current_key = None

    if in_frontmatter:
        return {}, text
    body = "\n".join(lines[body_start:]).strip()
    return frontmatter, body


def first_heading_or_stem(path: Path, text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return path.stem.replace("-", " ").replace("_", " ").title()


def extract_summary(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped
    return ""


def clean_words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", text)


def note_body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    _, body = parse_frontmatter(text)
    return body or text


def repo_relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def wiki_relative(path: Path) -> str:
    return path.relative_to(WIKI_DIR).as_posix()


def load_note(path: Path, default_type: str) -> Note:
    text = path.read_text(encoding="utf-8")
    frontmatter, body = parse_frontmatter(text)
    title = str(frontmatter.get("title") or first_heading_or_stem(path, body or text))
    note_type = str(frontmatter.get("type") or default_type)
    summary = extract_summary(body)
    return Note(
        path=path,
        rel_path=repo_relative(path),
        title=title,
        note_type=note_type,
        frontmatter=frontmatter,
        summary=summary,
    )


def iter_note_files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    files = []
    for path in sorted(folder.glob("*.md")):
        if path.name in SKIP_FILENAMES:
            continue
        files.append(path)
    return files


def load_catalog_notes() -> list[Note]:
    notes: list[Note] = []
    for folder_name, default_type in CATALOG_DIRS.items():
        folder = WIKI_DIR / folder_name
        for path in iter_note_files(folder):
            notes.append(load_note(path, default_type))
    return sorted(notes, key=lambda note: note.rel_path)


def catalog_dir_key(rel_path: str) -> str:
    """Return the CATALOG_DIRS key a note's repo-relative path falls under.

    Not just `parts[1]`: nested catalog dirs (content/ideas, ...) need the
    longest matching key, so grouping lines up with CATALOG_DIRS itself.
    """
    inner = Path(rel_path).relative_to("wiki").as_posix()
    for key in sorted(CATALOG_DIRS, key=len, reverse=True):
        if inner.startswith(f"{key}/"):
            return key
    return Path(rel_path).parts[1]


def promotion_notes(note_types: set[str] | None = None) -> list[Note]:
    notes = load_catalog_notes()
    if note_types is None:
        note_types = PROMOTION_NOTE_TYPES
    return [note for note in notes if note.note_type in note_types]


def list_source_files() -> list[Path]:
    files: list[Path] = []
    if INBOX_DIR.exists():
        for path in INBOX_DIR.rglob("*"):
            if not path.is_file():
                continue
            if path.name in {"README.md", ".gitkeep"}:
                continue
            if INBOX_ASSETS_DIR in path.parents:
                continue
            files.append(path)
    unique = sorted({path.resolve(): path for path in files}.values(), key=lambda item: repo_relative(item))
    return unique


def raw_source_title(path: Path) -> str:
    if path.suffix.lower() != ".md":
        return path.stem.replace("-", " ").replace("_", " ").title()
    text = path.read_text(encoding="utf-8")
    frontmatter, body = parse_frontmatter(text)
    if frontmatter.get("title"):
        return str(frontmatter["title"])
    if frontmatter.get("Title"):
        return str(frontmatter["Title"])
    return first_heading_or_stem(path, body or text)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        rows.append(json.loads(stripped))
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    text = "\n".join(json.dumps(row, sort_keys=True) for row in rows)
    if text:
        text += "\n"
    path.write_text(text, encoding="utf-8")


def normalize_sources(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def validate_source_path(source_path: str) -> bool:
    path = ROOT / source_path
    if not path.exists():
        return False
    try:
        relative = path.relative_to(ROOT).as_posix()
    except ValueError:
        return False
    return relative.startswith("wiki/inbox/")


def coverage_map(notes: list[Note]) -> dict[str, list[str]]:
    coverage: dict[str, list[str]] = defaultdict(list)
    for note in notes:
        sources = normalize_sources(note.frontmatter.get("sources"))
        for source in sources:
            coverage[source].append(note.rel_path)
        if note.note_type == "source":
            raw_source = note.frontmatter.get("raw_source")
            if isinstance(raw_source, str) and raw_source.strip():
                coverage[raw_source.strip()].append(note.rel_path)
    return {key: sorted(set(value)) for key, value in coverage.items()}


def generate_catalog() -> list[dict[str, Any]]:
    rows = []
    for note in load_catalog_notes():
        row = {
            "path": note.rel_path,
            "title": note.title,
            "type": note.note_type,
            "status": note.frontmatter.get("status", ""),
            "tags": note.frontmatter.get("tags", []),
            "sources": normalize_sources(note.frontmatter.get("sources")),
            "source_count": int(note.frontmatter.get("source_count", 0) or 0),
            "updated": note.frontmatter.get("updated", ""),
            "summary": note.summary,
        }
        rows.append(row)
    return rows


def inbox_status(path: Path) -> str:
    if path.suffix.lower() != ".md":
        return ""
    frontmatter, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
    return str(frontmatter.get("status") or "")


def generate_manifest(accept_covered: bool) -> list[dict[str, Any]]:
    notes = load_catalog_notes()
    coverage = coverage_map(notes)
    existing = {row["path"]: row for row in load_jsonl(MANIFEST_PATH) if "path" in row}
    rows = []
    for path in list_source_files():
        rel_path = repo_relative(path)
        covered_by = coverage.get(rel_path, [])
        was_processed = bool(existing.get(rel_path, {}).get("processed", False))
        is_archived = inbox_status(path) in {"archived", "processed"}
        processed = was_processed or is_archived or (accept_covered and bool(covered_by))
        rows.append(
            {
                "path": rel_path,
                "title": raw_source_title(path),
                "processed": processed,
                "covered_by": covered_by,
                "updated": TODAY,
            }
        )
    return sorted(rows, key=lambda row: row["path"])


def top_phrase_candidates(
    notes: list[Note],
    min_count: int,
    max_results: int,
    phrase_lengths: range,
) -> list[PromotionCandidate]:
    phrase_hits: dict[str, set[str]] = defaultdict(set)
    examples: dict[str, list[str]] = defaultdict(list)

    for note in notes:
        words = [word.lower() for word in clean_words(note_body(note.path))]
        seen_in_note: set[str] = set()
        for length in phrase_lengths:
            if len(words) < length:
                continue
            for index in range(len(words) - length + 1):
                phrase_words = words[index:index + length]
                if any(word in STOPWORDS for word in phrase_words):
                    continue
                phrase = " ".join(phrase_words)
                if phrase in seen_in_note:
                    continue
                seen_in_note.add(phrase)
                phrase_hits[phrase].add(note.rel_path)
                if len(examples[phrase]) < 2:
                    examples[phrase].append(note.title)

    candidates = []
    for phrase, note_paths in phrase_hits.items():
        if len(note_paths) < min_count:
            continue
        candidates.append(
            PromotionCandidate(
                label=phrase,
                count=len(note_paths),
                note_paths=sorted(note_paths),
                examples=examples[phrase],
            )
        )
    candidates.sort(key=lambda candidate: (-candidate.count, candidate.label))
    return candidates[:max_results]


def top_name_candidates(notes: list[Note], min_count: int, max_results: int) -> list[PromotionCandidate]:
    name_hits: dict[str, set[str]] = defaultdict(set)
    examples: dict[str, list[str]] = defaultdict(list)
    pattern = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b")

    for note in notes:
        body = note_body(note.path)
        seen_in_note: set[str] = set()
        for match in pattern.findall(body):
            candidate = match.strip()
            if candidate.lower() in STOPWORDS:
                continue
            if candidate in {"Los Angeles", "Today", "Good Morning"}:
                continue
            if candidate in seen_in_note:
                continue
            seen_in_note.add(candidate)
            name_hits[candidate].add(note.rel_path)
            if len(examples[candidate]) < 2:
                examples[candidate].append(note.title)

    candidates = []
    for name, note_paths in name_hits.items():
        if len(note_paths) < min_count:
            continue
        candidates.append(
            PromotionCandidate(
                label=name,
                count=len(note_paths),
                note_paths=sorted(note_paths),
                examples=examples[name],
            )
        )
    candidates.sort(key=lambda candidate: (-candidate.count, candidate.label))
    return candidates[:max_results]


def orphan_candidates() -> list[dict[str, str]]:
    notes = [note for note in load_catalog_notes() if note.note_type not in {"journal", "research"}]
    all_targets = {note.path.relative_to(WIKI_DIR).as_posix(): note for note in notes}
    inbound_counts = {target: 0 for target in all_targets}
    link_pattern = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
    stem_to_relative: dict[str, str] = {}
    for relative in inbound_counts:
        stem_to_relative.setdefault(Path(relative).stem.lower(), relative)

    # Project session logs and plans aren't catalog notes, but their links still count.
    source_paths = [note.path for note in notes] + sorted((WIKI_DIR / "projects").rglob("*.md"))
    for source_path in source_paths:
        body = note_body(source_path)
        base = source_path.parent
        for _, target in link_pattern.findall(body):
            if "://" in target or target.startswith("#"):
                continue
            resolved = (base / target).resolve()
            try:
                relative = resolved.relative_to(WIKI_DIR).as_posix()
            except ValueError:
                continue
            if relative in inbound_counts:
                inbound_counts[relative] += 1
        for wikitarget in WIKILINK_TARGET_PATTERN.findall(body):
            key = wikitarget.strip().lower()
            if not key or key not in stem_to_relative:
                continue
            relative = stem_to_relative[key]
            if relative == source_path.relative_to(WIKI_DIR).as_posix():
                continue
            inbound_counts[relative] += 1

    results = []
    for relative, count in sorted(inbound_counts.items()):
        if count == 0:
            note = all_targets[relative]
            results.append({"path": note.rel_path, "title": note.title, "type": note.note_type})
    return results


CROSS_LINK_TARGET_TYPES = {"topic", "page", "entity", "synthesis", "source", "crm"}
INLINE_CODE_PATTERN = re.compile(r"`[^`\n]+`")
EXISTING_LINK_PATTERN = re.compile(r"\[\[[^\]]*\]\]|\[[^\]]*\]\([^)]*\)")


def cross_link_candidates(max_per_file: int = 25) -> list[dict[str, str]]:
    """Find plain-text mentions of other notes' titles/aliases that aren't linked yet.

    Mirrors Obsidian's per-note "Unlinked mentions" panel, but vault-wide.
    Deliberately surfaces candidates only -- a text match isn't always a real
    reference, so linking is a judgment call for the reader (or an agent
    reviewing the output), not an automatic rewrite.
    """
    notes = load_catalog_notes()
    targets: dict[str, tuple[Note, str]] = {}
    for note in notes:
        if note.note_type not in CROSS_LINK_TARGET_TYPES:
            continue
        names = [note.title] + [
            str(alias) for alias in note.frontmatter.get("aliases", []) if str(alias).strip()
        ]
        for name in names:
            name = name.strip()
            if len(name) < 4 or name.lower() in STOPWORDS:
                continue
            targets.setdefault(name.lower(), (note, name))

    if not targets:
        return []

    name_pattern = re.compile(
        r"\b(" + "|".join(re.escape(name) for _, name in targets.values()) + r")\b",
        re.IGNORECASE,
    )

    results: list[dict[str, str]] = []
    for source in notes:
        body = note_body(source.path)
        linked_paths = {
            (source.path.parent / unquote(target.split("#", 1)[0].strip())).resolve()
            for _, target in MARKDOWN_LINK_PATTERN.findall(body)
            if "://" not in target
        }
        linked_stems = {target.strip().lower() for target in WIKILINK_TARGET_PATTERN.findall(body)}
        found_targets: set[str] = set()
        per_file = 0
        in_fence = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or stripped.startswith("#"):
                continue
            cleaned = INLINE_CODE_PATTERN.sub("", line)
            cleaned = EXISTING_LINK_PATTERN.sub("", cleaned)
            for match in name_pattern.finditer(cleaned):
                matched_text = match.group(1)
                target_note, canonical_name = targets[matched_text.lower()]
                if target_note.rel_path == source.rel_path:
                    continue
                if target_note.path.resolve() in linked_paths or target_note.path.stem.lower() in linked_stems:
                    continue
                dedup_key = target_note.rel_path
                if dedup_key in found_targets:
                    continue
                if per_file >= max_per_file:
                    break
                found_targets.add(dedup_key)
                per_file += 1
                results.append(
                    {
                        "source": source.rel_path,
                        "target": target_note.rel_path,
                        "target_title": canonical_name,
                        "matched": matched_text,
                        "excerpt": stripped[:160],
                    }
                )
    return results


MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
WIKILINK_TARGET_PATTERN = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def wiki_markdown_index() -> dict[str, Path]:
    """basename (lowercased, no extension) -> path, for every markdown file in wiki/.

    Used to resolve [[wikilinks]], which Obsidian matches by filename across
    the whole vault rather than by relative path.
    """
    index: dict[str, Path] = {}
    for path in WIKI_DIR.rglob("*.md"):
        index.setdefault(path.stem.lower(), path)
    return index


def wiki_attachment_index() -> dict[str, Path]:
    """basename (lowercased, with extension) -> path, for non-markdown files in wiki/.

    Used to resolve [[image.jpg]]-style embed wikilinks, which (unlike note
    wikilinks) keep their extension and aren't covered by wiki_markdown_index().
    """
    index: dict[str, Path] = {}
    for path in WIKI_DIR.rglob("*"):
        if path.is_file() and path.suffix.lower() != ".md":
            index.setdefault(path.name.lower(), path)
    return index


def dead_link_candidates() -> list[dict[str, str]]:
    """Find [text](target) and [[wikilink]] targets that don't resolve to a real file.

    wiki_tool.py lint validates frontmatter and source/raw_source paths, but
    not that every in-body link target actually exists -- this fills that gap.
    """
    notes = load_catalog_notes()
    name_index = wiki_markdown_index()
    attachment_index = wiki_attachment_index()
    results: list[dict[str, str]] = []

    for note in notes:
        body = note_body(note.path)
        base = note.path.parent
        in_fence = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            cleaned = INLINE_CODE_PATTERN.sub("", line)

            for _, target in MARKDOWN_LINK_PATTERN.findall(cleaned):
                target = target.strip()
                if not target or "://" in target or target.startswith("#") or target.lower().startswith("mailto:"):
                    continue
                target_path = unquote(target.split("#", 1)[0].strip())
                if not target_path or not target_path.lower().endswith(".md"):
                    continue
                resolved = (base / target_path).resolve()
                if resolved.exists():
                    continue
                suggestions = difflib.get_close_matches(Path(target_path).stem.lower(), name_index.keys(), n=3)
                results.append(
                    {
                        "source": note.rel_path,
                        "link_type": "markdown",
                        "target": target_path,
                        "excerpt": stripped[:160],
                        "suggestions": ", ".join(wiki_relative(name_index[s]) for s in suggestions),
                    }
                )

            for wikitarget in WIKILINK_TARGET_PATTERN.findall(cleaned):
                key = wikitarget.strip().lower()
                if not key:
                    continue
                is_attachment = Path(key).suffix not in ("", ".md")
                if is_attachment:
                    if key in attachment_index:
                        continue
                    suggestions = difflib.get_close_matches(key, attachment_index.keys(), n=3)
                    suggestion_paths = [attachment_index[s] for s in suggestions]
                else:
                    if key in name_index:
                        continue
                    suggestions = difflib.get_close_matches(key, name_index.keys(), n=3)
                    suggestion_paths = [name_index[s] for s in suggestions]
                results.append(
                    {
                        "source": note.rel_path,
                        "link_type": "wikilink",
                        "target": wikitarget.strip(),
                        "excerpt": stripped[:160],
                        "suggestions": ", ".join(wiki_relative(p) for p in suggestion_paths),
                    }
                )
    return results


def root_inbox_files() -> list[Path]:
    """Loose .md files dropped directly in wiki/ root, awaiting triage.

    Distinct from wiki/inbox/: this catches files mistakenly dropped at the
    vault root rather than the intentional capture zone. Files land here by
    hand and are expected to be promoted into the correct subdirectory,
    moved into wiki/inbox/, or deleted, not to accumulate indefinitely. No
    frontmatter or naming convention is required here.
    """
    if not WIKI_DIR.exists():
        return []
    files = []
    for path in sorted(WIKI_DIR.glob("*.md")):
        if path.name in WIKI_ROOT_CORE_FILES:
            continue
        files.append(path)
    return files


INDEX_SUMMARY_MAX_CHARS = 140
# Dated captures: the root index lists them as links only; their folder index keeps a summary.
ROOT_INDEX_LINK_ONLY = {"journal", "field-reports"}
FILLER_SUMMARY_RE = re.compile(r"^(\d{1,2}:\d{2}\s*[AP]M|lorem ipsum\b.*)$", re.IGNORECASE)
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
WIKILINK_RE = re.compile(r"\[\[(?:[^\]|]+\|)?([^\]]+)\]\]")


def index_summary(summary: str) -> str:
    """A note's summary shortened for an index entry, so indexes link to notes instead of copying
    them. Links become their text (a cut can't break one); time stamps and filler become ''."""
    text = WIKILINK_RE.sub(r"\1", MARKDOWN_LINK_RE.sub(r"\1", summary))
    text = " ".join(text.split())
    if FILLER_SUMMARY_RE.match(text):
        return ""
    if len(text) <= INDEX_SUMMARY_MAX_CHARS:
        return text
    cut = text[:INDEX_SUMMARY_MAX_CHARS].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-") + "…"


def index_entry(title: str, link: str, summary: str) -> str:
    return f"- [{title}]({link})" + (f": {summary}" if summary else "")


def build_folder_index(folder_name: str, notes: list[Note]) -> None:
    folder = WIKI_DIR / folder_name
    # Self-heal a missing catalog dir: most of wiki/ is gitignored, so nested
    # stage dirs (content/*) can be absent on a fresh clone until synced.
    folder.mkdir(parents=True, exist_ok=True)
    index_path = folder / "index.md"
    title = SECTION_LABELS.get(folder_name, folder_name.replace("-", " ").title())
    lines = [
        f"# {title} Index",
        "",
        f"Generated on {TODAY}.",
        "",
    ]
    if not notes:
        lines.extend(["No notes yet.", ""])
    else:
        for note in notes:
            lines.append(index_entry(note.title, note.path.name, index_summary(note.summary)))
        lines.append("")
    index_path.write_text("\n".join(lines), encoding="utf-8")


def build_root_index(notes: list[Note]) -> None:
    grouped: dict[str, list[Note]] = defaultdict(list)
    for note in notes:
        folder_name = catalog_dir_key(note.rel_path)
        grouped[folder_name].append(note)

    lines = [
        "# Vault Index",
        "",
        "This is the root catalog for the vault.",
        "",
        "## Core",
        "",
        "- [Overview](overview.md): top-level map of the knowledge base, current scope, and open questions.",
        "- [Log](log.md): append-only record of meaningful vault operations.",
        "- [Catalog](catalog.jsonl): machine-readable note catalog generated by `scripts/wiki_tool.py build`.",
        "",
        "## Wiki",
        "",
    ]

    ordered_sections = [
        ("topics", SECTION_LABELS["topics"]),
        ("pages", SECTION_LABELS["pages"]),
        ("crm", SECTION_LABELS["crm"]),
        ("journal", SECTION_LABELS["journal"]),
        ("field-reports", SECTION_LABELS["field-reports"]),
        ("patterns", SECTION_LABELS["patterns"]),
        ("research", SECTION_LABELS["research"]),
        ("content/ideas", SECTION_LABELS["content/ideas"]),
        ("content/drafts", SECTION_LABELS["content/drafts"]),
        ("content/output", SECTION_LABELS["content/output"]),
    ]

    lines.append("### Inbox")
    lines.append("")
    lines.append("- [Inbox](inbox/README.md): staging area for raw captures and Web Clipper clips before triage. Not catalog-indexed; not linted.")
    lines.append("")

    for folder_name, label in ordered_sections:
        lines.append(f"### {label}")
        lines.append("")
        lines.append(f"- [{label} Index]({folder_name}/index.md)")
        entries = grouped.get(folder_name, [])
        if not entries:
            lines.append(f"- {EMPTY_MESSAGES.get(folder_name, f'No {label.lower()} pages yet.')}")
        else:
            for note in entries:
                summary = "" if folder_name in ROOT_INDEX_LINK_ONLY else index_summary(note.summary)
                lines.append(index_entry(note.title, note.path.relative_to(WIKI_DIR).as_posix(), summary))
        lines.append("")

    lines.extend(
        [
            "## Maintenance",
            "",
            f"- Source manifest: [`Schema/source-manifest.jsonl`](../Schema/source-manifest.jsonl)",
            "",
        ]
    )
    (WIKI_DIR / "index.md").write_text("\n".join(lines), encoding="utf-8")


def command_doctor(_: argparse.Namespace) -> int:
    required = [
        WIKI_DIR,
        INBOX_DIR,
        SCHEMA_DIR,
        WIKI_DIR / "topics",
        WIKI_DIR / "pages",
        WIKI_DIR / "crm",
        WIKI_DIR / "journal",
        WIKI_DIR / "content",
    ]
    missing = [repo_relative(path) for path in required if not path.exists()]
    if missing:
        raise WikiError(f"Missing required paths: {', '.join(missing)}")
    print(f"python={sys.version.split()[0]}")
    print(f"catalog_exists={CATALOG_PATH.exists()}")
    print(f"manifest_exists={MANIFEST_PATH.exists()}")
    print(f"raw_source_count={len(list_source_files())}")
    print(f"wiki_note_count={len(load_catalog_notes())}")
    print(f"root_inbox_count={len(root_inbox_files())}")
    return 0


def command_build(_: argparse.Namespace) -> int:
    notes = load_catalog_notes()
    rows = generate_catalog()
    write_jsonl(CATALOG_PATH, rows)
    grouped: dict[str, list[Note]] = defaultdict(list)
    for note in notes:
        folder_name = catalog_dir_key(note.rel_path)
        grouped[folder_name].append(note)
    for folder_name in CATALOG_DIRS:
        build_folder_index(folder_name, grouped.get(folder_name, []))
    build_root_index(notes)
    print(f"built catalog={repo_relative(CATALOG_PATH)} notes={len(rows)}")
    return 0


def validate_common_frontmatter(note: Note, errors: list[str]) -> None:
    required = ["title", "type", "status", "created", "updated", "tags"]
    for key in required:
        if key not in note.frontmatter:
            errors.append(f"{note.rel_path}: missing frontmatter field `{key}`")
    tags = note.frontmatter.get("tags")
    if tags is not None and not isinstance(tags, list):
        errors.append(f"{note.rel_path}: `tags` must be a list")


def command_lint(_: argparse.Namespace) -> int:
    errors: list[str] = []
    for note in load_catalog_notes():
        if note.note_type not in ALLOWED_TYPES:
            errors.append(f"{note.rel_path}: unsupported type `{note.note_type}`")
            continue
        if note.note_type in STRICT_NOTE_TYPES:
            validate_common_frontmatter(note, errors)
        if note.note_type == "source":
            raw_source = note.frontmatter.get("raw_source")
            if not isinstance(raw_source, str) or not raw_source.strip():
                errors.append(f"{note.rel_path}: source notes require `raw_source`")
            elif not validate_source_path(raw_source.strip()):
                errors.append(f"{note.rel_path}: raw_source does not exist: {raw_source}")
        if note.note_type in {"topic", "page", "entity", "synthesis", "crm"}:
            sources = normalize_sources(note.frontmatter.get("sources"))
            source_count = note.frontmatter.get("source_count")
            if not isinstance(source_count, int):
                errors.append(f"{note.rel_path}: `source_count` must be an integer")
            elif source_count != len(sources):
                errors.append(f"{note.rel_path}: source_count={source_count} but sources={len(sources)}")
            for source in sources:
                if not validate_source_path(source):
                    errors.append(f"{note.rel_path}: missing source path `{source}`")
        if note.note_type == "source":
            tags = note.frontmatter.get("tags", [])
            if isinstance(tags, list) and "source" not in tags:
                errors.append(f"{note.rel_path}: source notes should include the `source` tag")

    # Structural checks only: an idle idea is a nudge for `content status`, not a lint failure.
    errors.extend(content_problems(content_items(), stale_days=None))

    if errors:
        raise WikiError("\n".join(errors))
    print("lint=ok")
    return 0


def command_source_scan(args: argparse.Namespace) -> int:
    rows = generate_manifest(accept_covered=args.accept_covered)
    if args.update:
        write_jsonl(MANIFEST_PATH, rows)
        print(f"manifest_updated={repo_relative(MANIFEST_PATH)} entries={len(rows)}")
        return 0
    for row in rows:
        print(json.dumps(row, sort_keys=True))
    return 0


def command_source_lint(_: argparse.Namespace) -> int:
    errors: list[str] = []
    rows = load_jsonl(MANIFEST_PATH)
    manifest_paths = set()
    for row in rows:
        path = row.get("path")
        if not isinstance(path, str) or not path:
            errors.append("Schema/source-manifest.jsonl: every row needs a `path`")
            continue
        manifest_paths.add(path)
        absolute = ROOT / path
        if not absolute.exists():
            errors.append(f"{path}: manifest path does not exist")
        covered_by = row.get("covered_by", [])
        if not isinstance(covered_by, list):
            errors.append(f"{path}: `covered_by` must be a list")
            covered_by = []
        for wiki_path in covered_by:
            if not (ROOT / str(wiki_path)).exists():
                errors.append(f"{path}: covered_by target missing: {wiki_path}")
        if bool(row.get("processed")) and not covered_by:
            errors.append(f"{path}: processed source has no wiki coverage")
    actual_paths = {repo_relative(path) for path in list_source_files()}
    for missing in sorted(actual_paths - manifest_paths):
        errors.append(f"{missing}: missing from source manifest")
    if errors:
        raise WikiError("\n".join(errors))
    print("source_lint=ok")
    return 0


def command_source_delta(_: argparse.Namespace) -> int:
    manifest_paths = {row.get("path") for row in load_jsonl(MANIFEST_PATH)}
    actual_paths = [repo_relative(path) for path in list_source_files()]
    missing = [path for path in actual_paths if path not in manifest_paths]
    if not missing:
        print("source_delta=clean")
        return 0
    for path in missing:
        print(path)
    return 0


def command_source_coverage(_: argparse.Namespace) -> int:
    manifest = load_jsonl(MANIFEST_PATH)
    if not manifest:
        rows = generate_manifest(accept_covered=False)
    else:
        rows = manifest
    for row in rows:
        covered_by = row.get("covered_by", [])
        print(f"{row['path']}: {len(covered_by)} coverage -> {', '.join(covered_by) if covered_by else 'none'}")
    return 0


def command_search_catalog(args: argparse.Namespace) -> int:
    query = args.query.strip().lower()
    if not query:
        raise WikiError("query cannot be empty")
    rows = load_jsonl(CATALOG_PATH)
    matches = []
    for row in rows:
        haystack = " ".join(
            [
                str(row.get("title", "")),
                str(row.get("path", "")),
                " ".join(str(item) for item in row.get("tags", [])),
                " ".join(str(item) for item in row.get("sources", [])),
                str(row.get("summary", "")),
            ]
        ).lower()
        if query in haystack:
            matches.append(row)
    for row in matches:
        print(json.dumps(row, sort_keys=True))
    print(f"matches={len(matches)}")
    return 0


def command_promotion_candidates(args: argparse.Namespace) -> int:
    note_types = {item.strip() for item in args.note_types.split(",") if item.strip()}
    notes = promotion_notes(note_types=note_types)
    if args.mode == "phrases":
        candidates = top_phrase_candidates(notes, args.min_count, args.limit, range(2, 4))
    elif args.mode == "names":
        candidates = top_name_candidates(notes, args.min_count, args.limit)
    else:
        raise WikiError(f"unsupported mode: {args.mode}")
    for candidate in candidates:
        print(
            json.dumps(
                {
                    "label": candidate.label,
                    "count": candidate.count,
                    "note_paths": candidate.note_paths,
                    "examples": candidate.examples,
                },
                sort_keys=True,
            )
        )
    print(f"candidates={len(candidates)}")
    return 0


def command_orphan_notes(_: argparse.Namespace) -> int:
    results = orphan_candidates()
    for row in results:
        print(json.dumps(row, sort_keys=True))
    print(f"orphans={len(results)}")
    return 0


def command_cross_link_candidates(args: argparse.Namespace) -> int:
    results = cross_link_candidates(max_per_file=args.max_per_file)
    for row in results:
        print(json.dumps(row, sort_keys=True))
    print(f"candidates={len(results)}")
    return 0


def command_dead_links(_: argparse.Namespace) -> int:
    results = dead_link_candidates()
    for row in results:
        print(json.dumps(row, sort_keys=True))
    print(f"dead_links={len(results)}")
    return 0


def command_root_inbox(_: argparse.Namespace) -> int:
    files = root_inbox_files()
    for path in files:
        size = path.stat().st_size
        print(
            json.dumps(
                {"path": repo_relative(path), "bytes": size, "empty": size == 0},
                sort_keys=True,
            )
        )
    print(f"root_inbox_files={len(files)}")
    return 0


def command_log(args: argparse.Namespace) -> int:
    title = args.title.strip()
    details = args.details.strip()
    if not title or not details:
        raise WikiError("title and details are required")
    if not LOG_PATH.exists():
        raise WikiError("wiki/log.md does not exist")
    entry = f"\n## [{TODAY}] tool | {title}\n\n{details}\n"
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(entry)
    print(f"log_appended={repo_relative(LOG_PATH)}")
    return 0


def write_text_atomic(path: Path, text: str) -> None:
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(text, encoding="utf-8")
    temp_path.replace(path)


def set_frontmatter_value(text: str, key: str, value: str) -> str:
    """Replace a top-level frontmatter scalar line in place, leaving everything else byte-identical."""
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise WikiError("file has no frontmatter")
    for index in range(1, len(lines)):
        if lines[index] == "---":
            raise WikiError(f"frontmatter has no `{key}:` line")
        if lines[index].startswith(f"{key}:"):
            lines[index] = f"{key}: {value}"
            return "\n".join(lines)
    raise WikiError("frontmatter is not closed")


def todo_project_prefix(item_text: str) -> str | None:
    head, separator, _ = item_text.partition(": ")
    return head if separator and " " not in head else None


def add_todo_item(text: str, item_text: str) -> str:
    lines = text.split("\n")
    item_pattern = re.compile(r"^- \[[ x]\] ")
    if any(item_pattern.sub("", line, count=1) == item_text for line in lines if item_pattern.match(line)):
        raise WikiError("an identical todo item already exists")
    prefix = todo_project_prefix(item_text)
    insert_after = None
    if prefix:
        for index, line in enumerate(lines):
            if item_pattern.match(line) and item_pattern.sub("", line, count=1).startswith(f"{prefix}: "):
                insert_after = index
    if insert_after is None:
        for index, line in enumerate(lines):
            if item_pattern.match(line):
                insert_after = index
    if insert_after is None:
        raise WikiError("todo.md has no checklist items to anchor to")
    # Indented lines (an agent's ❓ question, Adam's A: answer) belong to the item above them.
    while insert_after + 1 < len(lines) and lines[insert_after + 1][:1] in (" ", "\t") and lines[insert_after + 1].strip():
        insert_after += 1
    lines.insert(insert_after + 1, f"- [ ] {item_text}")
    return "\n".join(lines)


def check_todo_item(text: str, match: str, note: str | None) -> str:
    lines = text.split("\n")
    hits = [index for index, line in enumerate(lines) if line.startswith("- [ ] ") and match in line]
    if not hits:
        raise WikiError(f"no unchecked todo item contains: {match}")
    if len(hits) > 1:
        preview = "; ".join(lines[index][6:80] for index in hits)
        raise WikiError(f"{len(hits)} unchecked items match, be more specific: {preview}")
    line = lines[hits[0]]
    lines[hits[0]] = "- [x] " + line[6:] + (f" — {note}" if note else "") + f" — completed: {TODAY}"
    return "\n".join(lines)


def archive_todo_items(text: str, as_of: date, include_undated: bool = False) -> tuple[str, list[str], int]:
    cutoff = as_of - timedelta(days=7)
    remaining: list[str] = []
    archived: list[str] = []
    newly_dated = 0
    following: list[str] = remaining  # where an indented line under the last item goes

    for line in text.split("\n"):
        if line[:1] in (" ", "\t") and line.strip():
            # An item's indented lines (questions, answers, notes) move with it.
            if following is archived:
                archived[-1] += "\n" + line
            else:
                following.append(line)
            continue
        if not line.startswith("- [x] "):
            remaining.append(line)
            following = remaining
            continue

        match = re.search(r" — completed(?: by)?: (\d{4}-\d{2}-\d{2})$", line)
        if match:
            try:
                completed_on = date.fromisoformat(match.group(1))
            except ValueError as error:
                raise WikiError(f"invalid todo completion date: {match.group(1)}") from error
            should_archive = completed_on <= cutoff
        else:
            should_archive = include_undated
            if not should_archive:
                line += f" — completed by: {as_of.isoformat()}"
                newly_dated += 1

        if should_archive:
            archived.append(line)
            following = archived
        else:
            remaining.append(line)
            following = remaining

    return "\n".join(remaining), archived, newly_dated


def append_todo_archive(text: str, items: list[str], archived_on: str) -> str:
    if not text:
        text = "---\ntitle: Todo Archive\ntype: todo\nupdated: " + archived_on + "\n---\n\n# Todo Archive\n"
    text = set_frontmatter_value(text, "updated", archived_on)
    return text.rstrip("\n") + f"\n\n## Archived {archived_on}\n\n" + "\n".join(items) + "\n"


def set_plan_status(text: str, status: str, note: str | None) -> str:
    if status not in PLAN_STATUSES:
        raise WikiError(f"status must be one of: {', '.join(PLAN_STATUSES)}")
    text = set_frontmatter_value(text, "status", status)
    text = set_frontmatter_value(text, "updated", TODAY)
    if note is None:
        return text
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.startswith("**Status:**"):
            lines[index] = f"**Status:** {note}"
            return "\n".join(lines)
    raise WikiError("plan has no `**Status:**` line to apply --note to")


CHECKBOX_RE = re.compile(r"(\s*(?:[-*+]|\d+[.)])\s+\[)([ xX])(\]\s+)(.*)")
LIST_ITEM_RE = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")


def tick_plan_items(text: str, items: list[str]) -> tuple[str, int, list[str]]:
    """Tick the open checkbox items with exactly this text (an item's indented continuation
    lines are part of it, whitespace collapsed). Returns the text, how many were ticked, and
    the items not found exactly once; one that is already ticked is neither."""
    lines = text.split("\n")
    boxes: list[tuple[int, bool, list[str]]] = []
    current = None
    for index, line in enumerate(lines):
        match = CHECKBOX_RE.match(line)
        if match:
            current = [match.group(4)]
            boxes.append((index, match.group(2) == " ", current))
        elif current and line[:1].isspace() and line.strip() and not LIST_ITEM_RE.match(line):
            current.append(line)
        else:
            current = None
    ticked, missing = 0, []
    for item in items:
        wanted = " ".join(item.split())
        hits = [(index, is_open) for index, is_open, parts in boxes if " ".join(" ".join(parts).split()) == wanted]
        if len(hits) != 1:
            missing.append(item)
        elif hits[0][1]:
            lines[hits[0][0]] = CHECKBOX_RE.sub(r"\1x\3\4", lines[hits[0][0]], count=1)
            ticked += 1
    return "\n".join(lines), ticked, missing


def decode_items(encoded: str) -> list[str]:
    try:
        items = json.loads(base64.b64decode(encoded, validate=True))
    except ValueError as error:   # bad base64, UTF-8 or JSON
        raise WikiError(f"--tick-b64 is not base64 JSON: {error}") from error
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise WikiError("--tick-b64 must be a JSON list of strings")
    return items


def command_todo(args: argparse.Namespace) -> int:
    if not TODO_PATH.exists():
        raise WikiError("wiki/todo.md does not exist")
    text = TODO_PATH.read_text(encoding="utf-8")
    if args.action == "archive":
        remaining, archived, newly_dated = archive_todo_items(text, date.fromisoformat(TODAY), args.include_undated)
        if not archived and not newly_dated:
            print("todo_archived=0 todo_dated=0")
            return 0
        if archived:
            archive_text = TODO_ARCHIVE_PATH.read_text(encoding="utf-8") if TODO_ARCHIVE_PATH.exists() else ""
            write_text_atomic(TODO_ARCHIVE_PATH, append_todo_archive(archive_text, archived, TODAY))
        write_text_atomic(TODO_PATH, set_frontmatter_value(remaining, "updated", TODAY))
        print(f"todo_archived={len(archived)} todo_dated={newly_dated}")
        return 0
    if args.action == "add":
        text = add_todo_item(text, args.text)
    else:
        text = check_todo_item(text, args.match, args.note)
    write_text_atomic(TODO_PATH, set_frontmatter_value(text, "updated", TODAY))
    print(f"todo_{args.action}=ok")
    return 0


def list_plans(status: str) -> list[dict[str, str]]:
    """Project plans (wiki/projects/*/plans/YYYY-MM-DD[-slug].md) with this status."""
    plans = []
    for path in sorted(WIKI_DIR.glob("projects/*/plans/*.md")):
        if not PLAN_NAME_RE.fullmatch(path.stem):
            continue
        frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if frontmatter.get("status") != status:
            continue
        heading = re.search(r"(?m)^# (.+)$", body)
        title = str(frontmatter.get("title") or (heading.group(1) if heading else path.stem))
        plans.append({"project": path.parent.parent.name, "plan": path.stem, "date": path.stem[:10],
                      "title": title.strip(), "body": body.strip()})
    return plans


def command_plan(args: argparse.Namespace) -> int:
    if args.action == "list":
        print(json.dumps(list_plans(args.status)))
        return 0
    if not PROJECT_SLUG_RE.fullmatch(args.project):
        raise WikiError(f"bad project slug: {args.project!r}")
    if not PLAN_NAME_RE.fullmatch(args.plan):
        raise WikiError(f"bad plan name (want YYYY-MM-DD or YYYY-MM-DD-slug): {args.plan!r}")
    path = WIKI_DIR / "projects" / args.project / "plans" / f"{args.plan}.md"
    if not path.exists():
        raise WikiError(f"no such plan: {repo_relative(path)}")
    text = set_plan_status(path.read_text(encoding="utf-8"), args.status, args.note)
    if args.tick_b64:
        text, ticked, missing = tick_plan_items(text, decode_items(args.tick_b64))
        # An item reworded since the agent planned it must not stop the status change.
        print(f"plan_ticked={ticked} not_found={json.dumps(missing, ensure_ascii=False)}")
    write_text_atomic(path, text)
    print(f"plan_status={args.status} file={repo_relative(path)}")
    return 0


def pending_research(min_age_minutes: int) -> list[str]:
    """Research notes waiting for the agent, skipping ones edited too recently to be finished questions."""
    cutoff = time.time() - min_age_minutes * 60
    pending = []
    for path in iter_note_files(WIKI_DIR / "research"):
        frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if frontmatter.get("status", "queued") == "queued" and body.strip() and path.stat().st_mtime <= cutoff:
            pending.append(repo_relative(path))
    return pending


def set_research_status(text: str, status: str) -> str:
    if not text.startswith("---\n"):
        return f"---\ntype: research\nstatus: {status}\nupdated: {TODAY}\n---\n\n{text}"
    frontmatter, _ = parse_frontmatter(text)
    for key, value in {"status": status, "updated": TODAY}.items():
        if key in frontmatter:
            text = set_frontmatter_value(text, key, value)
        else:
            text = text.replace("---\n", f"---\n{key}: {value}\n", 1)
    return text


RESEARCH_SLUG_MAX_WORDS = 8


def research_note_name(stem: str, body: str) -> str:
    """`YYYY-MM-DD-slug` for a note Adam named freely, slugged from its name or, if untitled, its question."""
    if PLAN_NAME_RE.fullmatch(stem) and len(stem) > len(TODAY):
        return stem
    untitled = re.fullmatch(r"(?i)untitled(?: \d+)?|\d{4}-\d{2}-\d{2}", stem)
    source = body.strip().split("\n", 1)[0] if untitled else stem
    words = re.sub(r"[^a-z0-9]+", " ", source.lower()).split()[:RESEARCH_SLUG_MAX_WORDS]
    return f"{TODAY}-{'-'.join(words) or 'question'}"


def research_note_path(arg: str) -> Path:
    path = ROOT / arg
    if path.resolve().parent != (WIKI_DIR / "research").resolve() or not path.is_file():
        raise WikiError(f"not a research note: {arg}")
    return path


def command_research(args: argparse.Namespace) -> int:
    if args.action == "pending":
        print(json.dumps(pending_research(args.min_age_minutes)))
        return 0
    path = research_note_path(args.file)
    if args.action == "claim":
        # Rename here rather than in the agent, so the agent needs no `mv` permission.
        _, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        name = research_note_name(path.stem, body)
        target, suffix = path.with_name(f"{name}.md"), 2
        while target != path and target.exists():
            target, suffix = path.with_name(f"{name}-{suffix}.md"), suffix + 1
        path = path.rename(target)
        write_text_atomic(path, set_research_status(path.read_text(encoding="utf-8"), "in-progress"))
        print(repo_relative(path))
        return 0
    write_text_atomic(path, set_research_status(path.read_text(encoding="utf-8"), args.status))
    print(f"research_status={args.status} file={repo_relative(path)}")
    return 0


DIGEST_OPEN_PLAN_STATUSES = ("in-progress", "ready", "planned")
TODO_PROJECT_RE = re.compile(r"^([a-z0-9][a-z0-9-]*):\s+(.+)$")
DATED_NOTE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def unchecked_items(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [match.group(1).strip() for match in re.finditer(r"(?m)^- \[ \] (.+)$", path.read_text(encoding="utf-8"))]


PICKUP_ITEM_RE = re.compile(r"^- \[([ xX])\] (.+)$")
PICKUP_QUESTION_RE = re.compile(r"^\s+- ❓\s*\(agent, (\d{4}-\d{2}-\d{2})\):\s*(.+)$")
PICKUP_ANSWER_RE = re.compile(r"^\s+- A:\s*\S")


def pickup_items(path: Path) -> list[dict[str, Any]]:
    """Unchecked items of PICKUP.md or todo.md, each with the agent's questions that no `A:` line
    answers yet.

    The daily triage agent asks under an item as `  - ❓ (agent, YYYY-MM-DD): question`; Adam
    answers with an indented `  - A: answer` after it. An item with an open question waits."""
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        item = PICKUP_ITEM_RE.match(line)
        if item:
            current = {"text": item.group(2).strip(), "open_questions": []} if item.group(1) == " " else None
            if current:
                items.append(current)
        elif line.strip() and not line[0].isspace():
            current = None
        elif current is not None:
            question = PICKUP_QUESTION_RE.match(line)
            if question:
                current["open_questions"].append({"asked": question.group(1), "question": question.group(2).strip()})
            elif PICKUP_ANSWER_RE.match(line) and current["open_questions"]:
                current["open_questions"].pop()
    return items


def command_pickup(args: argparse.Namespace) -> int:
    path = TODO_PATH if getattr(args, "file", "pickup") == "todo" else WIKI_DIR / "PICKUP.md"
    print(json.dumps(pickup_items(path)))
    return 0


def note_title(path: Path, frontmatter: dict[str, Any], body: str) -> str:
    heading = re.search(r"(?m)^# (.+)$", body)
    return str(frontmatter.get("title") or (heading.group(1) if heading else path.stem)).strip()


def digest_data(as_of: date) -> dict[str, Any]:
    """Everything outstanding in the vault, grouped by project, for the daily digest email."""
    projects: dict[str, dict[str, Any]] = defaultdict(lambda: {"todos": [], "plans": [], "last_activity": None})
    unsorted = []
    for item in unchecked_items(TODO_PATH):
        match = TODO_PROJECT_RE.match(item)
        if match:
            projects[match.group(1)]["todos"].append(match.group(2))
        else:
            unsorted.append(item)

    plan_paths = sorted(WIKI_DIR.glob("projects/*/plans/*.md")) + sorted(WIKI_DIR.glob("pages/*.md"))
    for path in plan_paths:
        frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if frontmatter.get("type", "plan" if path.parent.name == "plans" else None) != "plan":
            continue
        if frontmatter.get("status") not in DIGEST_OPEN_PLAN_STATUSES:
            continue
        project = path.parent.parent.name if path.parent.name == "plans" else "unsorted"
        projects[project]["plans"].append({"title": note_title(path, frontmatter, body),
                                           "status": frontmatter["status"], "path": wiki_relative(path)})

    for slug, project in projects.items():
        dated = [note.stem[:10] for note in (WIKI_DIR / "projects" / slug).glob("*/*.md") if DATED_NOTE_RE.match(note.stem)]
        project["last_activity"] = max(dated, default=None)
        project["slug"] = slug

    since = (as_of - timedelta(days=1)).isoformat()
    answered, failed = [], []
    for path in iter_note_files(WIKI_DIR / "research"):
        frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        entry = {"title": note_title(path, frontmatter, body), "path": wiki_relative(path)}
        if frontmatter.get("status") == "done" and str(frontmatter.get("updated", "")) >= since:
            answered.append(entry)
        elif frontmatter.get("status") == "failed":
            failed.append(entry)

    return {
        "date": as_of.isoformat(),
        "pickup": unchecked_items(WIKI_DIR / "PICKUP.md"),
        # The triage agent's unanswered questions, from PICKUP.md and then todo.md.
        "pickup_questions": [{"item": item["text"], **question}
                             for path in (WIKI_DIR / "PICKUP.md", TODO_PATH)
                             for item in pickup_items(path) for question in item["open_questions"]],
        "research": {"answered": answered, "failed": failed},
        # Most recently active first: the digest is about current projects.
        "projects": sorted(projects.values(), key=lambda project: project["last_activity"] or "", reverse=True),
        "unsorted_todos": unsorted,
    }


def command_digest(_: argparse.Namespace) -> int:
    print(json.dumps(digest_data(date.today())))
    return 0


SESSION_LOG_MAX_CHARS = 4000


def session_log_bullet(text: str) -> str:
    """One bullet: control characters dropped, continuation lines indented."""
    text = re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)).strip()
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if not lines:
        raise WikiError("session-log text is empty")
    if len(text) > SESSION_LOG_MAX_CHARS:
        raise WikiError(f"session-log text is over {SESSION_LOG_MAX_CHARS} characters")
    first, rest = lines[0], lines[1:]
    return "\n".join([f"- {first.removeprefix('- ')}", *(f"  {line}" for line in rest)])


def append_session_log(text: str, bullet: str, source: str) -> str:
    text = text.rstrip("\n")
    gap = "\n\n" if text.rsplit("\n", 1)[-1].startswith("#") else "\n"   # a list after a heading
    return text + f"{gap}{bullet}\n<!-- source: {source} -->\n"


def new_session_log(project: str) -> str:
    return (f"---\ntitle: {TODAY} {project} Session Log\ntype: journal\nproject: {project}\n"
            f"created: {TODAY}\nupdated: {TODAY}\ntags:\n  - journal\n  - session-log\n---\n\n"
            f"# {TODAY} {project} Session Log\n")


def command_session_log(args: argparse.Namespace) -> int:
    """Append one bullet to wiki/projects/<project>/session-logs/<today>.md. The text may come
    base64-encoded (--text-b64), so callers like n8n never put it through a shell."""
    if not PROJECT_SLUG_RE.fullmatch(args.project):
        raise WikiError(f"bad project slug: {args.project!r}")
    project_dir = WIKI_DIR / "projects" / args.project
    if not project_dir.is_dir():
        raise WikiError(f"no such project: {repo_relative(project_dir)}")
    if not re.fullmatch(r"[a-z0-9-]{1,40}", args.source):
        raise WikiError(f"bad source: {args.source!r}")
    if args.text_b64 is not None:
        try:
            raw = base64.b64decode(args.text_b64, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as error:
            raise WikiError(f"--text-b64 is not base64 UTF-8: {error}") from error
    else:
        raw = args.text
    bullet = session_log_bullet(raw)
    path = project_dir / "session-logs" / f"{TODAY}.md"
    path.parent.mkdir(exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else new_session_log(args.project)
    text = set_frontmatter_value(append_session_log(text, bullet, args.source), "updated", TODAY)
    write_text_atomic(path, text)
    print(f"session_log=ok file={repo_relative(path)}")
    return 0


@dataclass
class ContentItem:
    """One stage file in wiki/content/, keyed by its slug."""

    slug: str
    stage: str
    channel: str
    note: Note


def split_output_name(stem: str) -> tuple[str, str]:
    """`slug--channel` -> (slug, channel); a bare stem has no channel."""
    slug, separator, channel = stem.partition("--")
    return (slug, channel) if separator else (stem, "")


def content_items() -> list[ContentItem]:
    stage_by_dir = {folder_name: stage for stage, folder_name in CONTENT_DIRS.items()}
    items: list[ContentItem] = []
    for note in load_catalog_notes():
        stage = stage_by_dir.get(catalog_dir_key(note.rel_path))
        if stage is None:
            continue
        stem = Path(note.rel_path).stem
        slug, channel = split_output_name(stem) if stage == "output" else (stem, "")
        items.append(ContentItem(slug=slug, stage=stage, channel=channel, note=note))
    return items


def content_problems(items: list[ContentItem], stale_days: int | None) -> list[str]:
    """Structural problems, plus idle developing ideas unless stale_days is None."""
    problems: list[str] = []
    idea_slugs = {item.slug for item in items if item.stage == "idea"}

    for item in sorted(items, key=lambda entry: entry.note.rel_path):
        note, stage = item.note, item.stage
        if stage != "idea" and item.slug not in idea_slugs:
            problems.append(f"{note.rel_path}: no idea for slug `{item.slug}`")

        declared = note.frontmatter.get("slug")
        if isinstance(declared, str) and declared.strip() and declared.strip() != item.slug:
            problems.append(f"{note.rel_path}: frontmatter slug `{declared.strip()}` != filename slug `{item.slug}`")

        status = str(note.frontmatter.get("status", "")).strip()
        allowed = CONTENT_STATUSES[stage]
        if status not in allowed:
            shown = status or "(missing)"
            problems.append(f"{note.rel_path}: status `{shown}` not one of {', '.join(allowed)}")

        if stage == "output":
            channel = str(note.frontmatter.get("channel", "")).strip()
            if item.channel and channel and channel != item.channel:
                problems.append(f"{note.rel_path}: frontmatter channel `{channel}` != filename channel `{item.channel}`")

    draft_slugs = {item.slug for item in items if item.stage == "draft"}
    for item in sorted((i for i in items if i.stage == "idea"), key=lambda entry: entry.slug):
        if item.slug in draft_slugs:
            continue
        status = str(item.note.frontmatter.get("status", "")).strip()
        if status == "drafted":
            problems.append(f"{item.note.rel_path}: status `drafted` but no draft for slug `{item.slug}`")
            continue
        # `raw` is the idea bank and may sit indefinitely; only in-flight ideas go stale.
        if status != "developing" or stale_days is None:
            continue
        cutoff = date.fromisoformat(TODAY) - timedelta(days=stale_days)
        touched = str(item.note.frontmatter.get("updated") or item.note.frontmatter.get("created") or "").strip()
        try:
            if date.fromisoformat(touched) < cutoff:
                problems.append(f"{item.note.rel_path}: idle since {touched}, no draft ({stale_days}+ days)")
        except ValueError:
            problems.append(f"{item.note.rel_path}: unreadable created/updated date `{touched or '(missing)'}`")
    return problems


SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# Status the previous stage moves to once the next stage exists.
ADVANCED_STATUS = {"idea": "drafted", "draft": "ready"}


def content_path(stage: str, slug: str, channel: str = "") -> Path:
    name = f"{slug}--{channel}" if (stage == "output" and channel) else slug
    return WIKI_DIR / CONTENT_DIRS[stage] / f"{name}.md"


def yaml_quote(value: str) -> str:
    """Quote a frontmatter scalar - titles routinely contain `:` and `?`."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def content_note_text(
    stage: str,
    slug: str,
    title: str,
    *,
    project: str = "",
    channel: str = "",
    spark: str = "",
) -> str:
    """The single definition of a content note's shape.

    wiki/templates/content-*-template.md mirror this for the Obsidian-side
    human path; `content status` validates whichever route produced the file,
    so the two can't drift silently.
    """
    lines = [
        "---",
        f"title: {yaml_quote(title)}",
        f"type: {stage}",
        f"slug: {slug}",
        f"status: {CONTENT_STATUSES[stage][0]}",
        f"created: {TODAY}",
        f"updated: {TODAY}",
    ]
    if stage == "output":
        lines.append(f"channel: {channel}")
        lines.extend(["published:", "url:"])
    if project:
        lines.append(f"project: {project}")
    lines.append("tags:")
    lines.append("  - content")
    if project:
        lines.append(f"  - {project}")
    lines.extend(["---", "", f"# {title}", ""])

    if stage == "idea":
        lines.extend(["## The Spark", "", spark or "_What prompted this._", ""])
        lines.extend(["## Why It Might Land", "", "- ", "", "## Possible Channels", "", "- ", ""])
    elif stage == "draft":
        lines.extend([f"Idea: [{slug}](../ideas/{slug}.md)", "", "## Argument", ""])
        lines.extend(["The one thing this piece is actually claiming.", "", "## Draft", "", "## Open Questions", "", "- ", ""])
    else:
        lines.extend([f"Draft: [{slug}](../drafts/{slug}.md)", "", "## Final Copy", ""])
        lines.extend(["## Publication Notes", "", "- ", ""])
    return "\n".join(lines)


def command_content_new(args: argparse.Namespace) -> int:
    slug = args.slug.strip()
    if not SLUG_PATTERN.fullmatch(slug):
        raise WikiError(f"slug must be kebab-case ([a-z0-9] and single hyphens): `{slug}`")
    path = content_path("idea", slug)
    if path.exists():
        raise WikiError(f"already exists: {repo_relative(path)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    title = (args.title or slug.replace("-", " ")).strip()
    write_text_atomic(path, content_note_text("idea", slug, title, project=args.project or "", spark=args.spark or ""))
    print(f"content_new={repo_relative(path)}")
    return 0


def command_content_promote(args: argparse.Namespace) -> int:
    slug = args.slug.strip()
    stage = args.to
    channel = (args.channel or "").strip()
    if stage == "output" and channel and not SLUG_PATTERN.fullmatch(channel):
        raise WikiError(f"channel must be kebab-case: `{channel}`")

    previous_stage = "idea" if stage == "draft" else "draft"
    previous_path = content_path(previous_stage, slug)
    if not previous_path.exists():
        raise WikiError(
            f"no {previous_stage} for slug `{slug}` ({repo_relative(previous_path)} missing) - "
            f"the stages are a chain, so create the {previous_stage} first"
        )

    path = content_path(stage, slug, channel)
    if path.exists():
        raise WikiError(f"already exists: {repo_relative(path)}")

    previous_text = previous_path.read_text(encoding="utf-8")
    previous_frontmatter, _ = parse_frontmatter(previous_text)
    title = str(previous_frontmatter.get("title") or slug.replace("-", " ")).strip()
    project = str(previous_frontmatter.get("project") or "").strip()

    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, content_note_text(stage, slug, title, project=project, channel=channel))

    # Link forward from the previous stage, mirroring the back-link in content_note_text.
    link = f"[{path.stem}](../{path.parent.name}/{path.name})"
    forward_line = f"{stage.capitalize()}: {link}"
    updated_text = previous_text if link in previous_text else previous_text.rstrip("\n") + f"\n\n{forward_line}\n"

    # Advance the previous stage, but never walk a status backwards.
    advanced = ADVANCED_STATUS[previous_stage]
    current = str(previous_frontmatter.get("status") or "").strip()
    order = CONTENT_STATUSES[previous_stage]
    if current in order and order.index(advanced) > order.index(current):
        updated_text = set_frontmatter_value(updated_text, "status", advanced)
        print(f"{previous_stage}_status={advanced} file={repo_relative(previous_path)}")
    if updated_text != previous_text:
        write_text_atomic(previous_path, updated_text)
    print(f"content_promote={repo_relative(path)}")
    return 0


def command_content(args: argparse.Namespace) -> int:
    if args.action == "new":
        return command_content_new(args)
    if args.action == "promote":
        return command_content_promote(args)
    items = content_items()
    by_slug: dict[str, list[ContentItem]] = defaultdict(list)
    for item in items:
        by_slug[item.slug].append(item)

    if not by_slug:
        print("content_slugs=0")
        return 0

    width = max(len(slug) for slug in by_slug)
    for slug in sorted(by_slug):
        stages = by_slug[slug]
        cells = []
        for stage in CONTENT_DIRS:
            matching = [item for item in stages if item.stage == stage]
            if not matching:
                cells.append(f"{stage}:-")
                continue
            statuses = ",".join(
                f"{item.channel or stage}={str(item.note.frontmatter.get('status', '')).strip() or '?'}"
                for item in sorted(matching, key=lambda entry: entry.channel)
            )
            cells.append(f"{stage}:{statuses}")
        print(f"{slug.ljust(width)}  {'  '.join(cells)}")

    problems = content_problems(items, args.stale_days)
    print(f"\ncontent_slugs={len(by_slug)} files={len(items)} problems={len(problems)}")
    for problem in problems:
        print(f"- {problem}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LLM wiki maintenance tool")
    subparsers = parser.add_subparsers(dest="command", required=True)

    commands = {
        "doctor": command_doctor,
        "build": command_build,
        "lint": command_lint,
        "source-scan": command_source_scan,
        "source-lint": command_source_lint,
        "source-delta": command_source_delta,
        "source-coverage": command_source_coverage,
        "search-catalog": command_search_catalog,
        "promotion-candidates": command_promotion_candidates,
        "orphan-notes": command_orphan_notes,
        "cross-link-candidates": command_cross_link_candidates,
        "dead-links": command_dead_links,
        "root-inbox": command_root_inbox,
        "log": command_log,
        "todo": command_todo,
        "plan": command_plan,
        "session-log": command_session_log,
        "content": command_content,
        "research": command_research,
        "digest": command_digest,
        "pickup": command_pickup,
    }

    subparsers.add_parser("doctor")
    subparsers.add_parser("build")
    subparsers.add_parser("lint")
    scan_parser = subparsers.add_parser("source-scan")
    scan_parser.add_argument("--update", action="store_true")
    scan_parser.add_argument("--accept-covered", action="store_true")
    subparsers.add_parser("source-lint")
    subparsers.add_parser("source-delta")
    subparsers.add_parser("source-coverage")
    search_parser = subparsers.add_parser("search-catalog")
    search_parser.add_argument("--query", required=True)
    promotion_parser = subparsers.add_parser("promotion-candidates")
    promotion_parser.add_argument("--mode", choices=["phrases", "names"], required=True)
    promotion_parser.add_argument("--min-count", type=int, default=2)
    promotion_parser.add_argument("--limit", type=int, default=20)
    promotion_parser.add_argument(
        "--note-types",
        default="journal,topic,entity,synthesis,crm,source",
        help="comma-separated note types to scan",
    )
    subparsers.add_parser("orphan-notes")
    cross_link_parser = subparsers.add_parser("cross-link-candidates")
    cross_link_parser.add_argument("--max-per-file", type=int, default=25)
    subparsers.add_parser("dead-links")
    subparsers.add_parser("root-inbox")
    log_parser = subparsers.add_parser("log")
    log_parser.add_argument("--title", required=True)
    log_parser.add_argument("--details", required=True)
    todo_parser = subparsers.add_parser("todo")
    todo_subparsers = todo_parser.add_subparsers(dest="action", required=True)
    todo_add_parser = todo_subparsers.add_parser("add")
    todo_add_parser.add_argument("--text", required=True, help='item text, e.g. "project-slug: do the thing"')
    todo_check_parser = todo_subparsers.add_parser("check")
    todo_check_parser.add_argument("--match", required=True, help="substring identifying exactly one unchecked item")
    todo_check_parser.add_argument("--note", help="appended after the item as ` — note`")
    todo_archive_parser = todo_subparsers.add_parser("archive")
    todo_archive_parser.add_argument(
        "--include-undated", action="store_true", help="also archive legacy checked items with no completion date"
    )
    plan_parser = subparsers.add_parser("plan")
    plan_subparsers = plan_parser.add_subparsers(dest="action", required=True)
    plan_status_parser = plan_subparsers.add_parser("set-status")
    plan_status_parser.add_argument("--project", required=True)
    plan_status_parser.add_argument("--plan", "--date", dest="plan", required=True,
                                    help="plan file name without .md: YYYY-MM-DD or YYYY-MM-DD-slug")
    plan_status_parser.add_argument("--status", required=True, choices=PLAN_STATUSES)
    plan_status_parser.add_argument("--note", help="replaces the body's **Status:** line text")
    plan_status_parser.add_argument("--tick-b64", help="checkbox items to tick: a base64 JSON list of their exact text")
    plan_list_parser = plan_subparsers.add_parser("list", help="print matching plans as JSON")
    plan_list_parser.add_argument("--status", required=True, choices=PLAN_STATUSES)
    session_log_parser = subparsers.add_parser(
        "session-log", help="append a bullet to a project's session log for today")
    session_log_parser.add_argument("--project", required=True)
    session_text = session_log_parser.add_mutually_exclusive_group(required=True)
    session_text.add_argument("--text", help="the bullet; extra lines become indented continuation lines")
    session_text.add_argument("--text-b64", help="the same, base64-encoded UTF-8 (shell-safe)")
    session_log_parser.add_argument("--source", default="manual",
                                    help="who wrote it, recorded as a comment (e.g. agent-worker)")
    content_parser = subparsers.add_parser("content")
    content_subparsers = content_parser.add_subparsers(dest="action", required=True)
    content_status_parser = content_subparsers.add_parser("status")
    content_status_parser.add_argument(
        "--stale-days", type=int, default=30, help="flag developing ideas with no draft older than this"
    )
    content_new_parser = content_subparsers.add_parser("new")
    content_new_parser.add_argument("--slug", required=True, help="kebab-case join key, also the filename")
    content_new_parser.add_argument("--title", help="human-readable title (defaults to the slug, de-hyphenated)")
    content_new_parser.add_argument("--spark", help="the idea itself, one or two sentences")
    content_new_parser.add_argument("--project", help="tracked project slug, when the content is about one")
    content_promote_parser = content_subparsers.add_parser("promote")
    content_promote_parser.add_argument("--slug", required=True)
    content_promote_parser.add_argument("--to", required=True, choices=["draft", "output"])
    content_promote_parser.add_argument("--channel", help="output only, e.g. newsletter / x-thread / blog")

    subparsers.add_parser("digest", help="print outstanding todos, plans and research as JSON for the daily email")
    pickup_parser = subparsers.add_parser(
        "pickup", help="print unchecked PICKUP.md (or todo.md) items and their unanswered agent questions as JSON")
    pickup_parser.add_argument("--file", choices=("pickup", "todo"), default="pickup")
    research_parser = subparsers.add_parser("research")
    research_subparsers = research_parser.add_subparsers(dest="action", required=True)
    research_pending_parser = research_subparsers.add_parser("pending", help="print waiting research notes as JSON")
    research_pending_parser.add_argument(
        "--min-age-minutes", type=int, default=10, help="skip notes edited more recently than this (still being typed)"
    )
    research_claim_parser = research_subparsers.add_parser(
        "claim", help="rename to YYYY-MM-DD-slug.md, mark in-progress and print the new path")
    research_claim_parser.add_argument("--file", required=True, help="repo-relative path, e.g. wiki/research/x.md")
    research_status_parser = research_subparsers.add_parser("set-status")
    research_status_parser.add_argument("--file", required=True, help="repo-relative path, e.g. wiki/research/x.md")
    research_status_parser.add_argument("--status", required=True, choices=RESEARCH_STATUSES)

    parser.set_defaults(func=lambda args: commands[args.command](args))
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except WikiError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
