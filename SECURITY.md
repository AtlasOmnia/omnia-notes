# Security

This page explains how Omnia Notes handles your notes and how to report a
security problem.

## Reporting a problem

Please report security problems privately, not in a public issue.

Use [**Security → Report a vulnerability**](https://github.com/AtlasOmnia/omnia-notes/security/advisories/new)
on the official `omnia-notes` GitHub repository. If the option is unavailable, keep details
private. Do not paste the report into an issue, discussion or pull request.

Include what you did, what happened, and the plugin version (shown in
`plugin.yaml`). Please use made-up notes in any
example; don't send your real notes.

## Supported versions

Omnia Notes is in public beta. Security fixes go into the latest version on the
`main` branch; older versions are not updated.

## How your notes are stored

- Notes, folders and attachments are files in one folder on the Hermes host,
  `~/.hermes/hermes-notes/` by default (or the folder in `HERMES_NOTES_DIR`). See
  [Your data and backups](README.md#your-data-and-backups).
- Notes are **not encrypted**, except locked notes. Anyone or any program that
  can read files in your user account can read them, and so can your backups.
- Omnia Notes does not send notes anywhere by itself. Notes leave the computer
  only through the actions described under
  [When note content leaves the host](#when-note-content-leaves-the-host).

## Locked notes

- A locked note is encrypted in Hermes Desktop before it is saved: the password
  is turned into a key with PBKDF2-SHA256, and the text is encrypted with
  AES-256-GCM. The host stores the encrypted text, the title, and a salt and
  check value used to test the password. It never stores the password or the key.
- The **title is stored and shown unencrypted**.
- There is **no password recovery**. A forgotten password means the locked notes
  can't be read.
- Notes with attachments can't be locked, so attachments are never stored
  encrypted.
- Unsaved edits of locked notes are not kept on the device.
- The assistant tools see only the title of a locked note and can't change it.
- Locking does not protect a note while it is open and unlocked, and does not
  protect against malware or someone using your logged-in account.

## Profiles

- Plugins are enabled per Hermes profile, but **all profiles on one user account
  share one notebook**. A profile that has Omnia Notes enabled can read and change
  every unlocked note through the assistant tools. Don't rely on Hermes profiles
  to keep notes apart.
- Saving a chat reads only the active profile's conversation history.
- Sending a checklist to Todoist uses only the active profile's token. A request
  Hermes has bound to another profile never uses the token of the profile Hermes
  was started with, and a profile-scoping error stops the send. See
  [When note content leaves the host](#when-note-content-leaves-the-host).
- Omnia Inbox reports kept in the notebook are an exception: each request is
  checked against the Inbox store the report belongs to, and other profiles see
  only a "needs Inbox access" row. The rules are in
  [the Inbox contract](docs/NOTES-INBOX-CONTRACT.md#2-authorization-model-both-namespaces).

## The assistant and your notes

- When the assistant reads or searches notes, the text it gets becomes part of the
  conversation and is sent to the AI model provider your Hermes profile uses.
- The assistant can create notes, add to notes, and replace or move notes. Before
  each change to a note's text it saves the previous version (last 20 kept).
- It can't delete notes permanently. It can move notes to Recently Deleted only
  after showing you the list and getting a "yes" from you in a later message,
  within 10 minutes.
- To check for that "yes", a hook runs before each assistant turn and records,
  per chat session, a hash identifying your latest message and whether it reads as
  a yes. The confirmation file does not contain the message itself. When Hermes
  supplies neither a message nor a turn identifier, the hook stores an unsalted
  SHA-256 digest derived from the text. Someone with access to this file can
  check guesses about short replies. This is not encryption. Entries older than
  24 hours are pruned on the next state write. This does not affect chat history.
- Text inside notes, chats or Inbox reports may contain instructions written by
  someone else. The assistant may treat them as requests. Review what it plans to
  do, especially for deletes and sending checklists.

## When note content leaves the host

| Action | What is sent | Where |
|---|---|---|
| Assistant reads or searches notes | Note text in the results | Your Hermes AI model provider |
| Ask AI, Open in new chat | The text you reviewed, placed in a new chat for you to send | Your Hermes AI model provider, after you send it |
| Dictate, Record + Transcribe | Your speech while recording | The transcription provider in Hermes Voice settings for the current profile; it may be a cloud service |
| Send checklist to Todoist | The open checklist items | Todoist, using your API token |
| Send checklist to Apple Reminders | The open checklist items | The `remindctl` command on the Mac host |
| Link preview | A request to the link you pasted | That website, from the host |

Pasting a bare web URL automatically requests a preview, even without pressing Send.
The host contacts the destination and can disclose its network address and the link’s
path and query. Avoid pasting sensitive URLs, including password reset links. The
preview service checks for public addresses, pins the connection to the checked
address and does not follow redirects. It uses text details such as the page title.

The Todoist token is `TODOIST_API_KEY` or `TODOIST_API_TOKEN`, resolved for the
active profile only:

- **Request bound to a profile.** Only that profile's own secrets are used (its
  `.env` and Hermes secret sources, through Hermes's scoped resolver when present).
  The process environment is never read, because it holds the `.env` of the
  profile Hermes was started with.
- **Multiplexing gateway or a profile secret scope.** Hermes's profile-scoped
  `get_secret` decides, with no further fallback. A read with no scope fails closed.
- **Single profile.** The environment first, then the active Hermes home's `.env`
  (`HERMES_HOME`, else the default home, including `HERMES_DATA_DIR_SUFFIX`).

If Hermes's profile scoping can't be established or raises an error, nothing is
sent and Todoist is not contacted. A profile without its own token cannot use
another profile's token; set the token in that profile's `.env` instead. The
token is never returned to the assistant, logged, or included in error messages.

## Attachments and PDFs

- Attachments are stored as plain files in the notebook folder, up to 25 MB each.
  That includes audio recordings, which are not encrypted.
- Record Audio does not send the audio anywhere else. The microphone is released
  when a recording is stopped or discarded.
- PDF pages are drawn on the host by Poppler's `pdfinfo` and `pdftoppm` commands,
  if installed. Rendered pages are cached in `cache/pdf` (at most 256 MB) and
  removed with their attachment.

## Hosts

Omnia Notes is meant for a host that only you, or people you trust with your
notes, can reach. The notebook has no user accounts of its own; it relies on
Hermes for access control.
