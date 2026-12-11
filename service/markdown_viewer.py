"""업로드 문서의 Markdown을 웹 뷰어용 안전한 HTML로 변환한다.

업로드 문서와 모델 답변에 들어 있는 원문 HTML은 텍스트로 표시한다.
Markdown 변환 결과에도 허용 태그·속성·URL scheme만 남긴다.
"""
from __future__ import annotations

from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit

import markdown


_ALLOWED_TAGS = {
    "a", "blockquote", "br", "code", "del", "em", "h1", "h2", "h3",
    "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "strong", "table",
    "tbody", "td", "th", "thead", "tr", "ul",
}
_VOID_TAGS = {"br", "hr"}


def _safe_link(value: str) -> str | None:
    """웹 뷰어에서 이동 가능한 안전한 링크만 반환한다."""
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        scheme = urlsplit(cleaned).scheme.lower()
    except ValueError:
        return None
    if scheme not in {"", "http", "https", "mailto"}:
        return None
    return cleaned


class _Sanitizer(HTMLParser):
    """Markdown 변환 결과를 최소 허용 목록으로 다시 직렬화한다."""

    def __init__(self, *, preserve_mermaid: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.preserve_mermaid = preserve_mermaid

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _ALLOWED_TAGS:
            return
        safe_attrs: list[str] = []
        if tag == "a":
            values = dict(attrs)
            href = _safe_link(values.get("href") or "")
            if href:
                safe_attrs.append(f'href="{escape(href, quote=True)}"')
            title = values.get("title")
            if title:
                safe_attrs.append(f'title="{escape(title, quote=True)}"')
            # 새 창에서 열리는 외부 링크가 opener를 제어하지 못하게 한다.
            if href and urlsplit(href).scheme in {"http", "https"}:
                safe_attrs.extend(['target="_blank"', 'rel="noopener noreferrer"'])
        if tag == "ol":
            start = dict(attrs).get("start") or ""
            if start.isascii() and start.isdecimal() and len(start) <= 9:
                safe_attrs.append(f'start="{start}"')
        if tag == "code" and self.preserve_mermaid:
            classes = (dict(attrs).get("class") or "").split()
            if "language-mermaid" in classes:
                safe_attrs.append('class="language-mermaid"')
        suffix = f" {' '.join(safe_attrs)}" if safe_attrs else ""
        self.parts.append(f"<{tag}{suffix}>")

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in _ALLOWED_TAGS and tag not in _VOID_TAGS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(escape(data))

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&amp;{escape(name)};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&amp;#{escape(name)};")

    def html(self) -> str:
        return "".join(self.parts)


def render_markdown(markdown_text: str, *, preserve_mermaid: bool = False) -> str:
    """Markdown을 표·목록·코드 블록을 지원하는 안전한 HTML로 변환한다."""
    renderer = markdown.Markdown(
        extensions=["extra", "sane_lists"],
        output_format="html5",
    )
    # HTML을 Markdown 원문에 그대로 통과시키는 규칙을 끈다. 코드 블록의 문자는
    # Markdown이 한 번만 escape하므로 Java 제네릭이나 XML도 원래 모양대로 읽힌다.
    renderer.preprocessors.deregister("html_block")
    renderer.inlinePatterns.deregister("html")
    sanitizer = _Sanitizer(preserve_mermaid=preserve_mermaid)
    sanitizer.feed(renderer.convert(markdown_text))
    sanitizer.close()
    return sanitizer.html()


def add_markdown_previews(results: list[dict]) -> None:
    """검색 카드에 표시할 본문 앞부분을 HTML로 제공한다."""
    for result in results:
        if content := result.get("content"):
            result["content_html"] = render_markdown(content[:1500])
