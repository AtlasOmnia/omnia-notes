"""Serve the real Notes backend (plus a real Inbox with sample reports) on loopback for
harness/full-browser.mjs. Everything lives under the scratch root given as argv[1]; argv[2] is a
copy of the installed plugin, argv[3] the port. OMNIA_INBOX_SOURCE names an omnia-inbox copy;
without it (Omnia Inbox does not run on Windows) only Notes is served and the report test is skipped."""
import os, sys
from pathlib import Path
root, plugin, port = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
import uvicorn
if not os.environ.get("OMNIA_INBOX_SOURCE"):
    import importlib.util
    from fastapi import FastAPI
    os.environ["HERMES_NOTES_DIR"] = str(root / "notes-store")
    spec = importlib.util.spec_from_file_location("notes_api", plugin / "dashboard" / "plugin_api.py")
    notes_api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notes_api)
    app = FastAPI()
    app.include_router(notes_api.router, prefix="/api/plugins/hermes-notes")
    print("READY", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    raise SystemExit
sys.path.insert(0, str(plugin / "tests_integration"))
import harness
world = harness.World(root)
os.environ.update(HOME=str(world.root), HERMES_HOME=str(world.default), HERMES_NOTES_DIR=str(world.notes_dir))
client, notes_api, package = harness.build_app(world)
for i, subject in enumerate(["Weekly metrics", "Second report"]):
    item = harness.send_report(world, package, subject=subject)
    r = client.post(harness.NOTES + "/report-refs?profile=default", json={"item_id": item["item_id"], "content_digest": item["content_digest"], "client_mutation_id": f"keep-{i}"})
    assert r.status_code < 300, r.text
print("READY", flush=True)
uvicorn.run(client.app, host="127.0.0.1", port=port, log_level="warning")
