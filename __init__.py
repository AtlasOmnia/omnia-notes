"""hermes-notes: Apple-Notes-style notebook for Hermes Desktop + agent note tools.

The package ships:
  1. dashboard/plugin_api.py — FastAPI router at /api/plugins/hermes-notes
     storing notes as local JSON (default ~/.hermes/hermes-notes).
  2. desktop/plugin.js — the Apple-Notes-style desktop UI (nested folders, drag and drop).
  3. The ``hermes-notes`` toolset, sharing notes_core.py with the dashboard:
       tools.py          search / read / create / update / folders
       capture.py        add_to_list (quick capture) / digest (summaries)
       chat_capture.py   save_chat (save this chat or answer to a note)
       reminders.py      send_checklist (to Todoist or Apple Reminders)
       confirm_delete.py delete_preview / delete_confirm (+ a pre_llm_call hook
                         that records whether each new user message is a "yes")

Imports are deferred into ``register`` so this file can be imported standalone.
"""


def register(ctx=None):  # noqa: ANN001 - mirrors the hermes plugin API
    if ctx is None:
        return None
    from . import capture, chat_capture, confirm_delete, reminders, tools

    for module in (tools, capture, chat_capture, reminders, confirm_delete):
        for name, schema in module.SCHEMAS.items():
            ctx.register_tool(name=name, schema=schema, handler=module.HANDLERS[name], toolset=tools.TOOLSET)
    confirm_delete.register_hooks(ctx)
    return None
