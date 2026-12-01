from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any

PARA_CATEGORIES: tuple[str, ...] = (
    "Inbox",
    "Projects",
    "Areas",
    "Resources",
    "Archives",
)

VALID_TYPES: tuple[str, ...] = (
    "inbox",
    "project",
    "area",
    "resource",
    "archive",
    "moc",
)

VALID_STATUSES: tuple[str, ...] = (
    "inbox",
    "active",
    "done",
    "archived",
)

DEFAULT_TYPE_BY_CATEGORY: dict[str, str] = {
    "Inbox": "inbox",
    "Projects": "project",
    "Areas": "area",
    "Resources": "resource",
    "Archives": "archive",
}

DEFAULT_STATUS_BY_CATEGORY: dict[str, str] = {
    "Inbox": "inbox",
    "Projects": "active",
    "Areas": "active",
    "Resources": "active",
    "Archives": "archived",
}

KNOWN_FRONTMATTER_KEYS: tuple[str, ...] = (
    "title",
    "created",
    "updated",
    "type",
    "status",
    "tags",
    "source",
)

_WINDOWS_FORBIDDEN_CHARS = set('\\/:*?"<>|')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_TOP_LEVEL_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(.*)$")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n]+?)\]\]")
_TOKEN_RE = re.compile(r"[0-9A-Za-zА-Яа-яІіЇїЄєҐґ_-]+")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\r\n]+`")


class NoteError(Exception):
    """Base error for note storage operations."""


class ValidationError(NoteError):
    """Raised when note input or path fails validation."""


class ConflictError(NoteError):
    """Raised when file mtime on disk changed since the client loaded it."""


class NoteNotFoundError(NoteError):
    """Raised when a requested note does not exist."""


@dataclass
class NoteRecord:
    rel_path: str
    category: str
    filename: str
    mtime_ns: int
    title: str
    created: str
    updated: str
    note_type: str
    status: str
    tags: list[str]
    source: str
    body: str
    unknown_blocks: list[tuple[str, list[str]]] = field(default_factory=list)
    outlinks: list[str] = field(default_factory=list)
    backlinks: list[dict[str, str]] = field(default_factory=list)
    tokens: set[str] = field(default_factory=set)
    search_blob: str = ""

    def to_summary(self) -> dict[str, Any]:
        return {
            "rel_path": self.rel_path,
            "category": self.category,
            "filename": self.filename,
            "mtime_ns": str(self.mtime_ns),
            "title": self.title,
            "created": self.created,
            "updated": self.updated,
            "type": self.note_type,
            "status": self.status,
            "tags": list(self.tags),
            "source": self.source,
            "snippet": _make_snippet(self.body),
        }

    def to_detail(self, title_index: dict[str, str]) -> dict[str, Any]:
        links_info = []
        seen: set[str] = set()
        for target_title in self.outlinks:
            key = target_title.casefold()
            if key in seen:
                continue
            seen.add(key)
            target_rel = title_index.get(key)
            links_info.append(
                {
                    "title": target_title,
                    "rel_path": target_rel,
                    "exists": target_rel is not None,
                }
            )
        return {
            **self.to_summary(),
            "body": self.body,
            "outlinks": links_info,
            "backlinks": list(self.backlinks),
        }


def _make_snippet(body: str, max_len: int = 160) -> str:
    lines: list[str] = []
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("```"):
            continue
        lines.append(stripped)
        if sum(len(x) for x in lines) >= max_len:
            break
    text = " ".join(lines)
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def validate_title_for_filename(title: str) -> str:
    """Validate note title so it is safe as a Windows filename (<title>.md)."""
    cleaned = title.strip()
    if not cleaned:
        raise ValidationError("Назва нотатки (title) не може бути порожньою.")
    if len(cleaned) > 150:
        raise ValidationError("Назва нотатки занадто довга (максимум 150 символів).")
    if cleaned in {".", ".."} or cleaned.endswith("."):
        raise ValidationError("Назва нотатки не може бути '.' або '..' чи закінчуватися крапкою.")
    if any(ord(ch) < 32 or ch in _WINDOWS_FORBIDDEN_CHARS for ch in cleaned):
        raise ValidationError(
            'Назва містить заборонені для Windows символи (\\ / : * ? " < > |).'
        )
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES:
        raise ValidationError(f"Назва '{cleaned}' зарезервована операційною системою Windows.")
    return cleaned


def _unquote_yaml_scalar(value: str) -> str:
    s = value.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        inner = s[1:-1]
        if s[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        else:
            inner = inner.replace("''", "'")
        return inner
    return s


def _quote_yaml_scalar(value: str) -> str:
    if value == "":
        return '""'
    needs_quotes = (
        value.strip() != value
        or ": " in value
        or value.endswith(":")
        or value.startswith(("#", "-", "[", "{", '"', "'", "&", "*", "!", "|", ">", "%", "@", "`"))
        or " #" in value
        or "\n" in value
        or "\r" in value
    )
    if not needs_quotes:
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_inline_list(raw: str) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    current: list[str] = []
    quote_char: str | None = None
    escape_next = False
    for ch in inner:
        if escape_next:
            current.append(ch)
            escape_next = False
            continue
        if quote_char == '"' and ch == "\\":
            current.append(ch)
            escape_next = True
            continue
        if quote_char:
            if ch == quote_char:
                quote_char = None
            current.append(ch)
            continue
        if ch in ('"', "'"):
            quote_char = ch
            current.append(ch)
        elif ch == ",":
            item = _unquote_yaml_scalar("".join(current))
            if item:
                items.append(item)
            current = []
        else:
            current.append(ch)
    tail = _unquote_yaml_scalar("".join(current))
    if tail:
        items.append(tail)
    return items


def parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], list[tuple[str, list[str]]], str]:
    """Parse limited YAML frontmatter and preserve unknown top-level blocks verbatim."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]

    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, [], normalized

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, [], normalized

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    if body.startswith("\n"):
        body = body[1:]

    blocks: list[tuple[str, list[str]]] = []
    current_key: str | None = None
    current_lines: list[str] = []
    for line in fm_lines:
        match = _TOP_LEVEL_KEY_RE.match(line)
        if match and not line.startswith((" ", "\t")):
            if current_key is not None:
                blocks.append((current_key, current_lines))
            current_key = match.group(1)
            current_lines = [line]
        else:
            if current_key is not None:
                current_lines.append(line)
            elif line.strip():
                blocks.append(("__raw__", [line]))
    if current_key is not None:
        blocks.append((current_key, current_lines))

    known_set = set(KNOWN_FRONTMATTER_KEYS)
    parsed: dict[str, Any] = {}
    unknown_blocks: list[tuple[str, list[str]]] = []

    for key, block_lines in blocks:
        if key not in known_set:
            unknown_blocks.append((key, block_lines))
            continue

        first_match = _TOP_LEVEL_KEY_RE.match(block_lines[0])
        rest = first_match.group(2).strip() if first_match else ""

        if key == "tags":
            if rest.startswith("[") and rest.endswith("]"):
                parsed["tags"] = _parse_inline_list(rest)
            elif not rest and len(block_lines) > 1:
                tag_list: list[str] = []
                for sub in block_lines[1:]:
                    sub_stripped = sub.strip()
                    if sub_stripped.startswith("- "):
                        val = _unquote_yaml_scalar(sub_stripped[2:])
                        if val:
                            tag_list.append(val)
                parsed["tags"] = tag_list
            elif rest:
                parsed["tags"] = [_unquote_yaml_scalar(rest)]
            else:
                parsed["tags"] = []
        else:
            parsed[key] = _unquote_yaml_scalar(rest)

    return parsed, unknown_blocks, body


def serialize_note(
    *,
    title: str,
    created: str,
    updated: str,
    note_type: str,
    status: str,
    tags: list[str],
    source: str,
    body: str,
    unknown_blocks: list[tuple[str, list[str]]] | None = None,
) -> str:
    clean_tags = [t.strip() for t in tags if t.strip()]
    tags_repr = "[" + ", ".join(_quote_yaml_scalar(t) for t in clean_tags) + "]"

    fm_lines = [
        "---",
        f"title: {_quote_yaml_scalar(title)}",
        f"created: {_quote_yaml_scalar(created)}",
        f"updated: {_quote_yaml_scalar(updated)}",
        f"type: {_quote_yaml_scalar(note_type)}",
        f"status: {_quote_yaml_scalar(status)}",
        f"tags: {tags_repr}",
        f"source: {_quote_yaml_scalar(source)}",
    ]

    if unknown_blocks:
        for _, block_lines in unknown_blocks:
            fm_lines.extend(block_lines)

    fm_lines.append("---")
    clean_body = body.replace("\r\n", "\n").replace("\r", "\n").lstrip("\n")
    if clean_body and not clean_body.endswith("\n"):
        clean_body += "\n"
    return "\n".join(fm_lines) + "\n\n" + clean_body


def extract_wikilinks(body: str) -> list[str]:
    """Extract [[Note Title]] targets outside code blocks and inline code."""
    stripped = _FENCED_CODE_RE.sub(" ", body)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    targets: list[str] = []
    for match in _WIKILINK_RE.finditer(stripped):
        raw = match.group(1).strip()
        if "|" in raw:
            raw = raw.split("|", 1)[0].strip()
        if raw:
            targets.append(raw)
    return targets


def tokenize_text(text: str) -> set[str]:
    """Tokenize text preserving technical identifiers (e.g. RCC_AHB1ENR, 0x40023830, RISC-V)."""
    tokens: set[str] = set()
    for match in _TOKEN_RE.finditer(text.casefold()):
        tok = match.group(0).strip("-_")
        if tok:
            tokens.add(tok)
    return tokens


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(target.parent),
            prefix=".tmp_",
            suffix=".md",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class NotesStore:
    """In-memory index over flat PARA Markdown notes in notes/."""

    def __init__(self, notes_root: Path) -> None:
        self.notes_root = notes_root.resolve()
        self._lock = threading.RLock()
        self._notes: dict[str, NoteRecord] = {}
        self._title_index: dict[str, str] = {}
        self._inverted_index: dict[str, set[str]] = {}
        self.ensure_para_dirs()
        self.reindex()

    def ensure_para_dirs(self) -> None:
        self.notes_root.mkdir(parents=True, exist_ok=True)
        for category in PARA_CATEGORIES:
            (self.notes_root / category).mkdir(parents=True, exist_ok=True)

    def _resolve_note_path(self, rel_path: str) -> tuple[str, Path]:
        normalized = rel_path.replace("\\", "/").strip("/")
        parts = normalized.split("/")
        if len(parts) != 2:
            raise ValidationError("Дозволена лише пласка структура у 5 категоріях PARA.")
        category, filename = parts
        if category not in PARA_CATEGORIES:
            raise ValidationError(f"Невідома категорія PARA: {category}")
        if not filename.lower().endswith(".md") or filename in {".md", "..md"}:
            raise ValidationError("Файл нотатки повинен мати розширення .md.")
        validate_title_for_filename(filename[:-3])

        candidate = (self.notes_root / category / filename).resolve()
        category_dir = (self.notes_root / category).resolve()
        if not candidate.is_relative_to(category_dir) or candidate.parent != category_dir:
            raise ValidationError("Недопустимий шлях до файлу нотатки.")
        return f"{category}/{filename}", candidate

    def _load_file(self, category: str, path: Path) -> NoteRecord:
        stat = path.stat()
        raw_text = path.read_text(encoding="utf-8")
        meta, unknown_blocks, body = parse_frontmatter(raw_text)

        fallback_title = path.stem
        title = str(meta.get("title") or fallback_title).strip() or fallback_title
        today_str = date.today().isoformat()
        created = str(meta.get("created") or today_str).strip() or today_str
        updated = str(meta.get("updated") or created).strip() or created
        note_type = str(meta.get("type") or DEFAULT_TYPE_BY_CATEGORY[category]).strip()
        status = str(meta.get("status") or DEFAULT_STATUS_BY_CATEGORY[category]).strip()
        raw_tags = meta.get("tags", [])
        tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        source = str(meta.get("source") or "").strip()

        rel_path = f"{category}/{path.name}"
        outlinks = extract_wikilinks(body)
        searchable = "\n".join([title, " ".join(tags), body])
        tokens = tokenize_text(searchable)

        return NoteRecord(
            rel_path=rel_path,
            category=category,
            filename=path.name,
            mtime_ns=stat.st_mtime_ns,
            title=title,
            created=created,
            updated=updated,
            note_type=note_type,
            status=status,
            tags=tags,
            source=source,
            body=body,
            unknown_blocks=unknown_blocks,
            outlinks=outlinks,
            tokens=tokens,
            search_blob=searchable.casefold(),
        )

    def _rebuild_derived_indexes(self) -> None:
        self._title_index.clear()
        self._inverted_index.clear()

        for rel_path in sorted(self._notes.keys()):
            record = self._notes[rel_path]
            record.backlinks = []
            title_key = record.title.casefold()
            if title_key not in self._title_index:
                self._title_index[title_key] = rel_path
            for token in record.tokens:
                self._inverted_index.setdefault(token, set()).add(rel_path)

        for source_rel in sorted(self._notes.keys()):
            source_note = self._notes[source_rel]
            seen_targets: set[str] = set()
            for target_title in source_note.outlinks:
                target_rel = self._title_index.get(target_title.casefold())
                if target_rel and target_rel not in seen_targets:
                    seen_targets.add(target_rel)
                    self._notes[target_rel].backlinks.append(
                        {
                            "rel_path": source_note.rel_path,
                            "title": source_note.title,
                            "category": source_note.category,
                        }
                    )

    def reindex(self) -> int:
        with self._lock:
            self.ensure_para_dirs()
            new_notes: dict[str, NoteRecord] = {}
            for category in PARA_CATEGORIES:
                cat_dir = self.notes_root / category
                for entry in sorted(cat_dir.iterdir(), key=lambda p: p.name.casefold()):
                    if entry.is_file() and entry.suffix.lower() == ".md":
                        record = self._load_file(category, entry)
                        new_notes[record.rel_path] = record
            self._notes = new_notes
            self._rebuild_derived_indexes()
            return len(self._notes)

    def get_categories_summary(self) -> list[dict[str, Any]]:
        with self._lock:
            counts = {cat: 0 for cat in PARA_CATEGORIES}
            for note in self._notes.values():
                if note.category in counts:
                    counts[note.category] += 1
            return [{"name": cat, "count": counts[cat]} for cat in PARA_CATEGORIES]

    def get_tags_summary(self) -> list[dict[str, Any]]:
        with self._lock:
            tag_counts: dict[str, int] = {}
            for note in self._notes.values():
                for tag in set(note.tags):
                    tag_counts[tag] = tag_counts.get(tag, 0) + 1
            return [
                {"tag": tag, "count": count}
                for tag, count in sorted(tag_counts.items(), key=lambda item: (-item[1], item[0].casefold()))
            ]

    def search_notes(
        self,
        *,
        query: str = "",
        category: str = "",
        tag: str = "",
    ) -> list[dict[str, Any]]:
        with self._lock:
            cat_filter = category.strip()
            if cat_filter and cat_filter not in PARA_CATEGORIES:
                raise ValidationError(f"Невідома категорія PARA: {cat_filter}")
            tag_filter = tag.strip().casefold()
            raw_query = query.strip()
            query_terms = [t.casefold() for t in raw_query.split() if t.strip()]

            candidates: list[NoteRecord] = []
            for note in self._notes.values():
                if cat_filter and note.category != cat_filter:
                    continue
                if tag_filter and all(t.casefold() != tag_filter for t in note.tags):
                    continue
                candidates.append(note)

            if not query_terms:
                candidates.sort(key=lambda n: (n.updated, n.title.casefold()), reverse=True)
                return [n.to_summary() for n in candidates]

            candidate_map = {n.rel_path: n for n in candidates}
            matched_rels: set[str] = set(candidate_map.keys())

            for term in query_terms:
                term_tokens = tokenize_text(term)
                term_matches: set[str] = set()
                if term_tokens and len(term_tokens) == 1 and next(iter(term_tokens)) == term:
                    tok = next(iter(term_tokens))
                    exact_hits = self._inverted_index.get(tok, set())
                    for rel in matched_rels:
                        if rel in exact_hits or tok in candidate_map[rel].search_blob:
                            term_matches.add(rel)
                else:
                    for rel in matched_rels:
                        if term in candidate_map[rel].search_blob:
                            term_matches.add(rel)
                matched_rels &= term_matches
                if not matched_rels:
                    return []

            def rank_key(note: NoteRecord) -> tuple[int, str, str]:
                score = 0
                title_cf = note.title.casefold()
                tags_cf = [t.casefold() for t in note.tags]
                for term in query_terms:
                    if term in title_cf:
                        score += 10
                    if any(term in t for t in tags_cf):
                        score += 5
                    if term in note.body.casefold():
                        score += 1
                return (-score, note.title.casefold(), note.rel_path)

            results = [candidate_map[rel] for rel in matched_rels]
            results.sort(key=rank_key)
            return [n.to_summary() for n in results]

    def get_note(self, rel_path: str) -> dict[str, Any]:
        with self._lock:
            norm_rel, _ = self._resolve_note_path(rel_path)
            note = self._notes.get(norm_rel)
            if note is None:
                raise NoteNotFoundError(f"Нотатку '{norm_rel}' не знайдено в індексі.")
            return note.to_detail(self._title_index)

    def resolve_title_to_rel_path(self, title: str) -> str | None:
        with self._lock:
            return self._title_index.get(title.strip().casefold())

    def get_title_index(self) -> dict[str, str]:
        with self._lock:
            return dict(self._title_index)

    def create_inbox_note(
        self,
        *,
        title: str,
        body: str = "",
        tags: list[str] | None = None,
        source: str = "власний конспект",
        note_type: str = "inbox",
        status: str = "inbox",
    ) -> dict[str, Any]:
        with self._lock:
            clean_title = validate_title_for_filename(title)
            if note_type not in VALID_TYPES:
                raise ValidationError(f"Недопустимий type: {note_type}")
            if status not in VALID_STATUSES:
                raise ValidationError(f"Недопустимий status: {status}")

            inbox_dir = (self.notes_root / "Inbox").resolve()
            inbox_dir.mkdir(parents=True, exist_ok=True)
            target_path = (inbox_dir / f"{clean_title}.md").resolve()
            if not target_path.is_relative_to(inbox_dir):
                raise ValidationError("Недопустимий шлях для створення нотатки.")

            for existing in inbox_dir.iterdir():
                if existing.is_file() and existing.name.casefold() == f"{clean_title}.md".casefold():
                    raise ConflictError(f"Нотатка '{clean_title}' вже існує в Inbox.")

            today_str = date.today().isoformat()
            clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
            clean_source = source.strip() or "власний конспект"
            serialized = serialize_note(
                title=clean_title,
                created=today_str,
                updated=today_str,
                note_type=note_type,
                status=status,
                tags=clean_tags,
                source=clean_source,
                body=body,
            )
            _atomic_write_text(target_path, serialized)
            record = self._load_file("Inbox", target_path)
            self._notes[record.rel_path] = record
            self._rebuild_derived_indexes()
            return record.to_detail(self._title_index)

    def update_note(
        self,
        *,
        rel_path: str,
        expected_mtime_ns: int,
        title: str,
        body: str,
        note_type: str,
        status: str,
        tags: list[str],
        source: str,
    ) -> dict[str, Any]:
        with self._lock:
            norm_rel, old_path = self._resolve_note_path(rel_path)
            if not old_path.exists():
                raise NoteNotFoundError("Файл нотатки відсутній на диску. Натисніть «Переіндексувати».")

            current_stat = old_path.stat()
            if current_stat.st_mtime_ns != expected_mtime_ns:
                raise ConflictError(
                    "Файл змінено на диску після відкриття (конфлікт mtime). "
                    "Натисніть «Переіндексувати», щоб завантажити актуальну версію."
                )

            clean_title = validate_title_for_filename(title)
            if note_type not in VALID_TYPES:
                raise ValidationError(f"Недопустимий type: {note_type}")
            if status not in VALID_STATUSES:
                raise ValidationError(f"Недопустимий status: {status}")

            category = norm_rel.split("/", 1)[0]
            category_dir = (self.notes_root / category).resolve()
            # Keep requested filename casing: Path.resolve() on Windows adopts existing NTFS case.
            new_path = category_dir / f"{clean_title}.md"
            if not new_path.resolve().is_relative_to(category_dir) or new_path.parent != category_dir:
                raise ValidationError("Недопустимий шлях для збереження нотатки.")

            if new_path.name.casefold() != old_path.name.casefold():
                for existing in category_dir.iterdir():
                    if existing.is_file() and existing.name.casefold() == new_path.name.casefold():
                        raise ConflictError(f"Файл із назвою '{clean_title}.md' вже існує в {category}.")

            disk_text = old_path.read_text(encoding="utf-8")
            disk_meta, unknown_blocks, _ = parse_frontmatter(disk_text)
            today_str = date.today().isoformat()
            created = str(disk_meta.get("created") or today_str).strip() or today_str
            clean_tags = [str(t).strip() for t in tags if str(t).strip()]

            serialized = serialize_note(
                title=clean_title,
                created=created,
                updated=today_str,
                note_type=note_type,
                status=status,
                tags=clean_tags,
                source=source.strip(),
                body=body,
                unknown_blocks=unknown_blocks,
            )

            if old_path.name != new_path.name and old_path.name.casefold() == new_path.name.casefold():
                # Windows NTFS case-only rename: compare names (WindowsPath != is case-insensitive)
                tmp_stage = category_dir / f".rename_{os.getpid()}_{threading.get_ident()}.tmp"
                _atomic_write_text(tmp_stage, serialized)
                old_path.unlink()
                os.replace(tmp_stage, new_path)
            else:
                _atomic_write_text(new_path, serialized)
                if old_path.name != new_path.name and old_path.exists():
                    old_path.unlink()

            if norm_rel in self._notes and f"{category}/{new_path.name}" != norm_rel:
                del self._notes[norm_rel]

            updated_record = self._load_file(category, new_path)
            self._notes[updated_record.rel_path] = updated_record
            self._rebuild_derived_indexes()
            return updated_record.to_detail(self._title_index)
