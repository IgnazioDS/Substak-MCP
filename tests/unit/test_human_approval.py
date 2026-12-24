# ABOUTME: Verifies write actions are approved by a person when the client supports it.
# ABOUTME: Runs a real MCP client session against the server over in-memory streams.

from unittest.mock import AsyncMock, Mock, patch

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult

from src.server import SubstackMCPServer

WRITE_TOOLS = {
    "create_formatted_post",
    "update_post",
    "publish_post",
    "schedule_post",
    "duplicate_post",
    "delete_draft",
}


@pytest.fixture
def client():
    client = Mock()
    client.get_draft.return_value = {"id": "1", "draft_title": "My draft"}
    client.publish_draft.return_value = {"id": "1"}
    client.get_sections.return_value = []
    return client


async def run_tool(client, name, arguments, answer=None):
    """Call one tool, answering any approval request, and return (result, prompts)."""
    prompts = []

    async def respond(_context, params):
        prompts.append(params.message)
        return answer

    server = SubstackMCPServer()
    with patch.object(
        server, "_get_authenticated_client", AsyncMock(return_value=client)
    ):
        async with create_connected_server_and_client_session(
            server.server, elicitation_callback=respond if answer else None
        ) as session:
            result = await session.call_tool(name, arguments)
    return result, prompts


APPROVE = ElicitResult(action="accept", content={"approve": True})


async def test_publish_runs_once_the_person_approves(client):
    result, prompts = await run_tool(client, "publish_post", {"post_id": "1"}, APPROVE)

    assert result.isError is False
    client.publish_draft.assert_called_once_with("1")
    assert len(prompts) == 1
    assert "My draft" in prompts[0] and "email" in prompts[0]
    assert "confirmation_token" not in prompts[0]


@pytest.mark.parametrize(
    "answer",
    [
        ElicitResult(action="decline"),
        ElicitResult(action="cancel"),
        ElicitResult(action="accept", content={"approve": False}),
        ElicitResult(action="accept", content={}),
    ],
)
async def test_publish_does_nothing_without_approval(client, answer):
    result, _ = await run_tool(client, "publish_post", {"post_id": "1"}, answer)

    client.publish_draft.assert_not_called()
    assert "not approved" in result.content[0].text.lower()
    assert "Confirmation token" not in result.content[0].text


async def test_the_model_cannot_skip_the_person_with_a_confirm_flag(client):
    arguments = {
        "post_id": "1",
        "confirm_publish": True,
        "confirmation_token": "made-up",
    }

    _, prompts = await run_tool(
        client, "publish_post", arguments, ElicitResult(action="decline")
    )

    assert len(prompts) == 1
    client.publish_draft.assert_not_called()


async def test_update_prompt_shows_the_new_content(client):
    _, prompts = await run_tool(
        client,
        "update_post",
        {"post_id": "1", "content": "Fresh words"},
        ElicitResult(action="decline"),
    )

    assert "Fresh words" in prompts[0]


async def test_clients_without_prompts_fall_back_to_tokens(client):
    result, _ = await run_tool(client, "publish_post", {"post_id": "1"})

    assert result.isError is False
    assert "Confirmation token:" in result.content[0].text
    client.publish_draft.assert_not_called()


async def test_strict_mode_refuses_when_no_person_can_be_asked(client, monkeypatch):
    monkeypatch.setenv("SUBSTACK_MCP_REQUIRE_HUMAN_APPROVAL", "true")

    result, _ = await run_tool(client, "publish_post", {"post_id": "1"})

    assert result.isError is True
    assert "Confirmation token" not in result.content[0].text
    client.publish_draft.assert_not_called()


async def test_write_tools_declare_the_confirmation_token():
    server = SubstackMCPServer()
    async with create_connected_server_and_client_session(server.server) as session:
        tools = (await session.list_tools()).tools

    declaring = {
        tool.name
        for tool in tools
        if "confirmation_token" in tool.inputSchema["properties"]
    }
    assert declaring == WRITE_TOOLS


async def test_publish_prompt_does_not_understate_the_audience(client):
    client.get_sections.return_value = [{"id": 1, "subscriber_count": 0}]
    client.get_publication_subscriber_stats.return_value = {
        "available": True,
        "total_subscribers": 125,
    }

    _, prompts = await run_tool(
        client, "publish_post", {"post_id": "1"}, ElicitResult(action="decline")
    )

    assert "- Subscribers: 125" in prompts[0]
