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
    clean_path_text,
    ensure_pipeline_api_modules_path,
    infer_sequence_frame_range,
    infer_sequence_timecode_range,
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
        self.project: dict[str, Any] | None = None
        self.sgf = self._connect()

    def _connect(self):
        modules_path = ensure_pipeline_api_modules_path(self.config)
        try:
            shotgun_function = self._import_shotgun_function()
        except ImportError as exc:
            shotgun_function = self._import_shotgun_function_from_path(modules_path, exc)

        project = self._resolve_project(shotgun_function)
        self.project = project
        return shotgun_function

    def _resolve_project(self, shotgun_function):
        sg_project_name = os.getenv("K_PRJ_CODE", "").strip()

        if not sg_project_name:
            raise ValueError("K_PRJ_CODE is not set")

        try:
            sg, project, _project_id = shotgun_function.get_project(PRJ_CODE=sg_project_name)
        except TypeError as exc:
            raise ValueError(f"Invalid project name: {sg_project_name}") from exc
        if sg is not None and project is not None:
            return project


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

    def list_sequences(self) -> list[dict[str, Any]]:
        sequences = self.sgf.get_sequence_list_with_filter([])
        return sorted(sequences, key=lambda item: str(item.get("code") or item.get("name") or ""))

    def list_shots(self, sequence: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        filters = []
        if sequence is not None:
            filters.append(["sg_sequence", "is", sequence])
        shots = self.sgf.get_shot_list_with_filter(filters)
        for shot in shots:
            shot["_sequence_code"] = self._entity_code(shot.get("sg_sequence"))
        return sorted(
            shots,
            key=lambda item: (str(item.get("_sequence_code") or ""), str(item.get("code") or "")),
        )

    def _entity_code(self, value: Any) -> str:
        if isinstance(value, dict):
            return str(value.get("code") or value.get("name") or "")
        return str(value or "")

    def get_reels_for_shot(self, shot: str) -> list[dict[str, Any]]:
        shot_data = self.sgf.get_shot_data_by_name(shot)
        if shot_data is None:
            raise ValueError(f"FlowPT shot not found: {shot}")

        reels = self._find_reels(shot_data)
        for reel in reels:
            reel["_resolved_plate_path"] = self._resolve_plate_field(reel)
            reel["_resolved_stmap_path"] = self._resolve_stmap_field(reel)
        return reels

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

    def _resolve_plate_field(self, reel_data: dict[str, Any]) -> str:
        return resolve_plate_path(reel_data.get(self.plate_path_field), self.config)

    def _resolve_stmap_field(self, reel_data: dict[str, Any]) -> str:
        return resolve_stmap_value(reel_data.get(self.stmap_field), self.config)

    def _raw_field_text(self, reel_data: dict[str, Any], field: str) -> str:
        value = reel_data.get(field)
        if isinstance(value, dict):
            for key in (
                "local_path",
                "local_path_linux",
                "local_path_windows",
                "local_path_mac",
                "content",
                "url",
                "name",
            ):
                if value.get(key):
                    return clean_path_text(str(value[key]))
            return ""
        return clean_path_text(str(value)) if value is not None else ""

    def _to_plate_data(self, shot_data: dict[str, Any], reel_data: dict[str, Any]) -> PlateData:
        resolved_plate_path = self._resolve_plate_field(reel_data)
        resolved_stmap_path = self._resolve_stmap_field(reel_data)
        raw_plate_path = self._raw_field_text(reel_data, self.plate_path_field)
        raw_stmap_path = self._raw_field_text(reel_data, self.stmap_field)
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
            colorspace=str(self.config["plate_colorspace"]),
            frame_range=frame_range,
            tc_in=tc_in,
            tc_out=tc_out,
            metadata={
                "shot_id": shot_data.get("id"),
                "reel_id": reel_data.get("id"),
                "plate_path_field": self.plate_path_field,
                "stmap_field": self.stmap_field,
                "raw_plate_path": raw_plate_path,
                "raw_stmap_path": raw_stmap_path,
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
