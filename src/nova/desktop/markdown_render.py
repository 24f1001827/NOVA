"""Zero-dependency GitHub-Flavored Markdown to styled Qt Rich Text HTML renderer."""

from __future__ import annotations

import html
import re

_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+?)\*(?!\*)")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:=-]+\|[\s|:=-]*$")


def _format_inline(raw: str) -> str:
    """Format inline markdown (code spans, links, bold, italic) safely with HTML escaping."""
    placeholders: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        code_txt = html.escape(match.group(1))
        idx = len(placeholders)
        placeholders.append(
            "<span style=\"background-color:#1a2030; color:#7dd3fc; "
            "font-family:'Cascadia Code','Consolas',monospace; font-size:12px; "
            f'padding:1px 5px;">{code_txt}</span>'
        )
        return f"\x00CODE{idx}\x00"

    def _stash_link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1))
        url = html.escape(match.group(2), quote=True)
        idx = len(placeholders)
        placeholders.append(
            f'<a href="{url}" style="color:#38bdf8; text-decoration:none;">{label}</a>'
        )
        return f"\x00CODE{idx}\x00"

    working = _INLINE_CODE_RE.sub(_stash_code, raw)
    working = _LINK_RE.sub(_stash_link, working)
    working = html.escape(working)
    working = _BOLD_RE.sub(r"<b style='color:#ffffff;'>\1</b>", working)
    working = _ITALIC_RE.sub(r"<i>\1</i>", working)

    for idx, snippet in enumerate(placeholders):
        working = working.replace(f"\x00CODE{idx}\x00", snippet)
    return working


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def _render_table(lines: list[str]) -> str:
    header_cells = _split_table_row(lines[0])
    body_rows = [_split_table_row(row) for row in lines[2:] if row.strip()]

    parts = [
        (
            '<table width="100%" cellspacing="0" cellpadding="7" '
            'style="border-collapse:collapse; margin:8px 0; border:1px solid #252b3d; '
            'background-color:#0d1018; font-size:13px;">'
        ),
        "<thead><tr>",
    ]
    for cell in header_cells:
        parts.append(
            '<th align="left" style="background-color:#171c29; color:#f4f4f5; '
            'font-weight:600; border-bottom:1px solid #2d354b; border-right:1px solid #1e2433;">'
            f"{_format_inline(cell)}</th>"
        )
    parts.append("</tr></thead><tbody>")

    for r_idx, row in enumerate(body_rows):
        bg = "#0f121b" if r_idx % 2 == 0 else "#131722"
        parts.append("<tr>")
        for c_idx in range(len(header_cells)):
            val = row[c_idx] if c_idx < len(row) else ""
            parts.append(
                f'<td style="background-color:{bg}; color:#d4d4d8; '
                'border-bottom:1px solid #1c2130; border-right:1px solid #1c2130;">'
                f"{_format_inline(val)}</td>"
            )
        parts.append("</tr>")

    parts.append("</tbody></table>")
    return "".join(parts)


def markdown_to_qt_html(markdown_text: str) -> str:
    """Convert Markdown (headings, tables, fenced code blocks, lists, inline styles) to Qt HTML."""
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block ```lang ... ```
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            code_html = html.escape("\n".join(code_lines))
            lang_hdr = (
                f'<div style="color:#71717a; font-size:10px; font-weight:600; '
                f'letter-spacing:0.8px; margin-bottom:5px;">{html.escape(lang.upper())}</div>'
                if lang
                else ""
            )
            out.append(
                '<div style="background-color:#090b10; border:1px solid #222738; '
                'padding:10px 12px; margin:8px 0;">'
                f"{lang_hdr}"
                "<pre style=\"margin:0; font-family:'Cascadia Code','Consolas',monospace; "
                f'font-size:12px; color:#e2e8f0; white-space:pre-wrap;">{code_html}</pre></div>'
            )
            continue

        # GFM Table (header row + separator row)
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            tbl_lines = [line, lines[i + 1]]
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                tbl_lines.append(lines[i])
                i += 1
            out.append(_render_table(tbl_lines))
            continue

        # Headings (#, ##, ###)
        heading_match = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            size_px = {1: 18, 2: 16, 3: 14}[level]
            out.append(
                f'<div style="font-size:{size_px}px; font-weight:700; color:#fafafa; '
                f'margin:10px 0 4px 0;">{_format_inline(heading_match.group(2))}</div>'
            )
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^[-*_]{3,}$", stripped):
            out.append('<hr style="border:none; border-top:1px solid #252b3d; margin:10px 0;">')
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            q_html = "<br>".join(_format_inline(q) for q in q_lines)
            out.append(
                '<div style="border-left:3px solid #38bdf8; padding:4px 0 4px 12px; '
                f'margin:6px 0; color:#a1a1aa;">{q_html}</div>'
            )
            continue

        # Unordered list
        if re.match(r"^[-*•]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*•]\s+", lines[i]):
                item_txt = re.sub(r"^\s*[-*•]\s+", "", lines[i]).strip()
                items.append(f'<li style="margin:3px 0;">{_format_inline(item_txt)}</li>')
                i += 1
            out.append(f'<ul style="margin:6px 0 6px 18px; padding:0;">{"".join(items)}</ul>')
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_txt = re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip()
                items.append(f'<li style="margin:3px 0;">{_format_inline(item_txt)}</li>')
                i += 1
            out.append(f'<ol style="margin:6px 0 6px 20px; padding:0;">{"".join(items)}</ol>')
            continue

        # Regular paragraph (group contiguous plain lines)
        para_lines: list[str] = []
        while (
            i < n
            and lines[i].strip()
            and not lines[i].strip().startswith(("```", "#", ">"))
            and not re.match(r"^\s*[-*•]\s+", lines[i])
            and not re.match(r"^\s*\d+\.\s+", lines[i])
            and not (
                "|" in lines[i] and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1])
            )
        ):
            para_lines.append(_format_inline(lines[i].strip()))
            i += 1
        out.append(
            f'<p style="margin:5px 0; line-height:1.6; color:#e4e4e7;">{"<br>".join(para_lines)}</p>'
        )

    return (
        "<div style=\"font-family:'Segoe UI Variable Text','Segoe UI',sans-serif; "
        'font-size:14px; color:#e4e4e7; line-height:1.6;">'
        + "".join(out)
        + "</div>"
    )
