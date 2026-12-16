"""Capture the active Hermes conversation into Omnia Notes.

Plugin tool handlers receive ``session_id`` (model_tools._execute_tool passes
task_id / session_id / user_task to registry.dispatch). The conversation is read
from the active profile's session store with ``hermes_state.SessionDB`` pinned to
``<HERMES_HOME>/state.db`` (the same pattern conduit_push uses), including the
compression lineage so long chats keep their earlier parts. Only user and
assistant text is saved; system prompts, tool calls and tool results are not.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Callable

from . import notes_core as core
from .notes_markdown import markdown_to_html
from .tools import _int_arg, _str_arg, resolve_folder

MAX_CAPTURE_CHARS = 150_000


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
                if isinstance(part.get("text"), str):
                    pieces.append(part["text"])
        return "\n".join(pieces)
    return ""


MAX_ROWS = 2000


def load_session_messages(session_id: str) -> list[dict]:
    """Messages of ``session_id`` (oldest first) from this profile's session store."""
    from hermes_constants import get_hermes_home
    from hermes_state import SessionDB

    db = SessionDB(db_path=Path(get_hermes_home()) / "state.db")
    try:
        return db.get_messages(session_id, latest=True, limit=MAX_ROWS, include_ancestors=True)
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


def _messages(raw: Any) -> list[tuple[str, str]]:
    if not isinstance(raw, (list, tuple)):
        return []
    result = []
    for message in raw:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        if role == "assistant" and message.get("tool_calls"):
            continue  # an intermediate step that called tools, not an answer
        content = _text(message.get("content"))
        if content.strip():
            result.append((role, content))
    return result


def hermes_notes_save_chat(args: dict, session_id: str | None = None, *, loader: Callable | None = None, **_) -> str:
    try:
        scope = _str_arg(args, "scope", 32) or "last_answer"
        if scope not in {"last_answer", "conversation", "last_n"}:
            raise ValueError("scope must be last_answer, conversation, or last_n")
        include_user = args.get("include_user_messages", True)
        if not isinstance(include_user, bool):
            raise ValueError("include_user_messages must be a boolean")
        raw = []
        if session_id:
            try:
                raw = (loader or load_session_messages)(session_id)
            except Exception:
                raw = []
        msgs = _messages(raw)
        if not msgs:
            return json.dumps({"error": "No conversation context is available; call hermes_notes_create with the text itself."})
        if scope == "last_answer":
            selected = [(r, t) for r, t in msgs if r == "assistant"][-1:]
            if not selected:
                return json.dumps({"error": "There is no finished assistant answer in this chat yet. Write the answer first, "
                                            "then save it, or call hermes_notes_create with the text itself."})
            if include_user:
                previous_user = [(r, t) for r, t in msgs[:next((i for i in range(len(msgs)-1, -1, -1) if msgs[i][0] == "assistant"), len(msgs))] if r == "user"]
                selected = previous_user[-1:] + selected
        elif scope == "last_n":
            n = _int_arg(args, "n", 10, 1, 200)
            selected = msgs[-n:]
        else:
            selected = msgs
            if not include_user:
                selected = [(r, t) for r, t in selected if r == "assistant"]
        selected = [(r, t) for r, t in selected if r == "assistant" or include_user]
        if not selected:
            return json.dumps({"error": "No eligible conversation text is available to save."})
        omitted = 0
        rendered = []
        for role, text in selected:
            rendered.append((role, text))
        total = sum(len(t) for _, t in rendered)
        while rendered and total > MAX_CAPTURE_CHARS:
            role, text = rendered.pop(0)
            total -= len(text)
            omitted += 1
        title = _str_arg(args, "title", 80)
        if not title:
            first_user = next((t for r, t in msgs if r == "user"), "Chat")
            title = f"Chat — {date.today().isoformat()} — {first_user[:45]}"[:80]
        folder_ref = _str_arg(args, "folder", 300) or core.DEFAULT_FOLDER_NAME
        folder_id = resolve_folder(folder_ref)
        body = [f"# {title}"]
        if omitted:
            body.append(f"Earlier messages omitted ({omitted}) due to the capture size limit.")
        for role, text in rendered:
            body.extend(["**You:**" if role == "user" else "**Assistant:**", text])
        with core.locked():
            note = core.create_note(folder_id, markdown_to_html("\n\n".join(body)))
        return json.dumps({"created": True, "id": note["id"], "title": title, "folder": core.folder_paths().get(folder_id, core.DEFAULT_FOLDER_NAME), "messages_saved": len(rendered), "omitted": omitted})
    except (ValueError, LookupError, core.NotesError) as exc:
        return json.dumps({"error": str(exc)})


_ROUTE = "Save the current Hermes chat, last assistant answer, or recent messages to Omnia Notes. Uses the active conversation context; if unavailable, use hermes_notes_create with explicit text. Use this for 'save this to notes' unless the user explicitly says Apple Notes."
SCHEMAS = {"hermes_notes_save_chat": {"name": "hermes_notes_save_chat", "description": _ROUTE, "parameters": {"type": "object", "properties": {"scope": {"type": "string", "enum": ["last_answer", "conversation", "last_n"]}, "n": {"type": "integer", "minimum": 1, "maximum": 200}, "title": {"type": "string"}, "folder": {"type": "string"}, "include_user_messages": {"type": "boolean"}}, "additionalProperties": False}}}
HANDLERS = {"hermes_notes_save_chat": hermes_notes_save_chat}
