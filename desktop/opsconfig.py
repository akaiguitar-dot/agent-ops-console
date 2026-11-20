"""Five-Layer Zero-PII Configuration Resolver (`opsconfig`).

Core modules never hardcode owner names, repository paths, domains, or task-scheduler
folders. Configuration resolves deterministically across five layers (later overrides earlier):

1. `NEUTRAL_DEFAULTS` (built-in safe defaults — zero personal strings);
2. Optional plugin profile (`ops-plugins/<profile>/config.defaults.json`, skipped when `profile="none"`);
3. Workspace `ops.config.json`;
4. User `~/.opsconsole/config.json` (or `OPS_CONFIG` override for test isolation);
5. `OPS_*` environment variables (`OPS_PROJECT_ROOT`, `OPS_STATE_DIR`, `OPS_PUBLIC_ORIGIN`, `OPS_OWNER_NAME`).

Malformed or missing files fall back gracefully without crashing the bridge or guard hooks.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

NEUTRAL_DEFAULTS: dict[str, Any] = {
    "projectRoot": "",
    "stateDir": "~/.opsconsole",
    "publicOrigin": "",
    "siteHosts": [],
    "taskFolder": "\\OpsConsole\\",
    "weeklyDir": "",
    "cabinetDir": "~/ops-cabinet",
    "ownerName": "Owner",
    "profile": "none",
}

ENV_MAP = {
    "OPS_PROJECT_ROOT": "projectRoot",
    "OPS_STATE_DIR": "stateDir",
    "OPS_PUBLIC_ORIGIN": "publicOrigin",
    "OPS_SITE_HOSTS": "siteHosts",
    "OPS_TASK_FOLDER": "taskFolder",
    "OPS_WEEKLY_DIR": "weeklyDir",
    "OPS_CABINET_DIR": "cabinetDir",
    "OPS_OWNER_NAME": "ownerName",
}

_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_FOLDER_RE = re.compile(r"^[\w\- ./\\]{1,100}$")


def _read_json_safe(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def normalize_layer(raw: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, val in (raw or {}).items():
        if str(key).startswith("_"):
            continue
        if key == "siteHosts" and isinstance(val, list):
            hosts = [str(h).strip().lower() for h in val if _HOST_RE.match(str(h).strip().lower())]
            if hosts:
                cleaned["siteHosts"] = hosts
        elif key in NEUTRAL_DEFAULTS and isinstance(val, str):
            s = val.strip()
            if key == "taskFolder" and s and not _FOLDER_RE.match(s):
                continue
            if s or key in ("projectRoot", "publicOrigin", "weeklyDir", "profile"):
                cleaned[key] = s
    return cleaned


def _env_layer(environ: dict[str, str] | None = None) -> dict[str, Any]:
    env = environ if environ is not None else dict(os.environ)
    raw: dict[str, Any] = {}
    for env_key, cfg_key in ENV_MAP.items():
        val = env.get(env_key)
        if val is None or not val.strip():
            continue
        raw[cfg_key] = [h.strip() for h in val.split(",") if h.strip()] if cfg_key == "siteHosts" else val.strip()
    return normalize_layer(raw)


def load_config(
    *,
    workspace_config: Path | None = None,
    user_config: Path | None = None,
    plugin_config: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    merged = dict(NEUTRAL_DEFAULTS)
    for layer in (
        normalize_layer(_read_json_safe(plugin_config)),
        normalize_layer(_read_json_safe(workspace_config)),
        normalize_layer(_read_json_safe(user_config)),
        _env_layer(environ),
    ):
        merged.update(layer)
    return merged


def explain_config(
    *,
    workspace_config: Path | None = None,
    user_config: Path | None = None,
    plugin_config: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return `{field: {"value": ..., "source": ...}}` for diagnostics without exposing secrets."""
    sources = {k: "neutral_default" for k in NEUTRAL_DEFAULTS}
    values = dict(NEUTRAL_DEFAULTS)
    named_layers = (
        ("plugin_profile", normalize_layer(_read_json_safe(plugin_config))),
        ("workspace_file", normalize_layer(_read_json_safe(workspace_config))),
        ("user_file", normalize_layer(_read_json_safe(user_config))),
        ("environment", _env_layer(environ)),
    )
    for source_name, layer in named_layers:
        for k, v in layer.items():
            values[k] = v
            sources[k] = source_name
    return {k: {"value": values[k], "source": sources[k]} for k in NEUTRAL_DEFAULTS}
