# ABOUTME: Verifies failed Substack calls reach the client as errors, not empty results.
# ABOUTME: Covers the API wrapper, post handler and MCP error flag.

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
from mcp.types import CallToolRequest

from src.handlers.post_handler import PostHandler
from src.server import SubstackMCPServer
from src.utils.api_wrapper import APIWrapper, SubstackAPIError


@pytest.fixture
def expired_client():
    client = Mock()
    client.publication_url = "https://test.substack.com"
    error = RuntimeError("401 Unauthorized")
    client._session.get.side_effect = error
    client.get_drafts.side_effect = error
    client.get_sections.side_effect = error
    client.get_publication_subscriber_count.side_effect = error
    return APIWrapper(client)


@pytest.mark.parametrize(
    "method",
    [
        "list_drafts",
        "list_published",
        "list_scheduled_posts",
        "get_sections",
        "get_subscriber_count",
    ],
)
async def test_expired_login_is_reported(expired_client, method):
    with pytest.raises(SubstackAPIError, match="401"):
        await getattr(PostHandler(expired_client), method)()


async def test_genuinely_empty_lists_stay_empty():
    client = Mock()
    client.publication_url = "https://test.substack.com"
    client._session.get.side_effect = RuntimeError("dashboard feed unavailable")
    client.get_drafts.return_value = []

    assert await PostHandler(APIWrapper(client)).list_drafts() == []


def call_tool(server, name, arguments):
    handler = server.server.request_handlers[CallToolRequest]
    request = CallToolRequest(params={"name": name, "arguments": arguments})
    return asyncio.run(handler(request)).root


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("list_drafts", {}),
        ("get_sections", {}),
        ("get_subscriber_count", {}),
        ("preview_draft", {"post_id": "1"}),
        ("publish_post", {"post_id": "1"}),
        ("update_post", {"post_id": "1", "title": "x"}),
        ("duplicate_post", {"post_id": "1"}),
        ("schedule_post", {"post_id": "1", "scheduled_at": "2099-01-01T00:00:00Z"}),
        ("delete_draft", {"post_id": "1"}),
    ],
)
def test_api_failures_set_the_error_flag(expired_client, name, arguments):
    expired_client.client.get_draft.side_effect = RuntimeError("401 Unauthorized")
    server = SubstackMCPServer()

    with patch.object(
        server, "_get_authenticated_client", AsyncMock(return_value=expired_client)
    ):
        result = call_tool(server, name, arguments)

    assert result.isError is True
    assert "401" in result.content[0].text


def test_unknown_tool_is_an_error_and_never_authenticates():
    server = SubstackMCPServer()
    authenticate = AsyncMock()

    with patch.object(server, "_get_authenticated_client", authenticate):
        result = call_tool(server, "nope", {})

    assert result.isError is True
    assert "Unknown tool: nope" in result.content[0].text
    authenticate.assert_not_called()
