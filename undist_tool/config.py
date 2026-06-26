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
    "nuke_version",
    "nuke_template",
    "flowpt",
    "node_names",
)
REQUIRED_FLOWPT_KEYS = (
    "reel_shot_link_field",
    "reel_plate_path_field",
    "reel_camera_field",
    "reel_lens_field",
    "reel_focal_length_field",
)
REQUIRED_NODE_NAME_KEYS = (
    "plate_read",
    "stmap_read",
    "write_exr",
    "write_jpg",
    "write_thumbnail",
)
DEFAULT_OUTPUT_TEMPLATES = {
    "exr": "{output_root}/{shot}/EXR/{plate_name}_undist_{version}/{resolution}/{plate_name}_undist_{version}.%08d.exr",
    "jpg": "{output_root}/{shot}/JPEG/{plate_name}_undist_{version}/{resolution}/{plate_name}_undist_{version}.%08d.jpg",
    "thumbnail": "{output_root}/{shot}/Thmb/{plate_name}_thmb.jpg",
    "txt": "{output_root}/{shot}/{plate_name}_undist_{version}.txt",
    "nk": "{output_root}/nk/{shot}_{plate_name}_undist_{version}.nk",
    "job_json": "{tool_root}/_logs/{shot}_{plate_name}_undist_{version}.job.json",
}


def tool_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_config_path() -> Path:
    k_show = os.getenv("K_SHOW", "").strip()
    if k_show:
        return Path(k_show) / "Tools" / "config" / "create_undist_plate_config.yaml"
    return Path("config.yaml")


def ocio_config_path() -> str:
    """Return the OCIO config the launcher exported via the OCIO env var.

    Colour management (including the filter-cancel OCIOLookTransform's 'FILTER'
    look) is inherited from the OCIO environment variable rather than this tool's
    YAML, so the UI surfaces it to make the active config visible and auditable."""
    return os.getenv("OCIO", "").strip()


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    config = _load_yaml(path)
    _set_derived_config_values(config, path)
    _validate_required_config(config)
    _resolve_config_paths(config)
    _validate_resolved_config(config)
    config["_config_path"] = str(path)
    config["_tool_root"] = str(tool_root())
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
    flowpt.setdefault("reel_camera_field", "sg_camera")
    if not flowpt.get("reel_lens_field") and flowpt.get("reel_lens_serial_field"):
        flowpt["reel_lens_field"] = flowpt["reel_lens_serial_field"]
    flowpt.setdefault("reel_lens_field", "sg_lens_serial_link")
    flowpt.setdefault("reel_focal_length_field", "sg_focal_length")
    flowpt.setdefault("lens_lens_name_field", "sg_lens_name")
    flowpt.setdefault("lens_serial_field", "sg_lens_serial")
    missing_flowpt = [key for key in REQUIRED_FLOWPT_KEYS if not flowpt.get(key)]
    if missing_flowpt:
        raise ValueError(f"Missing required flowpt key(s): {', '.join(missing_flowpt)}")

    node_names = config["node_names"]
    if not isinstance(node_names, dict):
        raise ValueError("Config key node_names must be a mapping.")
    missing_node_names = [key for key in REQUIRED_NODE_NAME_KEYS if not node_names.get(key)]
    if missing_node_names:
        raise ValueError(f"Missing required node_names key(s): {', '.join(missing_node_names)}")


def _set_derived_config_values(config: dict[str, Any], path: Path) -> None:
    k_show = os.getenv("K_SHOW", "").strip()
    k_tools_root = os.getenv("K_TOOLS_ROOT", "").strip()
    pipeline_api_modules_path = os.getenv("K_PIPELINE_API_MODULES_PATH", "").strip()
    global_deadline_path = os.getenv("K_GLOBAL_DEADLINE_PATH", "").strip()

    config["k_show"] = k_show
    config["output_root"] = str(Path(k_show) / "DistortionPlate" / "UndistPlate") if k_show else ""
    config["stmap_root"] = str(Path(k_show) / "DistortionPlate" / "STmap") if k_show else ""
    config["pipeline_api_modules_path"] = pipeline_api_modules_path
    config["global_deadline_path"] = global_deadline_path
    config["use_studio_path_mappings"] = True
    config["nuke_driver"] = str(Path(__file__).resolve().with_name("nuke_driver.py"))
    config["plate_colorspace"] = "ACES2065-1"
    templates = dict(DEFAULT_OUTPUT_TEMPLATES)
    templates.update(config.get("output_templates") or {})
    config["output_templates"] = templates
    config["studio_nuke_include_path"] = (
        str(Path(k_tools_root) / "app" / "nuke" / "plugins" / "studio" / "Python" / "_include")
        if k_tools_root
        else ""
    )
    config["_tool_root"] = str(tool_root())


def _resolve_config_paths(config: dict[str, Any]) -> None:
    _expand_config_strings(config, config)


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

    env_keys = (
        ("k_show", "K_SHOW"),
        ("output_root", "K_SHOW"),
        ("stmap_root", "K_SHOW"),
        ("pipeline_api_modules_path", "K_PIPELINE_API_MODULES_PATH"),
        ("studio_nuke_include_path", "K_TOOLS_ROOT"),
    )
    for key, env_key in env_keys:
        if not str(config[key]).strip():
            raise ValueError(f"Environment variable {env_key} is required.")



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
