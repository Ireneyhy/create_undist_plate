from __future__ import annotations

import glob
import os
import re
import sys
from pathlib import Path
from typing import Any


FRAME_TOKENS = ("%08d", "%04d", "########", "####")
STMAP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*_[0-9]+mm(?:\.exr)?$")


def clean_path_text(value: str) -> str:
    return value.strip().strip('"').strip("'").strip()


def ensure_pipeline_api_modules_path(config: dict) -> str:
    modules_path = str(config["pipeline_api_modules_path"]).strip()
    if not modules_path:
        raise ValueError("Config key pipeline_api_modules_path must not be empty.")
    if modules_path and modules_path not in sys.path:
        sys.path.insert(0, modules_path)
    return modules_path


def normalize_path(value: Any, config: dict) -> str:
    path = clean_path_text(_path_value_to_text(value)).replace("\\", "/").replace("￥", "/")
    mapped = _map_with_studio_path_mappings(path, config)
    if mapped != path:
        return mapped.replace("\\", "/")

    for drive, mount in config.get("windows_drive_map", {}).items():
        drive_prefix = drive.replace("\\", "/")
        if path.lower().startswith(drive_prefix.lower()):
            path = mount.rstrip("/") + path[len(drive_prefix) :]
            break
    return path


def resolve_plate_path(value: Any, config: dict) -> str:
    path = normalize_path(value, config)
    path_obj = Path(path)
    if not path_obj.is_dir():
        return path

    exr_files = sorted(path_obj.glob("*.exr"))
    if not exr_files:
        return path

    first_file = exr_files[0]
    match = re.search(r"(\d+)(?=\.exr$)", first_file.name, flags=re.IGNORECASE)
    if not match:
        return str(first_file)

    frame_token = f"%0{len(match.group(1))}d"
    sequence_name = (
        first_file.name[: match.start(1)]
        + frame_token
        + first_file.name[match.end(1) :]
    )
    return str(first_file.with_name(sequence_name))


def infer_sequence_frame_range(plate_path: str) -> tuple[int, int] | None:
    frame_files = _sequence_frame_files(plate_path)
    if not frame_files:
        return None
    frames = [frame for frame, _path in frame_files]
    return min(frames), max(frames)


def infer_sequence_timecode_range(plate_path: str) -> tuple[str, str] | None:
    frame_files = _sequence_frame_files(plate_path)
    if not frame_files:
        return None

    first_path = frame_files[0][1]
    last_path = frame_files[-1][1]
    first_tc = _read_exr_timecode(first_path)
    last_tc = _read_exr_timecode(last_path)
    if not first_tc or not last_tc:
        return None
    return first_tc, last_tc


def _sequence_frame_files(plate_path: str) -> list[tuple[int, Path]]:
    path = clean_path_text(plate_path).replace("\\", "/").replace("￥", "/")
    if not path:
        return []

    frame_regex = _sequence_frame_regex(path)
    if frame_regex:
        candidates = [Path(item) for item in glob.glob(_sequence_glob(path))]
    elif Path(path).is_dir():
        candidates = sorted(Path(path).glob("*.exr"))
    else:
        candidates = [Path(path)] if Path(path).exists() else []

    frame_files: list[tuple[int, Path]] = []
    for candidate in candidates:
        match = frame_regex.match(candidate.name) if frame_regex else re.search(
            r"(\d+)(?=\.exr$)", candidate.name, flags=re.IGNORECASE
        )
        if match:
            frame_files.append((int(match.group("frame") if "frame" in match.groupdict() else match.group(1)), candidate))

    return sorted(frame_files, key=lambda item: item[0])


def _sequence_glob(plate_path: str) -> str:
    path = plate_path.replace("\\", "/")
    path = re.sub(r"%0\d+d", "*", path)
    path = path.replace("########", "*").replace("####", "*")
    return path


def _sequence_frame_regex(plate_path: str) -> re.Pattern[str] | None:
    name = Path(plate_path.replace("\\", "/")).name
    token_match = re.search(r"%0(\d+)d", name)
    if token_match:
        width = int(token_match.group(1))
        pattern = re.escape(name[: token_match.start()])
        pattern += rf"(?P<frame>\d{{{width}}})"
        pattern += re.escape(name[token_match.end() :])
        return re.compile(f"^{pattern}$")

    hashes = "########" if "########" in name else "####" if "####" in name else ""
    if hashes:
        start = name.index(hashes)
        pattern = re.escape(name[:start])
        pattern += rf"(?P<frame>\d{{{len(hashes)}}})"
        pattern += re.escape(name[start + len(hashes) :])
        return re.compile(f"^{pattern}$")
    return None


def _require_openexr():
    """Return the OpenEXR module, raising an actionable error when it is missing.

    A missing OpenEXR is an environment/configuration problem (the wrong
    interpreter, or the package not installed on a render/submit machine), not a
    property of the plate, so it must surface loudly instead of silently
    producing a blank timecode."""
    try:
        import OpenEXR  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "OpenEXR is required to read plate timecode but could not be imported "
            f"by this Python interpreter ({sys.executable}). Install it "
            "(e.g. pip install OpenEXR) or point the launcher at an interpreter "
            "that has it."
        ) from exc
    return OpenEXR


def _read_exr_timecode(path: Path) -> str | None:
    OpenEXR = _require_openexr()
    try:
        timecode = OpenEXR.InputFile(str(path)).header().get("timeCode")
    except Exception as exc:
        # A read/decode failure is specific to this file (e.g. no timeCode
        # attribute), not an environment problem: skip it but stay visible.
        print(f"WARNING: could not read EXR timecode from {path}: {exc}", file=sys.stderr)
        return None
    if timecode is None:
        return None
    return (
        f"{int(timecode.hours):02d}:"
        f"{int(timecode.minutes):02d}:"
        f"{int(timecode.seconds):02d}:"
        f"{int(timecode.frame):02d}"
    )


def _first_existing_exr_file(exr_path: str) -> Path | None:
    path = clean_path_text(exr_path).replace("\\", "/").replace("￥", "/")
    if not path:
        return None

    if Path(path).is_dir():
        matches = sorted(Path(path).glob("*.exr"))
        return matches[0] if matches else None

    for token in FRAME_TOKENS:
        if token in path:
            matches = sorted(glob.glob(path.replace(token, "*")))
            return Path(matches[0]) if matches else None

    path_obj = Path(path)
    return path_obj if path_obj.exists() else None


def resolve_stmap_value(value: Any, config: dict) -> str:
    raw_text = clean_path_text(_path_value_to_text(value)).replace("\\", "/").replace("￥", "/")
    if not raw_text:
        return ""
    if "/" in raw_text:
        return normalize_path(raw_text, config)

    filename = raw_text if raw_text.endswith(".exr") else f"{raw_text}.exr"
    camera_name = filename.split("_", 1)[0]
    return str(Path(config["stmap_root"]) / camera_name / filename)


def _path_value_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in (
            "local_path",
            _current_local_path_key(),
            "local_path_linux",
            "local_path_windows",
            "local_path_mac",
            "content",
            "url",
        ):
            path_value = value.get(key)
            if path_value:
                return str(path_value)
        return ""
    return str(value)


def _current_local_path_key() -> str:
    if sys.platform == "darwin":
        return "local_path_mac"
    if sys.platform.startswith("win"):
        return "local_path_windows"
    return "local_path_linux"


def _map_with_studio_path_mappings(path: str, config: dict) -> str:
    if not path:
        return path
    try:
        import path_mappings  # type: ignore
    except ImportError:
        ensure_pipeline_api_modules_path(config)
        try:
            import path_mappings  # type: ignore
        except ImportError:
            return path

    try:
        return str(path_mappings.replace(path))
    except Exception:
        return path


def validate_stmap_name(value: str) -> str | None:
    name = Path(clean_path_text(value).replace("\\", "/").replace("￥", "/")).name
    if not name:
        return "STMap filename is empty."
    if name.endswith(".0mm.exr") or name.endswith(".0mm"):
        return "STMap focal length must be an integer, e.g. 45mm, not 45.0mm."
    if not STMAP_NAME_RE.match(name):
        return "STMap filename should match {CameraName}_{LensName}_{FocalLength}mm[.exr]."
    return None


def derive_plate_name(plate_path: str) -> str:
    normalized = clean_path_text(plate_path).replace("\\", "/").replace("￥", "/")
    name = Path(normalized).name or Path(normalized).parent.name
    for token in FRAME_TOKENS:
        if token in name:
            name = name.split(token, 1)[0].rstrip("._-")
            break
    if "." in name:
        suffix = Path(name).suffix
        if suffix:
            name = name[: -len(suffix)]
    return name or "plate"


def has_plate_files(plate_path: str) -> bool:
    """Return True if the plate path pattern matches at least one EXR file on disk."""
    path = clean_path_text(plate_path).replace("\\", "/").replace("￥", "/")
    if not path:
        return False

    for token in FRAME_TOKENS:
        if token in path:
            return bool(glob.glob(path.replace(token, "*")))

    if Path(plate_path).is_dir():
        return bool(glob.glob(str(Path(plate_path) / "*.exr")))

    return Path(plate_path).exists()
