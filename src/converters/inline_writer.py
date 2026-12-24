# ABOUTME: Writes formatted text nodes as inline markdown.
# ABOUTME: The inverse of inline_parser, so reading and re-saving a post is lossless.

import re
from itertools import groupby
from typing import Any, Dict, List, Tuple

from src.converters.inline_parser import ESCAPABLE_CHARACTERS, parse_inline

Mark = Tuple[str, str]  # Mark type and link target, which is empty for other marks
Run = Tuple[str, Tuple[Mark, ...]]

PAYWALL_MARKER = re.compile(r"<(?=!--\s*paywall\s*-->)", re.IGNORECASE)
UNSAFE_IN_TARGET = re.compile(r'[\s()"\\]')
DELIMITERS = {"strong": "**", "em": "*"}
# An asterisk with spaces on both sides, as in "5 * 3", is never a delimiter
AMBIGUOUS_CHARACTERS = re.compile(r"[\[\]`]|(?<!\s)\*|\*(?!\s)")
AMBIGUOUS_BACKSLASH = re.compile(r"\\(?=[" + re.escape(ESCAPABLE_CHARACTERS) + r"]|$)")


def render_inline(nodes: List[Dict[str, Any]]) -> str:
    """Render text nodes as markdown, escaping text that would be misread.

    Args:
        nodes: Text nodes holding their text in either "text" or "content"
    """
    texts = [
        (str(node.get("text") or node.get("content") or ""), _marks_of(node))
        for node in nodes
    ]
    runs: List[Run] = [
        ("".join(text for text, _ in group), marks)
        for marks, group in groupby(texts, key=lambda run: run[1])
    ]
    runs = [run for run in runs if run[0]]
    return _render_runs(runs, touches_syntax=len(runs) > 1)


def render_image(src: str, alt: str) -> str:
    """Render an image as markdown."""
    markdown = f"![{alt}]({_safe_target(src)})"
    if parse_inline(markdown)[0].get("alt") == alt:
        return markdown
    safe_alt = re.sub(r"[\[\]`\\]", r"\\\g<0>", alt)
    return f"![{safe_alt}]({_safe_target(src)})"


def _safe_target(url: str) -> str:
    """Percent-encode a link target only when markdown would cut it short."""
    parsed = parse_inline(f"[x]({url})")
    if parsed == [
        {"type": "text", "content": "x", "marks": [{"type": "link", "href": url}]}
    ]:
        return url
    return UNSAFE_IN_TARGET.sub(lambda match: f"%{ord(match.group()):02X}", url)


def _marks_of(node: Dict[str, Any]) -> Tuple[Mark, ...]:
    """Collect the marks that markdown can express."""
    marks: List[Mark] = []
    for mark in node.get("marks") or []:
        mark_type = mark.get("type")
        if mark_type == "link":
            href = mark.get("href") or (mark.get("attrs") or {}).get("href") or "#"
            marks.append(("link", href))
        elif mark_type in ("strong", "em", "code"):
            marks.append((mark_type, ""))
    return tuple(marks)


def _render_runs(runs: List[Run], touches_syntax: bool) -> str:
    """Render runs, sharing one pair of delimiters across neighbours."""
    rendered = ""
    position = 0
    while position < len(runs):
        text, marks = runs[position]
        if not marks:
            rendered = _join(rendered, _escape(text, touches_syntax))
            position += 1
            continue

        # The mark covering the most neighbours goes outside; code is always inside
        candidates = [mark for mark in marks if mark[0] != "code"] or list(marks)
        mark = max(candidates, key=lambda item: _reach(runs, position, item))
        end = position + _reach(runs, position, mark)
        inner = [
            (inner_text, tuple(item for item in inner_marks if item != mark))
            for inner_text, inner_marks in runs[position:end]
        ]
        rendered = _join(rendered, _wrap(mark, inner))
        position = end
    return rendered


def _join(rendered: str, addition: str) -> str:
    """Join markdown, keeping "!" before a link from turning it into an image."""
    if rendered.endswith("!") and addition.startswith("["):
        return f"{rendered[:-1]}\\!{addition}"
    return rendered + addition


def _reach(runs: List[Run], start: int, mark: Mark) -> int:
    """Count how many consecutive runs carry a mark."""
    end = start
    while end < len(runs) and mark in runs[end][1]:
        end += 1
    return end - start


def _wrap(mark: Mark, runs: List[Run]) -> str:
    """Wrap runs in the markdown syntax of one mark."""
    mark_type, href = mark
    if mark_type == "code":
        code = "".join(text for text, _ in runs)
        longest = max((len(ticks) for ticks in re.findall(r"`+", code)), default=0)
        fence = "`" * (longest + 1)
        is_padded = code.startswith(" ") and code.endswith(" ") and code.strip()
        if code.startswith("`") or code.endswith("`") or is_padded:
            code = f" {code} "
        return f"{fence}{code}{fence}"

    inner = _render_runs(runs, touches_syntax=True)
    if mark_type == "link":
        return f"[{inner}]({_safe_target(href)})"

    # Markdown ignores delimiters with a space on the inside
    content = inner.strip()
    if not content:
        return inner
    leading = inner[: len(inner) - len(inner.lstrip())]
    trailing = inner[len(inner.rstrip()) :]
    delimiter = DELIMITERS[mark_type]
    return f"{leading}{delimiter}{content}{delimiter}{trailing}"


def _escape(text: str, touches_syntax: bool) -> str:
    """Escape text that the parser would misread.

    Text standing alone is only escaped when parsing it would change it. Next to
    or inside other formatting, any delimiter it contains could pair up with one.
    """
    escaped = text
    if touches_syntax or parse_inline(text) != [{"type": "text", "content": text}]:
        doubled = AMBIGUOUS_BACKSLASH.sub(r"\\\\", text)
        escaped = AMBIGUOUS_CHARACTERS.sub(r"\\\g<0>", doubled)
    return PAYWALL_MARKER.sub(r"\\<", escaped)
