import asyncio

from mcp.client.client import Client

from assistant.memory import MemoryStore
from mcp_server import create_server


def call(store, name, arguments=None):
    async def run():
        async with Client(create_server(store)) as client:
            return await client.call_tool(name, arguments or {})
    return asyncio.run(run())


def list_tools(store):
    async def run():
        async with Client(create_server(store)) as client:
            return (await client.list_tools()).tools
    return asyncio.run(run())


def test_server_exposes_the_four_memory_tools(tmp_path):
    tools = {tool.name: tool for tool in list_tools(MemoryStore(tmp_path / "m.db"))}

    assert set(tools) == {"propose_memory", "search_memory", "list_memories", "forget_memory"}
    assert tools["search_memory"].annotations.read_only_hint is True
    assert tools["forget_memory"].annotations.destructive_hint is True


def test_agent_proposal_is_not_remembered_until_a_person_approves(tmp_path):
    store = MemoryStore(tmp_path / "m.db")

    result = call(store, "propose_memory", {"text": "I prefer green tea"})

    assert not result.is_error
    assert result.structured_content["status"] == "pending"
    assert call(store, "search_memory", {"query": "green tea"}).structured_content["memories"] == []

    store.approve(result.structured_content["proposal_id"])

    found = call(store, "search_memory", {"query": "green tea"}).structured_content["memories"]
    assert [m["text"] for m in found] == ["I prefer green tea"]


def test_secrets_are_refused_with_a_clear_error(tmp_path):
    store = MemoryStore(tmp_path / "m.db")

    result = call(store, "propose_memory", {"text": "my api key is abc123"})

    assert result.is_error
    assert "Sensitive details cannot be saved" in result.content[0].text
    assert store.pending() == []


def test_list_shows_memories_and_pending_count(tmp_path):
    store = MemoryStore(tmp_path / "m.db")
    store.approve(store.propose("My favorite sport is tennis"))
    store.propose("I study at FEU Tech")

    listed = call(store, "list_memories").structured_content

    assert [m["text"] for m in listed["memories"]] == ["My favorite sport is tennis"]
    assert listed["pending_proposals"] == 1


def test_forget_removes_a_memory_and_reports_unknown_ids(tmp_path):
    store = MemoryStore(tmp_path / "m.db")
    memory = store.approve(store.propose("My favorite sport is tennis"))

    assert call(store, "forget_memory", {"memory_id": memory["id"]}).structured_content == {"forgotten": True}
    assert store.active() == []
    assert call(store, "forget_memory", {"memory_id": memory["id"]}).structured_content == {"forgotten": False}


def test_stdio_smoke_the_real_server_process(tmp_path):
    """Starts mcp_server.py as its own process, the way Claude Code or Codex would."""
    import sys
    from pathlib import Path

    from mcp.client.stdio import StdioServerParameters

    repo = Path(__file__).resolve().parents[1]
    db = tmp_path / "m.db"
    params = StdioServerParameters(command=sys.executable, args=[str(repo / "mcp_server.py"), "--db", str(db)],
                                   cwd=str(repo))

    async def run():
        async with Client(params) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            proposed = await client.call_tool("propose_memory", {"text": "I prefer green tea"})
            return names, proposed

    names, proposed = asyncio.run(run())

    assert "propose_memory" in names
    assert proposed.structured_content["status"] == "pending"
    assert MemoryStore(db).pending()[0]["text"] == "I prefer green tea"


def test_disabled_memory_refuses_proposals(tmp_path):
    store = MemoryStore(tmp_path / "m.db")
    store.set_enabled(False)

    result = call(store, "propose_memory", {"text": "I prefer green tea"})

    assert result.is_error
    assert "Memory is disabled" in result.content[0].text
