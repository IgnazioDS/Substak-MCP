# ABOUTME: MarkdownConverter class for converting Markdown text to Substack JSON blocks
# ABOUTME: Uses regex parsing to handle all markdown elements and formatting

import re
from itertools import groupby
from typing import Any, Dict, List, Optional, Tuple

from src.converters.block_builder import BlockBuilder
from src.converters.inline_parser import parse_inline, split_images

HEADER_PATTERN = re.compile(r"^(#{1,6})\s+(.+)$")
FENCE_PATTERN = re.compile(r"^\s*(`{3,})([^`]*)$")
LIST_ITEM_PATTERN = re.compile(r"^(\*|\-|\+|•|\d+\.) ")


class MarkdownConverter:
    """Converts Markdown text to Substack JSON block format"""

    def __init__(self) -> None:
        """Initialize the converter with a BlockBuilder instance"""
        self.builder = BlockBuilder()

    def convert(self, markdown: str) -> List[Dict[str, Any]]:
        """Convert markdown text to Substack JSON blocks

        Args:
            markdown: The markdown text to convert

        Returns:
            A list of Substack JSON blocks
        """
        if not markdown or not markdown.strip():
            return []

        blocks: List[Dict[str, Any]] = []
        lines = markdown.split("\n")
        i = 0

        while i < len(lines):
            line = lines[i]

            # Skip empty lines
            if not line.strip():
                i += 1
                continue

            # Check for code blocks
            if FENCE_PATTERN.match(line):
                block, i = self._parse_code_block(lines, i)
                if block:
                    blocks.append(block)
                continue

            # Check for headers
            if HEADER_PATTERN.match(line):
                blocks.extend(self._parse_header(line))
                i += 1
                continue

            # Check for horizontal rule
            if re.match(r"^(\-{3,}|\*{3,}|_{3,})$", line.strip()):
                blocks.append(self.builder.horizontal_rule())
                i += 1
                continue

            # Check for blockquote
            if line.startswith(">"):
                new_blocks, i = self._parse_blockquote(lines, i)
                blocks.extend(new_blocks)
                continue

            # Check for lists
            if LIST_ITEM_PATTERN.match(line.strip()):
                new_blocks, i = self._parse_list(lines, i)
                blocks.extend(new_blocks)
                continue

            # Default to paragraph
            new_blocks, i = self._parse_paragraph(lines, i)
            blocks.extend(new_blocks)

        return blocks

    def _parse_header(self, line: str) -> List[Dict[str, Any]]:
        """Parse a header line, followed by any images it contained"""
        match = HEADER_PATTERN.match(line)
        if not match:
            return []
        content, images = split_images(parse_inline(match.group(2).strip()))
        if images and not self._has_text(content):
            return images
        return [self.builder.header(content, len(match.group(1))), *images]

    def _parse_code_block(
        self, lines: List[str], start: int
    ) -> Tuple[Optional[Dict[str, Any]], int]:
        """Parse a code block"""
        opening = FENCE_PATTERN.match(lines[start])
        if not opening:
            return None, start + 1

        # Extract language if present
        fence = opening.group(1)
        language = opening.group(2).strip()

        # Find the closing fence, which is at least as long as the opening one
        code_lines: List[str] = []
        i = start + 1
        while i < len(lines):
            if re.match(r"^`+$", lines[i].strip()) and fence in lines[i]:
                code = "\n".join(code_lines)
                return self.builder.code_block(code, language), i + 1
            code_lines.append(lines[i])
            i += 1

        if language and not "".join(code_lines).strip():
            # With nothing to fence, the line is text that starts with backticks
            return self.builder.paragraph(lines[start].strip()), i

        # Without a closing fence, the rest of the document is code
        return self.builder.code_block("\n".join(code_lines).rstrip(), language), i

    def _parse_blockquote(
        self, lines: List[str], start: int
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Parse a blockquote"""
        quote_lines = []
        i = start

        while i < len(lines) and lines[i].strip().startswith(">"):
            quote_lines.append(lines[i].strip()[1:].strip())
            i += 1

        if quote_lines:
            # A bare ">" line separates the paragraphs of a quote
            quoted: List[Dict[str, Any]] = []
            images: List[Dict[str, Any]] = []
            for has_text, group in groupby(quote_lines, key=bool):
                if not has_text:
                    continue
                content, found_images = split_images(parse_inline(" ".join(group)))
                images.extend(found_images)
                if self._has_text(content):
                    quoted.append(self.builder.paragraph(content))
            if not quoted:
                return images, i
            return [{"type": "blockquote", "content": quoted}, *images], i

        return [], start + 1

    def _parse_list(
        self, lines: List[str], start: int
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Parse a list (ordered or unordered)"""
        first_line = lines[start].strip()

        # Determine list type
        is_ordered = bool(re.match(r"^\d+\. ", first_line))

        items = []
        i = start

        # Simple list parsing (not handling nested lists in this version)
        while i < len(lines):
            line = lines[i].strip()

            if not line:
                # Empty line might end the list
                if i + 1 < len(lines) and not LIST_ITEM_PATTERN.match(
                    lines[i + 1].strip()
                ):
                    break
                i += 1
                continue

            # Check if this line is a list item
            if is_ordered:
                match = re.match(r"^\d+\. (.+)$", line)
            else:
                match = re.match(r"^(\*|\-|\+|•) (.+)$", line)

            if match:
                content = match.group(1) if is_ordered else match.group(2)
                items.append(content)
                i += 1
            else:
                break

        if items:
            images: List[Dict[str, Any]] = []
            formatted_items = []
            for item in items:
                content, item_images = split_images(parse_inline(item))
                images.extend(item_images)
                if self._has_text(content):
                    formatted_items.append(content)

            if not formatted_items:
                return images, i
            if is_ordered:
                first_number = int(first_line.split(".", 1)[0])
                ordered = self.builder.ordered_list(formatted_items, first_number)
                return [ordered, *images], i
            else:
                return [self.builder.unordered_list(formatted_items), *images], i

        return [], start + 1

    def _parse_paragraph(
        self, lines: List[str], start: int
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Parse a paragraph with inline formatting"""
        paragraph_lines = []
        i = start

        while i < len(lines):
            line = lines[i]

            # Stop at empty lines or special syntax
            if (
                not line.strip()
                or HEADER_PATTERN.match(line)
                or line.startswith(">")
                or FENCE_PATTERN.match(line)
                or LIST_ITEM_PATTERN.match(line.strip())
                or re.match(r"^(\-{3,}|\*{3,}|_{3,})$", line.strip())
            ):
                break

            paragraph_lines.append(line)
            i += 1

        if paragraph_lines:
            return self._build_paragraph_blocks(" ".join(paragraph_lines)), i

        return [], start + 1

    def _build_paragraph_blocks(self, text: str) -> List[Dict[str, Any]]:
        """Build paragraphs from text, giving each inline image its own block"""
        blocks: List[Dict[str, Any]] = []
        content: List[Dict[str, Any]] = []

        for node in parse_inline(text):
            if node["type"] == "text":
                content.append(node)
                continue
            if self._has_text(content):
                blocks.append(self.builder.paragraph(content))
            blocks.append(node)
            content = []

        if self._has_text(content):
            blocks.append(self.builder.paragraph(content))
        return blocks

    def _has_text(self, content: List[Dict[str, Any]]) -> bool:
        """Check whether inline content holds more than whitespace"""
        return any(node["content"].strip() for node in content)
