# Omnia Notes by Atlas Omnia

A notebook for Hermes Desktop. It has folders, pinned notes, checklists, tags and a
Recently Deleted folder, and gives your Hermes assistant tools to find, read and
write notes for you.

Omnia Notes keeps your notes in files on the computer that runs Hermes. It does
not connect to Apple Notes, and it works without any other Omnia plugin.

> **Local beta candidate 0.3.0-beta.1.** Local review build from Atlas Omnia, not yet published. Back up your notes before you upgrade (see
> [Your data and backups](#your-data-and-backups)), and read
> [Known limits](#known-limits) before you rely on it.

![Standard note list and checklist editor](docs/light.png)

![Compact list in dark mode](docs/dark.png)

Desktop plugin rendered with fictional notes in an isolated browser host. [Icon credits and dependencies](DEPENDENCIES.md).

## Contents

- [What you can do](#what-you-can-do)
- [Where it runs](#where-it-runs)
- [Install](#install)
- [Update](#update)
- [Uninstall](#uninstall)
- [Your data and backups](#your-data-and-backups)
- [Locked notes](#locked-notes)
- [Working with your assistant](#working-with-your-assistant)
- [What needs your permission](#what-needs-your-permission)
- [Optional connections](#optional-connections)
- [Settings](#settings)
- [Known limits](#known-limits)
- [Security](#security), [Contributing](#contributing), [Changelog](#changelog)

## What you can do

In the Notes page of Hermes Desktop:

- Write notes with headings, lists, checklists, quotes, code, tables, links and
  `#tags`. The first line is the title.
- Organize notes in folders and subfolders (up to 5 levels). Drag a note onto a
  folder to move it, or onto Recently Deleted to delete it.
- Pin notes, and save filters as smart folders (by tag, checklist, attachment,
  pinned, locked, folder or how recently edited).
- Attach images and files (up to 25 MB each). PDFs can be read inside the note.
- Use **Record** to dictate text at the cursor, record audio into the note, or do
  both at once (see [What needs your permission](#what-needs-your-permission)).
- Lock a note with a password (see [Locked notes](#locked-notes)).
- Get your notes back: deleted notes stay in Recently Deleted for 30 days.
- Open a note in a new chat, or use **Ask AI** to have the assistant summarize,
  list action items, rewrite or organize it. You check the text before it goes to
  the chat (see [What needs your permission](#what-needs-your-permission)).

Through your assistant, you can search, read, create and change notes, add items
to a checklist, get a summary of a folder, save a chat as a note, send a checklist
to Todoist or Apple Reminders, and move notes to Recently Deleted.

## Where it runs

Omnia Notes has two parts. The backend stores your notes and provides the
assistant tools; it runs on the Hermes host. The Notes page runs inside Hermes
Desktop.

| Setup | Status |
|---|---|
| macOS host with Hermes Desktop on the same Mac | Backend tested on macOS. Editor tested in Electron with a synthetic host, not a full Desktop session. |
| Linux host | Tested on 64-bit ARM Linux: installed in the official Hermes container, and the Notes page used end to end in Chromium. Not yet tried in a full Desktop session. |
| Windows host | Tested on Windows 11: installed in a separate Hermes home, and the Notes page used end to end in Chrome. Not yet tried in a full Desktop session. Omnia Inbox does not run on Windows, so its reports are not available there. |
| Hermes Desktop on Windows, connected to a macOS host | The Notes page passes in Chrome on Windows. The Windows Desktop client connection is not yet qualified. |
| Phone apps | Not part of this package. |

Apple Reminders needs a Mac host. See [Optional connections](#optional-connections).

## Install

You need a working Hermes installation with Hermes Desktop.

Omnia Notes installs as a Hermes plugin named `hermes-notes`. The name is kept so
that existing notebooks keep working after an upgrade.

**Installation warning:** The tested Hermes version flags this source for review.
The scanner labels the editor’s local `exec` formatting helper as possible code
execution. It calls the browser’s `document.execCommand`, not a system shell.
The plugin also runs optional PDF and Reminders utilities and can contact
external services. Review [security and data sharing](SECURITY.md) first.

In an interactive terminal Hermes may offer a confirmation even if its summary
says “BLOCKED”. Decline if the source or warnings are unfamiliar. Without a
prompt, stop rather than forcing installation. Desktop and unattended installs
are not qualified. Only isolated test installations have been exercised.

1. After publication, set `NOTES_REPOSITORY` to the reviewed repository URL and run:

   ```sh
   hermes plugins install "${NOTES_REPOSITORY:?set the verified repository URL}"
   ```

   In Windows PowerShell, use `hermes plugins install "<repository URL>"` with the
   same reviewed URL.

   If asked about installing Node dependencies, decline for ordinary use. These
   dependencies are for development and testing. We tested an interactive local
   Git install with a prepared dependency cache, not a remote or cold installation.

   Hermes asks whether to enable the plugin. To answer in advance, add `--enable`
   or `--no-enable`.

2. If you installed it disabled, enable it:

   ```sh
   hermes plugins enable hermes-notes
   ```

3. Open Hermes Desktop and look for **Omnia Notes** in the sidebar. If missing,
   verify enablement in the same profile before reloading Desktop plugins.

Check that `hermes-notes` is **enabled**, not just installed:

```sh
hermes plugins list
```

If the plugin is listed but disabled, read the activation message. A fresh
Hermes runtime can require Python build dependencies even when the plugin files
are already present. An offline machine with an incomplete cache may fail at
this step. Resolve the reported host dependency issue before retrying activation.
Do not delete your notebook or override a security warning to fix it.

Plugins are installed per Hermes profile. If you use several profiles, install
and enable Omnia Notes in each profile where you want the assistant tools. Note
that all profiles share one notebook (see [Your data and backups](#your-data-and-backups)).

## Update

Back up your notebook first. For unpinned installations only, run the following.
If installed at a specific revision, the updater refuses to move that pin.
Wait for a reviewed replacement and its migration instructions.

```sh
hermes plugins update hermes-notes
```

If you use Hermes Desktop on a different computer from the host, update the plugin
on that computer too. The Notes page shows a banner when the host has a newer
version than the page.

Do not go back to an older version over a notebook that a newer version has used.
If you need to go back, restore the backup you made before updating.

## Uninstall

```sh
hermes plugins disable hermes-notes   # turn it off but keep it installed
hermes plugins remove hermes-notes    # remove the plugin
```

Removing the plugin deletes the plugin files only. **Your notes are not deleted.**
They stay in the notebook folder described below. To delete your notes too, delete
that folder yourself after you have checked you no longer need it.

## Your data and backups

Your notes are stored as files in one folder on the Hermes host:

```
~/.hermes/hermes-notes/
```

On Windows, `~` is your user folder: `C:\Users\<you>\.hermes\hermes-notes\`.
This is not the `AppData\Local\hermes` folder that holds Hermes itself.

This is one notebook for your user account on that computer. **Every Hermes
profile on the same account uses the same notebook.** A different folder can be
set with the `HERMES_NOTES_DIR` environment variable before Hermes starts; using
it to give each profile its own notebook has not been tested.

What is in the folder:

| Path | Contents |
|---|---|
| `notes/` | One file per note (text, folder, pinned state, dates). |
| `folders.json` | Your folders. |
| `attachments/` | Images and files attached to notes. |
| `history/` | Earlier versions saved before the assistant edited a note (last 20 per note). |
| `smart_folders.json` | Your smart folders. |
| `lock.json` | Information used to check your notes password. It does not contain the password. |
| `cache/` | Rendered PDF pages. Safe to delete; rebuilt when needed. |
| `refs/` | Saved Omnia Inbox reports, only if you use Omnia Inbox. |
| Hidden files and folders (names starting with `.`) | Locks, the assistant's delete confirmations, the record of checklist items already sent, and the Inbox store identity. |

Notes are not encrypted, except locked notes. Anyone who can read files in your
user account can read your unlocked notes.

Hermes Desktop also keeps a few things on each computer where you use it: unsaved
edits (as a crash backup, not for locked notes), which folders are collapsed, and
the size of PDF viewers.

### Back up

1. Quit Hermes Desktop and stop any Hermes sessions that might edit notes.
2. Copy the whole `~/.hermes/hermes-notes/` folder, **including hidden files**.
   Omnia Inbox features need the hidden file `refs/.store-id.json`.
3. Keep the copy somewhere else, such as an external drive.

### Restore

1. Quit Hermes Desktop and stop Hermes sessions.
2. Move the current `~/.hermes/hermes-notes/` folder aside (don't delete it yet).
3. Copy your backup back to the same path, `~/.hermes/hermes-notes/`.
4. Start Hermes Desktop and check your notes.

Restore to the same path you backed up from. If you use Omnia Inbox, a notebook
copied to a different path is treated as a moved store, and kept reports stop
working until it is fixed. The details are in
[the Inbox contract](docs/NOTES-INBOX-CONTRACT.md#10-compatibility-migration-and-rollback).

## Locked notes

You can set one notes password and lock individual notes with it.

- The note's text is encrypted in Hermes Desktop before it is saved. The host
  stores only the encrypted text.
- **The title of a locked note is not encrypted.** It shows in the note list, and
  the assistant can see it.
- **If you forget the password, your locked notes cannot be recovered.** The
  password is not stored anywhere, and there is no reset.
- You can't change the notes password while any note is locked. Unlock all
  notes first.
- A note with attachments can't be locked. Remove the attachments first.
- Locked notes are left out of search and tags.
- Unsaved edits in a locked note are not backed up on your computer. If Hermes
  Desktop crashes while you are typing, those edits can be lost.
- The assistant can't read or change a locked note.
- Locking protects the note text in the notebook files. It does not protect a
  note while it is unlocked on screen, and it does not protect against someone
  using your computer while you are logged in.

## Working with your assistant

Say "notes", "my notes" or "Omnia Notes". The assistant uses Apple Notes only if
you say "Apple Notes".

Examples:

- "Save this to my notes."
- "Make a note called *Trip ideas* in my Travel folder."
- "What's in my School folder?"
- "Find my notes about the kitchen renovation."
- "Add milk and eggs to my groceries list."
- "Add a heading *Next steps* to the end of my project note."
- "Summarize the notes I changed this week."
- "Save our conversation as a note."
- "Send the open items from my packing list to Apple Reminders."
- "Undo the last change you made to that note."
- "Delete my old draft notes." The assistant shows the list first and waits for
  your "yes".

What the assistant can and cannot do:

- It reads notes as Markdown and writes plain formatting: headings, lists,
  checklists, quotes, code, bold, italic, strikethrough, links and `#tags`.
- Before it changes a note's text, it saves the previous version. You can ask it
  to bring that version back. The last 20 versions per note are kept.
- It can't replace the whole text of a note that has attachments; it can only add
  to the end.
- It can't change locked notes or notes in Recently Deleted.
- It can never delete a note permanently. It can only move notes to Recently
  Deleted, after you say yes.
- When you save a chat, only your messages and the assistant's replies are saved,
  not tool calls or system text.

When the assistant reads a note, the note's text becomes part of the conversation
and is sent to the AI model your Hermes profile uses, like anything else in the chat.

## What needs your permission

- **Deleting notes with the assistant.** The assistant first shows exactly which
  notes it will move to Recently Deleted. They move only if you reply yes in a
  new message within 10 minutes. To check for that yes, Omnia Notes records, for
  each new message you send, whether it reads as a yes. It does not store the
  message text.
- **Sending checklists.** You choose Todoist or Apple Reminders each time. Items
  already sent to the same list are skipped unless you ask to send them again.
- **Ask AI.** You see the exact text that will go to the chat and tick a box to
  agree. The text is placed in a new chat but not sent; you send it. To use the
  reply, you paste it back. Your note does not change until you choose what to
  do with the reply.
- **Recording.** Your computer asks before Hermes can use the microphone. **Record
  Audio** saves only to your notebook. **Dictate** and **Record + Transcribe** also
  send your speech to the transcription provider set in Hermes Voice settings for
  the current profile, which may be a cloud service. The Record menu says so before
  you choose. Discard adds nothing to the note, but it can't recall speech already
  sent for transcription.
- **Link previews.** Pasting a bare web URL automatically requests a preview from the host. The website may receive the full path and query. Do not paste private links or sign-in URLs.

## Optional connections

Omnia Notes works without any of these.

| Connection | What it adds | What it needs |
|---|---|---|
| Dictation | Turn speech into text in a note. | A recent Hermes Desktop that offers dictation to plugins, and a transcription provider in Hermes Voice settings. Without it, Dictate and Record + Transcribe are turned off in the menu; Record Audio still works. |
| PDF viewer | Read PDF attachments inside the note. | Poppler on the computer running Hermes. macOS: `brew install poppler`. Windows: `winget install oschwartz10612.Poppler`. Debian or Ubuntu: `sudo apt install poppler-utils`. Without it, PDFs still attach and can be saved. |
| Apple Reminders | Send checklist items to Reminders. | macOS host with the `remindctl` command installed. |
| Todoist | Send checklist items to Todoist. | A Todoist API token in `TODOIST_API_KEY` or `TODOIST_API_TOKEN` for the active profile: in that profile's `.env` file (or a Hermes secret source), or in the environment of a single-profile Hermes. When Hermes serves a request for a profile other than the one it started with, only that profile's own token is used, never the starting profile's. The token is never shown or logged. |
| Omnia Inbox | Keep Inbox reports in your notebook, add your own notes to them, and ask about them. | The separate Omnia Inbox plugin, installed and enabled in the same profile. See [the Inbox contract](docs/NOTES-INBOX-CONTRACT.md). |

Without Omnia Inbox, Omnia Notes is a normal notebook. Inbox is loaded only from
the profile's own plugins folder, and only when it is enabled for that profile.

## Settings

There is no settings page. Everything you can set:

| Setting | Where |
|---|---|
| Notes password | In the Notes page, when you lock your first note. |
| Turn the plugin on or off | `hermes plugins enable hermes-notes` / `hermes plugins disable hermes-notes` |
| Notebook folder | `HERMES_NOTES_DIR` environment variable (default `~/.hermes/hermes-notes`; on Windows that is `C:\Users\<you>\.hermes\hermes-notes`). |
| Todoist token | `TODOIST_API_KEY` or `TODOIST_API_TOKEN` (see above). |
| Folder collapse, PDF viewer size | Remembered on each computer automatically. |

## Known limits

- On Windows, Omnia Inbox reports and Apple Reminders are not available.
- Keep the notebook on a local disk. File locking is not tested on network or
  cloud-synced folders.
- Drag and drop moves one item at a time. Folders can't be deleted by dragging.
- The PDF viewer shows up to 500 pages. It can't show password-protected or
  damaged PDFs.
- Attachments are limited to 25 MB each, including recordings. Stop a long
  recording before it gets that large.
- Locked notes can't hold recordings or dictation. Switching notes or profiles, or
  closing the note, ends a recording without saving it. Press Stop first.
- Recording is tested with a simulated microphone and transcription provider, not
  with every real device or provider.
- If two devices edit the same note at the same time, the losing edit is kept as
  a "Conflicted copy" note.
- All Hermes profiles on one user account share one notebook.

## Security

See [SECURITY.md](SECURITY.md) for how your notes are protected and how to report
a problem.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

Copyright 2026 Atlas Omnia. First-party code is licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) and [dependency credits](DEPENDENCIES.md) for third-party terms.
