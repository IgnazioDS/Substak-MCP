# ABOUTME: Parses inline markdown (bold, italic, code, links, images) into text nodes.
# ABOUTME: Shared by paragraphs, list items, headings and blockquotes.

import re
from bisect import bisect_left
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from src.converters.block_builder import BlockBuilder

Node = Dict[str, Any]

ESCAPABLE_CHARACTERS = "*[]`\\#>+-_!<"
ESCAPE_PATTERN = re.compile(r"\\([" + re.escape(ESCAPABLE_CHARACTERS) + r"])")
# Limits that keep parsing fast on text with stray delimiters or brackets
MAX_NESTING = 20
MAX_RUNS_IN_EMPHASIS = 200
EMPHASIS_MARKS = {1: ["em"], 2: ["strong"], 3: ["strong", "em"]}

_builder = BlockBuilder()


def parse_inline(
    text: str, marks: Optional[List[Node]] = None, depth: int = 0
) -> List[Node]:
    """Parse inline markdown into text nodes and captioned-image blocks.

    Args:
        text: The markdown text of a single block
        marks: Marks inherited from the enclosing formatting
        depth: How many constructs enclose the text

    Returns:
        Text nodes in order, with images as standalone captioned-image blocks
    """
    active_marks = marks or []
    if depth > MAX_NESTING:
        return [_text_node(text, active_marks)]
    nodes: List[Node] = []
    plain = ""
    position = 0

    while position < len(text):
        if _is_escape(text, position):
            plain += text[position + 1]
            position += 2
            continue

        parsed = _parse_construct(text, position, active_marks, depth)
        if parsed is None:
            # Keep a whole run of delimiters together so it stays literal
            end = _run_end(text, position) if text[position] in "*`" else position + 1
            plain += text[position:end]
            position = end
            continue

        if plain:
            nodes.append(_text_node(plain, active_marks))
            plain = ""
        construct_nodes, position = parsed
        nodes.extend(construct_nodes)

    if plain:
        nodes.append(_text_node(plain, active_marks))
    return nodes


def split_images(nodes: List[Node]) -> Tuple[List[Node], List[Node]]:
    """Separate text nodes from image blocks, for blocks that only hold text."""
    texts = [node for node in nodes if node["type"] == "text"]
    images = [node for node in nodes if node["type"] != "text"]
    return texts, images


def _parse_construct(
    text: str, position: int, marks: List[Node], depth: int
) -> Optional[Tuple[List[Node], int]]:
    """Parse the formatting construct that starts at position, if there is one."""
    character = text[position]
    if character == "`":
        return _parse_code(text, position, marks)
    if character == "*":
        return _parse_emphasis(text, position, marks, depth)
    if character == "[":
        return _parse_link(text, position, marks, depth)
    if text.startswith("![", position):
        return _parse_image(text, position)
    return None


def _parse_code(
    text: str, position: int, marks: List[Node]
) -> Optional[Tuple[List[Node], int]]:
    end = _code_span_end(text, position)
    if end is None:
        return None
    ticks = _run_end(text, position) - position
    code = text[position + ticks : end - ticks]
    if code.startswith(" ") and code.endswith(" ") and code.strip():
        # One space on each side separates the code from its backticks
        code = code[1:-1]
    return [_text_node(code, [*marks, {"type": "code"}])], end


def _parse_emphasis(
    text: str, position: int, marks: List[Node], depth: int
) -> Optional[Tuple[List[Node], int]]:
    run_end = _run_end(text, position)
    run_length = run_end - position
    if run_length > 3 or run_end >= len(text) or text[run_end].isspace():
        return None

    if run_length == 3:
        size, closer = 3, _find_emphasis_closer(text, run_end, 3)
        # Different delimiters close separately: the one closing last is outermost
        candidates = [
            (found, candidate)
            for candidate in (1, 2)
            if (found := _find_emphasis_closer(text, run_end, candidate, True))
            is not None
        ]
        if candidates and (closer is None or min(candidates)[0] < closer):
            closer, size = max(candidates)
        if closer is None:
            return None
    else:
        size, closer = run_length, _find_emphasis_closer(text, run_end, run_length)
        if closer is None:
            return None

    new_marks = [
        {"type": mark} for mark in EMPHASIS_MARKS[size] if {"type": mark} not in marks
    ]
    inner = text[position + size : closer]
    return parse_inline(inner, [*marks, *new_marks], depth + 1), closer + size


def _find_emphasis_closer(
    text: str, start: int, size: int, other_open: bool = False
) -> Optional[int]:
    """Find where a run of size asterisks closes, skipping code and links.

    Args:
        text: The text being parsed
        start: Where the emphasized text starts
        size: The number of asterisks that opened it
        other_open: Whether the other kind of emphasis opened at the same place
    """
    runs = _delimiter_runs(text)
    first = bisect_left(runs, (start, start))
    last = first + MAX_RUNS_IN_EMPHASIS
    # Runs after a space, which may open nested emphasis: (position, can open)
    spaced_runs: List[Tuple[int, bool]] = []
    for position, run_end in runs[first:last]:
        run_length = run_end - position
        follows_space = text[position - 1].isspace()
        if run_length == size:
            if follows_space:
                can_open = run_end < len(text) and not text[run_end].isspace()
                spaced_runs.append((position, can_open))
            else:
                openers = [i for i, run in enumerate(spaced_runs) if run[1]]
                if not openers:
                    return position
                spaced_runs.pop(openers[-1])
        elif run_length == 3 and size < 3 and not follows_space:
            # The inner emphasis closes first when it is still open
            return run_end - size if other_open else position
        elif run_length == 3 - size and not _is_isolated(text, position, run_end):
            other_open = not other_open
    # Accept "**Note: **", which is a common slip in bold text
    is_slip = size == 2 and spaced_runs and last >= len(runs)
    return spaced_runs[0][0] if is_slip else None


@lru_cache(maxsize=32)
def _delimiter_runs(text: str) -> List[Tuple[int, int]]:
    """List the start and end of asterisk runs outside code and links."""
    runs: List[Tuple[int, int]] = []
    position = 0
    while position < len(text):
        character = text[position]
        if _is_escape(text, position):
            position += 2
        elif character == "`":
            position = _code_span_end(text, position) or _run_end(text, position)
        elif character == "[":
            link = _match_link(text, position)
            position = link[3] if link else position + 1
        elif character == "*":
            run_end = _run_end(text, position)
            runs.append((position, run_end))
            position = run_end
        else:
            position += 1
    return runs


def _parse_link(
    text: str, position: int, marks: List[Node], depth: int
) -> Optional[Tuple[List[Node], int]]:
    match = _match_link(text, position)
    if match is None:
        return None
    label, href, _, end = match
    if not label:
        return None
    nodes = parse_inline(label, [*marks, {"type": "link", "href": href}], depth + 1)
    return [
        {**node, "href": href} if node["type"] == "captioned-image" else node
        for node in nodes
    ], end


def _parse_image(text: str, position: int) -> Optional[Tuple[List[Node], int]]:
    match = _match_link(text, position + 1)
    if match is None:
        return None
    alt, src, title, end = match
    return [_builder.image(src, ESCAPE_PATTERN.sub(r"\1", alt), title)], end


def _match_link(text: str, position: int) -> Optional[Tuple[str, str, str, int]]:
    """Match [label](target "title") and return label, target, title and end."""
    label_end = _bracket_pairs(text, "[", "]").get(position)
    if label_end is None or not text.startswith("(", label_end + 1):
        return None
    target_end = _bracket_pairs(text, "(", ")").get(label_end + 1)
    if target_end is None:
        return None

    target = text[label_end + 2 : target_end].strip()
    title = ""
    if target.endswith('"') and ' "' in target:
        target, title = target[:-1].split(' "', 1)
        target = target.strip()
    if not target:
        return None
    return text[position + 1 : label_end], target, title, target_end + 1


@lru_cache(maxsize=32)
def _bracket_pairs(text: str, opening: str, closing: str) -> Dict[int, int]:
    """Map the index of each opening bracket to its closing bracket."""
    pairs: Dict[int, int] = {}
    unclosed: List[int] = []
    position = 0
    while position < len(text):
        if _is_escape(text, position):
            position += 2
            continue
        if text[position] == opening:
            unclosed.append(position)
        elif text[position] == closing and unclosed:
            pairs[unclosed.pop()] = position
        position += 1
    return pairs


def _code_span_end(text: str, position: int) -> Optional[int]:
    """Return the index just past the code span opening at position."""
    opening_end = _run_end(text, position)
    ticks = opening_end - position
    search_from = opening_end
    while (start := text.find("`", search_from)) != -1:
        search_from = _run_end(text, start)
        if search_from - start == ticks:
            return search_from
    return None


def _run_end(text: str, position: int) -> int:
    """Return the index just past a run of one repeated character."""
    end = position
    while end < len(text) and text[end] == text[position]:
        end += 1
    return end


def _is_isolated(text: str, start: int, end: int) -> bool:
    """Check for a run with spaces on both sides, which is never a delimiter."""
    return text[start - 1].isspace() and (end >= len(text) or text[end].isspace())


def _is_escape(text: str, position: int) -> bool:
    """Check for a backslash that escapes the character after it."""
    if text[position] != "\\" or position + 1 >= len(text):
        return False
    following = text[position + 1]
    if following == "\\":
        # Double backslashes inside text, as in "\\\\server", stay as typed
        return position + 2 >= len(text) or text[position + 2] in ESCAPABLE_CHARACTERS
    return following in ESCAPABLE_CHARACTERS


def _text_node(content: str, marks: List[Node]) -> Node:
    node: Node = {"type": "text", "content": content}
    if marks:
        node["marks"] = [dict(mark) for mark in marks]
    return node
