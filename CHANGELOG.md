# Changelog

All notable changes for people using Omnia Notes. Earlier entries mention the
Omnia iPhone app and other Omnia plugins; those are separate and not part of this
package.

## Unreleased

### 0.3.0-beta.1 (public beta)
- Credit Atlas Omnia and include the Apache-2.0 license for first-party code.
- Resize and collapse panes, use focus mode, or browse compact and gallery views.
- Search within a note, preview an AI prompt and review replies before inserting them.
- Guard unsaved drafts and bulk actions. Hide report controls on new standalone notebooks.
- Keep the editor undimmed while the Ask AI panel is open.
- Runs on Windows and Linux hosts as well as macOS. On Windows, saving waits briefly when antivirus or a sync program has a notes file open.
- A folder list or notes-password file that can't be read for a moment is now reported as an error. It could have been treated as empty and then overwritten.
- Shortcut hints show Ctrl, Alt and Shift on Windows and Linux. Missing-PDF-tool messages name the right install command for the computer running Hermes.
- A **Record** menu sits beside Ask AI at every width. **Dictate** types your speech at the cursor, **Record Audio** saves an audio attachment, and **Record + Transcribe** does both. A strip shows the time, level and live text, with Pause, Resume, Stop and Discard. Dictation needs a recent Hermes Desktop and uses the transcription provider in your Hermes Voice settings; Record Audio stays in your notebook.
- Files, PDFs and recordings added while the cursor is in the middle of a line no longer disappear from the note. They go on their own line below it.
- Menus, pop-ups and dialogs have solid backgrounds in every theme. Note text no longer shows through them.
- Right-click menus open at the pointer. In Hermes Desktop they could open off to the side or off-screen.
- Typing a name for a new folder replaces "New Folder" instead of adding to it. New folders and smart folders open as soon as they are created.
- Choosing Body, a heading, a list, a quote or a table inside a Monospaced block now leaves the block.
- A checklist started next to a bulleted list stays separate, and so does a bulleted list started next to a checklist.
- Todoist: the token is resolved through Hermes for the active profile. A request bound to another profile uses only that profile's `override_home_secret`; missing or failing bound-profile lookups stop the send. Multiplexed and secret-scoped requests use Hermes's `get_secret` and fail closed on errors. The token is never returned, logged or included in errors.
- The Todoist token now comes only from Hermes's own secret lookup. Omnia Notes no longer opens .env files.
- Needs Hermes 1.0.3 or newer. Older versions now refuse the install with a clear message.
- Hermes's install scan no longer mistakes the editor's formatting helper for code execution, so the plugin installs from a terminal without a security override.

### Added
- User documentation: [README.md](README.md) (install, update, uninstall, data and
  backups, locked notes, assistant examples, optional connections),
  [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## 0.2.3 — unreleased

### Added
- **PDFs show inside the note.** A PDF attachment now gets an inline viewer under its file chip in the notebook editor: every page, scrolled in place and loaded as you reach it, with Hide/Show, Save Copy…, and a drag handle to resize (double-click it to fit one page). Size and hidden state are remembered per PDF on each computer.
- Backend routes `GET /attachments/{id}/pdf` (page count and size) and `GET /attachments/{id}/pdf/pages/{n}?w=` (one page as PNG, base64). Pages are rendered on the Mac with poppler (`pdfinfo`/`pdftoppm`, Homebrew `poppler`), cached under `~/.hermes/hermes-notes/cache/pdf` (256 MB cap, oldest dropped first) and removed with their attachment.

### Notes
- The stored note is unchanged: a PDF is still the same file chip, and the viewer is display-only (never saved, stripped on paste). Older notebook copies and the iPhone app keep working; they just show the chip.
- Without poppler on the Mac, or for password-protected/damaged PDFs, the viewer says why and the chip still saves a copy.
- Up to 500 pages are shown; longer PDFs say "first 500 shown".

## 0.2.2 — unreleased

### Fixed
- New notes vanished right after being created (the blank-note cleanup fired when the note finished loading, not only when leaving it).

### Fixed — sync between devices sharing one host

These are historical client fixes, not Windows backend support. See the [current platform matrix](README.md#where-it-runs).
- A remote edit is no longer ignored just because the cursor was left in the open note; only active typing (last 2.5 s) holds it back, and a held-back update is re-checked every 1.5 s instead of waiting for an unrelated change.
- Polling continues while the window is in the background, and refreshes on reconnect.
- Failed saves (backend unreachable, SSH drop, Mac asleep) retry automatically with backoff (1 s → 30 s) and on network return, with a "Retry now" button — previously they waited for your next keystroke.
- Unsaved edits are backed up on the device (not for locked notes) and restored when the note reopens after a crash or reload.
- Edit conflicts no longer discard the losing side: it is kept as a "Conflicted copy" note.
- Edits flush when the window is hidden or closed.
- A small status label shows Saving… / Saved / Offline — will retry / Updated from another device.

### Changed
- Product name is now **Omnia Notes** (sidebar, page header, tool descriptions; was "Notes" / "Hermes Notes" / "Notes for Hermes") so it isn't confused with Apple Notes. Internal plugin id, tool names, API routes and the data folder (`~/.hermes/hermes-notes`) are unchanged, so the iPhone app and remote Desktop clients keep working.
- Assistant tools now treat "notes", "my notes", "Omnia Notes", "Hermes Notes" and "save this to notes" as Omnia Notes; Apple Notes is used only when the user says "Apple Notes".
- Plugin description says "inspired by Apple Notes" rather than "Apple-Notes-style".

## 0.2.1 — unreleased

### Added
- `/health` reports the plugin version, and the notebook shows a dismissible banner when the server is newer than this computer's copy of the notebook screen. Remote Desktop clients need their local plugin UI updated separately.

## 0.2.0

### Added
- **Nested folders.** Folders can hold subfolders (up to 5 levels). The sidebar shows a collapsible tree (collapse state remembered); right-click a folder for New Subfolder, Rename, Move to… (Top Level or any valid folder, shown by full path) and Delete. Folder pickers (move note, editor, smart-folder dialog) show full paths such as `School / Math`, in tree order.
- **Agent tools** (toolset `hermes-notes`): `hermes_notes_search`, `hermes_notes_read`, `hermes_notes_create`, `hermes_notes_update` (append / replace / restore / move / pin), `hermes_notes_folders` (list tree, create folder or subfolder). Notes are read as Markdown and written as Markdown-lite (headings, lists, checklists, quotes, code, bold/italic/strike, links, #tags).
- **Drag and drop.** Drag a note onto any folder in the sidebar to move it, or onto Recently Deleted to delete it. Drag a folder onto another folder to nest it, or onto the "Folders" heading to move it back to the top level. Only valid targets highlight; hovering over a collapsed folder for a moment opens it.
- **More assistant tools** (same `hermes-notes` toolset):
  - `hermes_notes_add_to_list` — "add milk to my groceries list": adds to a checklist note, re-opens checked items, skips duplicates, can create the list.
  - `hermes_notes_digest` — bounded excerpts for "what's in my School folder?" and recent-change summaries (used by the weekly digest job).
  - `hermes_notes_save_chat` — saves the last answer, the last N messages, or the whole chat as a note (read from this profile's session store; user and assistant text only).
  - `hermes_notes_send_checklist` — sends unchecked items to Todoist (API) or Apple Reminders (remindctl); destination always chosen by the user; skips items already sent; can tick them off in the note.
  - `hermes_notes_delete_preview` / `hermes_notes_delete_confirm` — moves notes to Recently Deleted only after a preview and a "yes" from the user in a later message (a `pre_llm_call` hook records whether each new user message is affirmative; nothing else is stored).
- Every agent edit saves the previous version (last 20 per note); `restore` brings one back.

### Changed
- Storage logic moved to `notes_core.py`, shared by the dashboard and the tools, with a cross-process file lock so the app and the assistant can't overwrite each other.
- Deleting a folder also deletes its subfolders; all their notes go to Recently Deleted. `DELETE /folders/{id}` now also returns `folders_removed` and `notes_trashed`.
- `GET /state` folders include `parent_id` (null = top level). Older `folders.json` files without it load unchanged.

### Fixed
- Attachments removed from a note's text no longer stay on disk forever: they are marked when unreferenced and deleted after 24 hours unreferenced (so undo still works). Locked notes are never swept.
- Link previews connect to the exact address that passed the public-network check (TLS still verifies the real hostname), closing a DNS-rebinding path to private-network addresses.

### Known limits
- The assistant can only move notes to Recently Deleted (never delete permanently), and only after your later "yes". Locked notes: title only, never changed. Notes in Recently Deleted: read-only to the assistant.
- `replace` refuses notes with attachments (rewriting from Markdown would drop them); use `append`.
- The Omnia iPhone app shows subfolders as a flat list until it learns `parent_id`; deleting a parent folder from the phone also deletes its subfolders, without the phone saying so.
- Drag and drop is for one item at a time (there is no multi-select). Folders can't be deleted by dragging.
