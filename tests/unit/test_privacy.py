# ABOUTME: Verifies account details and session cookies do not leak to logs or disk.
# ABOUTME: Covers auth log lines, draft titles and the temporary cookie file.

import json
import logging
import os
from importlib.metadata import version
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from mcp.types import CallToolRequest

from src.handlers.auth_handler import AuthHandler
from src.server import SubstackMCPServer
from src.simple_auth_manager import SimpleAuthManager

EMAIL = "writer@example.com"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SUBSTACK_PUBLICATION_URL", "https://test.substack.com")
    monkeypatch.setenv("SUBSTACK_SESSION_TOKEN", "test-session")
    monkeypatch.delenv("SUBSTACK_EMAIL", raising=False)
    monkeypatch.delenv("SUBSTACK_PASSWORD", raising=False)
    AuthHandler._client_cache.clear()
    yield tmp_path
    AuthHandler._client_cache.clear()


def test_account_email_is_never_logged(home, caplog):
    caplog.set_level(logging.DEBUG)
    manager = SimpleAuthManager("https://test.substack.com")

    manager.store_token("token", EMAIL)

    assert manager.get_token() == "token"
    assert EMAIL not in caplog.text


@pytest.mark.parametrize("fails", [False, True])
async def test_cookie_file_is_gone_once_the_client_exists(home, fails):
    seen = []

    def build_client(cookies_path, publication_url):
        seen.append(cookies_path)
        assert json.loads(Path(cookies_path).read_text()) == {
            "substack.sid": "test-session"
        }
        assert os.stat(cookies_path).st_mode & 0o077 == 0
        if fails:
            raise RuntimeError("login rejected")
        return Mock(publication_url=publication_url)

    with patch("src.handlers.auth_handler.SubstackApi", side_effect=build_client):
        if fails:
            with pytest.raises(Exception, match="No valid authentication"):
                await AuthHandler().authenticate()
        else:
            await AuthHandler().authenticate()

    assert len(seen) == 1
    assert not os.path.exists(seen[0])


async def test_draft_titles_are_not_logged(caplog):
    caplog.set_level(logging.DEBUG)
    client = Mock()
    client.get_post_management.return_value = {
        "posts": [{"id": 1, "draft_title": "Unannounced launch"}]
    }
    server = SubstackMCPServer()
    handler = server.server.request_handlers[CallToolRequest]

    with patch.object(
        server, "_get_authenticated_client", AsyncMock(return_value=client)
    ):
        result = await handler(
            CallToolRequest(params={"name": "list_drafts", "arguments": {}})
        )

    assert "Unannounced launch" in result.root.content[0].text
    assert "Unannounced launch" not in caplog.text


def test_python_dotenv_has_the_symlink_overwrite_fix():
    installed = tuple(int(part) for part in version("python-dotenv").split(".")[:3])

    assert installed >= (1, 2, 2)


def test_dependency_ranges_exclude_the_vulnerable_python_dotenv():
    pyproject = Path(__file__).parents[2] / "pyproject.toml"

    assert '"python-dotenv>=1.2.2,<2"' in pyproject.read_text()
