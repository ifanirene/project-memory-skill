"""Test approvals with a local completed trigger and the exact rendered delta."""
import json

import principle_changes as changes
import decision_memory as dm


def approve(w, proposal, message=None):
    state = dm.ledger(w)
    delta = changes.describe(w, state, proposal)
    root = w / "sessions"
    root.mkdir(exist_ok=True)
    config = w / "config/repos.json"
    registry = dm.read(config, {"schema_version": 1, "repos": []})
    registry["dialog_roots"] = [str(root)]
    dm.atomic_write_json(config, registry)
    code = delta["approval_code"]
    path = root / (code + ".jsonl")
    rows = [dict(type="session_meta", payload=dict(id=code, cwd=str(w), source="cli")),
            dict(type="response_item", timestamp="2026-01-01T12:00:00Z", payload=dict(
                 id="approval-" + code, role="user", type="message", content=[dict(
                 type="input_text", text=message or "Approve " + code)])),
            dict(type="event_msg", payload=dict(type="task_complete"))]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return dict(proposal, approval=dict(path=str(path), line=2))


def propose_text(w, key, text):
    state = dm.ledger(w)
    return {"run_id": "approved-text-" + str(len(state["runs"])),
            "state_digest": dm.digest(state), "documents": {key: text}}
