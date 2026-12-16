import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent

def load():
    name='capture_test_pkg'
    for m in list(sys.modules):
        if m==name or m.startswith(name+'.'): del sys.modules[m]
    spec=importlib.util.spec_from_file_location(name,ROOT/'__init__.py',submodule_search_locations=[str(ROOT)])
    pkg=importlib.util.module_from_spec(spec); sys.modules[name]=pkg; spec.loader.exec_module(pkg)
    return importlib.import_module(name+'.notes_core'), importlib.import_module(name+'.capture')

class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); os.environ['HERMES_NOTES_DIR']=self.tmp.name
        self.c,self.cap=load()
    def tearDown(self):
        os.environ.pop('HERMES_NOTES_DIR',None); self.tmp.cleanup()
    def call(self,key,**kw): return json.loads(self.cap.HANDLERS[key](kw))
    def test_create_dedupe_reopen_and_history(self):
        out=self.call('hermes_notes_add_to_list',list='Groceries',items=['milk','eggs'],create_if_missing=True)
        self.assertEqual(out['added'],['milk','eggs'])
        n=self.c.load_note(out['id']); n['html']=n['html'].replace('milk</li>','milk</li>').replace('data-checked="false">eggs','data-checked="true">eggs'); self.c.save_note(n)
        out=self.call('hermes_notes_add_to_list',list='groceries',items=[' MILK ','eggs','bread'])
        self.assertEqual(out['already_there'],['MILK']); self.assertEqual(out['reopened'],['eggs']); self.assertEqual(out['added'],['bread'])
        self.assertTrue(self.c.history(out['id']))
    def test_matching_ambiguity_and_nested_nonterminal_checklist(self):
        n=self.c.create_note(None,'<div>Trip list</div><ul class="hn-checklist"><li data-checked="false">outer<ul><li>inner</li></ul></li></ul><div>tail</div><ul class="hn-checklist"><li data-checked="false">last</li></ul>')
        out=self.call('hermes_notes_add_to_list',list='Trip list',items=['new'])
        text=self.c.load_note(n['id'])['html']; self.assertIn('inner</li></ul></li>',text); self.assertLess(text.index('tail'),text.index('last'))
        self.assertIn('new</li></ul>',text)
        self.c.create_note(None,'<div>Trip planner</div>')
        self.assertIn('ambiguous',self.call('hermes_notes_add_to_list',list='Trip',items=['x'])['error'])
    def test_locked_trashed_refused(self):
        n=self.c.create_note(None,'<div>Private</div>'); x=self.c.load_note(n['id']); x['locked']=True; x['locked_title']='Private'; self.c.save_note(x)
        self.assertIn('locked',self.call('hermes_notes_add_to_list',list=n['id'],items=['x'])['error'])
        t=self.c.create_note(None,'<div>Gone</div>'); x=self.c.load_note(t['id']); x['deleted_at']=self.c.now(); self.c.save_note(x)
        self.assertIn('Recently Deleted',self.call('hermes_notes_add_to_list',list=t['id'],items=['x'])['error'])
    def test_digest_folder_days_and_bounds(self):
        f=self.c.create_folder('Work'); child=self.c.create_folder('Child',f['id'])
        self.c.create_note(f['id'],'<div>Parent note</div>'); old=self.c.create_note(child['id'],'<div>Old child</div>')
        n=self.c.load_note(old['id']); n['updated_at']=self.c.now()-900*86400; self.c.save_note(n)
        self.c.create_note(None,'<div>Other</div>')
        r=self.call('hermes_notes_digest',folder='Work',limit=1,chars_per_note=100)
        self.assertEqual(r['totals']['notes'],2); self.assertTrue(r['totals']['truncated']); self.assertEqual(len(r['notes']),1)
        r=self.call('hermes_notes_digest',changed_within_days=2)
        self.assertEqual({x['title'] for x in r['notes']},{'Parent note','Other'})
        self.assertIn('required',self.call('hermes_notes_digest')['error'])
    def test_bad_args(self):
        self.assertIn('items',self.call('hermes_notes_add_to_list',list='x',items=[] )['error'])
        self.assertIn('changed_within_days',self.call('hermes_notes_digest',changed_within_days=True)['error'])

if __name__=='__main__': unittest.main()


class MultiChecklistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        import importlib, importlib.util, sys
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        name = "hermes_notes_pkg"
        for m in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
            del sys.modules[m]
        spec = importlib.util.spec_from_file_location(name, root / "__init__.py", submodule_search_locations=[str(root)])
        pkg = importlib.util.module_from_spec(spec); sys.modules[name] = pkg; spec.loader.exec_module(pkg)
        self.core = importlib.import_module(name + ".notes_core")
        self.cap = importlib.import_module(name + ".capture")

    def tearDown(self):
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def test_items_in_earlier_checklists_are_found_and_new_go_last(self):
        html_in = ('<div>Shop</div><ul class="hn-checklist"><li data-checked="true">Milk</li>'
                   '<li data-checked="false">tea<ul><li>green</li></ul></li></ul>'
                   '<div>Hardware</div><ul class="hn-checklist"><li data-checked="false">nails</li></ul><div>end</div>')
        note = self.core.create_note(None, html_in)
        r = json.loads(self.cap.hermes_notes_add_to_list({"list": "Shop", "items": ["milk", "TEA", "glue", "glue", "green"]}))
        self.assertEqual((r["reopened"], r["already_there"], r["added"]), (["milk"], ["TEA", "glue"], ["glue", "green"]))
        out = self.core.load_note(note["id"])["html"]
        self.assertIn('<li data-checked="false">Milk</li>', out)
        self.assertIn('<li data-checked="false">nails</li><li data-checked="false">glue</li><li data-checked="false">green</li></ul><div>end</div>', out)
        self.assertEqual(out.count("<li"), 6)  # Milk, tea, green(nested), nails + glue, green
