# ABOUTME: HTMLConverter class for converting HTML to Substack JSON blocks
# ABOUTME: Uses BeautifulSoup to parse HTML and convert to block format

import re
from typing import Any, Dict, List, Optional, Tuple, cast

from bs4 import BeautifulSoup, Comment, NavigableString, PageElement, Tag
from bs4.element import PreformattedString

from src.converters.block_builder import BlockBuilder
from src.converters.inline_parser import split_images

PAYWALL_COMMENT = re.compile(r"^\s*paywall\s*$", re.IGNORECASE)
INLINE_MARKS = {
    "strong": "strong",
    "b": "strong",
    "em": "em",
    "i": "em",
    "code": "code",
}
INLINE_TAGS = frozenset(INLINE_MARKS) | frozenset(
    "a abbr br cite del img mark q s small span sub sup time u".split()
)
INVISIBLE_TAGS = ["script", "style", "title", "template", "noscript"]
NOT_BOLD = re.compile(r"font-weight\s*:\s*(normal|[1-4]00)\b", re.IGNORECASE)
BLOCK_TAGS = "p div ul ol pre blockquote hr figure table h1 h2 h3 h4 h5 h6".split()


class HTMLConverter:
    """Converts HTML content to Substack JSON block format"""

    def __init__(self) -> None:
        """Initialize the converter with a BlockBuilder instance"""
        self.builder = BlockBuilder()

    def convert(self, html: str) -> List[Dict[str, Any]]:
        """Convert HTML to Substack JSON blocks

        Args:
            html: The HTML content to convert

        Returns:
            A list of Substack JSON blocks
        """
        if not html or not html.strip():
            return []

        # Parse HTML with BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        for tag in soup.find_all(INVISIBLE_TAGS):
            tag.extract()

        # Process all top-level elements
        blocks = self._convert_children(soup)

        # Only the first marker becomes a paywall
        paywalls = [i for i, block in enumerate(blocks) if block["type"] == "paywall"]
        return [block for i, block in enumerate(blocks) if i not in paywalls[1:]]

    def _convert_children(self, parent: Tag) -> List[Dict[str, Any]]:
        """Convert a container's children, joining loose inline content"""
        blocks: List[Dict[str, Any]] = []
        loose_nodes: List[Dict[str, Any]] = []

        for child in parent.children:
            if self._is_inline(child):
                loose_nodes.extend(self._child_nodes(child))
                continue

            blocks.extend(self._build_paragraph_blocks(loose_nodes))
            loose_nodes = []
            block = self._process_element(child)
            if block:
                if isinstance(block, list):
                    blocks.extend(block)
                else:
                    blocks.append(block)

        blocks.extend(self._build_paragraph_blocks(loose_nodes))
        return blocks

    def _is_inline(self, node: PageElement) -> bool:
        """Check whether a node belongs inside a paragraph"""
        if not isinstance(node, Tag):
            return True
        return node.name.lower() in INLINE_TAGS and not node.find(BLOCK_TAGS)

    def _process_element(self, element: PageElement) -> Optional[Any]:
        """Process a single HTML element

        Args:
            element: BeautifulSoup Tag element

        Returns:
            A block dict, list of blocks, or None
        """
        if not isinstance(element, Tag) or not element.name:
            return None

        tag_name = element.name.lower()

        # Headers
        if tag_name in ["h1", "h2", "h3", "h4", "h5", "h6"]:
            level = int(tag_name[1])
            content, extras = split_images(self._inline_nodes(element))
            if not self._has_text(content):
                return extras or None
            return [self.builder.header(self._trim(content), level), *extras]

        # Paragraphs
        elif tag_name == "p":
            nodes = self._inline_nodes(element)
            if nodes:
                return self._build_paragraph_blocks(nodes)
            return self.builder.paragraph("")

        # Lists
        elif tag_name in ["ul", "ol"]:
            return self._build_list(element) or None

        # Code blocks
        elif tag_name == "pre":
            code_tag = element.find("code")
            if code_tag:
                # Extract language from class if present
                language = ""
                if "class" in code_tag.attrs:
                    for cls in code_tag["class"]:
                        if cls.startswith("language-"):
                            language = cls[9:]  # Remove 'language-' prefix
                            break

                code = code_tag.get_text()
                return self.builder.code_block(code, language)
            else:
                # Pre without code tag
                return self.builder.code_block(element.get_text())

        # Blockquotes
        elif tag_name == "blockquote":
            return self._build_blockquote(element)

        # Images
        elif tag_name == "img":
            src = self._string_attr(element, "src")
            alt = self._string_attr(element, "alt")
            caption = self._string_attr(element, "title")
            if src:
                return self.builder.image(src, alt, caption)

        # Horizontal rule
        elif tag_name == "hr":
            return self.builder.horizontal_rule()

        # For other elements, process their children
        else:
            return self._convert_children(element) or None

        return None

    def _build_paragraph_blocks(
        self, nodes: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Build paragraphs, giving images and paywalls their own blocks"""
        blocks: List[Dict[str, Any]] = []
        content: List[Dict[str, Any]] = []

        for node in nodes:
            if node["type"] == "text":
                content.append(node)
                continue
            if self._has_text(content):
                blocks.append(self.builder.paragraph(self._trim(content)))
            blocks.append(node)
            content = []

        if self._has_text(content):
            blocks.append(self.builder.paragraph(self._trim(content)))
        return blocks

    def _build_blockquote(self, element: Tag) -> List[Dict[str, Any]]:
        """Build a blockquote that keeps its paragraphs, followed by its images"""
        paragraphs = element.find_all("p")
        extras: List[Dict[str, Any]] = []
        if not paragraphs or self._has_content_outside(element, paragraphs):
            content, extras = split_images(self._inline_nodes(element))
            if not self._has_text(content):
                return extras
            return [self.builder.blockquote(self._trim(content)), *extras]

        quoted = []
        for paragraph in paragraphs:
            content, images = split_images(self._inline_nodes(paragraph))
            extras.extend(images)
            if self._has_text(content):
                quoted.append(self.builder.paragraph(self._trim(content)))
        if not quoted:
            return extras
        return [{"type": "blockquote", "content": quoted}, *extras]

    def _has_content_outside(self, element: Tag, paragraphs: List[Any]) -> bool:
        """Check whether an element holds text or images beyond the paragraphs"""
        inside = "".join(paragraph.get_text() for paragraph in paragraphs)
        images_inside = sum(len(paragraph.find_all("img")) for paragraph in paragraphs)
        return len(element.find_all("img")) != images_inside or "".join(
            element.get_text().split()
        ) != "".join(inside.split())

    def _build_list(self, element: Tag) -> List[Dict[str, Any]]:
        """Build a list with nested items flattened, split at any paywall"""
        ordered = element.name.lower() == "ol"
        start = self._string_attr(element, "start")
        number = int(start) if start.isdigit() else 1
        blocks: List[Dict[str, Any]] = []
        items: List[List[Dict[str, Any]]] = []
        extras: List[Dict[str, Any]] = []

        def flush() -> None:
            nonlocal number, items, extras
            if items and ordered:
                blocks.append(self.builder.ordered_list(items, number))
            elif items:
                blocks.append(self.builder.unordered_list(items))
            blocks.extend(extras)
            number += len(items)
            items, extras = [], []

        for node in element.descendants:
            if isinstance(node, Tag) and node.name.lower() == "li":
                content, item_extras = split_images(
                    self._inline_nodes(node, skip_tags=("ul", "ol", "li"))
                )
                if self._has_text(content):
                    items.append(self._trim(content))
                extras.extend(item_extras)
                if any(extra["type"] == "paywall" for extra in item_extras):
                    flush()
            elif self._is_paywall(node) and self._is_between_items(node):
                extras.append(self.builder.paywall())
                flush()
            elif self._is_between_items(node) and not self._holds_items(node):
                loose_blocks = self._build_paragraph_blocks(self._child_nodes(node))
                if loose_blocks:
                    flush()
                    blocks.extend(loose_blocks)

        flush()
        return blocks

    def _is_between_items(self, node: PageElement) -> bool:
        """Check whether a node sits directly in a list, outside its items"""
        return node.parent is not None and node.parent.name.lower() in ("ul", "ol")

    def _holds_items(self, node: PageElement) -> bool:
        """Check for a nested list, or a wrapper around list items"""
        return isinstance(node, Tag) and (
            node.name.lower() in ("ul", "ol") or node.find("li") is not None
        )

    def _inline_nodes(
        self,
        element: Tag,
        marks: Optional[List[Dict[str, Any]]] = None,
        skip_tags: Tuple[str, ...] = (),
    ) -> List[Dict[str, Any]]:
        """Flatten an element into marked text nodes, images and paywall markers

        Args:
            element: The element whose children are converted
            marks: Marks accumulated from parent elements
            skip_tags: Tags handled elsewhere by the caller

        Returns:
            Text nodes in order, with images and paywalls as standalone blocks
        """
        active_marks = marks or []
        nodes: List[Dict[str, Any]] = []

        for child in element.children:
            nodes.extend(self._child_nodes(child, active_marks, skip_tags))
        return nodes

    def _child_nodes(
        self,
        child: PageElement,
        marks: Optional[List[Dict[str, Any]]] = None,
        skip_tags: Tuple[str, ...] = (),
    ) -> List[Dict[str, Any]]:
        """Convert one inline child node, skipping comments"""
        if self._is_paywall(child):
            return [self.builder.paywall()]
        if isinstance(child, NavigableString):
            if not str(child) or isinstance(child, PreformattedString):
                return []
            return [self._text_node(str(child), marks or [])]
        if isinstance(child, Tag) and child.name.lower() not in skip_tags:
            return self._inline_tag_nodes(child, marks or [], skip_tags)
        return []

    def _inline_tag_nodes(
        self, tag: Tag, marks: List[Dict[str, Any]], skip_tags: Tuple[str, ...]
    ) -> List[Dict[str, Any]]:
        """Convert one inline tag and everything inside it"""
        tag_name = tag.name.lower()
        if tag_name == "br":
            return [self._text_node(" ", marks)]
        if tag_name == "img":
            src = self._string_attr(tag, "src")
            if not src:
                return []
            image = self.builder.image(
                src, self._string_attr(tag, "alt"), self._string_attr(tag, "title")
            )
            href = next((mark["href"] for mark in marks if "href" in mark), None)
            return [{**image, "href": href} if href else image]

        new_mark = self._mark_for(tag, tag_name)
        if new_mark and new_mark not in marks:
            marks = [*marks, new_mark]
        nodes = self._inline_nodes(tag, marks, skip_tags)
        if tag_name in BLOCK_TAGS:
            # Blocks flattened into one line still need a gap between them
            return [self._text_node(" ", []), *nodes, self._text_node(" ", [])]
        return nodes

    def _mark_for(self, tag: Tag, tag_name: str) -> Optional[Dict[str, Any]]:
        """Return the text mark an inline tag represents, if any"""
        if tag_name in INLINE_MARKS:
            if tag_name in ("b", "strong") and NOT_BOLD.search(
                self._string_attr(tag, "style")
            ):
                # Google Docs wraps everything it copies in a <b> that is not bold
                return None
            return {"type": INLINE_MARKS[tag_name]}
        href = self._string_attr(tag, "href") if tag_name == "a" else ""
        return {"type": "link", "href": href} if href else None

    def _is_paywall(self, node: PageElement) -> bool:
        """Check for a <!-- PAYWALL --> comment"""
        return isinstance(node, Comment) and bool(PAYWALL_COMMENT.match(str(node)))

    def _text_node(self, text: str, marks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Create a text node carrying its own copy of the marks"""
        node: Dict[str, Any] = {"type": "text", "content": text}
        if marks:
            node["marks"] = [dict(mark) for mark in marks]
        return node

    def _has_text(self, content: List[Dict[str, Any]]) -> bool:
        """Check whether inline content holds more than whitespace"""
        return any(node["content"].strip() for node in content)

    def _trim(self, content: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop surrounding whitespace from a block's inline content"""
        trimmed: List[Dict[str, Any]] = []
        for node in content:
            if node["content"] == " " and (
                not trimmed or trimmed[-1]["content"][-1].isspace()
            ):
                continue
            trimmed.append(node)
        while trimmed and not trimmed[0]["content"].strip():
            trimmed = trimmed[1:]
        while trimmed and not trimmed[-1]["content"].strip():
            trimmed = trimmed[:-1]
        if not trimmed:
            return []
        first = {**trimmed[0], "content": trimmed[0]["content"].lstrip()}
        trimmed = [first, *trimmed[1:]]
        last = {**trimmed[-1], "content": trimmed[-1]["content"].rstrip()}
        return [*trimmed[:-1], last]

    def _string_attr(self, element: Tag, attribute: str) -> str:
        """Return a BeautifulSoup attribute as a plain string."""
        value = element.get(attribute, "")
        if isinstance(value, list):
            return " ".join(str(item) for item in value)
        return cast(str, value or "")
