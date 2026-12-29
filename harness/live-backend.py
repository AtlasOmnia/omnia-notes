"""Serve the real Notes backend (plus a real Inbox with sample reports) on loopback for
harness/full-browser.mjs. Everything lives under the scratch root given as argv[1]; argv[2] is a
copy of the installed plugin, argv[3] the port. OMNIA_INBOX_SOURCE names an omnia-inbox copy."""
import os, sys, json
from pathlib import Path
root, plugin, port = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
sys.path.insert(0, str(plugin / "tests_integration"))
import harness
world = harness.World(root)
os.environ.update(HOME=str(world.root), HERMES_HOME=str(world.default), HERMES_NOTES_DIR=str(world.notes_dir))
client, notes_api, package = harness.build_app(world)
for i, subject in enumerate(["Weekly metrics", "Second report"]):
    item = harness.send_report(world, package, subject=subject)
    r = client.post(harness.NOTES + "/report-refs?profile=default", json={"item_id": item["item_id"], "content_digest": item["content_digest"], "client_mutation_id": f"keep-{i}"})
    assert r.status_code < 300, r.text
import uvicorn
print("READY", flush=True)
uvicorn.run(client.app, host="127.0.0.1", port=port, log_level="warning")
