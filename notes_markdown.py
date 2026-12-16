"""Markdown-lite <-> note HTML for the agent tools.

The editor stores sanitized HTML (see desktop/plugin.js sanitizeHtml). The
agent reads notes as Markdown and writes Markdown-lite, converted here to the
same block vocabulary the editor produces: <div> lines, <h1>-<h3>, <ul>/<ol>,
checklists (<ul class="hn-checklist"><li data-checked>), <blockquote>, <pre>,
and inline <b>/<i>/<s>/<code>/<a href>. Everything is escaped; only http(s)
and mailto links become anchors. Attachments can't be created from text.
"""
from __future__ import annotations

import html as _html
import re
from html.parser import HTMLParser

_SAFE_HREF = re.compile(r"^(https?:|mailto:)", re.I)
_LINK_RE = re.compile(r"\[([^\]\n]{1,500})\]\(((?:https?://|mailto:)[^\s)]{1,2000})\)")
_BARE_URL_RE = re.compile(r"(?<![\"'=>])\bhttps?://[^\s<>\"']{1,2000}")


# ------------------------------------------------------------ md -> html --

def _inline(text: str) -> str:
    """Escape, then apply links, `code`, **bold**, *italic*/_italic_, ~~strike~~."""
    links: list[str] = []

    def stash(markup: str) -> str:
        links.append(markup)
        return f"\x00{len(links) - 1}\x00"

    def link(m: re.Match) -> str:
        label, href = m.group(1), m.group(2)
        return stash(f'<a href="{_html.escape(href, quote=True)}">{_html.escape(label, quote=False)}</a>')

    def code(m: re.Match) -> str:
        return stash(f"<code>{_html.escape(m.group(1), quote=False)}</code>")

    text = re.sub(r"`([^`\n]{1,2000})`", code, text)
    text = _LINK_RE.sub(link, text)

    def bare(m: re.Match) -> str:
        url = m.group(0).rstrip(".,;:!?")
        tail = m.group(0)[len(url):]
        return stash(f'<a href="{_html.escape(url, quote=True)}">{_html.escape(url, quote=False)}</a>') + tail

    text = _BARE_URL_RE.sub(bare, text)
    out = _html.escape(text, quote=False)
    out = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", out)
    out = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"<i>\1</i>", out)
    out = re.sub(r"(?<![\w])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w])", r"<i>\1</i>", out)
    return re.sub(r"\x00(\d+)\x00", lambda m: links[int(m.group(1))], out)


_LIST_RE = re.compile(r"^(\s*)(?:([-*+])\s+(?:\[( |x|X)\]\s+)?|(\d{1,4})[.)]\s+)(.*)$")


def markdown_to_html(text: str) -> str:
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1  # closing fence (or EOF)
            out.append("<pre>" + _html.escape("\n".join(body), quote=False) + "</pre>")
            continue
        if not stripped:
            out.append("<div><br></div>")
            i += 1
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{_inline(m.group(2).strip())}</h{level}>")
            i += 1
            continue
        if stripped.startswith(">"):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append("<blockquote>" + "".join(f"<div>{_inline(q) or '<br>'}</div>" for q in quote) + "</blockquote>")
            continue
        if _LIST_RE.match(line):
            items = []
            while i < len(lines) and _LIST_RE.match(lines[i]):
                lm = _LIST_RE.match(lines[i])
                kind = "check" if lm.group(3) is not None else ("ol" if lm.group(4) else "ul")
                items.append((len(lm.group(1).expandtabs(4)), kind, lm.group(3), lm.group(5)))
                i += 1
            out.append(_render_list(items))
            continue
        out.append(f"<div>{_inline(stripped)}</div>")
        i += 1
    while out and out[-1] == "<div><br></div>":
        out.pop()
    return "".join(out)


def _render_list(items: list[tuple[int, str, str | None, str]]) -> str:
    """Nested lists from (indent, kind, check, text); a kind change starts a new list."""
    html_parts: list[str] = []
    stack: list[tuple[int, str]] = []  # (indent, kind)

    def open_list(kind: str) -> str:
        return {"check": '<ul class="hn-checklist">', "ol": "<ol>", "ul": "<ul>"}[kind]

    def close_list(kind: str) -> str:
        return "</ol>" if kind == "ol" else "</ul>"

    for indent, kind, check, text in items:
        while stack and (indent < stack[-1][0] or (indent == stack[-1][0] and kind != stack[-1][1])):
            html_parts.append("</li>" + close_list(stack.pop()[1]))
        if stack and indent == stack[-1][0]:
            html_parts.append("</li>")
        elif not stack or indent > stack[-1][0]:
            html_parts.append(open_list(kind))
            stack.append((indent, kind))
        attr = f' data-checked="{"true" if (check or "").lower() == "x" else "false"}"' if kind == "check" else ""
        html_parts.append(f"<li{attr}>{_inline(text.strip()) or '<br>'}")
    while stack:
        html_parts.append("</li>" + close_list(stack.pop()[1]))
    return "".join(html_parts)


# ------------------------------------------------------------ html -> md --

class _Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict | None = None, parent: "_Node | None" = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list = []
        self.parent = parent


_VOID = {"br", "img", "hr", "meta", "link", "input"}
_DROP = {"script", "style", "iframe", "object", "embed", "template", "head", "title"}


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("body")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k.lower(): (v or "") for k, v in attrs}, self.cur)
        self.cur.children.append(node)
        if tag not in _VOID:
            self.cur = node

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


_BLOCKS = {"div", "p", "ul", "ol", "table", "h1", "h2", "h3", "pre", "blockquote"}


def _text(node) -> str:
    if isinstance(node, str):
        return node
    return "".join(_text(c) for c in node.children)


def _inl(node) -> str:
    if isinstance(node, str):
        return node.replace("\xa0", " ")
    t = node.tag
    if t in _DROP:
        return ""
    if t == "br":
        return "\n"
    if t == "img":
        return f"[Image: {node.attrs.get('alt') or 'image'}]"
    cls = node.attrs.get("class", "").split()
    if t == "span" and "hn-audio" in cls:
        return f"[Audio: {node.attrs.get('data-name') or 'recording'}]"
    if t == "span" and "hn-file" in cls:
        return f"[Attachment: {node.attrs.get('data-name') or 'file'}]"
    inner = "".join(_inl(c) for c in node.children)
    if t == "a":
        href = node.attrs.get("href", "")
        if "hn-link" in cls:
            title = next((_text(c) for c in _walk(node) if isinstance(c, _Node) and "hn-link-title" in c.attrs.get("class", "")), "") or href
            return f"[{title.strip()}]({href})"
        text = inner.strip()
        return text if not href else (f"[{text}]({href})" if text and text != href else href)
    if t in ("b", "strong") and inner.strip():
        return f"**{inner}**"
    if t in ("i", "em") and inner.strip():
        return f"*{inner}*"
    if t in ("s", "strike", "del") and inner.strip():
        return f"~~{inner}~~"
    if t == "code":
        return f"`{inner}`"
    if t == "mark" and inner.strip():
        return f"=={inner}=="
    if t in _BLOCKS:
        return "\n" + "\n".join(_blocks(node)) + "\n"
    return inner


def _walk(node):
    for c in node.children:
        yield c
        if isinstance(c, _Node):
            yield from _walk(c)


def _list(node: _Node, depth: int) -> list[str]:
    out, i = [], 0
    check = node.tag == "ul" and "hn-checklist" in node.attrs.get("class", "").split()
    for li in node.children:
        if not isinstance(li, _Node) or li.tag != "li":
            continue
        i += 1
        nested = [c for c in li.children if isinstance(c, _Node) and c.tag in ("ul", "ol")]
        text = "".join(_inl(c) for c in li.children if c not in nested).strip().replace("\n", " ")
        if check:
            bullet = "- [x] " if li.attrs.get("data-checked") == "true" else "- [ ] "
        else:
            bullet = f"{i}. " if node.tag == "ol" else "- "
        out.append("  " * depth + bullet + text)
        for sub in nested:
            out.extend(_list(sub, depth + 1))
    return out


def _blocks(node: _Node) -> list[str]:
    out: list[str] = []
    line = ""

    def flush():
        nonlocal line
        for part in line.split("\n"):
            if part.strip():
                out.append(re.sub(r"[ \t]+", " ", part).strip())
        line = ""

    for n in node.children:
        if not (isinstance(n, _Node) and n.tag in _BLOCKS):
            line += _inl(n)
            continue
        flush()
        t = n.tag
        if t in ("h1", "h2", "h3"):
            out.append("#" * int(t[1]) + " " + "".join(_inl(c) for c in n.children).strip())
        elif t in ("ul", "ol"):
            out.extend(_list(n, 0))
        elif t == "pre":
            out.append("```\n" + _text(n).rstrip("\n") + "\n```")
        elif t == "blockquote":
            out.extend("> " + ln for ln in _blocks(n))
        elif t == "table":
            rows = []
            for tr in (c for c in _walk(n) if isinstance(c, _Node) and c.tag == "tr"):
                cells = [_text(c).strip().replace("|", "\\|") for c in tr.children if isinstance(c, _Node) and c.tag in ("td", "th")]
                rows.append("| " + " | ".join(cells) + " |")
            if rows:
                ncols = rows[0].count(" | ") + 1
                rows.insert(1, "|" + " --- |" * ncols)
            out.extend(rows)
        else:
            inner = _blocks(n)
            out.extend(inner if inner else [])
    flush()
    return out


def html_to_markdown(markup: str) -> str:
    builder = _TreeBuilder()
    try:
        builder.feed(markup or "")
        builder.close()
    except Exception:
        pass
    return "\n".join(_blocks(builder.root)).strip()
