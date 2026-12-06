"""Local manifest sync.

The upstream site list lives at data.sherlockproject.xyz. This module
compares that list with the copy in resources/data.json and leaves the
Chinese sites in resources/china.json untouched.
"""
from __future__ import annotations

import json
from pathlib import Path

import requests

from sherlock_project.sites import MANIFEST_URL

RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
LOCAL_MANIFEST_PATH = RESOURCES_DIR / "data.json"
CHINA_MANIFEST_PATH = RESOURCES_DIR / "china.json"

_COMPARE_KEYS = (
    "url",
    "urlMain",
    "urlProbe",
    "errorType",
    "errorMsg",
    "errorCode",
    "errorUrl",
    "regexCheck",
    "isNSFW",
    "headers",
    "request_method",
    "request_payload",
    "username_claimed",
)


def site_entries(manifest: dict) -> dict:
    """Drop the schema key and anything that is not a site object."""
    return {
        name: entry
        for name, entry in manifest.items()
        if name != "$schema" and isinstance(entry, dict)
    }


def load_manifest(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return site_entries(json.load(handle))


def fetch_remote_manifest(timeout: int = 30) -> dict:
    response = requests.get(MANIFEST_URL, timeout=timeout)
    response.raise_for_status()
    return site_entries(response.json())


def _signature(entry: dict) -> dict:
    return {key: entry[key] for key in _COMPARE_KEYS if key in entry}


def diff_manifests(local: dict, remote: dict) -> tuple[list[str], list[str], list[str]]:
    """Return (added, removed, changed) site names from local's point of view.

    added: present upstream, missing locally
    removed: present locally, missing upstream
    changed: present in both, but the probe definition differs
    """
    local_sites = site_entries(local)
    remote_sites = site_entries(remote)
    local_names = set(local_sites)
    remote_names = set(remote_sites)
    added = sorted(remote_names - local_names, key=str.lower)
    removed = sorted(local_names - remote_names, key=str.lower)
    changed = [
        name
        for name in sorted(local_names & remote_names, key=str.lower)
        if _signature(local_sites[name]) != _signature(remote_sites[name])
    ]
    return added, removed, changed


def _preview(names: list[str], limit: int = 8) -> str:
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        shown += f" 等 {len(names)} 个"
    return shown


def format_manifest_diff(
    added: list[str],
    removed: list[str],
    changed: list[str],
    *,
    verbose: bool = False,
) -> str:
    lines = [
        f"上游清单对比：新增 {len(added)}，删除 {len(removed)}，内容变更 {len(changed)}。"
    ]
    if not added and not removed and not changed:
        lines.append("本地 data.json 与 https://data.sherlockproject.xyz 一致。")
        return "\n".join(lines)

    sections = (("新增", added, "+"), ("删除", removed, "-"), ("变更", changed, "~"))
    if verbose:
        for title, names, marker in sections:
            if not names:
                continue
            lines.append(f"{title}：")
            lines.extend(f"  {marker} {name}" for name in names)
    else:
        for title, names, _marker in sections:
            if names:
                lines.append(f"{title}：{_preview(names)}")
        lines.append("查看全部差异：sherlock --sync")

    lines.append("写回本地清单：sherlock --sync --update-manifest")
    lines.append("中国网站在 china.json，这次对比不会改它。")
    return "\n".join(lines)


def local_catalog() -> list[dict]:
    """Site names from the local lists, for the web UI.

    A site is marked china only when it exists in china.json and not in the
    upstream snapshot. Upstream entries keep their own record if names clash.
    """
    local = load_manifest(LOCAL_MANIFEST_PATH)
    china = load_manifest(CHINA_MANIFEST_PATH) if CHINA_MANIFEST_PATH.is_file() else {}
    rows = []
    for name in sorted(set(local) | set(china), key=str.lower):
        entry = local.get(name) or china[name]
        rows.append({
            "name": name,
            "china": name in china and name not in local,
            "nsfw": bool(entry.get("isNSFW")),
            "url": entry.get("urlMain") or "",
        })
    return rows


def write_local_manifest(remote_sites: dict) -> None:
    """Replace resources/data.json with the upstream site list."""
    ordered = {"$schema": "data.schema.json"}
    for name in sorted(site_entries(remote_sites)):
        ordered[name] = remote_sites[name]
    text = json.dumps(ordered, indent=2, sort_keys=True, ensure_ascii=True)
    LOCAL_MANIFEST_PATH.write_text(text + "\n", encoding="utf-8")
