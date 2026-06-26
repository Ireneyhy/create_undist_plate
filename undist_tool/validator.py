from __future__ import annotations

import re
from pathlib import Path

from .models import PlateData, ValidationResult
from .path_utils import has_plate_files, validate_stmap_name


class Validator:
    def __init__(self, config: dict):
        self.config = config

    def validate(self, plate: PlateData, outputs: list[str] | None = None) -> ValidationResult:
        outputs = outputs or []
        result = ValidationResult()
        raw_plate = str(plate.metadata.get("raw_plate_path", plate.plate_path) or "")
        raw_stmap = str(plate.metadata.get("raw_stmap_path", plate.stmap_path) or "")

        self._validate_shotgrid_value(result, "plate", raw_plate)
        self._validate_shotgrid_value(result, "stmap", raw_stmap)
        self._validate_path_text(result, "plate", plate.plate_path)
        self._validate_path_text(result, "stmap", plate.stmap_path)

        if raw_stmap:
            stmap_error = validate_stmap_name(plate.stmap_path)
            if stmap_error:
                result.add("ERROR", stmap_error)

        self._validate_plate_files(result, plate.plate_path)
        self._validate_input_path(result, "stmap", plate.stmap_path)
        self._validate_input_path(result, "nuke template", str(self.config["nuke_template"]))
        self._validate_node_names(result, outputs)
        self._validate_template_node_names(result, outputs)
        self._validate_lens_filter(result, plate)
        return result

    def _validate_lens_filter(self, result: ValidationResult, plate: PlateData) -> None:
        if not str(self.config["node_names"].get("filter_look") or ""):
            return
        if not (plate.lens_filter or "").strip():
            result.add(
                "WARNING",
                "reel has no Lens Filter (sg_lens_filter): filter-cancel look will be "
                "disabled and the plate is left as shot.",
            )

    def _validate_shotgrid_value(self, result: ValidationResult, label: str, value: str) -> None:
        if not value.strip():
            result.add("ERROR", f"{label} ShotGrid field is empty.")

    def _validate_path_text(self, result: ValidationResult, label: str, value: str) -> None:
        if not value:
            result.add("ERROR", f"{label} resolved path is empty.")
            return
        if value != value.strip():
            result.add("WARNING", f"{label} resolved path has leading or trailing whitespace.")

    def _validate_plate_files(self, result: ValidationResult, value: str) -> None:
        if not value:
            return
        if has_plate_files(value):
            return
        result.add("ERROR", f"plate has no EXR files: {value}")

    def _validate_input_path(self, result: ValidationResult, label: str, value: str) -> None:
        if not value:
            return
        exists = Path(value).exists()
        if exists:
            return
        result.add("ERROR", f"{label} does not exist: {value}")

    def _validate_node_names(self, result: ValidationResult, outputs: list[str]) -> None:
        required = ["plate_read", "stmap_read"]
        if "exr" in outputs:
            required.append("write_exr")
        if "jpg" in outputs or "jpeg" in outputs:
            required.append("write_jpg")
        if "thumbnail" in outputs or "thmb" in outputs:
            required.append("write_thumbnail")
        node_names = self.config["node_names"]
        for key in required:
            if not node_names.get(key):
                result.add("ERROR", f"Missing node_names.{key} in config.")

    def _validate_template_node_names(self, result: ValidationResult, outputs: list[str]) -> None:
        template_path = Path(str(self.config["nuke_template"]))
        if not template_path.exists():
            return

        required = ["plate_read", "stmap_read"]
        if "exr" in outputs:
            required.append("write_exr")
        if "jpg" in outputs or "jpeg" in outputs:
            required.append("write_jpg")
        if "thumbnail" in outputs or "thmb" in outputs:
            required.append("write_thumbnail")

        try:
            template_text = template_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            result.add("ERROR", f"Could not read nuke template: {template_path} ({exc})")
            return

        for key in required:
            node_name = str(self.config["node_names"].get(key) or "")
            if node_name and not _template_has_node_name(template_text, node_name):
                result.add(
                    "ERROR",
                    f"nuke template is missing node_names.{key} node: {node_name}",
                )

        retime_name = str(self.config["node_names"].get("retime") or "")
        if retime_name and not _template_has_node_name(template_text, retime_name):
            result.add(
                "ERROR",
                f"nuke template is missing node_names.retime node: {retime_name}",
            )

        filter_look_name = str(self.config["node_names"].get("filter_look") or "")
        if filter_look_name and not _template_has_node_name(template_text, filter_look_name):
            result.add(
                "ERROR",
                f"nuke template is missing node_names.filter_look node: {filter_look_name}",
            )


def _template_has_node_name(template_text: str, node_name: str) -> bool:
    pattern = rf"(?m)^\s*name\s+{re.escape(node_name)}\s*$"
    return re.search(pattern, template_text) is not None
