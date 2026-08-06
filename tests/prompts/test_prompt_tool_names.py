import re

import pytest
from mcp.server.fastmcp import FastMCP

from immich_mcp.prompts import register_all as register_prompts
from immich_mcp.tools import register_all as register_tools

_BACKTICK_TOOL_NAME = re.compile(r"`(immich_[a-z0-9_]+)`")
_DOT_NOTATION = re.compile(r"immich\.[a-z_]+\.[a-z_]+")
_DENYLISTED_PARAMS = ("`person_id`", "`is_archived`")


@pytest.fixture
def mcp():
    instance = FastMCP("test-immich-prompts")
    register_tools(instance)
    register_prompts(instance)
    return instance


async def _prompt_bodies(mcp_instance: FastMCP) -> dict[str, str]:
    prompts = await mcp_instance.list_prompts()
    bodies = {}
    for prompt in prompts:
        result = await mcp_instance.get_prompt(prompt.name)
        text = "\n".join(
            msg.content.text for msg in result.messages if getattr(msg.content, "type", None) == "text"
        )
        bodies[prompt.name] = text
    return bodies


@pytest.mark.asyncio
async def test_prompt_tool_references_are_all_registered(mcp):
    tool_names = {t.name for t in mcp._tool_manager.list_tools()}
    bodies = await _prompt_bodies(mcp)

    for prompt_name, body in bodies.items():
        referenced = set(_BACKTICK_TOOL_NAME.findall(body))
        unknown = referenced - tool_names
        assert not unknown, f"{prompt_name} references unregistered tool(s): {unknown}"


@pytest.mark.asyncio
async def test_prompts_have_no_dot_notation_tool_names(mcp):
    bodies = await _prompt_bodies(mcp)

    for prompt_name, body in bodies.items():
        assert not _DOT_NOTATION.search(body), f"{prompt_name} still uses dot-notation tool names"


@pytest.mark.asyncio
async def test_prompts_do_not_reference_removed_parameters(mcp):
    bodies = await _prompt_bodies(mcp)

    for prompt_name, body in bodies.items():
        for denied in _DENYLISTED_PARAMS:
            assert denied not in body, f"{prompt_name} references removed parameter {denied}"
