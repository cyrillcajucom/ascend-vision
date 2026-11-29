"""MCP server for Vision's approved memory, so any MCP client (Claude Code, Codex, Cursor) can share it.

Agents can propose, search, list and forget memories. They can never approve one: a proposal only becomes a
memory when a person presses Keep in Vision's Memory tab, and it expires after 24 hours if nobody does.

Run: .venv\\Scripts\\python.exe mcp_server.py   (stdio; uses the same assistant_memory.db as Vision)
"""
from __future__ import annotations

import argparse
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel

from assistant.memory import PROPOSAL_LIFETIME, MemoryStore

HERE = Path(__file__).resolve().parent
INSTRUCTIONS = (
    "Long-term memory shared with the user's Ascend Vision assistant. Call search_memory before answering "
    "questions about the user's preferences, projects or past decisions. Use propose_memory for stable facts "
    "worth keeping; the user must approve each one in Vision before it is saved, so tell them it is pending. "
    "Never store secrets, card numbers, health details or addresses."
)


class Memory(BaseModel):
    id: int
    category: str
    text: str
    updated_at: str


class Proposal(BaseModel):
    proposal_id: int
    status: str
    expires_in_hours: int
    next_step: str


class Memories(BaseModel):
    memories: list[Memory]


class MemoryList(Memories):
    pending_proposals: int


class Forgotten(BaseModel):
    forgotten: bool


def _memories(rows: list[dict]) -> list[Memory]:
    return [Memory(id=r["id"], category=r["category"], text=r["text"], updated_at=r["updated_at"]) for r in rows]


def create_server(store: MemoryStore) -> MCPServer:
    server = MCPServer(name="ascend-vision-memory", instructions=INSTRUCTIONS)

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False))
    def propose_memory(text: str) -> Proposal:
        """Propose a fact about the user to remember (max 500 characters).

        Nothing is saved until the user presses Keep in Vision's Memory tab; unapproved proposals expire after
        24 hours. Secrets, card numbers, health details and addresses are refused.
        """
        try:
            proposal_id = store.propose(text)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return Proposal(
            proposal_id=proposal_id,
            status="pending",
            expires_in_hours=int(PROPOSAL_LIFETIME.total_seconds() // 3600),
            next_step="Ask the user to press Keep in Vision's Memory tab to save it.",
        )

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def search_memory(query: str, limit: int = 3) -> Memories:
        """Return up to `limit` (1-20) approved memories most relevant to `query`, best match first."""
        try:
            rows = store.search(query, limit=limit)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return Memories(memories=_memories(rows))

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def list_memories(limit: int = 20) -> MemoryList:
        """List the newest approved memories and how many proposals still wait for the user's approval."""
        try:
            rows = store.active(limit=limit)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        return MemoryList(memories=_memories(rows), pending_proposals=len(store.pending()))

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True))
    def forget_memory(memory_id: int) -> Forgotten:
        """Permanently delete one approved memory by id. Confirm with the user before calling this."""
        try:
            return Forgotten(forgotten=store.delete(memory_id))
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    return server


def default_db_path() -> Path:
    """The database Vision itself uses: assistant_memory.db next to storage.database in config.yaml."""
    from config import load_config  # imported here so tests don't need a config file

    config = load_config(HERE / "config.yaml")
    return Path(config.storage.database).parent / "assistant_memory.db"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, help="memory database (default: the one Vision uses)")
    args = parser.parse_args()
    create_server(MemoryStore(args.db or default_db_path())).run("stdio")


if __name__ == "__main__":
    main()
