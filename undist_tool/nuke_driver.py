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
    resolution = _infer_render_resolution(nuke, nodes, job["output_paths"], plate_node)
    job["resolution"] = resolution
    _set_resolution_environment(resolution)
    output_paths = _resolve_resolution_tokens(job["output_paths"], resolution)

    render_nodes: list[tuple[str, int, int]] = []
    if "exr" in output_paths:
        _set_write_node(
            nuke,
            nodes["write_exr"],
            output_paths["exr"],
            "exr",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_exr"], first, last))
    if "jpg" in output_paths:
        _set_write_node(
            nuke,
            nodes["write_jpg"],
            output_paths["jpg"],
            "jpeg",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_jpg"], first, last))
    if "thumbnail" in output_paths:
        _set_write_node(
            nuke,
            nodes["write_thumbnail"],
            output_paths["thumbnail"],
            "jpeg",
            studio_nuke_function,
        )
        render_nodes.append((nodes["write_thumbnail"], first, first))

    if "txt" in output_paths:
        _write_metadata_text(job, output_paths["txt"], resolution)

    nuke.scriptSaveAs(job["nuke_script_path"], overwrite=1)
    for node_name, render_first, render_last in render_nodes:
        nuke.execute(node_name, render_first, render_last)

    _write_completion_marker(job, output_paths)
    _hard_exit_after_success(0)


def _write_completion_marker(job: dict, output_paths: dict) -> None:
    marker_path = str(job.get("completion_marker_path") or "").strip()
    if not marker_path:
        return
    payload = {
        "status": "complete",
        "job_json_path": job.get("job_json_path", ""),
        "nuke_script_path": job.get("nuke_script_path", ""),
        "output_paths": output_paths,
    }
    Path(marker_path).parent.mkdir(parents=True, exist_ok=True)
    Path(marker_path).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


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


def _infer_render_resolution(nuke, nodes: dict, output_paths: dict, fallback_node) -> str:
    for output_name, node_key in (
        ("exr", "write_exr"),
        ("jpg", "write_jpg"),
        ("thumbnail", "write_thumbnail"),
    ):
        node_name = nodes.get(node_key)
        if output_name in output_paths and node_name:
            resolution = _node_format_resolution(_node(nuke, node_name))
            if resolution:
                return resolution

    resolution = _node_format_resolution(fallback_node)
    if resolution:
        return resolution
    raise RuntimeError("Could not infer render resolution from Nuke nodes.")


def _node_format_resolution(node) -> str | None:
    for candidate in _node_resolution_candidates(node):
        if candidate:
            width, height = candidate
            if width > 0 and height > 0:
                return f"{width}x{height}"
    return None


def _node_resolution_candidates(node):
    try:
        input_node = node.input(0)
    except Exception:
        input_node = None
    if input_node is not None:
        yield _format_size(input_node)

    yield _format_size(node)


def _format_size(node) -> tuple[int, int] | None:
    try:
        fmt = node.format()
        return int(fmt.width()), int(fmt.height())
    except Exception:
        return None


def _resolve_resolution_tokens(output_paths: dict, resolution: str) -> dict:
    return {
        key: str(value).replace("{Resolution_WxH}", resolution).replace("{Resolution WxH}", resolution)
        for key, value in output_paths.items()
    }


def _set_resolution_environment(resolution: str) -> None:
    os.environ["Resolution_WxH"] = resolution
    os.environ["Resolution WxH"] = resolution


def _write_metadata_text(job: dict, txt_path: str, resolution: str) -> None:
    Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
    plate = job.get("plate", {})
    frame_range = plate.get("frame_range")
    if isinstance(frame_range, dict):
        frame_range_text = f"{frame_range.get('first', '')}-{frame_range.get('last', '')}"
    else:
        frame_range_text = ""
    width, height = resolution.split("x", 1) if "x" in resolution else ("", "")
    lines = [
        f"reelname {job.get('reel', '')}",
        "",
        f"input/width {width}",
        f"input/height {height}",
        "",
        f"input/timecode {plate.get('tc_in') or ''}-{plate.get('tc_out') or ''}",
        "",
        f"framerange {frame_range_text}",
    ]
    Path(txt_path).write_text("\n".join(lines) + "\n", encoding="utf-8")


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


def _hard_exit_after_success(exit_code: int) -> None:
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(exit_code)


if __name__ == "__main__":
    _hard_exit_after_success(main())
