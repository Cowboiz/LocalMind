# Learning note — M1b Conversation Management

Short explanations of the concepts used in M1b, each tied to the LocalMind code.

**API contract-first development.** The three routes, their ordering, id validation, errors and
the send/delete rule were written into `docs/API_CONTRACT.md` *before* any code. The backend
worker (Codex) and the frontend (Claude) then built against that text in parallel; tests on both
sides assert the same contract (`tests/integration/test_conversations_api.py`,
`frontend/tests/conversations.test.mjs`). A contract is cheaper to change than two implementations.

**CRUD.** Create, Read, Update, Delete. Here: *Create* and *Update* happen through `POST /chat`
(a new turn creates a conversation or bumps `updated_at`), *Read* is `GET /conversations` and
`GET /conversations/{id}/messages`, *Delete* is `DELETE /conversations/{id}`. There is
deliberately no `POST /conversations` — an empty conversation has no use.

**Repository pattern.** All SQL lives in `ConversationRepository`
(`src/localmind/storage/repositories.py`); routes and services call methods such as
`list_page`, `messages`, `delete`, `save_exchange` and never see SQL. This keeps queries
parameterized in one place (`WHERE id = ?`, no string formatting) and lets tests swap the
database for a temporary file.

**Referential integrity.** `messages.conversation_id` is a foreign key to `conversations.id`, and
every connection runs `PRAGMA foreign_keys = ON` (SQLite has it off by default). The database
itself therefore refuses a message whose conversation does not exist — even if the application
has a bug.

**Cascade deletion.** `ON DELETE CASCADE` means one `DELETE FROM conversations WHERE id = ?`
also removes all its messages inside the same transaction: no orphan rows, no second query that
could be forgotten. M4 citations will hang off messages the same way.

**Frontend state management.** `store.js` keeps one state object; every change goes through
`_update()`, which notifies the renderer. Rendering is a pure function of state, so tests check
state transitions without a browser (`node --test`). Server data (list, messages) is reloaded
from the API instead of being invented locally — live mode never shows simulated history.

**Race conditions.** Two things happening "at the same time" in an order you did not expect:
- *Stale responses:* open A (slow), then B (fast) → A's answer arrives last. Fix: a sequence
  number per view (`_viewSeq`); responses for an older number are dropped.
- *Duplicate sends:* double Enter → two requests. Fix: one chat request at a time (`isSending`).
- *Shared browser state across tabs:* `localStorage` is one store per origin, so two tabs
  writing "my open conversation" race — the last writer wins on every reload (found in manual
  testing). Fix: keep per-tab state per tab — in the URL (`#conversation=<id>`), which also
  gives reload, bookmarks and back/forward for free.
- *Send vs. delete:* the conversation is deleted while Ollama is still answering. Fix in the
  database layer: the turn is stored in a `BEGIN IMMEDIATE` transaction that first checks the
  conversation still exists (`UPDATE … WHERE id = ?` affects 0 rows → `404`, nothing stored).
  Verified with a real Ollama call in the M1b smoke test.

**URL-based navigation lifecycle.** Per-tab UI state ("which conversation is open") belongs to
the tab, so it lives in the tab's URL fragment (`#conversation=<id>`). The browser then gives us
reload, bookmarks and back/forward. Rules that matter: a user click *pushes* a history entry,
a correction (new id assigned, deleted id dropped) *replaces* it, and following the URL
(reload, back/forward) writes nothing. Malformed ids are dropped before any request.

**State restoration on startup.** A reload is a cold start: the store is rebuilt from the URL.
Second defect found in a real browser: the restore ran only *after* `/health`, `/models` and
the list returned, so a slow Ollama check showed the New Conversation screen for seconds, and a
backend that was down left the user on a "new chat" (the URL still had the id, so a dismissed
error looked like lost state). Fix: open the URL's conversation first, in parallel; distinguish
*confirmed gone* (`404` → clear the URL) from *temporarily unreachable* (keep the id, offer
Retry). Lesson: restoration must not depend on unrelated requests.

**Cross-tab synchronization.** Tabs are independent programs. `BroadcastChannel` is a native
same-origin message bus between them: the deleting tab announces `{type, id}`; receivers update
their own state. Design rules: messages carry ids, not content; handlers are idempotent
(duplicates are harmless); only the tab that shows the deleted item changes view; and a
broadcast can be missed (sleeping tab), so a cheap revalidation on `visibilitychange` catches
up — no polling loop.

**Context assembly and truncation.** The model only "remembers" what each request sends:
system prompt + this conversation's last N messages (char budget) + the new message, oldest
first. Truncation drops the *oldest* history, never the new message. Tests with a capturing fake
LLM prove this part without any model (`tests/unit/test_chat_context.py`).

**Model-quality failure vs. application bug.** Reported: conversation A "forgot" A123 and
answered with an old weather reply plus `user` / `Assistant` labels; B recalled B456. Evidence,
in order: (1) the stored messages were in the right conversation and order; (2) every real
request's payload contained exactly A's history with the question last (eval script: payload
checks PASS in all runs); (3) the *same* payload answered correctly on CPU but wrongly on the
Vulkan GPU backend. So: not cross-conversation leakage and not context assembly — a runtime /
model-quality failure. The `user … Assistant …` text is the model writing a fake next turn
(transcript continuation); it is steered by the system prompt, not deleted by a regex, because
a filter would also remove legitimate transcripts and code.

**Hallucination and abstention.** A model without tools has no live data, yet it will happily
produce a plausible temperature or price (hallucination). Abstention = saying "I can't access
that" instead. The system prompt now states the capability limits; this is best effort, not a
guarantee — measured with synthetic real-time questions in `scripts/eval_chat_context.py`.
Real answers to such questions need a trusted tool (web/weather API), which is out of M1b scope.
