import json
import os

from jsonschema import validate

from sherlock_project.manifests import diff_manifests, local_catalog, site_entries


def test_diff_manifests_reports_added_removed_and_changed():
    local = {
        "$schema": "data.schema.json",
        "Keep": {"url": "https://keep.example/{}"},
        "Gone": {"url": "https://gone.example/{}"},
        "Edited": {"url": "https://old.example/{}"},
    }
    remote = {
        "Keep": {"url": "https://keep.example/{}"},
        "Edited": {"url": "https://new.example/{}"},
        "Fresh": {"url": "https://fresh.example/{}"},
    }

    added, removed, changed = diff_manifests(local, remote)

    assert added == ["Fresh"]
    assert removed == ["Gone"]
    assert changed == ["Edited"]
    assert "Keep" not in changed


def test_china_manifest_matches_schema():
    root = os.path.join(os.path.dirname(__file__), "../sherlock_project/resources")
    with open(os.path.join(root, "china.json"), encoding="utf-8") as handle:
        china = json.load(handle)
    with open(os.path.join(root, "data.schema.json"), encoding="utf-8") as handle:
        schema = json.load(handle)

    validate(instance=china, schema=schema)
    assert len(site_entries(china)) >= 20
    assert "豆瓣" in china
    assert "V2EX" in china


def test_local_catalog_marks_china_only_sites():
    rows = {row["name"]: row for row in local_catalog()}
    assert rows["豆瓣"]["china"] is True
    assert rows["GitHub"]["china"] is False
    assert rows["GitHub"]["url"].startswith("http")
