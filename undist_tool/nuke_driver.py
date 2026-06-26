from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


# Frame-number padding declared in a template Write node's file knob, e.g.
# ".../name_undist_v{###}.{########}.exr". Anchored at the end so the leading
# version token ({###}) is never mistaken for the frame token. Matches the hash
# form ({####}/####) and the printf form (%08d), with or without braces.
TEMPLATE_FRAME_HASH_RE = re.compile(r"(#+)\}?\.[A-Za-z0-9]+$")
TEMPLATE_FRAME_PRINTF_RE = re.compile(r"%0(\d+)d\}?\.[A-Za-z0-9]+$")
# Frame token in the YAML-built output path that gets repadded to match.
OUTPUT_FRAME_TOKEN_RE = re.compile(r"%0\d+d")

# Fallback first frame of the renumbered undist output when the template's retime
# node (node_names.retime) does not itself specify an output.first. The artist
# sets the start frame on the retime node in the template (e.g. 1 or 1001); the
# driver honours that and only uses this default when the node carries no usable
# value. The plate's native range is mapped 1:1 (speed 1) onto
# [start, start + span].
RETIME_OUTPUT_START_FRAME = 1001

# Canonical "no lens filter" value for the OCIOLookTransform FILTER context. The
# OCIO config ships luts/filter/NOLOOK.clf (an identity) and declares
# `environment: FILTER: NOLOOK`, so a reel with no Lens Filter resolves to a
# harmless no-op. An empty value1 instead yields filter/.clf, which does not
# exist and aborts the render (the template's disable expression does not catch
# it), so the driver substitutes NOLOOK rather than leaving value1 blank.
NO_FILTER_LOOK = "NOLOOK"


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare or execute one undistortion job inside Nuke.")
    parser.add_argument("--job-json", required=True)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()

    job_path = Path(args.job_json)
    job = json.loads(job_path.read_text(encoding="utf-8"))
    if args.prepare_only:
        prepare_job(job, job_path)
    else:
        execute_job(job)
    return 0


def prepare_job(job: dict, job_path: Path | None = None) -> None:
    import nuke  # type: ignore

    output_paths, first, last = _prepare_scene(nuke, job, render_sidecars=True)
    if job_path is not None:
        _write_prepared_job_json(job_path, job, output_paths, first, last)
    _write_completion_marker(job, output_paths, status="prepared")
    _hard_exit_after_success(0)


def execute_job(job: dict) -> None:
    import nuke  # type: ignore

    output_paths, first, last = _prepare_scene(nuke, job, render_sidecars=True)
    for node_name in _sequence_write_nodes(job):
        nuke.execute(node_name, first, last)

    _write_completion_marker(job, output_paths, status="complete")
    _hard_exit_after_success(0)


def _prepare_scene(nuke, job: dict, render_sidecars: bool) -> tuple[dict, int, int]:
    studio_nuke_function = _load_studio_nuke_function(job)
    _set_template_environment(job, studio_nuke_function)

    plate = job["plate"]
    nodes = job["node_names"]

    nuke.scriptOpen(job["nuke_template"])
    _apply_ocio_config(nuke)

    plate_node = _set_read_node(
        nuke,
        nodes["plate_read"],
        plate["plate_path"],
        colorspace=plate.get("colorspace"),
        frame_range=_plate_frame_range(plate),
    )
    plate_first = int(plate_node["first"].value())
    plate_last = int(plate_node["last"].value())

    first, last = _configure_output_range(nuke, nodes, plate_first, plate_last)
    nuke.root()["first_frame"].setValue(first)
    nuke.root()["last_frame"].setValue(last)

    _set_read_node(nuke, nodes["stmap_read"], plate["stmap_path"])
    _configure_filter_look(nuke, nodes, plate)
    resolution = _infer_render_resolution(nuke, nodes, job["output_paths"], plate_node)
    job["resolution"] = resolution
    _set_resolution_environment(resolution)
    output_paths = _resolve_resolution_tokens(job["output_paths"], resolution)
    output_paths = _apply_template_frame_padding(nuke, nodes, output_paths)
    job["output_paths"] = output_paths
    job["render_frame_range"] = {"first": first, "last": last}
    job["render_write_nodes"] = _sequence_write_nodes(job)

    if "exr" in output_paths:
        _set_write_node(nuke, nodes["write_exr"], output_paths["exr"], "exr", studio_nuke_function)
    if "jpg" in output_paths:
        _set_write_node(nuke, nodes["write_jpg"], output_paths["jpg"], "jpeg", studio_nuke_function)
    if "thumbnail" in output_paths:
        _set_write_node(
            nuke,
            nodes["write_thumbnail"],
            output_paths["thumbnail"],
            "jpeg",
            studio_nuke_function,
        )

    if "txt" in output_paths:
        _write_metadata_text(job, output_paths["txt"], resolution, first, last)
    if render_sidecars and "thumbnail" in output_paths:
        nuke.execute(nodes["write_thumbnail"], first, first)

    nuke.scriptSaveAs(job["nuke_script_path"], overwrite=1)
    return output_paths, first, last


def _write_prepared_job_json(job_path: Path, job: dict, output_paths: dict, first: int, last: int) -> None:
    job["output_paths"] = output_paths
    job["render_frame_range"] = {"first": first, "last": last}
    job["render_write_nodes"] = _sequence_write_nodes(job)
    job_path.write_text(json.dumps(job, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_completion_marker(job: dict, output_paths: dict, status: str) -> None:
    marker_path = str(job.get("completion_marker_path") or "").strip()
    if not marker_path:
        return
    payload = {
        "status": status,
        "job_json_path": job.get("job_json_path", ""),
        "nuke_script_path": job.get("nuke_script_path", ""),
        "output_paths": output_paths,
    }
    Path(marker_path).parent.mkdir(parents=True, exist_ok=True)
    Path(marker_path).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _sequence_write_nodes(job: dict) -> list[str]:
    nodes = job.get("node_names", {})
    output_paths = job.get("output_paths", {})
    write_nodes = []
    if "exr" in output_paths and nodes.get("write_exr"):
        write_nodes.append(str(nodes["write_exr"]))
    if "jpg" in output_paths and nodes.get("write_jpg"):
        write_nodes.append(str(nodes["write_jpg"]))
    return write_nodes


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


def _configure_output_range(nuke, nodes: dict, plate_first: int, plate_last: int) -> tuple[int, int]:
    """Return the frame range to render the downstream Write nodes over.

    When the template carries a retime node (node_names.retime), the plate's
    native range is renumbered 1:1 (speed 1) onto a range whose start frame is
    taken from the retime node's own output.first (so the artist controls whether
    the plate begins at 1, 1001, ...); RETIME_OUTPUT_START_FRAME is only the
    fallback when the node carries no usable value. The Write nodes (which pull
    their in/out from the retime) are rendered over that output range. Without a
    retime node the native plate range is rendered unchanged."""
    retime_name = str(nodes.get("retime") or "").strip()
    if not retime_name:
        return plate_first, plate_last

    node = nuke.toNode(retime_name)
    if node is None:
        raise RuntimeError(f"Nuke template is missing configured retime node: {retime_name}")

    out_first = _retime_output_start(node)
    out_last = out_first + (plate_last - plate_first)
    _set_retime_knob(node, "input.first", plate_first)
    _set_retime_knob(node, "input.last", plate_last)
    _set_retime_knob(node, "output.first", out_first, lock="output.first_lock")
    _set_retime_knob(node, "output.last", out_last)
    return out_first, out_last


def _retime_output_start(node) -> int:
    """Return the start frame for the renumbered output.

    Honour the output.first the artist set on the retime node in the template;
    fall back to RETIME_OUTPUT_START_FRAME only when the knob is absent or holds
    a non-positive/unreadable value (e.g. a default of 0)."""
    if "output.first" in node.knobs():
        try:
            value = int(node["output.first"].value())
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return RETIME_OUTPUT_START_FRAME


def _apply_ocio_config(nuke) -> None:
    """Bake the launcher's OCIO config (the OCIO env var) into the Root node.

    The template Root pins a custom OCIO config (OCIO_config=custom,
    customOCIOConfigPath=...) which overrides the OCIO environment variable, so a
    stale pinned path silently wins over the SG->launcher->tool config and looks
    like 'FILTER' go missing. The OCIO env var is the source of truth the UI
    displays, so rewrite the Root to use it; baking the absolute path also means
    the render no longer depends on the OCIO env var surviving to the Deadline
    worker. Without an OCIO env var the template's own setting is left intact."""
    ocio_path = os.getenv("OCIO", "").strip()
    if not ocio_path:
        return
    root = nuke.root()
    knobs = root.knobs()
    if "colorManagement" in knobs:
        root["colorManagement"].setValue("OCIO")
    if "OCIO_config" in knobs:
        root["OCIO_config"].setValue("custom")
    if "customOCIOConfigPath" in knobs:
        root["customOCIOConfigPath"].setValue(ocio_path)
    print(f">>> OCIO config: {ocio_path}")


def _configure_filter_look(nuke, nodes: dict, plate: dict) -> None:
    """Feed the reel's Lens Filter into the filter-cancel OCIOLookTransform.

    The template node (node_names.filter_look) cancels the on-set lens filter to
    neutralise the plate. Its OCIO 'FILTER' look resolves filter/${FILTER}.clf via
    the Context variable on key1/value1, so the driver only needs to write the
    clf basename into value1 (key1 stays 'FILTER'). When the reel has no Lens
    Filter the driver writes NOLOOK (filter/NOLOOK.clf is the config's identity)
    rather than leaving value1 blank, which would resolve to filter/.clf and abort
    the render. NOLOOK leaves the plate as shot."""
    look_name = str(nodes.get("filter_look") or "").strip()
    if not look_name:
        return
    node = nuke.toNode(look_name)
    if node is None:
        raise RuntimeError(f"Nuke template is missing configured filter look node: {look_name}")

    filter_value = str(plate.get("lens_filter") or "").strip() or NO_FILTER_LOOK
    if "key1" in node.knobs():
        node["key1"].setValue("FILTER")
    if "value1" in node.knobs():
        node["value1"].setValue(filter_value)
    print(f">>> filter look {look_name}: value1={filter_value}")


def _set_retime_knob(node, knob_name: str, value: int, lock: str | None = None) -> None:
    if knob_name in node.knobs():
        node[knob_name].setValue(int(value))
    if lock and lock in node.knobs():
        node[lock].setValue(True)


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


def _apply_template_frame_padding(nuke, nodes: dict, output_paths: dict) -> dict:
    """Override the frame-number padding of the sequence outputs with the width
    declared in the matching template Write node. The YAML output_templates
    padding (e.g. %08d) is kept as the fallback when the template Write node
    declares no frame token."""
    resolved = dict(output_paths)
    for output_key, node_key in (("exr", "write_exr"), ("jpg", "write_jpg")):
        if output_key not in resolved:
            continue
        node_name = nodes.get(node_key)
        if not node_name:
            continue
        width = _template_frame_padding(_node(nuke, node_name))
        if width:
            resolved[output_key] = OUTPUT_FRAME_TOKEN_RE.sub(f"%0{width}d", str(resolved[output_key]))
    return resolved


def _template_frame_padding(node) -> int | None:
    if "file" not in node.knobs():
        return None
    current = str(node["file"].value() or "")
    hash_match = TEMPLATE_FRAME_HASH_RE.search(current)
    if hash_match:
        return len(hash_match.group(1))
    printf_match = TEMPLATE_FRAME_PRINTF_RE.search(current)
    if printf_match:
        return int(printf_match.group(1))
    return None


def _set_resolution_environment(resolution: str) -> None:
    os.environ["Resolution_WxH"] = resolution
    os.environ["Resolution WxH"] = resolution


def _write_metadata_text(
    job: dict, txt_path: str, resolution: str, render_first: int, render_last: int
) -> None:
    Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
    plate = job.get("plate", {})
    width, height = resolution.split("x", 1) if "x" in resolution else ("", "")
    lines = [
        f"reelname {job.get('reel', '')}",
        "",
        f"input/width {width}",
        f"input/height {height}",
        "",
        f"input/timecode {plate.get('tc_in') or ''}-{plate.get('tc_out') or ''}",
        "",
        f"framerange {render_first}-{render_last}",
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
