"""将不可信论坛/Feed HTML 或 BBCode 转换为保留基本结构的纯文本。"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_BLOCK_START = {"p", "div", "section", "article", "header", "footer", "table", "tr"}
_IGNORED = {"script", "style", "noscript", "form", "button", "svg"}

_BBCODE_QUOTE = re.compile(
    r"\[quote(?:=[^\]]*)?\]((?:(?!\[quote(?:=[^\]]*)?\]|\[/quote\]).)*?)\[/quote\]",
    re.I | re.S,
)
_BBCODE_URL_NAMED = re.compile(r"\[url=([^\]]+)\](.*?)\[/url\]", re.I | re.S)
_BBCODE_URL_PLAIN = re.compile(r"\[url\](.*?)\[/url\]", re.I | re.S)
_BBCODE_IMG_PAIR = re.compile(r"\[img(?:=[^\]]*)?\].*?\[/img\]", re.I | re.S)
_BBCODE_IMG_SINGLE = re.compile(r"\[img=[^\]]+\]", re.I)
_BBCODE_LIST_ITEM = re.compile(r"\[\*\]", re.I)
_BBCODE_BREAK = re.compile(r"\[(?:br|hr)\s*/?\]", re.I)
_BBCODE_KNOWN_TAGS = re.compile(
    r"\[/?(?:b|i|u|s|del|color|size|font|align|center|left|right|code|pre|"
    r"spoiler|hide|sup|sub|list|email|quote|url|img|attach|flash|video|audio|"
    r"table|tr|td|th)(?:=[^\]]*)?\]",
    re.I,
)


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.ignored_depth = 0
        self.quote_depth = 0

    def handle_starttag(self, tag: str, attrs):
        tag = _tag(tag)
        if tag in _IGNORED:
            self.ignored_depth += 1
            return
        if self.ignored_depth:
            return
        if tag in _BLOCK_START:
            self._break(2)
        elif tag == "br":
            self._break(1)
        elif tag == "li":
            self._break(1)
            self.parts.append("- ")
        elif tag == "blockquote":
            self._break(2)
            self.quote_depth += 1
            self.parts.append("> ")

    def handle_endtag(self, tag: str):
        tag = _tag(tag)
        if tag in _IGNORED:
            self.ignored_depth = max(0, self.ignored_depth - 1)
            return
        if self.ignored_depth:
            return
        if tag in _BLOCK_START:
            self._break(2)
        elif tag == "li":
            self._break(1)
        elif tag == "blockquote":
            self.quote_depth = max(0, self.quote_depth - 1)
            self._break(2)

    def handle_data(self, data: str):
        if self.ignored_depth or not data:
            return
        text = re.sub(r"[\t\r\f\v ]+", " ", data)
        if not text.strip():
            return
        if self.quote_depth and (not self.parts or self.parts[-1].endswith("\n")):
            self.parts.append("> ")
        self.parts.append(text)

    def _break(self, count: int):
        current = "".join(self.parts[-2:])
        trailing = len(current) - len(current.rstrip("\n"))
        if trailing < count:
            self.parts.append("\n" * (count - trailing))


def html_to_text(value: str) -> str:
    parser = _TextParser()
    parser.feed(str(value or ""))
    parser.close()
    return normalize_text("".join(parser.parts))


def bbcode_to_text(value: str) -> str:
    """将论坛 BBCode 转换为保留引用、列表与链接结构的可读纯文本。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _BBCODE_IMG_PAIR.sub("[图片]", text)
    text = _BBCODE_IMG_SINGLE.sub("[图片]", text)
    text = _BBCODE_URL_NAMED.sub(_replace_named_url, text)
    text = _BBCODE_URL_PLAIN.sub(lambda m: m.group(1).strip(), text)
    text = _BBCODE_LIST_ITEM.sub("\n- ", text)
    text = _BBCODE_BREAK.sub("\n", text)

    # 由内向外展开 [quote]...[/quote]，保留引用层级视觉。
    for _ in range(6):
        updated = _BBCODE_QUOTE.sub(_replace_quote_block, text)
        if updated == text:
            break
        text = updated

    text = _BBCODE_KNOWN_TAGS.sub("", text)
    return normalize_text(text, markdown_hints=False)

_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_MD_RULE = re.compile(r"^\s*([-*_])\1{2,}\s*$", re.M)
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(https?://[^)]+\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_MD_EMPHASIS = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")


def markdown_to_text(value: str) -> str:
    """将蜂巢等来源的 Markdown 摘要转为保留段落、引用和链接的纯文本。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _MD_IMAGE.sub("[图片]", text)
    text = _MD_LINK.sub(r"\1：\2", text)
    text = _MD_HEADING.sub("", text)
    text = _MD_RULE.sub("", text)
    text = _MD_EMPHASIS.sub(r"\2", text)
    return normalize_text(text, markdown_hints=False)


def _replace_named_url(match: re.Match) -> str:
    href = match.group(1).strip().strip("\"'")
    label = match.group(2).strip()
    if not re.match(r"^https?://", href, re.I):
        return label
    if not label or label == href:
        return href
    if href in label:
        return label
    return f"{label}：{href}"


def _replace_quote_block(match: re.Match) -> str:
    body = match.group(1).strip()
    if not body:
        return "\n\n"
    quoted = []
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        quoted.append(stripped if stripped.startswith(">") else f"> {stripped}")
    return "\n\n" + "\n".join(quoted) + "\n\n"


def normalize_text(value: str, *, markdown_hints: bool = True) -> str:
    text = html.unescape(str(value or ""))
    if markdown_hints:
        text = _format_markdown_hints(text)
    lines: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"[\t ]+", " ", raw).strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _format_markdown_hints(value: str) -> str:
    value = re.sub(r"!\[[^\]]*\]\(https?://[^)]+\)", "[图片]", value)
    value = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1：\2", value)
    value = re.sub(r"\s+>\s+", "\n> ", value)
    value = re.sub(r"(?<=\S)\s+-\s+(?=\S)", "\n- ", value)
    return value


def _tag(tag: str) -> str:
    return tag.rsplit(":", 1)[-1].lower()
