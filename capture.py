"""Quick checklist capture and bounded note digests for Omnia Notes."""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from typing import Any

from . import notes_core as core
from .notes_markdown import html_to_markdown
from .tools import _int_arg, _norm, _ok, _err, resolve_folder, _FOLDER_DESC


def _items_html(items: list[str]) -> str:
    return '<ul class="hn-checklist">' + ''.join(f'<li data-checked="false">{html.escape(x)}</li>' for x in items) + '</ul>'


def _title(n: dict) -> str:
    s = core.summarize(n)
    return s["title"] or "(untitled)"


def _folder_id(ref: str | None) -> str | None:
    return resolve_folder(ref) if ref else None


def _li_entries(block: str):
    # Returns outer list-item bounds and text; nested lists are excluded from text matching.
    token = re.compile(r'<li\b([^>]*)>|</li\s*>', re.I)
    stack = []
    for m in token.finditer(block):
        if m.group(0).lower().startswith('</'):
            if stack:
                start, attrs, depth = stack.pop()
                if depth == 0:
                    body = block[start:m.start()]
                    body = re.sub(r'<ul\b[^>]*>.*?</ul\s*>', '', body, flags=re.I|re.S)
                    yield start, m.end(), attrs, re.sub(r'<[^>]*>', '', body).strip()
        else:
            stack.append((m.end(), m.group(1), len(stack)))


def _checklist_spans(markup: str):
    pat = re.compile(r'<ul\b(?=[^>]*\bclass=["\']hn-checklist["\'])[^>]*>', re.I)
    spans = []
    for m in pat.finditer(markup):
        depth = 1
        for t in re.finditer(r'<(/?)ul\b[^>]*>', markup[m.end():], re.I):
            depth += -1 if t.group(1) else 1
            if depth == 0:
                end = m.end() + t.end()
                spans.append((m.start(), end, m.end(), m.end() + t.start()))  # (start, end, content start, closing </ul> start)
                break
    return spans


def _add_items(markup: str, items: list[str]):
    """Re-open or skip items already in ANY checklist of the note; append new ones
    to the last checklist (or a new checklist at the end)."""
    added, reopened, already, fresh = [], [], [], []
    for item in items:
        key = _norm(item)
        found = False
        for s, e, _, _ in reversed(_checklist_spans(markup)):
            block = markup[s:e]
            for a, b, attrs, text in _li_entries(block):
                if _norm(html.unescape(text)) != key:
                    continue
                found = True
                if re.search(r'data-checked=["\']true["\']', attrs, re.I):
                    tag_start = block.rfind("<li", 0, a)  # entries start after the <li ...> tag
                    tag = re.sub(r'data-checked=["\']true["\']', 'data-checked="false"', block[tag_start:a], count=1, flags=re.I)
                    markup = markup[:s + tag_start] + tag + markup[s + a:]
                    reopened.append(item)
                else:
                    already.append(item)
                break
            if found:
                break
        if found:
            continue
        if key in {_norm(x) for x in added}:
            already.append(item)
            continue
        added.append(item)
        spans = _checklist_spans(markup)
        if spans:
            close = spans[-1][3]  # start of the checklist's closing </ul>
            markup = markup[:close] + f'<li data-checked="false">{html.escape(item, quote=False)}</li>' + markup[close:]
        else:
            fresh.append(item)
    if fresh:
        markup += _items_html(fresh)
    return markup, added, reopened, already


def hermes_notes_add_to_list(args: dict, **_: Any) -> str:
    try:
        ref = _str_required(args, "list", 300)
        raw = args.get("items")
        if not isinstance(raw, list) or not 1 <= len(raw) <= 50 or any(not isinstance(x, str) or not x.strip() or len(x) > 500 for x in raw):
            raise ValueError("items must be an array of 1-50 non-empty strings, each at most 500 characters")
        items = [x.strip() for x in raw]
        create = args.get("create_if_missing", False)
        if not isinstance(create, bool): raise ValueError("create_if_missing must be a boolean")
        folder_ref = args.get("folder")
        if folder_ref is not None and (not isinstance(folder_ref, str) or len(folder_ref) > 300): raise ValueError("folder must be a string")
        with core.locked():
            paths = core.folder_paths()
            fid = _folder_id(folder_ref.strip() if folder_ref else None)
            alln = core.all_notes()
            note = next((n for n in alln if n['id'] == ref), None)
            if note is not None and note.get('deleted_at'):
                return _err("this note is in Recently Deleted; it cannot be changed")
            if note is None:
                eligible = [n for n in alln if not n.get('deleted_at') and not n.get('locked') and (fid is None or n.get('folder_id', core.DEFAULT_FOLDER_ID) == fid)]
                exact = [n for n in eligible if _norm(_title(n)) == _norm(ref)]
                candidates = exact or [n for n in eligible if _norm(ref) in _norm(_title(n)) or _norm(_title(n)).startswith(_norm(ref))]
                if len(candidates) > 1:
                    return _err("list name is ambiguous", candidates=[{"title":_title(n),"folder":paths.get(n.get('folder_id'),core.DEFAULT_FOLDER_NAME),"id":n['id']} for n in candidates])
                note = candidates[0] if candidates else None
            if note is None:
                if not create: return _err("list not found; set create_if_missing=true to create it")
                fid = fid or core.DEFAULT_FOLDER_ID
                note = core.create_note(fid, '<div>'+html.escape(ref)+'</div>'+_items_html(items))
                return _ok({"list":ref,"id":note['id'],"folder":core.folder_paths().get(fid,core.DEFAULT_FOLDER_NAME),"added":items,"reopened":[],"already_there":[],"rev":note['rev']})
            if note.get('locked'): return _err("this note is locked; it cannot be changed")
            if note.get('deleted_at'): return _err("this note is in Recently Deleted; it cannot be changed")
            updated_html, added, reopened, already = _add_items(note.get('html',''),items)
            if updated_html != note.get('html',''):
                updated = core.update_note(note['id'], {"base_rev":note.get('rev'),"html":updated_html}, keep_snapshot=True)
            else: updated = note
            return _ok({"list":_title(updated),"id":updated['id'],"folder":core.folder_paths().get(updated.get('folder_id'),core.DEFAULT_FOLDER_NAME),"added":added,"reopened":reopened,"already_there":already,"rev":updated.get('rev')})
    except (ValueError, LookupError) as exc: return _err(str(exc))
    except core.NotesError as exc: return _err(exc.detail.get('message',str(exc)) if isinstance(exc.detail,dict) else str(exc))


def _str_required(args, key, limit):
    value=args.get(key)
    if not isinstance(value,str) or not value.strip() or len(value)>limit: raise ValueError(f"{key} is required and must be at most {limit} characters")
    return value.strip()


def hermes_notes_digest(args: dict, **_: Any) -> str:
    try:
        folder_ref=args.get('folder')
        days=args.get('changed_within_days')
        if folder_ref is None and days is None: raise ValueError("at least one of folder or changed_within_days is required")
        if days is not None and (isinstance(days,bool) or not isinstance(days,int) or not 1<=days<=365): raise ValueError("changed_within_days must be an integer from 1 to 365")
        include=args.get('include_subfolders',True)
        if not isinstance(include,bool): raise ValueError("include_subfolders must be a boolean")
        limit=_int_arg(args,'limit',20,1,50); chars=_int_arg(args,'chars_per_note',600,100,4000)
        with core.locked():
            paths=core.folder_paths(); fid=_folder_id(folder_ref.strip()) if isinstance(folder_ref,str) and folder_ref.strip() else None
            scope={fid} if fid else set()
            if fid and include and fid != core.DEFAULT_FOLDER_ID: scope |= core.descendants(fid,core.parent_map(core.load_folders()))
            cutoff=core.now()-days*86400 if days is not None else None
            notes=[n for n in core.all_notes() if not n.get('deleted_at') and (fid is None or n.get('folder_id',core.DEFAULT_FOLDER_ID) in scope) and (cutoff is None or float(n.get('updated_at') or 0)>=cutoff)]
            notes.sort(key=lambda n:float(n.get('updated_at') or 0), reverse=True)
            total=len(notes); notes=notes[:limit]
            rows=[]; budget=40000
            for n in notes:
                locked=bool(n.get('locked')); title=_title(n)
                if locked: excerpt=None; tags=[]; open_count=checked_count=0
                else:
                    excerpt=html_to_markdown(n.get('html',''))[:min(chars,budget)]
                    budget=max(0,budget-len(excerpt))
                    tags=core.summarize(n).get('tags',[])
                    spans=_checklist_spans(n.get('html','')); li=[(attrs,text) for s,e,op,cl in spans for _,_,attrs,text in _li_entries(n['html'][s:e])]
                    open_count=sum('data-checked="true"' not in a for a,t in li); checked_count=len(li)-open_count
                rows.append({"id":n['id'],"title":title,"folder":paths.get(n.get('folder_id'),core.DEFAULT_FOLDER_NAME),"modified":_iso(n.get('updated_at')),"created":_iso(n.get('created_at')),"tags":tags,"open_checklist_items":open_count,"checked_items":checked_count,"excerpt":excerpt})
            return _ok({"notes":rows,"totals":{"notes":total,"truncated":total>len(rows) or budget==0},"note":"Summarize from these excerpts; use hermes_notes_read for detail."})
    except (ValueError,LookupError) as exc: return _err(str(exc))
    except core.NotesError as exc: return _err(str(exc))


def _iso(ts):
    return datetime.fromtimestamp(ts,tz=timezone.utc).astimezone().isoformat(timespec='seconds') if isinstance(ts,(int,float)) else None


ROUTE="This is Omnia Notes, not Apple Reminders or Todoist."
SCHEMAS={
"hermes_notes_add_to_list":{"name":"hermes_notes_add_to_list","description":"For 'add X to my Y list' requests by text or voice. Adds items to a checklist in Omnia Notes, not Apple Reminders/Todoist. " + ROUTE,"parameters":{"type":"object","properties":{"list":{"type":"string"},"items":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":50},"folder":{"type":"string","description":_FOLDER_DESC},"create_if_missing":{"type":"boolean","default":False}},"required":["list","items"],"additionalProperties":False}},
"hermes_notes_digest":{"name":"hermes_notes_digest","description":"Bounded excerpts for 'what's in my X folder?', recent-note summaries, and weekly digest jobs. " + ROUTE,"parameters":{"type":"object","properties":{"folder":{"type":"string","description":_FOLDER_DESC},"include_subfolders":{"type":"boolean","default":True},"changed_within_days":{"type":"integer","minimum":1,"maximum":365},"limit":{"type":"integer","minimum":1,"maximum":50,"default":20},"chars_per_note":{"type":"integer","minimum":100,"maximum":4000,"default":600}},"additionalProperties":False}},
}
HANDLERS={"hermes_notes_add_to_list":hermes_notes_add_to_list,"hermes_notes_digest":hermes_notes_digest}
