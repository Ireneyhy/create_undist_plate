from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any


def resolve_nuke_executable_from_deadline(config: dict[str, Any]) -> str | None:
    version = str(config["nuke_version"]).strip()
    plugin_dir = _get_deadline_nuke_plugin_dir(config)
    if not plugin_dir:
        return None

    param_path = plugin_dir / "Nuke.param"
    if not param_path.exists():
        return None

    sections = _read_deadline_param_defaults(param_path)
    if version:
        executable = _select_executable_for_version(sections, version)
        if executable:
            return executable

    return _select_highest_available_executable(sections)


def _get_deadline_nuke_plugin_dir(config: dict[str, Any]) -> Path | None:
    command_module = _load_call_deadline_command(config)
    if command_module is not None and hasattr(command_module, "execute"):
        try:
            output, _error = command_module.execute(["-GetRepositoryPath", "plugins/Nuke"])
            path = output.strip()
            if path:
                return Path(path)
        except Exception:
            pass

    deadline_command = _deadline_command_path()
    if deadline_command:
        try:
            import subprocess

            completed = subprocess.run(
                [deadline_command, "-GetRepositoryPath", "plugins/Nuke"],
                capture_output=True,
                text=True,
                check=False,
            )
            path = completed.stdout.strip()
            if completed.returncode == 0 and path:
                return Path(path)
        except Exception:
            pass
    return None


def _load_call_deadline_command(config: dict[str, Any]):
    deadline_root = os.path.expandvars(str(config["global_deadline_path"]))
    if not deadline_root:
        return None

    module_path = Path(deadline_root) / "CallDeadlineCommand.py"
    if not module_path.exists():
        return None

    module_name = "_undist_call_deadline_command"
    if module_name in sys.modules:
        return sys.modules[module_name]

    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    sys.modules[module_name] = module
    return module


def deadline_command_path() -> str | None:
    return _deadline_command_path()


def _deadline_command_path() -> str | None:
    deadline_path = os.getenv("DEADLINE_PATH", "")
    if deadline_path:
        candidate = Path(deadline_path) / ("deadlinecommand.exe" if os.name == "nt" else "deadlinecommand")
        if candidate.exists():
            return str(candidate)
    return shutil.which("deadlinecommand")


def _read_deadline_param_defaults(param_path: Path) -> dict[str, str]:
    sections: dict[str, dict[str, str]] = {}
    current: str | None = None

    for raw_line in param_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        section_match = re.match(r"^\[(.+)]$", line)
        if section_match:
            current = section_match.group(1)
            sections[current] = {}
            continue
        if current and "=" in line:
            key, value = line.split("=", 1)
            sections[current][key.strip()] = value.strip()

    return {
        section: data["Default"]
        for section, data in sections.items()
        if section.startswith("RenderExecutable") and "Default" in data
    }


def _select_executable_for_version(sections: dict[str, str], version: str) -> str | None:
    key = _render_executable_key(version)
    value = sections.get(key)
    if not value and "." in version:
        major_key = _render_executable_key(version.split(".", 1)[0])
        value = sections.get(major_key)
    if not value:
        return None
    return _select_current_os_path(value)


def _select_highest_available_executable(sections: dict[str, str]) -> str | None:
    for section in sorted(sections, key=_section_version_sort_key, reverse=True):
        executable = _select_current_os_path(sections[section], require_exists=True)
        if executable:
            return executable
    for section in sorted(sections, key=_section_version_sort_key, reverse=True):
        executable = _select_current_os_path(sections[section], require_exists=False)
        if executable:
            return executable
    return None


def _render_executable_key(version: str) -> str:
    parts = version.strip().replace("_", ".").split(".")
    if len(parts) == 1:
        parts.append("0")
    return "RenderExecutable" + "_".join(parts[:2])


def _section_version_sort_key(section: str) -> tuple[int, int]:
    match = re.match(r"RenderExecutable(\d+)_(\d+)", section)
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2)))


def _select_current_os_path(value: str, require_exists: bool = False) -> str | None:
    candidates = [item.strip() for item in value.replace("\n", ";").split(";") if item.strip()]
    os_candidates = [item for item in candidates if _path_matches_current_os(item)]
    if not os_candidates:
        os_candidates = candidates

    for candidate in os_candidates:
        if not require_exists or Path(candidate).exists():
            return candidate
    return None


def _path_matches_current_os(path: str) -> bool:
    normalized = path.replace("\\", "/")
    if sys.platform == "darwin":
        return normalized.startswith("/Applications/") or ".app/Contents/MacOS/" in normalized
    if sys.platform.startswith("win"):
        return bool(re.match(r"^[A-Za-z]:/", normalized))
    return normalized.startswith("/")
