import re
from html.parser import HTMLParser
from typing import Final

_BREAK_TAGS: Final = frozenset({"br"})
_LINE_TAGS: Final = frozenset({"li", "tr", "dt", "dd"})
_BLOCK_TAGS: Final = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "center",
        "dl",
        "div",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    }
)
_INLINE_TAGS: Final = frozenset(
    {
        "a",
        "abbr",
        "b",
        "big",
        "cite",
        "code",
        "del",
        "em",
        "font",
        "i",
        "img",
        "ins",
        "kbd",
        "mark",
        "q",
        "s",
        "small",
        "span",
        "strike",
        "strong",
        "sub",
        "sup",
        "tbody",
        "tfoot",
        "thead",
        "tt",
        "u",
        "wbr",
    }
)
_CELL_TAGS: Final = frozenset({"td", "th"})
# A media element's content is fallback text for a browser that can't play it.
_MEDIA_TAGS: Final = frozenset({"audio", "object", "video"})
_SKIP_CONTENT_TAGS: Final = frozenset({"iframe", "script", "style"}) | _MEDIA_TAGS
_KNOWN_TAGS: Final = (
    _BREAK_TAGS
    | _LINE_TAGS
    | _BLOCK_TAGS
    | _INLINE_TAGS
    | _CELL_TAGS
    | _SKIP_CONTENT_TAGS
)

_LINE_ENDING = re.compile(r"\r\n?")
_TRAILING_SPACE = re.compile(r"(?<![ \t])[ \t]+\n")
_LEADING_SPACE = re.compile(r"\n[ \t]+")
_EXTRA_BLANK_LINES = re.compile(r"\n{3,}")


class _TextExtractor(HTMLParser):
    def __init__(self, skip_tags: frozenset[str] = _SKIP_CONTENT_TAGS) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_tags = skip_tags
        self._skip_depth = 0
        # Set after "• " so the item's first text lands on the bullet's line.
        self._bullet_pending = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth and tag not in self._skip_tags:
            return
        if tag not in _KNOWN_TAGS:
            # Plain text such as "<Insert Name>" parses as a tag; keep it verbatim.
            self._bullet_pending = False
            self.parts.append(self.get_starttag_text() or "")
        elif tag in self._skip_tags:
            self._skip_depth += 1
        elif tag in _CELL_TAGS:
            self.parts.append(" ")
        elif tag == "li":
            self._bullet_pending = True
            self.parts.append("\n• ")
        elif self._bullet_pending:
            pass
        elif tag in _BREAK_TAGS:
            self.parts.append("\n")
        elif tag in _LINE_TAGS:
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A self-closed <iframe/> has no content, and no end tag to close a skip.
        if tag in self._skip_tags:
            return
        if tag in _KNOWN_TAGS or self._skip_depth:
            self.handle_starttag(tag, attrs)
        else:
            self._bullet_pending = False
            self.parts.append(self.get_starttag_text() or "")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth and tag not in self._skip_tags:
            return
        if tag not in _KNOWN_TAGS:
            self.parts.append(f"</{tag}>")
        elif tag in self._skip_tags:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n\n")

    @property
    def skipping(self) -> bool:
        return self._skip_depth > 0

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._bullet_pending:
            if data.isspace():
                return
            data = data.lstrip()
            self._bullet_pending = False
        self.parts.append(data)


def html_to_text(value: str | None) -> str:
    """Turn provider HTML into plain text, keeping paragraphs and line breaks as newlines."""
    if not value:
        return ""
    if "<" not in value and "&" not in value:
        return _tidy_whitespace(value, keep_indent=True)

    parser = _parse(value, _SKIP_CONTENT_TAGS)
    if parser.skipping:
        # An unclosed media element would hide the rest, so keep its content instead.
        parser = _parse(value, _SKIP_CONTENT_TAGS - _MEDIA_TAGS)
    return _tidy_whitespace("".join(parser.parts))


def _parse(value: str, skip_tags: frozenset[str]) -> _TextExtractor:
    parser = _TextExtractor(skip_tags)
    parser.feed(value)
    # An unterminated "<..." at the end is plain text the parser would drop.
    tail_start = parser.rawdata.find("<")
    tail = parser.rawdata[tail_start:] if tail_start >= 0 else ""
    if tail:
        parser.rawdata = parser.rawdata[:tail_start]
    parser.close()
    parser.parts.append(tail)
    return parser


def _tidy_whitespace(text: str, *, keep_indent: bool = False) -> str:
    """Collapse the blank runs that spacer paragraphs and CRLF line endings leave."""
    text = _LINE_ENDING.sub("\n", text).replace("\xa0", " ")
    text = _TRAILING_SPACE.sub("\n", text)
    # In HTML, leading spaces are source formatting; in plain text, they're indentation.
    if not keep_indent:
        text = _LEADING_SPACE.sub("\n", text)
    return _EXTRA_BLANK_LINES.sub("\n\n", text).strip()
