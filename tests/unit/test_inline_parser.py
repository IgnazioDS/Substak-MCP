# ABOUTME: Tests the inline markdown parser used for paragraphs, lists, headings and quotes.
# ABOUTME: Covers nested marks, links with parentheses, escapes and inline images.

import time

import pytest

from src.converters.inline_parser import parse_inline


def simplify(nodes):
    """Reduce nodes to (text, marks) pairs, and images to their source."""
    simplified = []
    for node in nodes:
        if node["type"] == "captioned-image":
            simplified.append(("IMAGE", node["src"]))
            continue
        marks = [mark.get("href", mark["type"]) for mark in node.get("marks", [])]
        simplified.append((node["content"], marks))
    return simplified


@pytest.mark.parametrize(
    "text, expected",
    [
        ("plain", [("plain", [])]),
        ("a **b** c", [("a ", []), ("b", ["strong"]), (" c", [])]),
        ("***x***", [("x", ["strong", "em"])]),
        (
            "**a *b* c**",
            [("a ", ["strong"]), ("b", ["strong", "em"]), (" c", ["strong"])],
        ),
        ("***a** b*", [("a", ["em", "strong"]), (" b", ["em"])]),
        ("***a* b**", [("a", ["strong", "em"]), (" b", ["strong"])]),
        ("**[site](https://a.com)**", [("site", ["strong", "https://a.com"])]),
        (
            "[**b** c](https://a.com)",
            [("b", ["https://a.com", "strong"]), (" c", ["https://a.com"])],
        ),
        (
            "[x](https://en.wikipedia.org/wiki/Foo_(bar)) now",
            [("x", ["https://en.wikipedia.org/wiki/Foo_(bar)"]), (" now", [])],
        ),
        ('[x](https://a.com "Title")', [("x", ["https://a.com"])]),
        ("`**raw**`", [("**raw**", ["code"])]),
        ("2 * 3 * 4", [("2 * 3 * 4", [])]),
        ("**open", [("**open", [])]),
        ("[note] (aside)", [("[note] (aside)", [])]),
        (r"\*not\* \[link\]", [("*not* [link]", [])]),
        (
            "see ![pic](https://a.com/p.png) here",
            [("see ", []), ("IMAGE", "https://a.com/p.png"), (" here", [])],
        ),
    ],
)
def test_parse_inline(text, expected):
    assert simplify(parse_inline(text)) == expected


def test_image_keeps_alt_and_caption():
    (image,) = parse_inline('![Alt](https://a.com/p.png "Caption")')

    assert (image["alt"], image["caption"]) == ("Alt", "Caption")


def test_linked_image_keeps_its_link():
    (image,) = parse_inline("[![Alt](https://a.com/p.png)](https://b.com)")

    assert image["src"] == "https://a.com/p.png"
    assert image["href"] == "https://b.com"


@pytest.mark.parametrize("text", ["[" * 3000, "*a " * 3000, "`" * 3001, "![" * 3000])
def test_unbalanced_input_is_kept_verbatim(text):
    assert "".join(node["content"] for node in parse_inline(text)) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "***a* b *c***",
            [("a", ["strong", "em"]), (" b ", ["strong"]), ("c", ["strong", "em"])],
        ),
        ("*a***b**", [("a", ["em"]), ("b", ["strong"])]),
        ("*a **b***", [("a ", ["em"]), ("b", ["em", "strong"])]),
        ("**Note: **text", [("Note: ", ["strong"]), ("text", [])]),
        ("**Note: ** text", [("Note: ", ["strong"]), (" text", [])]),
        ("**a **b** c", [("**a ", []), ("b", ["strong"]), (" c", [])]),
        ("*a *b* c*", [("a ", ["em"]), ("b", ["em"]), (" c", ["em"])]),
        (r"\# a \\* b", [("# a \\* b", [])]),
        (r"C:\dir\new", [(r"C:\dir\new", [])]),
    ],
)
def test_adjacent_and_loose_delimiters(text, expected):
    assert simplify(parse_inline(text)) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("`` `x` ``", [("`x`", ["code"])]),
        ("` `", [(" ", ["code"])]),
        (r"Wow\![here](https://e.com)", [("Wow!", []), ("here", ["https://e.com"])]),
        (r"\<!-- PAYWALL -->", [("<!-- PAYWALL -->", [])]),
    ],
)
def test_code_padding_and_escaped_symbols(text, expected):
    assert simplify(parse_inline(text)) == expected


def test_image_alt_text_may_hold_escaped_brackets():
    assert parse_inline(r"![a\]b](https://e.com/p.png)")[0]["alt"] == "a]b"


@pytest.mark.parametrize(
    "text", ["*a " * 20000, "*a " * 10000 + "x*", "**a *b " * 8000, "a ***b " * 8000]
)
def test_many_stray_asterisks_parse_quickly(text):
    started = time.perf_counter()

    nodes = parse_inline(text)

    assert time.perf_counter() - started < 5
    letters = "".join(node["content"] for node in nodes).replace("*", "")
    assert letters == text.replace("*", "")


def test_very_deep_nesting_is_kept_as_text():
    nodes = parse_inline("[" * 3000 + "x" + "](y)" * 3000)

    assert "x" in "".join(node["content"] for node in nodes)
