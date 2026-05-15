from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .deadline_utils import deadline_command_path, resolve_nuke_executable_from_deadline


@dataclass(frozen=True)
class RunResult:
    returncode: int
    command: list[str]


@dataclass(frozen=True)
class DeadlineSubmitResult:
    returncode: int
    command: list[str]
    output: str
    job_id: str | None = None


class NukeRunner:
    def __init__(self, config: dict):
        self.config = config

    def run(self, job_json: Path) -> RunResult:
        prepare_result = self.prepare_scene(job_json)
        if prepare_result.returncode != 0:
            return prepare_result

        job = self._read_job(job_json)
        write_nodes = _sequence_write_nodes(job)
        if not write_nodes:
            return prepare_result

        command = self._nuke_scene_render_command(job, write_nodes)
        print("COMMAND:", " ".join(command))
        completed = subprocess.run(command, check=False)
        return RunResult(completed.returncode, command)

    def prepare_scene(self, job_json: Path) -> RunResult:
        command = self._nuke_prepare_command(job_json)
        print("PREPARE:", " ".join(command))

        nuke_executable = command[0]
        if not self._is_executable_available(nuke_executable):
            raise FileNotFoundError(
                f"Nuke executable not found: {nuke_executable}. Update the selected show config."
            )

        completed = subprocess.run(command, check=False)
        returncode = completed.returncode
        if returncode != 0 and self._job_marker_status(job_json) in {"prepared", "complete"}:
            print(
                f"WARNING: Nuke exited with {returncode} after writing the prepare marker; "
                "treating the prepare step as successful."
            )
            returncode = 0
        return RunResult(returncode, command)

    def submit_to_deadline(self, job_json: Path) -> DeadlineSubmitResult:
        command_path = deadline_command_path()
        if not command_path:
            raise FileNotFoundError("deadlinecommand not found. Check DEADLINE_PATH or PATH.")

        prepare_result = self.prepare_scene(job_json)
        if prepare_result.returncode != 0:
            return DeadlineSubmitResult(
                prepare_result.returncode,
                prepare_result.command,
                "Prepare scene failed; Deadline job was not submitted.",
            )

        job = self._read_job(job_json)
        write_nodes = _sequence_write_nodes(job)
        if not write_nodes:
            return DeadlineSubmitResult(
                0,
                prepare_result.command,
                "Prepared scene and sidecar outputs locally; no EXR/JPG sequence render was requested.",
            )

        with tempfile.TemporaryDirectory(prefix="undist_deadline_") as submit_dir_name:
            submit_dir = Path(submit_dir_name)
            job_info = submit_dir / f"{Path(job_json).stem}.deadline.job"
            plugin_info = submit_dir / f"{Path(job_json).stem}.deadline.plugin"

            self._write_deadline_info_files(job, job_info, plugin_info, write_nodes)

            command = [command_path, str(job_info), str(plugin_info)]
            print("DEADLINE:", " ".join(command))
            completed = subprocess.run(command, capture_output=True, text=True, check=False)
            output = (completed.stdout or "") + (completed.stderr or "")
        if output:
            print(output.rstrip())
        return DeadlineSubmitResult(
            completed.returncode,
            command,
            output,
            self._parse_deadline_job_id(output),
        )

    def _nuke_prepare_command(self, job_json: Path) -> list[str]:
        nuke_executable = self._resolve_nuke_executable()
        driver = str(self.config["nuke_driver"])
        return [nuke_executable, "-t", driver, "--job-json", str(job_json), "--prepare-only"]

    def _nuke_scene_render_command(self, job: dict, write_nodes: list[str]) -> list[str]:
        nuke_executable = self._resolve_nuke_executable()
        first, last = _render_frame_range(job)
        return [
            nuke_executable,
            "-x",
            "-F",
            f"{first}-{last}",
            "-X",
            ",".join(write_nodes),
            str(job["nuke_script_path"]),
        ]

    def _write_deadline_info_files(
        self,
        job: dict,
        job_info: Path,
        plugin_info: Path,
        write_nodes: list[str],
    ) -> None:
        job_name = f"Undist {job.get('shot', '')} {job.get('plate_name', '')} {job.get('version', '')}".strip()
        pool = os.getenv("K_SG_KSN_PROJECT_TYPE", "").strip().lower()
        first, last = _render_frame_range(job)

        job_lines = [
            "Plugin=Nuke",
            "Group=nuke",
            "SecondaryPool=all",
            f"Name={job_name}",
            f"Frames={first}-{last}",
        ]
        if pool:
            job_lines.append(f"Pool={pool}")
        job_info.write_text("\n".join(job_lines) + "\n", encoding="utf-8")

        plugin_info.write_text(
            "\n".join(
                [
                    f"SceneFile={job.get('nuke_script_path', '')}",
                    f"Version={self._deadline_nuke_version()}",
                    "BatchMode=True",
                    f"WriteNode={','.join(write_nodes)}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    def _deadline_nuke_version(self) -> str:
        version = str(self.config["nuke_version"]).strip()
        if not version:
            return "16.0"
        parts = version.split(".")
        if len(parts) == 1:
            return f"{parts[0]}.0"
        return ".".join(parts[:2])

    def _resolve_nuke_executable(self) -> str:
        local_executable = self._resolve_local_nuke_executable()
        if local_executable:
            return local_executable

        deadline_executable = resolve_nuke_executable_from_deadline(self.config)
        if deadline_executable:
            return deadline_executable

        raise FileNotFoundError(
            f"Could not resolve local Nuke {self.config['nuke_version']} executable. "
            "Install Nuke locally or check Deadline Nuke plugin executable config."
        )

    def _resolve_local_nuke_executable(self) -> str | None:
        version = str(self.config["nuke_version"]).strip()
        candidates = _local_nuke_candidates(version)
        for candidate in candidates:
            if Path(candidate).exists():
                return str(candidate)
        for name in _local_nuke_binary_names(version):
            executable = shutil.which(name)
            if executable:
                return executable
        return None

    def _is_executable_available(self, executable: str) -> bool:
        if "/" in executable or "\\" in executable:
            return Path(executable).exists()
        return shutil.which(executable) is not None

    def _parse_deadline_job_id(self, output: str) -> str | None:
        for line in output.splitlines():
            if line.lower().startswith("jobid="):
                return line.split("=", 1)[1].strip()
            if "job id" in line.lower() and ":" in line:
                return line.split(":", 1)[1].strip()
        return None

    def _read_job(self, job_json: Path) -> dict:
        return json.loads(Path(job_json).read_text(encoding="utf-8"))

    def _job_marker_status(self, job_json: Path) -> str:
        try:
            job = self._read_job(job_json)
        except Exception:
            return ""

        marker_path = str(job.get("completion_marker_path") or "").strip()
        if not marker_path or not Path(marker_path).exists():
            return ""

        try:
            marker = json.loads(Path(marker_path).read_text(encoding="utf-8"))
        except Exception:
            return ""
        return str(marker.get("status") or "")


def _local_nuke_candidates(version: str) -> list[Path]:
    names = _local_nuke_binary_names(version)
    candidates: list[Path] = []
    if os.name == "nt":
        roots = [Path(os.environ.get("ProgramFiles", "C:/Program Files"))]
        candidates.extend(root / name / f"{name}.exe" for root in roots for name in names)
    elif sys_platform_darwin():
        candidates.extend(
            Path("/Applications") / f"{name}.app" / "Contents" / "MacOS" / name
            for name in names
        )
    else:
        for root in (Path("/opt"), Path("/usr/local")):
            candidates.extend(root / name / name for name in names)
            for name in names:
                try:
                    candidates.extend(sorted(root.glob(f"{name}v*/{name}")))
                except OSError:
                    pass
    return candidates


def _local_nuke_binary_names(version: str) -> list[str]:
    version = version.strip()
    names = []
    if version:
        names.append(f"Nuke{version}")
        if "." in version:
            major = version.split(".", 1)[0]
            names.append(f"Nuke{major}")
    names.append("Nuke")
    return list(dict.fromkeys(names))


def sys_platform_darwin() -> bool:
    import sys

    return sys.platform == "darwin"


def _sequence_write_nodes(job: dict) -> list[str]:
    if isinstance(job.get("render_write_nodes"), list):
        return [str(node) for node in job["render_write_nodes"] if str(node)]

    nodes = job.get("node_names", {})
    output_paths = job.get("output_paths", {})
    write_nodes = []
    if "exr" in output_paths and nodes.get("write_exr"):
        write_nodes.append(str(nodes["write_exr"]))
    if "jpg" in output_paths and nodes.get("write_jpg"):
        write_nodes.append(str(nodes["write_jpg"]))
    return write_nodes


def _render_frame_range(job: dict) -> tuple[int, int]:
    render_range = job.get("render_frame_range")
    if isinstance(render_range, dict):
        first = render_range.get("first")
        last = render_range.get("last")
        if first is not None and last is not None:
            return int(first), int(last)

    plate_range = job.get("plate", {}).get("frame_range")
    if isinstance(plate_range, dict):
        first = plate_range.get("first")
        last = plate_range.get("last")
        if first is not None and last is not None:
            return int(first), int(last)

    raise ValueError("Prepared job is missing render_frame_range.")
