from __future__ import annotations

from contextlib import contextmanager
import importlib
import importlib.util
import os
import re
import ssl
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


def preload_shotgun_function(config: dict) -> None:
    modules_path = ensure_pipeline_api_modules_path(config)
    _drop_mismatched_shotgun_function_module(modules_path)
    with _without_shotgun_function_auto_init():
        importlib.import_module("shotgun_function")


class ShotgunFunctionFlowPTClient:
    """FlowPT/ShotGrid adapter using the studio shotgun_function module."""

    def __init__(self, config: dict):
        self.config = config
        self.flowpt_config = dict(config["flowpt"])
        self.plate_path_field = self.flowpt_config["reel_plate_path_field"]
        self.camera_field = self.flowpt_config.get("reel_camera_field", "sg_camera")
        self.lens_field = (
            self.flowpt_config.get("reel_lens_field")
            or self.flowpt_config.get("reel_lens_serial_field")
            or "sg_lens_serial_link"
        )
        self.focal_length_field = self.flowpt_config.get("reel_focal_length_field", "sg_focal_length")
        self.lens_name_field = self.flowpt_config.get("lens_lens_name_field", "sg_lens_name")
        self.lens_serial_field = self.flowpt_config.get("lens_serial_field", "sg_lens_serial")
        self.lens_filter_field = self.flowpt_config.get("reel_lens_filter_field", "sg_lens_filter")
        self.stmap_field = "_derived_stmap_source"
        self.link_field = self.flowpt_config["reel_shot_link_field"]
        self.project: dict[str, Any] | None = None
        self.sgf = self._connect()

    def _connect(self):
        modules_path = ensure_pipeline_api_modules_path(self.config)
        self._drop_mismatched_shotgun_function(modules_path)
        try:
            shotgun_function = self._import_shotgun_function()
        except ImportError as exc:
            shotgun_function = self._import_shotgun_function_from_path(modules_path, exc)

        self._normalize_shotgrid_url(shotgun_function)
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
        except Exception as exc:
            self._raise_shotgrid_connection_error(exc, shotgun_function)
        if sg is not None and project is not None:
            return project

    def _normalize_shotgrid_url(self, shotgun_function) -> None:
        url = str(
            os.getenv("K_SHOTGUN_URL")
            or os.getenv("SHOTGUN_URL")
            or getattr(shotgun_function, "SHOTGUN_URL", "")
        ).strip()
        if not url:
            return
        normalized = url
        if normalized.startswith("http://") and "shotgrid.autodesk.com" in normalized:
            normalized = "https://" + normalized[len("http://"):]
        if normalized == url:
            return
        os.environ["SHOTGUN_URL"] = normalized
        if os.getenv("K_SHOTGUN_URL"):
            os.environ["K_SHOTGUN_URL"] = normalized
        try:
            shotgun_function.SHOTGUN_URL = normalized
        except Exception:
            pass

    def _raise_shotgrid_connection_error(self, exc: Exception, shotgun_function) -> None:
        if not self._is_ssl_wrong_version_error(exc):
            raise exc
        url = str(os.getenv("SHOTGUN_URL") or getattr(shotgun_function, "SHOTGUN_URL", "") or "").strip()
        proxy_names = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
        proxies = [name for name in proxy_names if os.getenv(name)]
        proxy_hint = ", ".join(proxies) if proxies else "none detected"
        raise ConnectionError(
            "ShotGrid SSL接続に失敗しました: wrong SSL version number. "
            "SHOTGUN_URL/K_SHOTGUN_URL が https:// のShotGrid URLか確認してください。"
            "また HTTPS_PROXY/HTTP_PROXY が不正なURLを指していないか確認してください。 "
            f"URL: {url or 'unknown'}. Proxy env: {proxy_hint}."
        ) from exc

    def _is_ssl_wrong_version_error(self, exc: Exception) -> bool:
        if "WRONG_VERSION_NUMBER" in str(exc).upper() or "WRONG VERSION NUMBER" in str(exc).upper():
            return True
        current: BaseException | None = exc
        while current is not None:
            if isinstance(current, ssl.SSLError):
                ssl_text = str(current).upper()
                if "WRONG_VERSION_NUMBER" in ssl_text or "WRONG VERSION NUMBER" in ssl_text:
                    return True
            current = current.__cause__ or current.__context__
        return False

    def _drop_mismatched_shotgun_function(self, modules_path: str) -> None:
        _drop_mismatched_shotgun_function_module(modules_path)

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

    def get_reels_for_shot(self, shot: str | dict[str, Any]) -> list[dict[str, Any]]:
        shot_data = self._resolve_shot_data(shot)
        reels = self._find_reels(shot_data)
        for reel in reels:
            reel["_resolved_plate_path"] = self._resolve_plate_field(reel)
            reel[self.stmap_field] = self._derive_stmap_filename(reel)
            reel["_resolved_stmap_path"] = self._resolve_stmap_field(reel)
        return reels

    def _resolve_shot_data(self, shot: str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(shot, dict):
            shot_id = shot.get("id")
            if shot_id and hasattr(self.sgf, "get_shot_data_by_id"):
                shot_data = self.sgf.get_shot_data_by_id(shot_id)
                if shot_data is not None:
                    return shot_data
            if shot.get("code"):
                return shot
            raise ValueError("FlowPT shot data is missing code/id.")

        shot_data = self.sgf.get_shot_data_by_name(shot)
        if shot_data is None:
            raise ValueError(f"FlowPT shot not found: {shot}")
        return shot_data

    def _find_reels(self, shot_data: dict[str, Any]) -> list[dict[str, Any]]:
        fields = [
            "id", "code",
            self.plate_path_field,
            self.camera_field,
            self.lens_field,
            self.focal_length_field,
            self.lens_filter_field,
            self.link_field,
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
            if item.get(self.plate_path_field) and self._derive_stmap_filename(item):
                return item
        return reels[0]

    def _resolve_plate_field(self, reel_data: dict[str, Any]) -> str:
        return resolve_plate_path(reel_data.get(self.plate_path_field), self.config)

    def _resolve_stmap_field(self, reel_data: dict[str, Any]) -> str:
        return resolve_stmap_value(self._derive_stmap_filename(reel_data), self.config)

    def _derive_stmap_filename(self, reel_data: dict[str, Any]) -> str:
        camera_name = self._first_entity_name(reel_data.get(self.camera_field))
        lens_name = self._lens_entity_lens_name(reel_data.get(self.lens_field))
        focal = self._focal_length_integer(reel_data.get(self.focal_length_field))
        if not camera_name or not lens_name or focal is None:
            return ""
        camera_name = self._sanitize_stmap_part(camera_name)
        lens_name = self._sanitize_stmap_part(lens_name)
        return f"{camera_name}_{lens_name}_{focal}mm.exr"

    def _first_entity(self, value: Any) -> dict[str, Any] | None:
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    return item
            return None
        return value if isinstance(value, dict) else None

    def _first_entity_name(self, value: Any) -> str:
        entity = self._first_entity(value)
        if entity:
            return str(entity.get("name") or entity.get("code") or "").strip()
        return str(value or "").strip()

    def _lens_entity_lens_name(self, value: Any) -> str:
        entity = self._first_entity(value)
        if not entity:
            return ""
        direct_name = str(entity.get(self.lens_name_field) or "").strip()
        if direct_name:
            return direct_name
        fetched = self._fetch_linked_entity(entity, ["id", "code", "name", self.lens_name_field, self.lens_serial_field])
        if fetched:
            return str(fetched.get(self.lens_name_field) or "").strip()
        return ""

    def _fetch_linked_entity(self, entity: dict[str, Any], fields: list[str]) -> dict[str, Any] | None:
        entity_type = str(entity.get("type") or entity.get("entity_type") or "")
        entity_id = entity.get("id")
        if not entity_type or not entity_id:
            return None
        try:
            matches = self.sgf._client._find(entity_type, [["id", "is", entity_id]], fields)
        except Exception:
            return None
        return matches[0] if matches else None

    def _focal_length_integer(self, value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return None

    def _sanitize_stmap_part(self, value: str) -> str:
        return re.sub(r"\s+", "", clean_path_text(value))

    def _lens_filter_text(self, reel_data: dict[str, Any]) -> str:
        """Return the Lens Filter clf basename for the OCIOLookTransform context.

        The OCIO 'FILTER' look resolves filter/${FILTER}.clf via search_path, so
        the context value must be the bare basename with no path and no .clf
        suffix; strip a stray extension if the FlowPT field carries one."""
        value = reel_data.get(self.lens_filter_field)
        if isinstance(value, list):
            value = next((item for item in value if item), None)
        if isinstance(value, dict):
            text = str(value.get("name") or value.get("code") or value.get("content") or "")
        else:
            text = str(value) if value is not None else ""
        text = clean_path_text(text).replace("\\", "/").rsplit("/", 1)[-1]
        if text.lower().endswith(".clf"):
            text = text[: -len(".clf")]
        return text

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
        raw_stmap_path = self._derive_stmap_filename(reel_data)
        reel_data[self.stmap_field] = raw_stmap_path
        resolved_stmap_path = self._resolve_stmap_field(reel_data)
        raw_plate_path = self._raw_field_text(reel_data, self.plate_path_field)
        source_frame_range = infer_sequence_frame_range(resolved_plate_path)
        source_timecode_range = infer_sequence_timecode_range(resolved_plate_path)
        frame_range = FrameRange(*source_frame_range) if source_frame_range else None
        tc_in = source_timecode_range[0] if source_timecode_range else None
        tc_out = source_timecode_range[1] if source_timecode_range else None
        lens_filter = self._lens_filter_text(reel_data)

        return PlateData(
            shot=shot_data["code"],
            reel=reel_data.get("code") or "main",
            plate_path=resolved_plate_path,
            stmap_path=resolved_stmap_path,
            colorspace=str(self.config["plate_colorspace"]),
            frame_range=frame_range,
            tc_in=tc_in,
            tc_out=tc_out,
            lens_filter=lens_filter or None,
            metadata={
                "shot_id": shot_data.get("id"),
                "reel_id": reel_data.get("id"),
                "plate_path_field": self.plate_path_field,
                "stmap_field": self.stmap_field,
                "stmap_source": "derived_from_camera_lens_focal_length",
                "camera_field": self.camera_field,
                "lens_field": self.lens_field,
                "focal_length_field": self.focal_length_field,
                "lens_name_field": self.lens_name_field,
                "lens_serial_field": self.lens_serial_field,
                "lens_filter_field": self.lens_filter_field,
                "raw_plate_path": raw_plate_path,
                "raw_stmap_path": raw_stmap_path,
            },
        )


def _drop_mismatched_shotgun_function_module(modules_path: str) -> None:
    loaded = sys.modules.get("shotgun_function")
    loaded_file = Path(str(getattr(loaded, "__file__", ""))).resolve() if loaded else None
    expected_root = Path(modules_path).resolve()
    if loaded_file and expected_root not in loaded_file.parents:
        sys.modules.pop("shotgun_function", None)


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
