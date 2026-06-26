from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FrameRange:
    first: int
    last: int

    def validate(self) -> None:
        if self.first > self.last:
            raise ValueError(f"Invalid frame range: {self.first}-{self.last}")


@dataclass(frozen=True)
class PlateData:
    shot: str
    reel: str
    plate_path: str
    stmap_path: str
    colorspace: str
    frame_range: FrameRange | None = None
    tc_in: str | None = None
    tc_out: str | None = None
    width: int | None = None
    height: int | None = None
    lens_filter: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UndistJob:
    shot: str
    reel: str
    version: str
    plate_name: str
    shot_output_code: str
    resolution: str
    plate: PlateData
    nuke_template: str
    k_show: str
    studio_nuke_include_path: str
    nuke_script_path: str
    output_paths: dict[str, str]
    node_names: dict[str, str]
    job_json_path: str
    completion_marker_path: str


@dataclass(frozen=True)
class ValidationMessage:
    level: str
    message: str


@dataclass
class ValidationResult:
    messages: list[ValidationMessage] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(message.level == "ERROR" for message in self.messages)

    def add(self, level: str, message: str) -> None:
        self.messages.append(ValidationMessage(level, message))

    def print(self) -> None:
        if not self.messages:
            print("VALIDATION: OK")
            return
        for message in self.messages:
            print(f"{message.level}: {message.message}")
