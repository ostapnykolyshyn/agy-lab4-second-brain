from __future__ import annotations

import html
import re
from typing import Mapping

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_START_RE = re.compile(r"^```([A-Za-z0-9_+-]*)\s*$")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$")
_UL_RE = re.compile(r"^[-*]\s+(.*)$")
_OL_RE = re.compile(r"^\d+\.\s+(.*)$")
_HR_RE = re.compile(r"^([-*_])(?:\s*\1){2,}\s*$")
_BLOCKQUOTE_RE = re.compile(r"^>\s?(.*)$")

_INLINE_CODE_RE = re.compile(r"`([^`\r\n]+)`")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n]+?)\]\]")
_MD_LINK_RE = re.compile(r"\[([^\[\]\r\n]+)\]\(([^()\r\n\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _render_inline(raw_text: str, title_index: Mapping[str, str]) -> str:
    """Render inline Markdown safely using placeholders for code spans and links."""
    placeholders: list[str] = []

    def stash(html_fragment: str) -> str:
        token = f"\x00PH{len(placeholders)}\x00"
        placeholders.append(html_fragment)
        return token

    def replace_code(match: re.Match[str]) -> str:
        return stash(f"<code>{html.escape(match.group(1), quote=True)}</code>")

    text = _INLINE_CODE_RE.sub(replace_code, raw_text)

    def replace_wikilink(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if "|" in inner:
            target_title, display = inner.split("|", 1)
            target_title = target_title.strip()
            display = display.strip() or target_title
        else:
            target_title = inner
            display = inner

        escaped_display = html.escape(display, quote=True)
        rel_path = title_index.get(target_title.casefold())
        if rel_path is not None:
            escaped_rel = html.escape(rel_path, quote=True)
            return stash(
                f'<a href="#" class="wikilink" data-rel-path="{escaped_rel}">{escaped_display}</a>'
            )
        return stash(
            f'<span class="wikilink wikilink-broken" title="Нотатку не знайдено">'
            f"{escaped_display} <small>(не знайдено)</small></span>"
        )

    text = _WIKILINK_RE.sub(replace_wikilink, text)

    def replace_md_link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1), quote=True)
        url = match.group(2).strip()
        lower = url.lower()
        if lower.startswith(("http://", "https://")):
            escaped_url = html.escape(url, quote=True)
            return stash(
                f'<a href="{escaped_url}" target="_blank" rel="noopener noreferrer">{label}</a>'
            )
        return stash(f"{label} ({html.escape(url, quote=True)})")

    text = _MD_LINK_RE.sub(replace_md_link, text)

    escaped = html.escape(text, quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)

    for idx, fragment in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", fragment)
    return escaped


def render_markdown(markdown_text: str, title_index: Mapping[str, str] | None = None) -> str:
    """Render a safe subset of Markdown to HTML with strict html.escape protection."""
    index = title_index or {}
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block -> monospace <pre><code> without syntax highlighting
        fence_match = _FENCE_START_RE.match(stripped)
        if fence_match:
            lang = fence_match.group(1)
            code_lines: list[str] = []
            i += 1
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < total:
                i += 1
            escaped_code = html.escape("\n".join(code_lines), quote=True)
            lang_attr = f' data-lang="{html.escape(lang, quote=True)}"' if lang else ""
            out.append(f"<pre><code{lang_attr}>{escaped_code}</code></pre>")
            continue

        # Headings
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            content = _render_inline(heading_match.group(2).strip(), index)
            out.append(f"<h{level}>{content}</h{level}>")
            i += 1
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            out.append("<hr>")
            i += 1
            continue

        # Simple Markdown table
        if "|" in line and i + 1 < total and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            headers = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < total and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_table_row(lines[i]))
                i += 1

            th_html = "".join(f"<th>{_render_inline(cell, index)}</th>" for cell in headers)
            body_rows_html: list[str] = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(
                    f"<td>{_render_inline(cell, index)}</td>" for cell in padded[: len(headers)]
                )
                body_rows_html.append(f"<tr>{tds}</tr>")
            out.append(
                f"<table><thead><tr>{th_html}</tr></thead>"
                f"<tbody>{''.join(body_rows_html)}</tbody></table>"
            )
            continue

        # Unordered list
        if _UL_RE.match(line):
            items: list[str] = []
            while i < total:
                ul_match = _UL_RE.match(lines[i])
                if not ul_match:
                    break
                items.append(f"<li>{_render_inline(ul_match.group(1).strip(), index)}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        # Ordered list
        if _OL_RE.match(line):
            items = []
            while i < total:
                ol_match = _OL_RE.match(lines[i])
                if not ol_match:
                    break
                items.append(f"<li>{_render_inline(ol_match.group(1).strip(), index)}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Blockquote
        if _BLOCKQUOTE_RE.match(line):
            quote_lines: list[str] = []
            while i < total:
                bq_match = _BLOCKQUOTE_RE.match(lines[i])
                if not bq_match:
                    break
                quote_lines.append(_render_inline(bq_match.group(1), index))
                i += 1
            out.append(f"<blockquote>{'<br>'.join(quote_lines)}</blockquote>")
            continue

        # Paragraph
        para_lines: list[str] = []
        while i < total:
            cur = lines[i]
            cur_stripped = cur.strip()
            if (
                not cur_stripped
                or _FENCE_START_RE.match(cur_stripped)
                or _HEADING_RE.match(cur)
                or _HR_RE.match(cur_stripped)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
                or _BLOCKQUOTE_RE.match(cur)
                or ("|" in cur and i + 1 < total and _TABLE_SEP_RE.match(lines[i + 1].strip()))
            ):
                break
            para_lines.append(_render_inline(cur_stripped, index))
            i += 1
        out.append(f"<p>{' '.join(para_lines)}</p>")

    return "\n".join(out)
