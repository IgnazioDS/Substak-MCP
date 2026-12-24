# ABOUTME: Verifies post content survives conversion, readback, update and duplication.
# ABOUTME: Asserts on the exact draft body that would be sent to Substack.

import json
from unittest.mock import Mock

from urllib.parse import unquote

import pytest

from src.converters.html_converter import HTMLConverter
from src.converters.markdown_converter import MarkdownConverter
from src.handlers.post_handler import PostHandler

BOLD = [{"type": "strong"}]
LINK = [{"type": "link", "attrs": {"href": "https://a.com"}}]


@pytest.fixture
def client():
    client = Mock()
    client.get_user_id.return_value = 1
    client.publication_url = "https://test.substack.com"
    client.post_draft.return_value = {"id": "2"}
    client.put_draft.return_value = {"id": "1"}
    client.get_draft.return_value = {"id": "1", "audience": "everyone"}
    return client


@pytest.fixture
def handler(client):
    return PostHandler(client)


async def created_nodes(handler, client, content, content_type="markdown"):
    await handler.create_draft("Post title", content, content_type=content_type)
    payload = client.post_draft.call_args.args[0]
    return json.loads(payload["draft_body"])["content"]


def all_text(value):
    """Concatenate every text node below a draft node."""
    if isinstance(value, list):
        return "".join(all_text(item) for item in value)
    if isinstance(value, dict):
        return value.get("text", "") + all_text(value.get("content", []))
    return ""


@pytest.mark.parametrize("prefix", ["- ", "1. ", "## ", "> "])
async def test_inline_marks_apply_outside_paragraphs(handler, client, prefix):
    nodes = await created_nodes(
        handler, client, f"{prefix}**Bold** and [link](https://a.com)"
    )

    body = json.dumps(nodes)
    assert "**" not in body and "](" not in body
    assert json.dumps({"type": "text", "text": "Bold", "marks": BOLD}) in body
    assert json.dumps({"type": "text", "text": "link", "marks": LINK}) in body


@pytest.mark.parametrize("line", ["#buildinpublic rocks", "#1 mistake I made", "#"])
def test_hash_lines_that_are_not_headings_are_kept(line):
    blocks = MarkdownConverter().convert(f"Before\n{line}\n\nAfter")

    assert line in json.dumps(blocks)
    assert all(block["type"] == "paragraph" for block in blocks)


def test_image_inside_paragraph_becomes_its_own_block():
    blocks = MarkdownConverter().convert("Look ![pic](https://a.com/p.png) here")

    assert [block["type"] for block in blocks] == [
        "paragraph",
        "captioned-image",
        "paragraph",
    ]


@pytest.mark.parametrize("prefix", ["- ", "## ", "> "])
def test_images_inside_other_blocks_are_not_lost(prefix):
    blocks = MarkdownConverter().convert(f"{prefix}Look ![pic](https://a.com/p.png)")

    assert [block["type"] for block in blocks][1:] == ["captioned-image"]


def test_html_keeps_inline_images_and_nested_links():
    blocks = HTMLConverter().convert(
        '<p>See <img src="https://a.com/p.png" alt="pic"> here</p>'
        '<p><strong><a href="https://a.com">Site</a></strong></p>'
        '<ul><li><b>Bold</b> <a href="https://a.com">a</a></li></ul>'
        "<h2>A <em>b</em></h2><blockquote><p>q1</p><p>q2</p></blockquote>"
    )

    assert [block["type"] for block in blocks] == [
        "paragraph",
        "captioned-image",
        "paragraph",
        "paragraph",
        "bulleted-list",
        "heading-two",
        "blockquote",
    ]
    assert blocks[3]["content"][0]["marks"] == [
        {"type": "strong"},
        {"type": "link", "href": "https://a.com"},
    ]
    item = blocks[4]["content"][0]["content"][0]["content"]
    assert item[0]["marks"] == [{"type": "strong"}]
    assert item[-1]["marks"] == [{"type": "link", "href": "https://a.com"}]
    assert blocks[5]["content"][1]["marks"] == [{"type": "em"}]
    assert len(blocks[6]["content"]) == 2


def test_html_nested_list_items_stay_separate():
    (block,) = HTMLConverter().convert("<ul><li>a<ul><li>b</li></ul></li></ul>")

    texts = [item["content"][0]["content"][0]["content"] for item in block["content"]]
    assert texts == ["a", "b"]


def test_html_comments_are_not_published():
    blocks = HTMLConverter().convert("<!-- secret --><p>a<!-- hidden -->b</p>")

    assert "secret" not in json.dumps(blocks) and "hidden" not in json.dumps(blocks)


async def test_html_paywall_comment_becomes_a_paywall(handler, client):
    nodes = await created_nodes(
        handler, client, "<p>Free</p><!-- PAYWALL --><p>Paid</p>", "html"
    )

    assert [node["type"] for node in nodes] == ["paragraph", "paywall", "paragraph"]
    assert client.post_draft.call_args.args[0]["audience"] == "only_paid"


async def test_multi_paragraph_quote_keeps_paragraphs(handler, client):
    nodes = await created_nodes(
        handler, client, "<blockquote><p>q1</p><p>q2</p></blockquote>", "html"
    )

    assert [all_text(paragraph) for paragraph in nodes[0]["content"]] == ["q1", "q2"]


async def test_update_adding_a_paywall_restricts_the_audience(handler, client):
    await handler.update_draft("1", content="Free\n\n<!-- PAYWALL -->\n\nPaid")

    assert client.put_draft.call_args.kwargs["audience"] == "only_paid"


@pytest.mark.parametrize(
    "current, content",
    [("everyone", "No paywall"), ("founding", "a\n\n<!-- PAYWALL -->\n\nb")],
)
async def test_update_otherwise_leaves_the_audience_alone(
    handler, client, current, content
):
    client.get_draft.return_value = {"id": "1", "audience": current}

    await handler.update_draft("1", content=content)

    assert "audience" not in client.put_draft.call_args.kwargs


MARKDOWN = """## Heading **bold**

- item [link](https://a.com)

> quote

```python
print("# not a heading")
```

---

![alt](https://a.com/p.png "Caption")

<!-- PAYWALL -->

End"""


@pytest.mark.parametrize("as_string", [True, False])
@pytest.mark.parametrize("field", ["body", "draft_body"])
async def test_duplicate_is_an_exact_copy(handler, client, field, as_string):
    source = await created_nodes(handler, client, MARKDOWN)
    source.append({"type": "youtube2", "attrs": {"videoId": "abc"}})
    document = {"type": "doc", "content": source}
    client.get_draft.return_value = {
        "id": "1",
        "draft_title": "T",
        field: json.dumps(document) if as_string else document,
    }

    await handler.duplicate_post("1")

    copied = json.loads(client.post_draft.call_args.args[0]["draft_body"])
    assert copied == document


async def test_duplicate_converts_html_bodies(handler, client):
    client.get_draft.return_value = {
        "id": "1",
        "title": "T",
        "body": "<h2>Head</h2><p>Text</p>",
    }

    await handler.duplicate_post("1")

    copied = json.loads(client.post_draft.call_args.args[0]["draft_body"])["content"]
    assert [node["type"] for node in copied] == ["heading", "paragraph"]


async def test_duplicate_refuses_unknown_structures(handler, client):
    client.get_draft.return_value = {"id": "1", "title": "T", "body": '{"foo": 1}'}

    with pytest.raises(ValueError, match="unsupported"):
        await handler.duplicate_post("1")

    client.post_draft.assert_not_called()


async def test_readback_includes_every_block_this_server_writes(handler, client):
    nodes = await created_nodes(handler, client, MARKDOWN)
    client.get_draft.return_value = {
        "id": "1",
        "draft_title": "T",
        "draft_body": json.dumps({"type": "doc", "content": nodes}),
    }

    content = (await handler.get_post_content("1"))["content"]

    for expected in [
        "## Heading **bold**",
        "[link](https://a.com)",
        "> quote",
        '```python\nprint("# not a heading")\n```',
        "\n---\n",
        "![alt](https://a.com/p.png)",
        "Caption",
        "<!-- PAYWALL -->",
    ]:
        assert expected in content


async def test_readback_includes_native_ordered_lists_and_small_headings(
    handler, client
):
    def paragraph(text):
        return {"type": "paragraph", "content": [{"type": "text", "text": text}]}

    client.get_draft.return_value = {
        "id": "1",
        "draft_body": {
            "type": "doc",
            "content": [
                {
                    "type": "ordered_list",
                    "content": [{"type": "list_item", "content": [paragraph("one")]}],
                },
                {"type": "heading-four", "content": [{"type": "text", "text": "h"}]},
            ],
        },
    }

    content = (await handler.get_post_content("1"))["content"]

    assert "1. one" in content
    assert "#### h" in content


@pytest.mark.parametrize("wrapper", ["{}", "<div>{}</div>"])
def test_html_inline_tags_outside_paragraphs_keep_their_marks(wrapper):
    block, heading = HTMLConverter().convert(
        wrapper.format('Go to <b>my</b> <a href="https://a.com">site</a><h2>Next</h2>')
    )

    assert "".join(node["content"] for node in block["content"]) == "Go to my site"
    assert block["content"][1]["marks"] == [{"type": "strong"}]
    assert block["content"][-1]["marks"] == [{"type": "link", "href": "https://a.com"}]
    assert heading["type"] == "heading-two"


def lines_of(nodes):
    return [all_text(node) for node in nodes]


def assert_no_empty_text(value):
    """ProseMirror refuses to load a document holding an empty text node."""
    if isinstance(value, list):
        for item in value:
            assert_no_empty_text(item)
    elif isinstance(value, dict):
        assert value.get("type") != "text" or value["text"]
        assert_no_empty_text(value.get("content"))


IMAGE = "![x](https://a.com/p.png)"


@pytest.mark.parametrize(
    "content, content_type, types",
    [
        (f"> {IMAGE}", "markdown", ["captionedImage"]),
        (f"- {IMAGE}", "markdown", ["captionedImage"]),
        (f"## {IMAGE}", "markdown", ["captionedImage"]),
        ('<h2><img src="https://a.com/p.png"></h2>', "html", ["captionedImage"]),
        ('<blockquote><img src="u"></blockquote>', "html", ["captionedImage"]),
        ("<h2></h2><p></p><p>x</p>", "html", ["paragraph", "paragraph"]),
        ("```\n```", "markdown", ["code_block"]),
    ],
)
async def test_no_empty_text_nodes_are_sent(
    handler, client, content, content_type, types
):
    nodes = await created_nodes(handler, client, content, content_type)

    assert_no_empty_text(nodes)
    assert [node["type"] for node in nodes] == types


@pytest.mark.parametrize(
    "content, lines",
    [
        ("<ul><li>one<li>two<li>three</ul>", ["• one", "• two", "• three"]),
        ("<ul><li><p>a</p><p>b</p></li></ul>", ["• a b"]),
        ('<ol start="3"><li>a</li><li>b</li></ol>', ["3. a", "4. b"]),
    ],
)
async def test_html_list_items_appear_exactly_once(handler, client, content, lines):
    assert lines_of(await created_nodes(handler, client, content, "html")) == lines


async def test_markdown_lists_keep_their_first_number(handler, client):
    nodes = await created_nodes(handler, client, "3. a\n4. b")

    assert lines_of(nodes) == ["3. a", "4. b"]


@pytest.mark.parametrize(
    "content",
    [
        "<ul><li>a</li><!-- PAYWALL --><li>b</li></ul>",
        "<ul><li>a<!-- PAYWALL --></li><li>b</li></ul>",
    ],
)
async def test_paywall_inside_a_list_hides_the_items_after_it(handler, client, content):
    nodes = await created_nodes(handler, client, content, "html")

    assert [node["type"] for node in nodes] == ["paragraph", "paywall", "paragraph"]
    assert client.post_draft.call_args.args[0]["audience"] == "only_paid"


async def test_unclosed_code_fence_keeps_its_content_as_code(handler, client):
    nodes = await created_nodes(handler, client, "```python\nx = 1\n# note")

    assert [node["type"] for node in nodes] == ["code_block"]
    assert nodes[0]["attrs"] == {"language": "python"}
    assert all_text(nodes) == "x = 1\n# note"


@pytest.mark.parametrize(
    "content", ["```html\n<!-- PAYWALL -->\n```", "Type `<!-- PAYWALL -->` to add one"]
)
async def test_paywall_markers_shown_as_code_are_not_paywalls(handler, client, content):
    nodes = await created_nodes(handler, client, content)

    assert len(nodes) == 1 and "<!-- PAYWALL -->" in all_text(nodes)
    assert client.post_draft.call_args.args[0]["audience"] == "everyone"


@pytest.mark.parametrize("body", ["if x<y and y>z then go", "a<b and c>d", "[1, 2]"])
async def test_duplicate_keeps_plain_text_that_resembles_markup(handler, client, body):
    client.get_draft.return_value = {"id": "1", "title": "T", "body": body}

    await handler.duplicate_post("1")

    draft = json.loads(client.post_draft.call_args.args[0]["draft_body"])
    assert all_text(draft) == body


def text(value, *marks):
    node = {"type": "text", "text": value}
    return {**node, "marks": [{"type": mark} for mark in marks]} if marks else node


@pytest.mark.parametrize(
    "content",
    [
        [text("Use *args* and **kwargs** here")],
        [text("# not a heading")],
        [text("- not a list")],
        [text("> not a quote")],
        [text("see [docs](https://e.com) now")],
        [text(r"a literal \* and `tick`")],
        [text("Note: ", "strong"), text("trailing space")],
        [text("a", "strong"), text("b", "strong", "em"), text("c", "strong")],
        [text("a", "em"), text("b", "strong")],
        [text("5 * 3 [1]")],
    ],
)
async def test_reading_then_saving_a_post_changes_nothing(handler, client, content):
    paragraph = {"type": "paragraph", "content": content}
    client.get_draft.return_value = {
        "id": "1",
        "draft_body": {"type": "doc", "content": [paragraph]},
    }

    readable = (await handler.get_post_content("1"))["content"]
    await handler.update_draft("1", content=readable)

    saved = json.loads(client.put_draft.call_args.kwargs["draft_body"])["content"]
    assert len(saved) == 1
    assert flatten(saved[0]["content"]) == flatten(content)


def flatten(nodes):
    """List each character with its marks, ignoring marks on spaces and node splits."""
    return [
        (
            character,
            sorted(mark["type"] for mark in node.get("marks", []) if character != " "),
        )
        for node in nodes
        for character in node["text"]
    ]


async def test_readback_does_not_escape_harmless_symbols(handler, client):
    client.get_draft.return_value = {
        "id": "1",
        "draft_body": {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [text("5 * 3 [1]")]}],
        },
    }

    assert (await handler.get_post_content("1"))["content"] == "5 * 3 [1]"


@pytest.mark.parametrize("weight", ["normal", "400", " Normal "])
async def test_google_docs_wrapper_is_not_bold(handler, client, weight):
    content = f'<b style="color:red;font-weight:{weight};"><span>Just text</span></b>'

    nodes = await created_nodes(handler, client, content, "html")

    assert nodes[0]["content"] == [{"type": "text", "text": "Just text"}]


async def test_invisible_html_is_not_published(handler, client):
    content = (
        "<html><head><title>T</title><style>p {margin:0}</style>"
        "<script>var x = 1;</script><body><p>Body</p><noscript>n</noscript>"
    )

    assert lines_of(await created_nodes(handler, client, content, "html")) == ["Body"]


async def test_loose_text_in_a_list_is_kept_in_order(handler, client):
    content = "<ol>lead <b>text</b><li>one</li>mid<li>two</li></ol>"

    nodes = await created_nodes(handler, client, content, "html")

    assert " ".join(lines_of(nodes)).split() == "lead text 1. one mid 2. two".split()


async def test_only_the_first_html_paywall_is_kept(handler, client):
    content = "<p>A</p><!-- paywall --><p>B</p><!-- paywall --><p>C</p>"

    nodes = await created_nodes(handler, client, content, "html")

    types = [node["type"] for node in nodes]
    assert types == ["paragraph", "paywall", "paragraph", "paragraph"]


async def test_escaped_paywall_marker_is_text(handler, client):
    nodes = await created_nodes(handler, client, r"Use \<!-- PAYWALL --> to gate")

    assert lines_of(nodes) == ["Use <!-- PAYWALL --> to gate"]
    assert client.post_draft.call_args.args[0]["audience"] == "everyone"


async def test_text_that_only_looks_like_a_fence_is_kept(handler, client):
    assert lines_of(await created_nodes(handler, client, "```js is code")) == [
        "```js is code"
    ]


async def test_longer_fences_can_hold_shorter_ones(handler, client):
    content = "````\na\n```\n<!-- PAYWALL -->\n````\n\nafter"

    nodes = await created_nodes(handler, client, content)

    assert lines_of(nodes) == ["a\n```\n<!-- PAYWALL -->", "after"]


def native(node_type, *content, **attrs):
    node = {"type": node_type, "content": list(content)}
    return {**node, "attrs": attrs} if attrs else node


def linked(value, href):
    mark = {"type": "link", "attrs": {"href": href}}
    return {"type": "text", "text": value, "marks": [mark]}


@pytest.mark.parametrize(
    "document, lines",
    [
        (
            [
                native(
                    "bullet_list",
                    native("list_item", native("paragraph", text("one"))),
                    native("list_item", native("paragraph", text("two"))),
                )
            ],
            ["• one", "• two"],
        ),
        (
            [native("code_block", text("a\n```\nb")), native("paragraph", text("z"))],
            ["a\n```\nb", "z"],
        ),
        ([native("paragraph", text("```js is code"))], ["```js is code"]),
        (
            [native("paragraph", text("Use <!-- PAYWALL --> here"))],
            ["Use <!-- PAYWALL --> here"],
        ),
    ],
)
async def test_reading_then_saving_keeps_blocks(handler, client, document, lines):
    saved = await read_and_save(handler, client, document)

    assert lines_of(saved) == lines
    assert "audience" not in client.put_draft.call_args.kwargs


async def test_reading_then_saving_keeps_quote_paragraphs(handler, client):
    quote = native(
        "blockquote",
        native("paragraph", text("q1")),
        native("paragraph", text("q2")),
    )

    saved = await read_and_save(handler, client, [quote])

    assert len(saved) == 1
    assert lines_of(saved[0]["content"]) == ["q1", "q2"]


@pytest.mark.parametrize(
    "content",
    [
        [text("Wow!"), linked("here", "https://e.com/p")],
        [text("`x", "code"), text(" and "), text("x`", "code")],
        [linked("spec", "https://e.com/a)b")],
        [linked("wiki", "https://e.com/a_(b)")],
    ],
)
async def test_reading_then_saving_keeps_links_and_code(handler, client, content):
    saved = await read_and_save(handler, client, [native("paragraph", *content)])

    assert len(saved) == 1
    assert flatten(saved[0]["content"]) == flatten(content)
    hrefs = [
        unquote(mark["attrs"]["href"])
        for node in saved[0]["content"]
        for mark in node.get("marks", [])
        if mark["type"] == "link"
    ]
    expected = [
        mark["attrs"]["href"]
        for node in content
        for mark in node.get("marks", [])
        if mark["type"] == "link"
    ]
    assert hrefs == expected


async def test_reading_then_saving_keeps_brackets_in_alt_text(handler, client):
    attrs = {"src": "https://e.com/p.png", "alt": "a]b"}
    image = native("captionedImage", {"type": "image2", "attrs": attrs})

    saved = await read_and_save(handler, client, [image])

    assert [node["type"] for node in saved] == ["captionedImage"]
    assert saved[0]["content"][0]["attrs"]["alt"] == "a]b"


async def read_and_save(handler, client, document):
    """Read a post, save what was read unchanged, and return the saved nodes."""
    client.get_draft.return_value = {
        "id": "1",
        "audience": "everyone",
        "draft_body": {"type": "doc", "content": document},
    }
    readable = (await handler.get_post_content("1"))["content"]
    await handler.update_draft("1", content=readable)
    return json.loads(client.put_draft.call_args.kwargs["draft_body"])["content"]
