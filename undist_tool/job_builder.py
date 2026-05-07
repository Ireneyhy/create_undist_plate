from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from .models import PlateData, UndistJob
from .path_utils import derive_plate_name


RESOLUTION_TOKEN = "{Resolution_WxH}"


class JobBuilder:
    def __init__(self, config: dict):
        self.config = config

    def build(self, plate_data: PlateData, version: str | None, outputs: list[str]) -> UndistJob:
        output_root = Path(self.config["output_root"])
        shot_dir = plate_data.shot
        plate_name = derive_plate_name(plate_data.plate_path)
        resolution = RESOLUTION_TOKEN
        resolved_version = version or self._next_version(output_root, shot_dir, plate_name)

        output_paths: dict[str, str] = {}
        if "exr" in outputs:
            output_paths["exr"] = str(
                output_root
                / shot_dir
                / "EXR"
                / f"{plate_name}_undist_{resolved_version}"
                / resolution
                / f"{plate_name}_undist_{resolved_version}.%08d.exr"
            )
        if "jpg" in outputs or "jpeg" in outputs:
            output_paths["jpg"] = str(
                output_root
                / shot_dir
                / "JPEG"
                / f"{plate_name}_undist_{resolved_version}"
                / resolution
                / f"{plate_name}_undist_{resolved_version}.%08d.jpg"
            )
        if "thumbnail" in outputs or "thmb" in outputs:
            output_paths["thumbnail"] = str(output_root / shot_dir / "Thmb" / f"{plate_name}_thmb.jpg")
        if "txt" in outputs or "text" in outputs:
            output_paths["txt"] = str(output_root / shot_dir / f"{plate_name}_undist_{resolved_version}.txt")

        nk_path = output_root / "nk" / f"{plate_data.shot}_{plate_name}_undist_{resolved_version}.nk"
        job_json_path = (
            Path(self.config.get("_tool_root", "."))
            / "_logs"
            / f"{shot_dir}_{plate_name}_undist_{resolved_version}.job.json"
        )
        completion_marker_path = job_json_path.with_suffix(".done.json")

        return UndistJob(
            shot=plate_data.shot,
            reel=plate_data.reel,
            version=resolved_version,
            plate_name=plate_name,
            shot_output_code=shot_dir,
            resolution=resolution,
            plate=plate_data,
            nuke_template=str(self.config["nuke_template"]),
            k_show=str(self.config["k_show"]),
            studio_nuke_include_path=str(self.config["studio_nuke_include_path"]),
            nuke_script_path=str(nk_path),
            output_paths=output_paths,
            node_names=dict(self.config["node_names"]),
            job_json_path=str(job_json_path),
            completion_marker_path=str(completion_marker_path),
        )

    def write_job(self, job: UndistJob) -> Path:
        path = Path(job.job_json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        Path(job.nuke_script_path).parent.mkdir(parents=True, exist_ok=True)
        self._write_metadata_text(job)

        path.write_text(
            json.dumps(asdict(job), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(f"JOB: {path}")
        return path

    def _next_version(self, output_root: Path, shot_dir: str, plate_name: str) -> str:
        exr_root = output_root / shot_dir / "EXR"
        pattern = re.compile(rf"^{re.escape(plate_name)}_undist_v(\d{{3}})$")
        max_version = 0
        if exr_root.exists():
            for child in exr_root.iterdir():
                match = pattern.match(child.name)
                if match:
                    max_version = max(max_version, int(match.group(1)))
        return f"v{max_version + 1:03d}"

    def _write_metadata_text(self, job: UndistJob) -> None:
        txt_path = job.output_paths.get("txt")
        if not txt_path:
            return
        Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
        plate = job.plate
        frame_range = (
            f"{plate.frame_range.first}-{plate.frame_range.last}"
            if plate.frame_range
            else ""
        )
        lines = [
            f"reelname {job.reel}",
            "",
            f"input/width {plate.width or ''}",
            f"input/height {plate.height or ''}",
            "",
            f"input/timecode {plate.tc_in or ''}-{plate.tc_out or ''}",
            "",
            f"framerange {frame_range}",
        ]
        Path(txt_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
