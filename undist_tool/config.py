from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


ENV_TOKEN_RE = re.compile(r"\{([A-Z][A-Z0-9_]*)\}")
UNRESOLVED_ENV_RE = re.compile(
    r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\{[A-Z][A-Z0-9_]*\}"
)
REQUIRED_TOP_LEVEL_KEYS = (
    "k_show",
    "output_root",
    "stmap_root",
    "nuke_executable",
    "nuke_version",
    "nuke_template",
    "nuke_driver",
    "studio_nuke_include_path",
    "default_colorspace",
    "use_studio_path_mappings",
    "pipeline_api_modules_path",
    "flowpt",
    "node_names",
)
REQUIRED_FLOWPT_KEYS = (
    "reel_shot_link_field",
    "reel_plate_path_field",
    "reel_stmap_field",
)
REQUIRED_NODE_NAME_KEYS = (
    "plate_read",
    "stmap_read",
    "write_exr",
    "write_jpg",
    "write_thumbnail",
)


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    config = _load_yaml(path)
    _validate_required_config(config)
    _resolve_config_paths(config)
    _validate_resolved_config(config)
    config["_config_path"] = str(path)
    return config


def expand_config_value(value: str, config: dict[str, Any]) -> str:
    expanded = value.replace("{K_SHOW}", str(config.get("k_show", "")))
    expanded = ENV_TOKEN_RE.sub(lambda match: os.getenv(match.group(1), match.group(0)), expanded)
    return os.path.expandvars(expanded)


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return _load_simple_yaml(path)

    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config must be a mapping: {path}")
    return data


def _load_simple_yaml(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, data)]

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if ":" not in raw_line:
            raise ValueError(f"Unsupported config line: {raw_line}")
        key, value = raw_line.strip().split(":", 1)
        value = value.strip()

        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if value == "":
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_scalar(value)
    return data


def _parse_scalar(value: str) -> Any:
    if value in ("true", "True"):
        return True
    if value in ("false", "False"):
        return False
    if value in ("null", "None", "~"):
        return None
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    try:
        return int(value)
    except ValueError:
        return value


def _validate_required_config(config: dict[str, Any]) -> None:
    missing = [key for key in REQUIRED_TOP_LEVEL_KEYS if key not in config]
    if missing:
        raise ValueError(f"Missing required config key(s): {', '.join(missing)}")

    flowpt = config["flowpt"]
    if not isinstance(flowpt, dict):
        raise ValueError("Config key flowpt must be a mapping.")
    missing_flowpt = [key for key in REQUIRED_FLOWPT_KEYS if not flowpt.get(key)]
    if missing_flowpt:
        raise ValueError(f"Missing required flowpt key(s): {', '.join(missing_flowpt)}")

    node_names = config["node_names"]
    if not isinstance(node_names, dict):
        raise ValueError("Config key node_names must be a mapping.")
    missing_node_names = [key for key in REQUIRED_NODE_NAME_KEYS if not node_names.get(key)]
    if missing_node_names:
        raise ValueError(f"Missing required node_names key(s): {', '.join(missing_node_names)}")


def _resolve_config_paths(config: dict[str, Any]) -> None:
    config["k_show"] = expand_config_value(str(config["k_show"]), config)
    _expand_config_strings(config, config)

    if str(config["nuke_executable"]).strip().lower() in {"deadline", "deadline_plugin", "auto"}:
        if "global_deadline_path" not in config:
            raise ValueError(
                "Missing required config key: global_deadline_path "
                "when nuke_executable resolves through Deadline."
            )


def _expand_config_strings(value: Any, root_config: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(child, str):
                value[key] = expand_config_value(child, root_config)
            elif isinstance(child, dict):
                _expand_config_strings(child, root_config)
            elif isinstance(child, list):
                value[key] = _expand_list_strings(child, root_config)


def _expand_list_strings(values: list[Any], root_config: dict[str, Any]) -> list[Any]:
    expanded: list[Any] = []
    for value in values:
        if isinstance(value, str):
            expanded.append(expand_config_value(value, root_config))
        elif isinstance(value, dict):
            _expand_config_strings(value, root_config)
            expanded.append(value)
        elif isinstance(value, list):
            expanded.append(_expand_list_strings(value, root_config))
        else:
            expanded.append(value)
    return expanded


def _validate_resolved_config(config: dict[str, Any]) -> None:
    unresolved = list(_find_unresolved_env_tokens(config))
    if unresolved:
        details = ", ".join(f"{path}={value}" for path, value in unresolved)
        raise ValueError(f"Unresolved environment variable(s) in config: {details}")

    for key in ("k_show", "output_root", "stmap_root", "pipeline_api_modules_path"):
        if not str(config[key]).strip():
            raise ValueError(f"Config key {key} must not be empty.")

    if str(config["nuke_executable"]).strip().lower() in {"deadline", "deadline_plugin", "auto"}:
        if not str(config.get("global_deadline_path", "")).strip():
            raise ValueError("Config key global_deadline_path must not be empty.")


def _find_unresolved_env_tokens(value: Any, path: str = ""):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            yield from _find_unresolved_env_tokens(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _find_unresolved_env_tokens(child, f"{path}[{index}]")
    elif isinstance(value, str) and UNRESOLVED_ENV_RE.search(value):
        yield path, value
