"""Two-step, later-turn-only soft deletion for Omnia Notes."""
from __future__ import annotations
import hashlib, json, os, re, secrets, tempfile, time
from pathlib import Path
from . import notes_core as core
from .tools import resolve_folder

TTL = 600
_NEG = re.compile(r"\b(no|not|don't|dont|do not|never|cancel|wait|stop)\b", re.I)
_YES = re.compile(r"\b(yes|yep|yeah|ok|okay|sure|confirm(ed)?|delete (it|them|those|these)|do it|go ahead|proceed|approved?)\b", re.I)

def _path():
    return core.store_dir() / ".confirm" / "state.json"

def _locked_state():
    """Context yields state and writer; file lock is held for one atomic transaction."""
    class Guard:
        def __enter__(self):
            p=_path(); p.parent.mkdir(parents=True, exist_ok=True)
            self.fd=os.open(str(p)+".lock", os.O_CREAT|os.O_RDWR, 0o600); core.lock_fd(self.fd)
            try: self.data=json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError): self.data={"sessions":{},"tokens":{}}
            return self.data
        def __exit__(self,*a):
            tmp = None
            try:
                p = _path()
                now = time.time()
                self.data["tokens"] = {k: v for k, v in self.data.get("tokens", {}).items() if v.get("expires", 0) > now}
                self.data["sessions"] = {k: v for k, v in self.data.get("sessions", {}).items() if now - v.get("at", 0) < 86400}
                # Exclusive, owner-only from creation. Keep replacement on the same filesystem.
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                                 prefix=".confirm-", delete=False) as stream:
                    tmp = Path(stream.name)
                    json.dump(self.data, stream)
                core.replace_file(tmp, p)
                tmp = None
            finally:
                try:
                    if tmp is not None:
                        tmp.unlink(missing_ok=True)
                finally:
                    os.close(self.fd)  # closing the descriptor releases its lock
    return Guard()

def _user_text(kwargs):
    # Hermes passes user_message (agent/turn_context.py _collect_pre_llm_call_context); content
    # may be a list of parts for voice/attachments.
    text=kwargs.get("user_message")
    if isinstance(text,str): return text
    if isinstance(text,list):
        return " ".join(p if isinstance(p,str) else str(p.get("text","")) for p in text if isinstance(p,(str,dict)))
    messages=kwargs.get("messages")
    if isinstance(messages,list):
        for m in reversed(messages):
            if isinstance(m,dict) and m.get("role")=="user": return str(m.get("content", ""))
    return ""

def _turn_hook(session_id=None, **kwargs):
    if not isinstance(session_id,str) or not session_id: return
    text=_user_text(kwargs); msgid=kwargs.get("message_id") or kwargs.get("user_message_id")
    identity=kwargs.get("turn_id") or kwargs.get("user_turn_id") or kwargs.get("turn_index")
    digest=hashlib.sha256(("id:"+str(msgid) if msgid else "turn:"+str(identity) if identity is not None else "text:"+text).encode()).hexdigest()
    with _locked_state() as db:
        sessions=db.setdefault("sessions",{}); prev=sessions.get(session_id,{})
        if prev.get("digest")==digest: return
        turn=prev.get("turn",0)+1
        sessions[session_id]={"digest":digest,"turn":turn,"host_identity":identity,"affirmative":bool(_YES.search(text) and not _NEG.search(text)),"at":time.time()}

def _error(s): return json.dumps({"error":s},ensure_ascii=False)
def _ok(d): return json.dumps(d,ensure_ascii=False)

_DELETE_INSTRUCTIONS="Always call preview first, show the user the exact list, and ask them to confirm. Only call confirm after the user replies yes in a new message."
SCHEMAS={
 "hermes_notes_delete_preview":{"name":"hermes_notes_delete_preview","description":_DELETE_INSTRUCTIONS,"parameters":{"type":"object","properties":{"ids":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":20}},"required":["ids"],"additionalProperties":False}},
 "hermes_notes_delete_confirm":{"name":"hermes_notes_delete_confirm","description":_DELETE_INSTRUCTIONS,"parameters":{"type":"object","properties":{"token":{"type":"string"}},"required":["token"],"additionalProperties":False}},
}
def hermes_notes_delete_preview(args, **kwargs):
    sid=kwargs.get("session_id")
    if not isinstance(sid,str) or not sid: return _error("session identity required")
    ids=args.get("ids")
    if not isinstance(ids,list) or not 1<=len(ids)<=20 or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids): return _error("ids must contain 1-20 unique note ids")
    try:
        ids=sorted(core.check_id(i) for i in ids); rows=[]
        with core.locked():
            paths=core.folder_paths()
            for nid in ids:
                n=core.load_note(nid)
                if n is None: return _error("note not found: "+nid)
                if n.get("deleted_at"): return _error("note already in Recently Deleted: "+nid)
                if n.get("locked"): return _error("locked notes must be deleted in the Notes app: "+nid)
                s=core.summarize(n); rows.append({"id":nid,"title":s["title"] or "(untitled)","folder":paths.get(n.get("folder_id"),core.DEFAULT_FOLDER_NAME),"rev":n.get("rev")})
        token=secrets.token_urlsafe(32); expires=time.time()+TTL
        with _locked_state() as db: db.setdefault("tokens",{})[token]={"session":sid,"ids":ids,"rows":rows,"expires":expires,"preview_turn":db.get("sessions",{}).get(sid,{}).get("turn",0)}
        return _ok({"preview":rows,"token":token,"expires_in_seconds":TTL,"side_effects":False})
    except (ValueError,LookupError,core.NotesError) as e: return _error(str(e))
def hermes_notes_delete_confirm(args, session_id=None, **kwargs):
    if not isinstance(session_id,str) or not session_id: return _error("session identity required")
    token=args.get("token")
    if not isinstance(token,str): return _error("invalid token")
    # Consume and check consent in one transaction; callbacks never infer consent from args.
    with _locked_state() as db:
        item=db.setdefault("tokens",{}).pop(token,None)
        if not item or item.get("expires",0)<=time.time(): return _error("invalid, expired, or already-used token")
        if item.get("session")!=session_id: return _error("token belongs to another session")
        state=db.get("sessions",{}).get(session_id,{})
        if not state.get("affirmative") or state.get("turn",0)<=item.get("preview_turn",0):
            # restore token when refusal is only lack of later approval (it expires naturally)
            db["tokens"][token]=item
            return _error("a later affirmative user message is required")
    try:
        with core.locked():
            notes=[]
            for row in item["rows"]:
                n=core.load_note(row["id"])
                if n is None or n.get("deleted_at") or n.get("locked") or n.get("rev")!=row["rev"]: return _error("note changed since preview; request a new preview")
                notes.append(n)
            stamp=core.now()
            for n in notes:
                n["deleted_at"]=stamp; n["pinned"]=False; n["rev"]=int(n.get("rev",0))+1; n["updated_at"]=stamp; core.save_note(n)
        return _ok({"moved_to_recently_deleted":item["rows"],"recoverable_for":"30 days"})
    except core.NotesError as e: return _error(str(e))
HANDLERS={"hermes_notes_delete_preview":hermes_notes_delete_preview,"hermes_notes_delete_confirm":hermes_notes_delete_confirm}
HOOKS={"pre_llm_call":_turn_hook}
def register_hooks(ctx):
    """Call from plugin register(ctx): ctx.register_hook(name, callback)."""
    for name, callback in HOOKS.items(): ctx.register_hook(name, callback)
