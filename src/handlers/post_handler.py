# ABOUTME: PostHandler class for managing Substack post operations
# ABOUTME: Handles creating, updating, publishing, and listing posts with formatting

import copy
import itertools
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from substack.post import Post

from src.converters.block_builder import BlockBuilder
from src.converters.html_converter import HTMLConverter
from src.converters.inline_writer import render_image, render_inline
from src.converters.markdown_converter import MarkdownConverter
from src.utils.api_wrapper import SubstackAPIError

logger = logging.getLogger(__name__)

# Plain text can contain "<" and ">", so only complete, known elements count as HTML
HTML_PATTERN = re.compile(
    r"</(?:p|div|span|a|b|i|strong|em|code|pre|ul|ol|li|blockquote|figure|table"
    r"|h[1-6])\s*>|<(?:br|hr|img)\b[^<>]*>",
    re.IGNORECASE,
)
# Code comes first, and a backslash makes a marker plain text, so a marker shown as an example is not taken for a paywall
PAYWALL_PATTERN = re.compile(
    r"^[ \t]*(?P<fence>`{3,})[^`\n]*$.*?(?:^[ \t]*(?P=fence)`*[ \t]*$|\Z)|`[^`\n]*`"
    r"|(?<!\\)(?P<paywall><!--\s*paywall\s*-->)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
BLOCK_SYNTAX_PATTERN = re.compile(r"^(?:#{1,6}\s|>|```|[-*+] |(?:-{3,}|\*{3,}|_{3,})$)")
HEADING_LEVELS = {
    "heading-one": 1,
    "heading-two": 2,
    "heading-three": 3,
    "heading-four": 4,
    "heading-five": 5,
    "heading-six": 6,
}


class PostHandler:
    """Handles post operations for Substack"""

    VALID_AUDIENCES = {"everyone", "only_paid", "only_free"}

    def __init__(self, client: Any) -> None:
        """Initialize the post handler with an authenticated client

        Args:
            client: An authenticated Substack API client
        """
        self.client = client
        self.markdown_converter = MarkdownConverter()
        self.html_converter = HTMLConverter()
        self.block_builder = BlockBuilder()

        # Debug: Log client type and attributes
        logger.debug(f"PostHandler initialized with client type: {type(client)}")
        logger.debug(f"Client class name: {client.__class__.__name__}")
        logger.debug(
            f"Client has _handle_response: {hasattr(client, '_handle_response')}"
        )
        logger.debug(
            f"Client attributes: {[attr for attr in dir(client) if not attr.startswith('_')]}[:10]"
        )

    async def create_draft(
        self,
        title: str,
        content: str,
        subtitle: Optional[str] = None,
        content_type: str = "markdown",
    ) -> Dict[str, Any]:
        """Create a draft post with formatted content

        Args:
            title: The post title
            content: The post content (markdown, HTML, or plain text)
            subtitle: Optional subtitle for the post
            content_type: Type of content ("markdown", "html", or "plain")

        Returns:
            The created post data from Substack

        Raises:
            ValueError: If content_type is not supported or invalid input
        """
        # Input validation
        if not title or not isinstance(title, str):
            raise ValueError("Title must be a non-empty string")

        if len(title) > 280:  # Substack title limit
            raise ValueError("Title must be 280 characters or less")

        if not content or not isinstance(content, str):
            raise ValueError("Content must be a non-empty string")

        if subtitle is not None and not isinstance(subtitle, str):
            raise ValueError("Subtitle must be a string if provided")

        if subtitle and len(subtitle) > 280:  # Substack subtitle limit
            raise ValueError("Subtitle must be 280 characters or less")

        valid_content_types = ["markdown", "html", "plain"]
        if content_type not in valid_content_types:
            raise ValueError(
                f"content_type must be one of: {', '.join(valid_content_types)}"
            )
        # Convert content to blocks based on type
        blocks = self._convert_content_to_blocks(content, content_type)

        # Handle paywall markers in content
        blocks = self._process_paywall_markers(content, blocks, content_type)

        # Remove duplicate title if the first block is a heading matching the post title
        if blocks and blocks[0].get("type") in [
            "heading-one",
            "heading-two",
            "heading-three",
            "heading-four",
            "heading-five",
            "heading-six",
        ]:
            # Extract text from the first block's content
            first_block_text = self._extract_text_from_content(
                blocks[0].get("content", [])
            )
            # Compare case-insensitively
            if first_block_text.strip().lower() == title.strip().lower():
                logger.info("Removing duplicate title from content")
                blocks = blocks[1:]  # Skip the first block

        # Create a Post object as required by python-substack
        # Get user_id from the client
        user_id = self.client.get_user_id()

        # Substack shows a free preview above the paywall only on paid posts
        audience = "only_paid" if self._has_paywall(blocks) else "everyone"

        # Create Post object
        post = Post(
            title=title, subtitle=subtitle or "", user_id=user_id, audience=audience
        )

        # Add content blocks using the Post object's methods
        self._add_blocks_to_post(post, blocks)

        # Create the draft
        result = self.client.post_draft(post.get_draft())
        if not isinstance(result, dict):
            raise ValueError("Draft creation response was not a dictionary")
        return result

    async def update_draft(
        self,
        post_id: str,
        title: Optional[str] = None,
        content: Optional[str] = None,
        subtitle: Optional[str] = None,
        content_type: str = "markdown",
    ) -> Dict[str, Any]:
        """Update an existing draft post

        Args:
            post_id: The ID of the post to update
            title: New title (optional)
            content: New content (optional)
            subtitle: New subtitle (optional)
            content_type: Type of content if content is provided

        Returns:
            The updated post data from Substack

        Raises:
            ValueError: If invalid input provided
        """
        # Input validation
        if not post_id or not isinstance(post_id, str):
            raise ValueError("post_id must be a non-empty string")

        if title is not None:
            if not isinstance(title, str) or not title:
                raise ValueError("Title must be a non-empty string if provided")
            if len(title) > 280:
                raise ValueError("Title must be 280 characters or less")

        if subtitle is not None:
            if not isinstance(subtitle, str):
                raise ValueError("Subtitle must be a string if provided")
            if len(subtitle) > 280:
                raise ValueError("Subtitle must be 280 characters or less")

        if content is not None:
            if not isinstance(content, str) or not content:
                raise ValueError("Content must be a non-empty string if provided")

            valid_content_types = ["markdown", "html", "plain"]
            if content_type not in valid_content_types:
                raise ValueError(
                    f"content_type must be one of: {', '.join(valid_content_types)}"
                )
        # Get the current draft to check if it's published
        current_draft = self.client.get_draft(post_id)
        is_draft = not current_draft.get("post_date")

        update_data = {}

        if title is not None:
            # Use draft_title for drafts, title for published
            if is_draft:
                update_data["draft_title"] = title
            else:
                update_data["title"] = title

        if subtitle is not None:
            # Use draft_subtitle for drafts, subtitle for published
            if is_draft:
                update_data["draft_subtitle"] = subtitle
            else:
                update_data["subtitle"] = subtitle

        if content is not None:
            # For content updates, we need to use the same format as Post.get_draft()
            # Create a temporary Post object to format the content properly
            temp_post = Post(
                title=title or "Temp",
                subtitle=subtitle or "",
                user_id=self.client.get_user_id(),
            )

            # Convert and add blocks
            blocks = self._convert_content_to_blocks(content, content_type)
            blocks = self._process_paywall_markers(content, blocks, content_type)

            # Remove duplicate title if updating with a title and first block matches
            if (
                title is not None
                and blocks
                and blocks[0].get("type")
                in [
                    "heading-one",
                    "heading-two",
                    "heading-three",
                    "heading-four",
                    "heading-five",
                    "heading-six",
                ]
            ):
                first_block_text = self._extract_text_from_content(
                    blocks[0].get("content", [])
                )
                if first_block_text.strip().lower() == title.strip().lower():
                    logger.info("Removing duplicate title from updated content")
                    blocks = blocks[1:]

            # Add blocks to Post object
            self._add_blocks_to_post(temp_post, blocks)

            # Get the properly formatted draft data
            temp_draft = temp_post.get_draft()

            # Use draft_body for drafts, body for published
            if is_draft:
                update_data["draft_body"] = temp_draft["draft_body"]
            else:
                update_data["body"] = temp_draft["draft_body"]  # Same format for both

            # A paywall only takes effect on paid posts; never widen other audiences
            if self._has_paywall(blocks) and self._is_free_to_all(current_draft):
                update_data["audience"] = "only_paid"

        result = self.client.put_draft(post_id, **update_data)
        if not isinstance(result, dict):
            raise ValueError("Draft update response was not a dictionary")
        return result

    async def publish_draft(self, post_id: str) -> Dict[str, Any]:
        """Publish a draft post immediately

        Args:
            post_id: The ID of the draft to publish

        Returns:
            The published post data

        Raises:
            ValueError: If invalid input provided
        """
        # Input validation
        if not post_id or not isinstance(post_id, str):
            raise ValueError("post_id must be a non-empty string")

        result = self.client.publish_draft(post_id)
        if not isinstance(result, dict):
            raise ValueError("Publish response was not a dictionary")
        return result

    async def schedule_draft(
        self,
        post_id: str,
        scheduled_at: str,
        post_audience: str = "everyone",
        email_audience: str = "everyone",
    ) -> Dict[str, Any]:
        """Schedule a draft for future publication."""
        if not post_id or not isinstance(post_id, str):
            raise ValueError("post_id must be a non-empty string")
        if not scheduled_at or not isinstance(scheduled_at, str):
            raise ValueError("scheduled_at must be a non-empty ISO 8601 string")
        self._validate_audience(post_audience, "post_audience")
        self._validate_audience(email_audience, "email_audience")

        normalized_schedule = self._normalize_future_timestamp(scheduled_at)
        draft = self.client.get_draft(post_id)

        if not isinstance(draft, dict):
            raise ValueError("Unable to load draft before scheduling")
        if draft.get("is_published") or draft.get("post_date"):
            raise ValueError("Only unpublished drafts can be scheduled")

        result = self.client.schedule_draft(
            post_id=post_id,
            trigger_at=normalized_schedule,
            post_audience=post_audience,
            email_audience=email_audience,
        )
        if not isinstance(result, dict):
            raise ValueError("Schedule response was not a dictionary")
        return result

    async def list_scheduled_posts(self, limit: int = 10) -> List[Dict[str, Any]]:
        """List drafts that currently have a scheduled release."""
        if not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        if limit < 1 or limit > 25:
            raise ValueError("limit must be between 1 and 25")

        managed_posts = self._get_post_management_rows(
            view="scheduled",
            limit=limit,
            order_by="trigger_at",
            order_direction="asc",
        )
        if managed_posts is not None:
            return [
                {
                    "id": str(post.get("id")),
                    "title": post.get("draft_title") or post.get("title") or "Untitled",
                    "scheduled_at": post.get("trigger_at"),
                    "post_audience": post.get("post_audience") or post.get("audience"),
                    "email_audience": post.get("email_audience")
                    or post.get("audience"),
                    "schedule_count": 1,
                    "schedules": [
                        {
                            "trigger_at": post.get("trigger_at"),
                            "post_audience": post.get("post_audience")
                            or post.get("audience"),
                            "email_audience": post.get("email_audience")
                            or post.get("audience"),
                        }
                    ],
                }
                for post in managed_posts[:limit]
            ]

        drafts = await self.list_drafts(limit=25)
        scheduled_posts = []

        for draft in drafts:
            schedules = draft.get("postSchedules") or []
            if not schedules:
                continue

            next_schedule = min(
                schedules,
                key=lambda item: item.get("trigger_at") or "",
            )
            scheduled_posts.append(
                {
                    "id": str(draft.get("id")),
                    "title": draft.get("draft_title")
                    or draft.get("title")
                    or "Untitled",
                    "scheduled_at": next_schedule.get("trigger_at"),
                    "post_audience": next_schedule.get("post_audience"),
                    "email_audience": next_schedule.get("email_audience"),
                    "schedule_count": len(schedules),
                    "schedules": schedules,
                }
            )

        scheduled_posts.sort(key=lambda item: item.get("scheduled_at") or "")
        return scheduled_posts[:limit]

    def _normalize_future_timestamp(self, value: str) -> str:
        """Normalize an ISO timestamp to the UTC format Substack expects."""
        normalized = value.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"

        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(
                "scheduled_at must be a valid ISO 8601 datetime, for example 2026-03-10T09:00:00Z"
            ) from exc

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        parsed_utc = parsed.astimezone(timezone.utc)
        skew_cutoff = datetime.now(timezone.utc) - timedelta(seconds=60)
        if parsed_utc < skew_cutoff:
            raise ValueError(
                "scheduled_at must be in the future or within 60 seconds of the current time"
            )

        return parsed_utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def _validate_audience(self, value: str, field_name: str) -> None:
        """Validate supported Substack audience enums."""
        if value not in self.VALID_AUDIENCES:
            allowed = ", ".join(sorted(self.VALID_AUDIENCES))
            raise ValueError(f"{field_name} must be one of: {allowed}")

    def _get_post_management_rows(
        self,
        view: str,
        limit: int,
        order_by: str,
        order_direction: str,
    ) -> Optional[List[Dict[str, Any]]]:
        """Best-effort wrapper around Substack's publish dashboard feed."""
        try:
            result = self.client.get_post_management(
                view=view,
                limit=min(limit, 25),
                offset=0,
                order_by=order_by,
                order_direction=order_direction,
            )
        except Exception:
            return None

        if not isinstance(result, dict):
            return None

        posts = result.get("posts")
        if not isinstance(posts, list):
            return None

        return posts[:limit]

    async def list_drafts(self, limit: int = 10) -> List[Dict[str, Any]]:
        """List recent draft posts

        Args:
            limit: Maximum number of drafts to return (1-50)

        Returns:
            List of draft posts

        Raises:
            ValueError: If limit is invalid
        """
        # Input validation
        if not isinstance(limit, int):
            raise ValueError("limit must be an integer")

        if limit < 1 or limit > 25:
            raise ValueError("limit must be between 1 and 25")
        managed_posts = self._get_post_management_rows(
            view="drafts",
            limit=limit,
            order_by="draft_updated_at",
            order_direction="desc",
        )
        if managed_posts is not None:
            return managed_posts

        drafts = list(self.client.get_drafts(limit=min(limit, 25)))
        logger.info(f"Fallback draft fetch returned {len(drafts)} drafts")
        return drafts[:limit]

    async def list_published(self, limit: int = 10) -> List[Dict[str, Any]]:
        """List recent published posts

        Args:
            limit: Maximum number of published posts to return (1-50)

        Returns:
            List of published posts

        Raises:
            ValueError: If limit is invalid
        """
        # Input validation
        if not isinstance(limit, int):
            raise ValueError("limit must be an integer")

        if limit < 1 or limit > 25:
            raise ValueError("limit must be between 1 and 25")

        managed_posts = self._get_post_management_rows(
            view="published",
            limit=limit,
            order_by="post_date",
            order_direction="desc",
        )
        if managed_posts is not None:
            return managed_posts

        all_posts = self.client.get_drafts(limit=min(limit, 25))
        published = [post for post in all_posts if post.get("post_date")]
        return published[:limit]

    async def get_post_analytics(self, post_id: str) -> Dict[str, Any]:
        """Get analytics for a published post from the publish dashboard feed."""
        if not post_id or not isinstance(post_id, str):
            raise ValueError("post_id must be a non-empty string")

        page_size = 25
        offset = 0

        while True:
            result = self.client.get_post_management(
                view="published",
                limit=page_size,
                offset=offset,
                order_by="post_date",
                order_direction="desc",
            )
            posts = result.get("posts", []) if isinstance(result, dict) else []
            total = (
                result.get("total", len(posts))
                if isinstance(result, dict)
                else len(posts)
            )

            for post in posts:
                if str(post.get("id")) != post_id:
                    continue
                stats = post.get("stats") or {}
                sent = stats.get("delivered", stats.get("sent", 0)) or 0
                opened = stats.get("opened", 0) or 0
                open_rate = (opened / sent) if sent else None
                return {
                    "id": str(post.get("id")),
                    "title": post.get("title") or "Untitled",
                    "post_date": post.get("post_date"),
                    "email_sent_at": post.get("email_sent_at"),
                    "views": stats.get("views", 0) or 0,
                    "sent": stats.get("sent", 0) or 0,
                    "delivered": stats.get("delivered", 0) or 0,
                    "opened": opened,
                    "open_rate": open_rate,
                    "signups": stats.get("signups", 0) or 0,
                    "subscribes": stats.get("subscribes", 0) or 0,
                    "estimated_value": stats.get("estimated_value"),
                    "comment_count": post.get("comment_count", 0) or 0,
                    "reaction_count": post.get("reaction_count", 0) or 0,
                }

            offset += len(posts)
            if not posts or offset >= total:
                break

        raise ValueError(
            f"Could not find published post {post_id} in the analytics feed"
        )

    async def get_post(self, post_id: str) -> Dict[str, Any]:
        """Get a specific post by ID

        Args:
            post_id: The ID of the post to retrieve

        Returns:
            The post data
        """
        # python-substack uses get_draft for both drafts and published posts
        result = self.client.get_draft(post_id)
        if not isinstance(result, dict):
            raise ValueError("Post lookup response was not a dictionary")
        return result

    async def get_post_content(self, post_id: str) -> Dict[str, Any]:
        """Get the full content of a post with formatting details

        Args:
            post_id: The ID of the post to read

        Returns:
            Post data with title, subtitle, and formatted content
        """
        try:
            # Debug logging
            logger.debug(f"get_post_content called with post_id: {post_id}")
            logger.debug(f"Client type: {type(self.client)}")
            logger.debug(f"Client class: {self.client.__class__.__name__}")
            logger.debug(
                f"Is APIWrapper: {self.client.__class__.__name__ == 'APIWrapper'}"
            )

            # This should raise SubstackAPIError if response is a string
            logger.debug(f"About to call client.get_draft({post_id})")
            post = self.client.get_draft(post_id)
            logger.debug(f"get_draft returned successfully, type: {type(post)}")

            # Extra safety check
            if not isinstance(post, dict):
                logger.error(
                    f"Unexpected response type from Substack API: {type(post)}, value: {post}"
                )
                raise ValueError(
                    f"Invalid response from Substack API - expected dict, got {type(post)}"
                )

            # Debug: Log the structure of the response
            logger.debug(f"Post keys: {list(post.keys())[:20]}")
            logger.debug(
                f"Has body: {'body' in post}, Has draft_body: {'draft_body' in post}"
            )
            if "body" in post:
                logger.debug(f"body type: {type(post['body'])}")
                if isinstance(post["body"], dict):
                    logger.debug(f"body keys: {list(post['body'].keys())[:10]}")
            if "draft_body" in post:
                logger.debug(f"draft_body type: {type(post['draft_body'])}")
                if isinstance(post["draft_body"], dict):
                    logger.debug(
                        f"draft_body keys: {list(post['draft_body'].keys())[:10]}"
                    )

            # Extract the content in a readable format
            content = self._extract_readable_content(post)

            # Add debug info if content is empty
            # Remove debug info - tests expect clean output
            debug_info = ""

            result = {
                "id": post.get("id"),
                "title": post.get("title") or post.get("draft_title", "Untitled"),
                "subtitle": post.get("subtitle") or post.get("draft_subtitle", ""),
                "status": "published" if post.get("post_date") else "draft",
                "content": content,
                "publication_date": post.get("post_date"),
                "audience": post.get("audience", "everyone"),
            }

            return result

        except SubstackAPIError as e:
            # API errors should bubble up as-is
            logger.error(
                f"SubstackAPIError in get_post_content for post_id {post_id}: {str(e)}"
            )
            raise
        except AttributeError as e:
            # This is likely the 'str' object has no attribute 'get' error
            logger.error(
                f"AttributeError in get_post_content - API likely returned a string: {str(e)}"
            )
            logger.error(f"Exception type: {type(e)}, Full details: {repr(e)}")
            logger.error(
                f"Post variable type: {type(post) if 'post' in locals() else 'Not defined'}"
            )
            if "post" in locals() and isinstance(post, str):
                logger.error(f"Post is a string: {post}")
            raise ValueError(f"API returned invalid data format for post {post_id}")
        except Exception as e:
            logger.error(
                f"Unexpected error in get_post_content for post_id {post_id}: {str(e)}, type: {type(e)}"
            )
            raise ValueError(f"Failed to get content for post {post_id}: {str(e)}")

    async def duplicate_post(
        self, post_id: str, new_title: Optional[str] = None
    ) -> Dict[str, Any]:
        """Create a copy of an existing post as a new draft

        Args:
            post_id: The ID of the post to duplicate
            new_title: Optional title for the new draft (defaults to "Copy of [original]")

        Returns:
            The new draft post data
        """
        try:
            # Debug logging
            logger.debug(f"duplicate_post called with post_id: {post_id}")
            logger.debug(f"Client type: {type(self.client)}")
            logger.debug(f"Client class: {self.client.__class__.__name__}")
            logger.debug(
                f"Is APIWrapper: {self.client.__class__.__name__ == 'APIWrapper'}"
            )

            # Get the original post - wrapper should raise if string
            logger.debug(f"About to call client.get_draft({post_id})")
            original = self.client.get_draft(post_id)

            # Extra safety check
            if not isinstance(original, dict):
                logger.error(
                    f"Unexpected response type from Substack API: {type(original)}, value: {original}"
                )
                raise ValueError(
                    f"Invalid response from Substack API - expected dict, got {type(original)}"
                )

            # Extract title and content
            original_title = original.get("title") or original.get(
                "draft_title", "Untitled"
            )
            title = new_title or f"Copy of {original_title}"
            subtitle = original.get("subtitle") or original.get("draft_subtitle", "")

            # Create new post with same content
            user_id = self.client.get_user_id()
            post = Post(
                title=title,
                subtitle=subtitle,
                user_id=user_id,
                audience=original.get("audience", "everyone"),
            )

            # Copy the original content into the new post
            self._copy_body_to_post(
                post, original.get("body") or original.get("draft_body")
            )

            # Create the draft
            result = self.client.post_draft(post.get_draft())
            if not isinstance(result, dict):
                raise ValueError("Duplicate draft response was not a dictionary")
            return result

        except SubstackAPIError as e:
            # API errors should bubble up as-is
            logger.error(
                f"SubstackAPIError in duplicate_post for post_id {post_id}: {str(e)}"
            )
            raise
        except AttributeError as e:
            # This is likely the 'str' object has no attribute 'get' error
            logger.error(
                f"AttributeError in duplicate_post - API likely returned a string: {str(e)}"
            )
            logger.error(f"Exception type: {type(e)}, Full details: {repr(e)}")
            logger.error(
                f"Original variable type: {type(original) if 'original' in locals() else 'Not defined'}"
            )
            if "original" in locals() and isinstance(original, str):
                logger.error(f"Original is a string: {original}")
            raise ValueError(f"API returned invalid data format for post {post_id}")
        except Exception as e:
            logger.error(
                f"Unexpected error in duplicate_post for post_id {post_id}: {str(e)}, type: {type(e)}"
            )
            raise ValueError(f"Failed to duplicate post {post_id}: {str(e)}")

    def _copy_body_to_post(self, post: Post, body: Any) -> None:
        """Copy a stored post body into a Post, whatever format it is stored in

        Raises:
            ValueError: If the body structure is not recognized
        """
        if not body:
            return

        parsed_body = body
        if isinstance(body, str):
            try:
                parsed_body = json.loads(body)
            except ValueError:
                content_type = "html" if HTML_PATTERN.search(body) else "plain"
                self._add_blocks_to_post(
                    post, self._convert_content_to_blocks(body, content_type)
                )
                return

        if isinstance(parsed_body, dict):
            if parsed_body.get("type") == "doc":
                # Native documents are copied verbatim so no node type is lost
                post.draft_body = copy.deepcopy(parsed_body)
                return
            if "blocks" in parsed_body:
                self._add_blocks_to_post(post, parsed_body["blocks"])
                return
        elif isinstance(body, str):
            # Plain text that happens to be valid JSON, such as "[1]"
            self._add_blocks_to_post(post, self._plain_text_to_blocks(body))
            return

        raise ValueError("The post body has an unsupported structure")

    async def get_sections(self) -> List[Dict[str, Any]]:
        """Get available sections/categories for organizing posts

        Returns:
            List of sections with their IDs and names
        """
        sections = self.client.get_sections()
        return list(sections) if sections else []

    async def get_subscriber_count(self) -> Dict[str, Any]:
        """Get the total subscriber count for the publication

        Returns:
            Dictionary with subscriber count and other stats
        """
        try:
            stats = self.client.get_publication_subscriber_stats()
            return {
                "total_subscribers": stats.get("total_subscribers"),
                "publication_url": self.client.publication_url,
                "available": stats.get("available", False),
                "source": stats.get("source"),
                "checked_sources": stats.get("checked_sources", []),
                "reason": stats.get("reason"),
            }
        except Exception as e:
            logger.error("Failed to get subscriber count: %s", e)
            if isinstance(e, SubstackAPIError):
                raise e
            raise SubstackAPIError(f"Failed to get subscriber count: {str(e)}")

    def _clean_publication_url(self, url: str) -> str:
        """Clean publication URL by removing API paths

        Args:
            url: The URL to clean

        Returns:
            Clean publication URL without API paths
        """
        if not url:
            return url

        # Remove /api/v1 or /api/v1/ if present
        clean_url = url.replace("/api/v1/", "/").replace("/api/v1", "")

        # Ensure it doesn't end with a slash
        if clean_url.endswith("/"):
            clean_url = clean_url[:-1]

        return clean_url

    async def preview_draft(self, post_id: str) -> Dict[str, Any]:
        """Get a preview link for a draft post

        Args:
            post_id: The ID of the draft to preview

        Returns:
            Preview information including shareable link
        """
        try:
            # First get the draft to check if it's published
            draft = self.client.get_draft(post_id)

            if not isinstance(draft, dict):
                logger.error(f"Unexpected draft response type: {type(draft)}")
                raise ValueError("Invalid draft response")

            # Extract slug from draft for published posts
            slug = draft.get("slug") or draft.get("draft_slug", "")

            # Try prepublish_draft to see if it returns a preview URL
            preview_url_from_api = None
            try:
                preview_data = self.client.prepublish_draft(post_id)
                logger.debug(f"prepublish_draft response: {preview_data}")

                if isinstance(preview_data, dict):
                    # Check for various possible URL fields
                    preview_url_from_api = (
                        preview_data.get("preview_url")
                        or preview_data.get("preview_link")
                        or preview_data.get("url")
                        or preview_data.get("draft_url")
                    )
                    if preview_url_from_api:
                        logger.info(
                            f"Found preview URL from API: {preview_url_from_api}"
                        )

                    # Also check for slug if we don't have one
                    if not slug:
                        slug = preview_data.get("slug") or preview_data.get(
                            "draft_slug", ""
                        )

            except Exception as e:
                logger.warning(
                    f"prepublish_draft failed (will construct URL manually): {str(e)}"
                )

            # Check if this is actually a draft (not published)
            # Check multiple fields that indicate published status
            is_published = (
                draft.get("post_date") is not None
                or draft.get("published_at") is not None
                or draft.get("is_published", False)
                or draft.get("published", False)
            )

            # If we got a preview URL from the API, use it
            if preview_url_from_api:
                preview_url = preview_url_from_api
                logger.info("Using preview URL from prepublish_draft API")
            elif self.client.publication_url:
                # Construct preview URL
                if is_published and slug:
                    # It's a published post, return the public URL
                    base_url = self._clean_publication_url(self.client.publication_url)
                    preview_url = f"{base_url}/p/{slug}"
                    logger.info(f"Post {post_id} is published, returning public URL")
                else:
                    # It's a draft, construct the author-only edit/preview URL
                    # Format: https://publication.substack.com/publish/post/{post_id}?back=%2Fpublish%2Fposts%2Fdrafts
                    import urllib.parse

                    base_url = self._clean_publication_url(self.client.publication_url)

                    # Build query parameters
                    params = {"back": "/publish/posts/drafts"}

                    query_string = urllib.parse.urlencode(params)
                    preview_url = f"{base_url}/publish/post/{post_id}?{query_string}"
                    logger.info(
                        f"Post {post_id} is a draft, returning author-only preview URL"
                    )

            # If we still don't have a URL, try edit URL format as fallback
            if not preview_url and self.client.publication_url:
                # Fallback: use the edit URL format
                base_url = self._clean_publication_url(self.client.publication_url)
                preview_url = f"{base_url}/publish/post/{post_id}"
                logger.info(f"Using fallback edit URL for post {post_id}")

            # Determine the type of URL for the message
            if preview_url:
                if "?postPreview=" in preview_url:
                    message = f"Draft preview link (share for feedback): {preview_url}"
                elif "/publish/post/" in preview_url:
                    message = f"Author-only preview link (not shareable - you must be logged in): {preview_url}"
                elif is_published:
                    message = f"Published post link: {preview_url}"
                else:
                    message = f"Preview link: {preview_url}"
            else:
                message = "Unable to generate preview URL"

            return {
                "post_id": post_id,
                "preview_url": preview_url,
                "title": draft.get("draft_title") or draft.get("title", "Untitled"),
                "is_published": is_published,
                "message": message,
            }

        except Exception as e:
            logger.error(
                f"Error in preview_draft for post_id {post_id}: {str(e)}, type: {type(e)}"
            )
            # Re-raise with more context
            if isinstance(e, SubstackAPIError):
                raise
            raise ValueError(f"Failed to generate preview for post {post_id}: {str(e)}")

    def _extract_readable_content(self, post: Dict[str, Any]) -> str:
        """Extract content from a post in a readable text format

        Args:
            post: The post data

        Returns:
            Readable text content
        """
        # Safely get body - it could be a dict OR a string
        body = post.get("body") or post.get("draft_body")
        logger.debug(f"_extract_readable_content - body type: {type(body)}")

        # If body is a string, it might be JSON
        if isinstance(body, str):
            logger.info(f"Body is a string. Length: {len(body)}")

            # Try to parse it as JSON
            try:
                parsed_body = json.loads(body)

                # Check for different JSON structures
                if isinstance(parsed_body, dict):
                    if "blocks" in parsed_body:
                        logger.info("Found blocks structure")
                        body = parsed_body
                        # Continue to process blocks below
                    elif parsed_body.get("type") == "doc" and "content" in parsed_body:
                        logger.info("Found doc/content structure, converting to blocks")
                        # This is a different format - convert content array to blocks
                        body = {"blocks": parsed_body["content"]}
                        # Continue to process blocks below
                    else:
                        # Unknown structure, return as-is
                        logger.warning(
                            f"Unknown JSON structure: {list(parsed_body.keys())[:5]}"
                        )
                        return str(body)
                else:
                    # Not the expected format, return as-is
                    return str(body)
            except (json.JSONDecodeError, ValueError):
                # Not JSON, return the string as-is
                logger.debug("Body string is not JSON, returning as plain text")
                return str(body)

        # If body is not a dict, we can't extract blocks
        if not isinstance(body, dict):
            logger.warning(f"Post body is neither string nor dict: {type(body)}")
            return ""

        # Body is a dict, proceed with block extraction
        logger.debug(f"Body keys: {list(body.keys())[:10]}")

        blocks = body.get("blocks") or (
            body.get("content", []) if body.get("type") == "doc" else []
        )
        logger.debug(f"Number of blocks: {len(blocks)}")
        if blocks:
            logger.debug(
                f"First block type: {blocks[0].get('type') if isinstance(blocks[0], dict) else 'not a dict'}"
            )

        content_parts = []
        for block in blocks:
            block_type = block.get("type")

            if block_type == "paragraph":
                text = self._extract_text_from_content(block.get("content", []))
                if BLOCK_SYNTAX_PATTERN.match(text):
                    text = f"\\{text}"
                if text:
                    content_parts.append(text)

            elif block_type in HEADING_LEVELS or block_type == "heading":
                text = self._extract_text_from_content(block.get("content", []))
                if text:
                    # Check if attrs contains level for new format
                    if block_type == "heading" and "attrs" in block:
                        level_num = block["attrs"].get("level", 1)
                        level = "#" * level_num
                    else:
                        level = "#" * HEADING_LEVELS.get(block_type, 1)
                    content_parts.append(f"{level} {text}")

            elif block_type == "bulleted-list" or block_type == "bullet_list":
                items = block.get("content", [])
                for item in items:
                    if isinstance(item, dict):
                        item_text = ""

                        # Check if this is a list_item type
                        if item.get("type") == "list_item" and "content" in item:
                            # This is the structure from the real post
                            item_content = item["content"]
                            if isinstance(item_content, list) and item_content:
                                # Check if first element is a paragraph
                                first_elem = item_content[0]
                                if (
                                    isinstance(first_elem, dict)
                                    and first_elem.get("type") == "paragraph"
                                ):
                                    if "content" in first_elem:
                                        item_text = self._extract_text_from_content(
                                            first_elem["content"]
                                        )
                                else:
                                    item_text = self._extract_text_from_content(
                                        item_content
                                    )
                            else:
                                item_text = self._extract_text_from_content(
                                    item_content
                                )
                        # Check various possible fields
                        elif "text" in item and "content" not in item:
                            item_text = item["text"]
                        elif "paragraph" in item and "content" not in item:
                            # Some items have paragraph field instead of content
                            para = item["paragraph"]
                            if isinstance(para, dict) and "content" in para:
                                item_text = self._extract_text_from_content(
                                    para["content"]
                                )
                            else:
                                item_text = str(para)
                        elif "content" in item:
                            # List items can have nested structure - extract all content
                            item_content = item["content"]

                            if isinstance(item_content, str):
                                # Content is directly a string
                                item_text = item_content
                            elif isinstance(item_content, list):
                                # Try to extract text from all elements
                                text_parts = []
                                for elem in item_content:
                                    if isinstance(elem, dict):
                                        if (
                                            elem.get("type") == "paragraph"
                                            and "content" in elem
                                        ):
                                            extracted = self._extract_text_from_content(
                                                elem["content"]
                                            )
                                            if extracted:
                                                text_parts.append(extracted)
                                        elif (
                                            elem.get("type") == "text"
                                            and "text" in elem
                                        ):
                                            # Direct text node
                                            text_parts.append(elem["text"])
                                        else:
                                            # Try generic extraction
                                            extracted = self._extract_text_from_content(
                                                elem
                                            )
                                            if extracted:
                                                text_parts.append(extracted)

                                item_text = (
                                    " ".join(text_parts)
                                    if text_parts
                                    else "[empty bullet]"
                                )
                            else:
                                # Not a list, extract directly
                                item_text = (
                                    self._extract_text_from_content(item_content)
                                    or "[empty bullet]"
                                )

                        # Always add the bullet point, even if empty
                        content_parts.append(f"• {item_text}")

            elif block_type in ["ordered-list", "ordered_list"]:
                items = block.get("content", [])
                first_number = (block.get("attrs") or {}).get("start") or 1
                for i, item in enumerate(items, first_number):
                    if isinstance(item, dict):
                        item_text = ""

                        # Check if this is a list_item type
                        if item.get("type") == "list_item" and "content" in item:
                            # This is the structure from the real post
                            item_content = item["content"]
                            if isinstance(item_content, list) and item_content:
                                # Check if first element is a paragraph
                                first_elem = item_content[0]
                                if (
                                    isinstance(first_elem, dict)
                                    and first_elem.get("type") == "paragraph"
                                ):
                                    if "content" in first_elem:
                                        item_text = self._extract_text_from_content(
                                            first_elem["content"]
                                        )
                                else:
                                    item_text = self._extract_text_from_content(
                                        item_content
                                    )
                            else:
                                item_text = self._extract_text_from_content(
                                    item_content
                                )
                        # Check various possible fields
                        elif "text" in item and "content" not in item:
                            item_text = item["text"]
                        elif "paragraph" in item and "content" not in item:
                            # Some items have paragraph field instead of content
                            para = item["paragraph"]
                            if isinstance(para, dict) and "content" in para:
                                item_text = self._extract_text_from_content(
                                    para["content"]
                                )
                            else:
                                item_text = str(para)
                        elif "content" in item:
                            # List items can have nested structure - extract all content
                            item_content = item["content"]

                            if isinstance(item_content, str):
                                # Content is directly a string
                                item_text = item_content
                            elif isinstance(item_content, list):
                                # Try to extract text from all elements
                                text_parts = []
                                for elem in item_content:
                                    if isinstance(elem, dict):
                                        if (
                                            elem.get("type") == "paragraph"
                                            and "content" in elem
                                        ):
                                            extracted = self._extract_text_from_content(
                                                elem["content"]
                                            )
                                            if extracted:
                                                text_parts.append(extracted)
                                        elif (
                                            elem.get("type") == "text"
                                            and "text" in elem
                                        ):
                                            # Direct text node
                                            text_parts.append(elem["text"])
                                        else:
                                            # Try generic extraction
                                            extracted = self._extract_text_from_content(
                                                elem
                                            )
                                            if extracted:
                                                text_parts.append(extracted)

                                item_text = (
                                    " ".join(text_parts)
                                    if text_parts
                                    else "[empty item]"
                                )
                            else:
                                # Not a list, extract directly
                                item_text = (
                                    self._extract_text_from_content(item_content)
                                    or "[empty item]"
                                )

                        # Always add the list item, even if empty
                        content_parts.append(f"{i}. {item_text}")

            elif block_type == "blockquote":
                quote = block.get("content", [])
                quote_parts = quote if isinstance(quote, list) else [quote]
                if not all(
                    isinstance(part, dict) and part.get("type") == "paragraph"
                    for part in quote_parts
                ):
                    quote_parts = [quote]
                quoted = [
                    self._extract_text_from_content(
                        part.get("content", []) if isinstance(part, dict) else part
                    )
                    for part in quote_parts
                ]
                # A bare ">" line separates the paragraphs of a quote
                quote_text = "\n>\n".join(f"> {text}" for text in quoted if text)
                if quote_text:
                    content_parts.append(quote_text)

            elif block_type in ["code", "code_block"]:
                code = block.get("content", "")
                if isinstance(code, list):
                    code = "".join(str(node.get("text", "")) for node in code)
                language = block.get("language") or (block.get("attrs") or {}).get(
                    "language"
                )
                if code:
                    longest = max(map(len, re.findall(r"`+", code)), default=0)
                    fence = "`" * max(3, longest + 1)
                    content_parts.append(f"{fence}{language or ''}\n{code}\n{fence}")

            elif block_type in ["hr", "horizontal_rule"]:
                content_parts.append("---")

            elif block_type == "paywall":
                content_parts.append("<!-- PAYWALL -->")

            elif block_type in ["captioned-image", "captionedImage", "image", "image2"]:
                # Handle captioned-image, captionedImage, and plain image

                # Initialize defaults
                src = ""
                alt = "Image"
                caption_text = ""

                # Check multiple possible locations for image data
                if "attrs" in block:
                    # attrs on block level
                    attrs = block["attrs"]
                    # Check multiple possible URL field names in attrs
                    src = attrs.get("src") or attrs.get("url") or attrs.get("href", "")
                    alt = attrs.get("alt", "Image")
                elif "src" in block:
                    # Direct src/alt on block
                    src = block.get("src", "")
                    alt = block.get("alt", "Image")
                    caption_text = block.get("caption", "")
                elif "url" in block:
                    # Some images use 'url' instead of 'src'
                    src = block.get("url", "")
                    alt = block.get("alt", "Image")
                    caption_text = block.get("caption", "")
                elif "href" in block:
                    # Some images use 'href'
                    src = block.get("href", "")
                    alt = block.get("alt", "Image")
                    caption_text = block.get("caption", "")
                else:
                    # Check content block
                    content_block = block.get("content")

                    # Handle captionedImage with content array
                    if isinstance(content_block, list) and content_block:
                        # Look for image2 in content array
                        for elem in content_block:
                            if isinstance(elem, dict) and elem.get("type") == "image2":
                                attrs = elem.get("attrs", {})
                                src = attrs.get("src", "")
                                alt = attrs.get("alt", "Image")
                                caption_text = attrs.get("title") or ""
                            elif (
                                isinstance(elem, dict) and elem.get("type") == "caption"
                            ):
                                caption_text = self._extract_text_from_content(
                                    elem.get("content", [])
                                )
                    elif isinstance(content_block, dict):
                        # New format: content is an object with type and attrs
                        attrs = content_block.get("attrs", {})
                        src = attrs.get("src", "")
                        alt = attrs.get("alt", "Image")
                        caption_blocks = block.get("content", [])
                        if isinstance(caption_blocks, list) and len(caption_blocks) > 1:
                            # Second item might be caption
                            caption_text = ""
                            for cap_block in caption_blocks[1:]:
                                if (
                                    isinstance(cap_block, dict)
                                    and cap_block.get("type") == "caption"
                                ):
                                    caption_text = self._extract_text_from_content(
                                        cap_block.get("content", [])
                                    )
                        else:
                            caption_text = ""
                    else:
                        # Old format
                        alt = block.get("alt", "Image")
                        src = block.get("src", "")
                        caption_text = block.get("caption", "")

                # Always add image, even without src
                content_parts.append(render_image(src, alt))
                if caption_text:
                    content_parts.append(f"*{caption_text}*")

            # Add spacing between blocks
            if content_parts and block_type != "paywall":
                content_parts.append("")

        return "\n".join(content_parts).strip()

    def _convert_content_to_blocks(
        self, content: str, content_type: str
    ) -> List[Dict[str, Any]]:
        """Convert content to Substack blocks based on content type

        Args:
            content: The content to convert
            content_type: Type of content ("markdown", "html", or "plain")

        Returns:
            List of Substack blocks

        Raises:
            ValueError: If content_type is not supported
        """
        if content_type == "markdown":
            return self.markdown_converter.convert(content)
        elif content_type == "html":
            return self.html_converter.convert(content)
        elif content_type == "plain":
            return self._plain_text_to_blocks(content)
        else:
            raise ValueError(f"Unsupported content type: {content_type}")

    def _plain_text_to_blocks(self, content: str) -> List[Dict[str, Any]]:
        """Convert plain text to paragraph blocks

        Args:
            content: Plain text content

        Returns:
            List of paragraph blocks
        """
        blocks = []
        paragraphs = content.split("\n\n")

        for paragraph in paragraphs:
            if paragraph.strip():
                blocks.append(self.block_builder.paragraph(paragraph.strip()))

        return blocks

    def _process_paywall_markers(
        self, content: str, blocks: List[Dict[str, Any]], content_type: str
    ) -> List[Dict[str, Any]]:
        """Process paywall markers in content

        Args:
            content: Original content string
            blocks: Converted blocks
            content_type: Type of content

        Returns:
            Blocks with paywall markers inserted
        """
        if content_type != "markdown":
            return blocks

        parts = []
        part_start = 0
        for match in PAYWALL_PATTERN.finditer(content):
            if match.group("paywall"):
                parts.append(content[part_start : match.start()])
                part_start = match.end()
        if not parts:
            return blocks
        parts.append(content[part_start:])

        # Only the first marker becomes a paywall
        new_blocks = [
            *self.markdown_converter.convert(parts[0]),
            self.block_builder.paywall(),
        ]
        for part in parts[1:]:
            new_blocks.extend(self.markdown_converter.convert(part))
        return new_blocks

    def _has_paywall(self, blocks: List[Dict[str, Any]]) -> bool:
        """Check whether converted blocks contain a paywall divider"""
        return any(block.get("type") == "paywall" for block in blocks)

    def content_has_paywall(self, content: str, content_type: str = "markdown") -> bool:
        """Check whether content would produce a paywall divider when saved"""
        blocks = self._convert_content_to_blocks(content, content_type)
        return self._has_paywall(
            self._process_paywall_markers(content, blocks, content_type)
        )

    def _is_free_to_all(self, post: Dict[str, Any]) -> bool:
        """Check whether a post is currently readable by everyone"""
        return post.get("audience") in (None, "everyone")

    def adds_paid_audience(self, post: Dict[str, Any], content: str) -> bool:
        """Check whether updating a post with content would make it paid-only"""
        return self._is_free_to_all(post) and self.content_has_paywall(content)

    def _format_blocks_for_api(self, blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Format blocks for Substack API

        Args:
            blocks: List of block dictionaries

        Returns:
            Formatted body object for API
        """
        return {"blocks": blocks}

    def _add_blocks_to_post(self, post: Post, blocks: List[Dict[str, Any]]) -> None:
        """Add blocks to a Post object using the correct python-substack methods

        Args:
            post: The Post object to add content to
            blocks: List of block dictionaries to add
        """
        for block in blocks:
            block_type = block.get("type")
            content = block.get("content")

            if block_type == "paragraph":
                post.draft_body["content"].append(self._build_paragraph_node(content))

            elif block_type in [
                "heading-one",
                "heading-two",
                "heading-three",
                "heading-four",
                "heading-five",
                "heading-six",
            ]:
                level_map = {
                    "one": 1,
                    "two": 2,
                    "three": 3,
                    "four": 4,
                    "five": 5,
                    "six": 6,
                }
                level_text = block_type.split("-")[1]
                actual_level = level_map.get(level_text, 1)
                post.draft_body["content"].append(
                    {
                        "type": "heading",
                        "attrs": {"level": actual_level},
                        "content": self._normalize_inline_content(content),
                    }
                )

            elif block_type == "hr":
                post.draft_body["content"].append({"type": "horizontal_rule"})

            elif block_type == "paywall":
                post.draft_body["content"].append({"type": "paywall"})

            elif block_type == "captioned-image":
                post.draft_body["content"].append(self._build_image_node(block))

            elif block_type == "code":
                code_content = block.get("content", "")
                language = block.get("language", "")
                code_block: Dict[str, Any] = {
                    "type": "code_block",
                    "content": self._normalize_inline_content(code_content),
                }
                if language:
                    code_block["attrs"] = {"language": language}
                post.draft_body["content"].append(code_block)

            elif block_type in ["bulleted-list", "ordered-list"]:
                list_items = block.get("content", [])
                for i, item in enumerate(list_items, block.get("start", 1)):
                    if isinstance(item, dict) and "content" in item:
                        item_content = item["content"]
                        if isinstance(item_content, list) and len(item_content) > 0:
                            normalized = self._normalize_inline_content(
                                item_content[0].get("content", [])
                            )
                            prefix = (
                                "\u2022 " if block_type == "bulleted-list" else f"{i}. "
                            )
                            post.draft_body["content"].append(
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {"type": "text", "text": prefix},
                                        *normalized,
                                    ],
                                }
                            )

            elif block_type == "blockquote":
                post.draft_body["content"].append(
                    {
                        "type": "blockquote",
                        "content": self._build_quote_paragraphs(content),
                    }
                )

            else:
                if content:
                    post.draft_body["content"].append(
                        self._build_paragraph_node(content)
                    )

    def _build_quote_paragraphs(self, content: Any) -> List[Dict[str, Any]]:
        """Build one paragraph node per quoted paragraph."""
        if (
            isinstance(content, list)
            and content
            and all(
                isinstance(item, dict) and item.get("type") == "paragraph"
                for item in content
            )
        ):
            return [
                self._build_paragraph_node(item.get("content", [])) for item in content
            ]
        return [self._build_paragraph_node(content)]

    def _build_paragraph_node(self, content: Any) -> Dict[str, Any]:
        """Build a paragraph node for the serialized draft body."""
        return {
            "type": "paragraph",
            "content": self._normalize_inline_content(content),
        }

    def _normalize_inline_content(self, content: Any) -> List[Dict[str, Any]]:
        """Convert converter text nodes into the structure expected by draft_body."""
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []

        normalized: List[Dict[str, Any]] = []
        for item in content or []:
            if isinstance(item, str):
                normalized.append({"type": "text", "text": item})
                continue

            if not isinstance(item, dict):
                continue

            item_type = item.get("type")
            if item_type == "text":
                text = item.get("text") or item.get("content", "")
                if not text:
                    continue  # Substack's editor rejects empty text nodes
                node: Dict[str, Any] = {"type": "text", "text": str(text)}
                marks = self._normalize_marks(item.get("marks", []))
                if marks:
                    node["marks"] = marks
                normalized.append(node)
            elif item_type == "paragraph":
                normalized.extend(
                    self._normalize_inline_content(item.get("content", []))
                )
            else:
                nested_content = item.get("content")
                if nested_content:
                    normalized.extend(self._normalize_inline_content(nested_content))

        return normalized

    def _normalize_marks(self, marks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Normalize text marks to the shape used by python-substack draft JSON."""
        normalized_marks: List[Dict[str, Any]] = []
        for mark in marks or []:
            if not isinstance(mark, dict):
                continue

            mark_type = mark.get("type")
            if not mark_type:
                continue

            normalized_mark: Dict[str, Any] = {"type": mark_type}
            if mark_type == "link":
                href = mark.get("href")
                if not href and isinstance(mark.get("attrs"), dict):
                    href = mark["attrs"].get("href")
                if href:
                    normalized_mark["attrs"] = {"href": href}
            normalized_marks.append(normalized_mark)
        return normalized_marks

    def _build_image_node(self, block: Dict[str, Any]) -> Dict[str, Any]:
        """Build the captioned-image node shape expected by Substack drafts."""
        return {
            "type": "captionedImage",
            "content": [
                {
                    "type": "image2",
                    "attrs": {
                        "src": block.get("src", ""),
                        "fullscreen": False,
                        "imageSize": "normal",
                        "height": block.get("height", 819),
                        "width": block.get("width", 1456),
                        "resizeWidth": block.get("resizeWidth", 728),
                        "bytes": block.get("bytes"),
                        "alt": block.get("alt", ""),
                        "title": block.get("caption", ""),
                        "type": None,
                        "href": block.get("href"),
                        "belowTheFold": False,
                        "internalRedirect": None,
                    },
                }
            ],
        }

    def _is_text_node(self, item: Any) -> bool:
        """Check for a text node with possible formatting"""
        return isinstance(item, dict) and item.get("type") == "text"

    def _extract_text_from_content(self, content: Any) -> str:
        """Extract plain text from AST content structure

        Args:
            content: Content from block (can be string, list, or dict)

        Returns:
            Plain text string with formatting applied
        """
        if isinstance(content, str):
            return content

        elif isinstance(content, list):
            text_parts = []
            for is_text, group in itertools.groupby(content, key=self._is_text_node):
                if is_text:
                    text_parts.append(render_inline(list(group)))
                    continue
                for item in group:
                    if isinstance(item, dict):
                        # Handle nested structures recursively
                        text_parts.append(
                            self._extract_text_from_content(item.get("content", ""))
                        )
                    elif isinstance(item, str):
                        text_parts.append(item)

            return "".join(text_parts)

        elif isinstance(content, dict):
            # Handle dict content recursively
            return self._extract_text_from_content(content.get("content", ""))

        return str(content)

    def _add_formatted_content_to_paragraph(self, para: Any, content: Any) -> None:
        """Add formatted content to a paragraph object

        Args:
            para: The paragraph object from Post
            content: The content list from the AST
        """
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get(
                        "content", item.get("text", "")
                    )  # Check both 'content' and 'text'
                    marks = item.get("marks", [])

                    # Add text first
                    para.text(text)

                    # Then apply marks if any
                    if (
                        marks and len(marks) > 0
                    ):  # Only call marks() if we have actual marks
                        para.marks(marks)

        elif isinstance(content, str):
            para.text(content)

    def _convert_content_to_text_nodes(self, content: Any) -> List[Dict[str, Any]]:
        """Convert AST content to proper text nodes with marks

        Args:
            content: Content from AST

        Returns:
            List of text nodes with proper marks
        """
        if isinstance(content, list):
            nodes = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    node = {"type": "text", "text": item.get("content", "")}
                    if "marks" in item and item["marks"]:
                        node["marks"] = item["marks"]
                    nodes.append(node)
            return nodes
        return []

    def _get_comment_char(self, language: str) -> str:
        """Get the appropriate comment character for a language

        Args:
            language: Programming language name

        Returns:
            Comment character(s) for that language
        """
        comment_chars = {
            "python": "#",
            "python3": "#",
            "py": "#",
            "ruby": "#",
            "rb": "#",
            "perl": "#",
            "bash": "#",
            "sh": "#",
            "shell": "#",
            "yaml": "#",
            "yml": "#",
            "makefile": "#",
            "r": "#",
            "julia": "#",
            "elixir": "#",
            "javascript": "//",
            "js": "//",
            "typescript": "//",
            "ts": "//",
            "java": "//",
            "c": "//",
            "cpp": "//",
            "c++": "//",
            "csharp": "//",
            "cs": "//",
            "go": "//",
            "golang": "//",
            "rust": "//",
            "rs": "//",
            "swift": "//",
            "kotlin": "//",
            "php": "//",
            "dart": "//",
            "scala": "//",
            "groovy": "//",
            "sql": "--",
            "postgresql": "--",
            "mysql": "--",
            "lua": "--",
            "haskell": "--",
            "elm": "--",
            "html": "<!--",
            "xml": "<!--",
            "css": "/*",
            "scss": "/*",
            "sass": "//",
            "less": "//",
            "lisp": ";",
            "clojure": ";",
            "scheme": ";",
            "asm": ";",
            "assembly": ";",
            "vb": "'",
            "vbnet": "'",
            "basic": "'",
            "matlab": "%",
            "octave": "%",
            "latex": "%",
            "tex": "%",
            "fortran": "!",
            "f90": "!",
            "ada": "--",
            "pascal": "//",
            "delphi": "//",
        }

        # Return the comment character for the language, default to #
        return comment_chars.get(language.lower(), "#")
