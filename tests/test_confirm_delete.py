import importlib, importlib.util, json, os, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent

def load():
 name="hermes_notes_pkg"
 for m in [x for x in sys.modules if x==name or x.startswith(name+".")]: del sys.modules[m]
 spec=importlib.util.spec_from_file_location(name,ROOT/"__init__.py",submodule_search_locations=[str(ROOT)])
 mod=importlib.util.module_from_spec(spec); sys.modules[name]=mod; spec.loader.exec_module(mod)
 return importlib.import_module(name+".confirm_delete"),importlib.import_module(name+".notes_core")
class DeleteTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); os.environ["HERMES_NOTES_DIR"]=self.tmp.name; os.environ["HERMES_HOME"]=self.tmp.name
  self.d,self.c=load(); self.n=self.c.create_note(None,"<div>Target note</div>",pinned=True)
 def tearDown(self): os.environ.pop("HERMES_NOTES_DIR",None); os.environ.pop("HERMES_HOME",None); self.tmp.cleanup()
 def preview(self,sid="s"):
  self.hook("please preview deletion",sid=sid,turn_id="request")
  return json.loads(self.d.HANDLERS["hermes_notes_delete_preview"]({"ids":[self.n["id"]]},session_id=sid))
 def confirm(self,token,sid="s"):
  return json.loads(self.d.HANDLERS["hermes_notes_delete_confirm"]({"token":token},session_id=sid))
 def hook(self,text="yes",sid="s",**kw): self.d.HOOKS["pre_llm_call"](session_id=sid,user_message=text,**kw)
 def test_state_is_private_before_first_write_and_does_not_follow_fixed_temp(self):
  from unittest.mock import patch
  import stat
  state=self.d._path(); state.parent.mkdir(parents=True,exist_ok=True)
  fixed=state.with_suffix('.tmp'); victim=state.parent/'unrelated'; victim.write_text('unchanged')
  if os.name=='posix': fixed.symlink_to(victim)  # Windows needs a special right to create links
  original=json.dump; modes=[]
  def check(data,stream,*args,**kwargs):
   modes.append(stat.S_IMODE(os.fstat(stream.fileno()).st_mode))
   return original(data,stream,*args,**kwargs)
  with patch.object(self.d.json,'dump',check): self.hook(turn_id='first')
  self.assertEqual(victim.read_text(),'unchanged'); self.assertEqual(len(modes),1)
  if os.name=='posix': self.assertEqual(modes,[0o600]); self.assertEqual(stat.S_IMODE(state.stat().st_mode),0o600)
 def test_replace_failure_preserves_state_releases_lock_and_removes_temp(self):
  from unittest.mock import patch
  self.hook(turn_id='before'); state=self.d._path(); before=state.read_bytes(); names=set(state.parent.iterdir())
  with patch.object(self.c.os,'replace',side_effect=OSError('synthetic write failure')):
   with self.assertRaises(OSError): self.hook(turn_id='failed')
  self.assertEqual(state.read_bytes(),before); self.assertEqual(set(state.parent.iterdir()),names)
  with open(str(state)+'.lock','r+') as handle: self.assertTrue(self.c.try_lock_fd(handle.fileno()))
  self.hook(turn_id='after'); self.assertNotEqual(state.read_bytes(),before)
 def test_preview_side_effect_free_and_success_after_new_turn_single_use(self):
  p=self.preview(); self.assertEqual(p["preview"][0]["title"],"Target note"); self.assertFalse(self.c.load_note(self.n["id"])["deleted_at"])
  self.hook("yes",turn_id="request"); self.assertIn("later affirmative",self.confirm(p["token"])["error"])
  self.hook("yes",turn_id="approval"); r=self.confirm(p["token"]); self.assertIn("moved_to_recently_deleted",r)
  self.assertTrue(self.c.load_note(self.n["id"])["deleted_at"]); self.assertFalse(self.c.load_note(self.n["id"])["pinned"])
  self.assertIn("invalid",self.confirm(p["token"])["error"])
 def test_consent_missing_same_turn_and_negative(self):
  p=self.preview(); self.assertIn("later affirmative",self.confirm(p["token"])["error"])
  self.hook("yes",turn_id="request"); self.assertIn("later affirmative",self.confirm(p["token"])["error"])
  self.hook("no, don't delete it",turn_id="next"); self.assertIn("later affirmative",self.confirm(p["token"])["error"])
 def test_expiry_changed_revision_and_cross_session(self):
  p=self.preview(); self.hook("yes",turn_id="approval"); path=self.c.store_dir()/".confirm"/"state.json"
  data=json.loads(path.read_text()); data["tokens"][p["token"]]["expires"]=0; path.write_text(json.dumps(data))
  self.assertIn("invalid",self.confirm(p["token"])["error"])
  p=self.preview(); self.hook("yes",turn_id="approval2"); self.assertIn("another session",self.confirm(p["token"],"other")["error"])
  p=self.preview(); self.hook("yes",turn_id="approval3"); self.c.update_note(self.n["id"],{"html":"<div>changed</div>"}); self.assertIn("changed since",self.confirm(p["token"])["error"])
 def test_reload_persists_token_and_duplicate_delivery_not_new_turn(self):
  p=self.preview(); self.hook("yes",turn_id="request"); self.hook("yes",turn_id="request"); self.d,self.c=load()
  self.assertIn("later affirmative",self.confirm(p["token"])["error"])
  self.hook("yes",message_id="m2",turn_id="approval2"); self.assertIn("moved_to_recently_deleted",self.confirm(p["token"]))
 def test_invalid_locked_deleted_and_missing_session(self):
  self.assertIn("session identity",json.loads(self.d.HANDLERS["hermes_notes_delete_preview"]({"ids":[self.n["id"]]}))["error"])
  n=self.c.load_note(self.n["id"]); n["locked"]=True; self.c.save_note(n)
  self.assertIn("locked",self.preview()["error"])
  n["locked"]=False; n["deleted_at"]=self.c.now(); self.c.save_note(n)
  self.assertIn("already",self.preview()["error"])
 def test_token_session_isolation(self):
  p=self.preview("A"); self.hook("yes",sid="A",turn_id="later")
  self.assertIn("another session",self.confirm(p["token"],"B")["error"])
if __name__=="__main__": unittest.main()
