from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute one undistortion job inside Nuke.")
    parser.add_argument("--job-json", required=True)
    args = parser.parse_args()

    job = json.loads(Path(args.job_json).read_text(encoding="utf-8"))
    execute_job(job)
    return 0


def execute_job(job: dict) -> None:
    import nuke  # type: ignore

    studio_nuke_function = _load_studio_nuke_function(job)
    _set_template_environment(job, studio_nuke_function)

    plate = job["plate"]
    nodes = job["node_names"]

    nuke.scriptOpen(job["nuke_template"])

    plate_node = _set_read_node(
        nuke,
        nodes["plate_read"],
        plate["plate_path"],
        colorspace=plate.get("colorspace"),
        frame_range=_plate_frame_range(plate),
    )
    first = int(plate_node["first"].value())
    last = int(plate_node["last"].value())

    nuke.root()["first_frame"].setValue(first)
    nuke.root()["last_frame"].setValue(last)

    _set_read_node(nuke, nodes["stmap_read"], plate["stmap_path"])

    render_nodes: list[tuple[str, int, int]] = []
    if "exr" in job["output_paths"]:
        _set_write_node(
            nuke,
            nodes["write_exr"],
            job["output_paths"]["exr"],
            "exr",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_exr"], first, last))
    if "jpg" in job["output_paths"]:
        _set_write_node(
            nuke,
            nodes["write_jpg"],
            job["output_paths"]["jpg"],
            "jpeg",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_jpg"], first, last))
    if "thumbnail" in job["output_paths"]:
        _set_write_node(
            nuke,
            nodes["write_thumbnail"],
            job["output_paths"]["thumbnail"],
            "jpeg",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_thumbnail"], first, first))

    nuke.scriptSaveAs(job["nuke_script_path"], overwrite=1)
    for node_name, render_first, render_last in render_nodes:
        nuke.execute(node_name, render_first, render_last)


def _set_read_node(nuke, node_name: str, file_path: str, **kwargs):
    node = _node(nuke, node_name)
    node["file"].setValue(file_path)
    if kwargs.get("colorspace") and "colorspace" in node.knobs():
        node["colorspace"].setValue(kwargs["colorspace"])
    frame_range = kwargs.get("frame_range")
    if frame_range:
        first, last = frame_range
        _set_frame_knob(node, "first", first)
        _set_frame_knob(node, "last", last)
        _set_frame_knob(node, "origfirst", first)
        _set_frame_knob(node, "origlast", last)
        if "origset" in node.knobs():
            node["origset"].setValue(True)
    return node


def _set_frame_knob(node, knob_name: str, value: int) -> None:
    if knob_name in node.knobs():
        node[knob_name].setValue(int(value))


def _plate_frame_range(plate: dict) -> tuple[int, int] | None:
    frame_range = plate.get("frame_range")
    if isinstance(frame_range, dict):
        first = frame_range.get("first")
        last = frame_range.get("last")
        if first is not None and last is not None:
            return int(first), int(last)
    return _infer_sequence_frame_range(str(plate.get("plate_path") or ""))


def _infer_sequence_frame_range(file_path: str) -> tuple[int, int] | None:
    frame_re = _sequence_frame_regex(file_path)
    if frame_re is None:
        return None

    frames = []
    for path in glob.glob(_sequence_glob(file_path)):
        match = frame_re.match(Path(path).name)
        if match:
            frames.append(int(match.group("frame")))
    if not frames:
        return None
    return min(frames), max(frames)


def _sequence_glob(file_path: str) -> str:
    path = file_path.replace("\\", "/")
    path = re.sub(r"%0\d+d", "*", path)
    path = path.replace("########", "*").replace("####", "*")
    return path


def _sequence_frame_regex(file_path: str) -> re.Pattern[str] | None:
    name = Path(file_path.replace("\\", "/")).name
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


def _set_write_node(
    nuke,
    node_name: str,
    file_path: str,
    file_type: str,
    studio_nuke_function: Any | None,
) -> None:
    Path(file_path).parent.mkdir(parents=True, exist_ok=True)
    if studio_nuke_function is not None:
        studio_nuke_function.SetWriteNodeValue(node_name, file_path, file_type)
        return

    node = _node(nuke, node_name)
    node["file"].setValue(file_path)
    if "file_type" in node.knobs():
        node["file_type"].setValue(file_type)
    if "create_directories" in node.knobs():
        node["create_directories"].setValue(True)
    if "use_limit" in node.knobs():
        node["use_limit"].setValue(False)


def _node(nuke, node_name: str):
    node = nuke.toNode(node_name)
    if node is None:
        raise RuntimeError(f"Nuke template is missing required node: {node_name}")
    return node


def _set_template_environment(job: dict, studio_nuke_function: Any | None) -> None:
    version = _normalize_version(job.get("version", ""), studio_nuke_function)
    version_digits = version[1:] if version.startswith("v") else version
    shotcode = str(job.get("shot_output_code", ""))
    resolution = str(job.get("resolution", ""))

    values = {
        "K_SHOW": job.get("k_show", ""),
        "SHOW": job.get("k_show", ""),
        "Shotcode": shotcode,
        "SHOTCODE": shotcode,
        "shotcode": shotcode,
        "Input_PlateName": job.get("plate_name", ""),
        "Resolution_WxH": resolution,
        "Resolution WxH": resolution,
        "VER": version,
        "VERSION": version,
        "###": version_digits,
    }
    for key, value in values.items():
        if value is not None and str(value) != "":
            os.environ[str(key)] = str(value)


def _normalize_version(version: str, studio_nuke_function: Any | None) -> str:
    version = str(version or "")
    if studio_nuke_function is not None:
        parsed = studio_nuke_function.GetVersion(f"render_{version}")
        if parsed:
            return parsed
    return version


def _load_studio_nuke_function(job: dict) -> Any | None:
    include_path = str(job.get("studio_nuke_include_path") or "").strip()
    if include_path and include_path not in sys.path:
        sys.path.insert(0, include_path)
    pipeline_include_path = os.getenv("K_PIPELINE_INCLUDE_PATH", "").strip()
    if pipeline_include_path and pipeline_include_path not in sys.path:
        sys.path.insert(0, pipeline_include_path)
    try:
        import nuke_function  # type: ignore
    except Exception as exc:
        print(f"WARNING: Could not import studio nuke_function; using local write setup: {exc}")
        return None
    return nuke_function


if __name__ == "__main__":
    raise SystemExit(main())
