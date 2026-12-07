"""Seed a throwaway SQLite database with synthetic conversations for the browser E2E run.

Prints the conversation ids as JSON. Never point this at a real LocalMind data directory.
"""

import json
import sys
from pathlib import Path

from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository


def main() -> None:
    db = Path(sys.argv[1])
    if db.exists():
        raise SystemExit(f"refusing to seed an existing database: {db}")
    initialize(db)
    repo = ConversationRepository(db)

    def make(title: str, turns: int = 1) -> str:
        cid = None
        for n in range(turns):
            cid = repo.save_exchange(
                conversation_id=cid, title=title, user_msg=f"{title} question {n + 1}",
                assistant_msg=f"{title} answer {n + 1}", model="e2e-model", mode="chat",
            ).conversation_id
        if cid is None:
            raise RuntimeError("no conversation created")
        return cid

    # The oldest conversation ends up beyond the first page (50) of the sidebar.
    old = make("Synthetic OLD", 2)
    fillers = [make(f"Synthetic filler {i:02d}") for i in range(55)]
    a = make("Synthetic A", 2)
    b = make("Synthetic B", 2)
    print(json.dumps({"A": a, "B": b, "OLD": old, "fillers": len(fillers)}))


if __name__ == "__main__":
    main()
