from pathlib import Path

import pytest
import yaml

from ostiary.config import load
from ostiary.setup import commission, configure


def prompts(mapping):
    def answer(prompt):
        return next((value for prefix, value in mapping.items() if prompt.startswith(prefix)), "")

    return answer


def kit_answers(**changes):
    answers = {
        "Longest measured": "418",
        "HTTPS Tailscale": "https://alarm.example.ts.net/ack",
        "Save this": "yes",
    }
    answers.update(changes)
    return prompts(answers)


def test_validated_kit_and_non_destructive_edit(tmp_path):
    source = tmp_path / "first.yaml"
    assert configure(source, ask=kit_answers(), say=lambda _: None) == 0
    cfg = load(source)
    assert [s.label for s in cfg.sensors] == ["Front door", "Hall motion"]
    assert [s.report_interval for s in cfg.sensors] == [418, 418]
    assert not cfg.keypad.enabled
    body = yaml.safe_load(source.read_text())
    body["mqtt"] = {"port": 1885}
    body["database"] = "/var/lib/ostiary/unique.sqlite"
    source.write_text(yaml.safe_dump(body))
    before = source.read_bytes()
    draft = tmp_path / "revised.yaml"
    assert (
        configure(
            draft,
            source,
            ask=kit_answers(**{"Primary contact topic": "parents"}),
            say=lambda _: None,
        )
        == 0
    )
    revised = load(draft)
    assert revised.notify.topic == "parents"
    assert revised.mqtt.port == 1885
    assert revised.database == Path("/var/lib/ostiary/unique.sqlite")
    assert source.read_bytes() == before
    assert (
        configure(
            source, ask=lambda _: pytest.fail("existing file was not protected"), say=lambda _: None
        )
        == 1
    )


def test_cancelled_setup_leaves_no_draft(tmp_path):
    target = tmp_path / "config.yaml"
    assert configure(target, ask=kit_answers(**{"Save this": "no"}), say=lambda _: None) == 1
    assert not target.exists()


def test_live_check_is_resumable_without_claiming_delivery_or_restart():
    calls = []
    lines = []

    def request(body):
        calls.append(body["op"])
        if body["op"] == "walk_status":
            return {
                "ok": True,
                "state": "active",
                "active": True,
                "steps": [
                    {"label": "Utility door", "zone": "z_1", "instruction": "Close it fully."}
                ],
            }
        if body["op"] == "contacts_status":
            return {
                "ok": True,
                "state": "pending",
                "contacts": {"primary": "confirmed", "secondary": "received_by_ntfy"},
            }
        pytest.fail("an active check should not be restarted")

    assert commission(request, ask=lambda _: pytest.fail(), say=lines.append, watch_seconds=0) == 1
    text = "\n".join(lines)
    assert "Utility door — Close it fully." in text
    assert "Secondary contact — accepted by ntfy" in text
    assert "Commissioning is incomplete" in text
    assert calls == ["walk_status", "contacts_status"]


def test_guided_check_observes_each_contact_confirmation(monkeypatch):
    from ostiary import setup

    monkeypatch.setattr(setup.time, "sleep", lambda _: None)
    counts = {"walk_status": 0, "contacts_status": 0}
    seen = []

    def request(body):
        op = body["op"]
        seen.append(op)
        if op == "walk_status":
            counts[op] += 1
            return {
                "ok": True,
                "state": "idle" if counts[op] == 1 else "passed",
                "active": False,
                "steps": [],
            }
        if op == "walk_start":
            return {"ok": True, "state": "active", "active": True, "steps": []}
        if op == "contacts_start":
            return {
                "ok": True,
                "state": "pending",
                "contacts": {"primary": "queued", "secondary": "queued"},
            }
        counts[op] += 1
        if counts[op] == 1:
            return {"ok": True, "state": "not_started", "contacts": {}}
        return {
            "ok": True,
            "state": "confirmed",
            "contacts": {"primary": "confirmed", "secondary": "confirmed"},
        }

    assert commission(request, ask=lambda _: "yes", say=lambda _: None) == 0
    assert seen == [
        "walk_status",
        "contacts_status",
        "walk_start",
        "contacts_start",
        "walk_status",
        "contacts_status",
    ]
