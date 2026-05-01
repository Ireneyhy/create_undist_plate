from __future__ import annotations

from contextlib import contextmanager
import importlib
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

from .models import FrameRange, PlateData
from .path_utils import (
    ensure_pipeline_api_modules_path,
    infer_exr_resolution,
    infer_sequence_frame_range,
    infer_sequence_timecode_range,
    normalize_path,
    resolve_plate_path,
    resolve_stmap_value,
)


class ShotgunFunctionFlowPTClient:
    """FlowPT/ShotGrid adapter using the studio shotgun_function module."""

    def __init__(self, config: dict):
        self.config = config
        self.flowpt_config = dict(config["flowpt"])
        self.plate_path_field = self.flowpt_config["reel_plate_path_field"]
        self.stmap_field = self.flowpt_config["reel_stmap_field"]
        self.link_field = self.flowpt_config["reel_shot_link_field"]
        self.sgf = self._connect()

    def _connect(self):
        modules_path = ensure_pipeline_api_modules_path(self.config)
        try:
            shotgun_function = self._import_shotgun_function()
        except ImportError as exc:
            shotgun_function = self._import_shotgun_function_from_path(modules_path, exc)

        project_code = (
            self.flowpt_config.get("project_code")
            or os.getenv("PRJ_CODE")
            or os.getenv("K_PRJ_CODE")
        )
        if not project_code:
            raise ValueError("Set flowpt.project_code, PRJ_CODE, or K_PRJ_CODE.")

        sg, project, _project_id = shotgun_function.get_project(PRJ_CODE=project_code)
        if sg is None or project is None:
            raise ValueError(f"FlowPT project not found: {project_code}")
        return shotgun_function

    def _import_shotgun_function(self):
        with _without_shotgun_function_auto_init():
            return importlib.import_module("shotgun_function")

    def _import_shotgun_function_from_path(self, modules_path: str, original_exc: ImportError):
        if not modules_path:
            raise ImportError(
                "Could not import shotgun_function. K_PIPELINE_API_MODULES_PATH is not set."
            ) from original_exc

        package_init = Path(modules_path) / "shotgun_function" / "__init__.py"
        if not package_init.exists():
            raise ImportError(
                f"Could not import shotgun_function. Missing package at {package_init}. "
                f"Original error: {original_exc}"
            ) from original_exc

        module_name = "shotgun_function"
        spec = importlib.util.spec_from_file_location(
            module_name,
            package_init,
            submodule_search_locations=[str(package_init.parent)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not load shotgun_function spec from {package_init}.") from original_exc

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            with _without_shotgun_function_auto_init():
                spec.loader.exec_module(module)
        except ImportError as exc:
            raise ImportError(
                f"Could not import shotgun_function from {package_init}. Import dependency failed: {exc}"
            ) from exc
        return module

    def get_plate_data(self, shot: str, reel: str | None = None) -> PlateData:
        shot_data = self.sgf.get_shot_data_by_name(shot)
        if shot_data is None:
            raise ValueError(f"FlowPT shot not found: {shot}")

        reels = self._find_reels(shot_data)
        if not reels:
            raise ValueError(f"No FlowPT reels found for shot: {shot}")

        selected = self._select_reel(reels, reel)
        return self._to_plate_data(shot_data, selected)

    def _find_reels(self, shot_data: dict[str, Any]) -> list[dict[str, Any]]:
        fields = [
            "id", "code",
            self.plate_path_field, self.stmap_field, self.link_field,
        ]
        linked = shot_data.get("sg_reels") or shot_data.get("reel") or []
        if isinstance(linked, dict):
            linked = [linked]
        if linked:
            ids = [r["id"] for r in linked if r.get("id")]
            if ids:
                return self.sgf._client._find("Reel", [["id", "in", ids]], fields)
        return self.sgf._client._find("Reel", [[self.link_field, "name_is", shot_data["code"]]], fields)

    def _select_reel(self, reels: list[dict[str, Any]], reel: str | None) -> dict[str, Any]:
        if reel:
            for item in reels:
                if item.get("code") == reel:
                    return item
            raise ValueError(f"Reel {reel} was not found.")
        for item in reels:
            if item.get(self.plate_path_field) and item.get(self.stmap_field):
                return item
        return reels[0]

    def _to_plate_data(self, shot_data: dict[str, Any], reel_data: dict[str, Any]) -> PlateData:
        plate_path = reel_data.get(self.plate_path_field)
        stmap = reel_data.get(self.stmap_field)
        resolved_plate_path = resolve_plate_path(str(plate_path or ""), self.config)
        resolved_stmap_path = resolve_stmap_value(str(stmap or ""), self.config)
        stmap_resolution = infer_exr_resolution(resolved_stmap_path)
        width = stmap_resolution[0] if stmap_resolution else None
        height = stmap_resolution[1] if stmap_resolution else None
        source_frame_range = infer_sequence_frame_range(resolved_plate_path)
        source_timecode_range = infer_sequence_timecode_range(resolved_plate_path)
        frame_range = FrameRange(*source_frame_range) if source_frame_range else None
        tc_in = source_timecode_range[0] if source_timecode_range else None
        tc_out = source_timecode_range[1] if source_timecode_range else None

        return PlateData(
            shot=shot_data["code"],
            reel=reel_data.get("code") or "main",
            plate_path=resolved_plate_path,
            stmap_path=resolved_stmap_path,
            colorspace=self.flowpt_config.get("plate_colorspace") or self.config["default_colorspace"],
            frame_range=frame_range,
            tc_in=tc_in,
            tc_out=tc_out,
            width=width,
            height=height,
            metadata={
                "shot_id": shot_data.get("id"),
                "reel_id": reel_data.get("id"),
            },
        )


@contextmanager
def _without_shotgun_function_auto_init():
    saved = {key: os.environ.get(key) for key in ("PRJ_CODE", "K_PRJ_CODE")}
    try:
        for key in saved:
            os.environ.pop(key, None)
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
