from __future__ import annotations

import json
import os
import shutil
import subprocess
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
        command = self._nuke_command(job_json)
        print("COMMAND:", " ".join(command))

        nuke_executable = command[0]
        if not self._is_executable_available(nuke_executable):
            raise FileNotFoundError(
                f"Nuke executable not found: {nuke_executable}. Update the selected show config."
            )

        completed = subprocess.run(command, check=False)
        returncode = completed.returncode
        if returncode != 0 and self._job_completed(job_json):
            print(
                f"WARNING: Nuke exited with {returncode} after writing the completion marker; "
                "treating the render as successful."
            )
            returncode = 0
        return RunResult(returncode, command)

    def submit_to_deadline(self, job_json: Path) -> DeadlineSubmitResult:
        command_path = deadline_command_path()
        if not command_path:
            raise FileNotFoundError("deadlinecommand not found. Check DEADLINE_PATH or PATH.")

        job = json.loads(Path(job_json).read_text(encoding="utf-8"))
        submit_dir = Path(job_json).parent / "_deadline"
        submit_dir.mkdir(parents=True, exist_ok=True)
        job_info = submit_dir / f"{Path(job_json).stem}.deadline.job"
        plugin_info = submit_dir / f"{Path(job_json).stem}.deadline.plugin"
        script_file = submit_dir / f"{Path(job_json).stem}.deadline_nuke_script.py"

        self._write_deadline_info_files(job, job_info, plugin_info, script_file, job_json)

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

    def _nuke_command(self, job_json: Path) -> list[str]:
        nuke_executable = self._resolve_nuke_executable()
        driver = str(self.config["nuke_driver"])
        return [nuke_executable, "-t", driver, "--job-json", str(job_json)]

    def _write_deadline_info_files(
        self,
        job: dict,
        job_info: Path,
        plugin_info: Path,
        script_file: Path,
        job_json: Path,
    ) -> None:
        job_name = f"Undist {job.get('shot', '')} {job.get('plate_name', '')} {job.get('version', '')}".strip()
        pool = os.getenv("K_SG_KSN_PROJECT_TYPE", "").strip().lower()

        job_lines = [
            "Plugin=Nuke",
            "Group=nuke",
            f"Name={job_name}",
            "Frames=0",
        ]
        if pool:
            job_lines.append(f"Pool={pool}")

        job_info.write_text("\n".join(job_lines) + "\n", encoding="utf-8")

        script_file.write_text(
            "\n".join(
                [
                    "from pathlib import Path",
                    "import importlib.util",
                    "import json",
                    f"driver_path = Path({str(self.config['nuke_driver'])!r})",
                    "spec = importlib.util.spec_from_file_location('_undist_nuke_driver', driver_path)",
                    "module = importlib.util.module_from_spec(spec)",
                    "spec.loader.exec_module(module)",
                    f"job = json.loads(Path({str(job_json)!r}).read_text(encoding='utf-8'))",
                    "module.execute_job(job)",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        plugin_info.write_text(
            "\n".join(
                [
                    f"SceneFile={job.get('nuke_template', '')}",
                    f"Version={self._deadline_nuke_version()}",
                    "BatchMode=True",
                    "ScriptJob=True",
                    f"ScriptFilename={script_file}",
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
        configured = str(self.config["nuke_executable"]).strip()
        if configured.lower() in ("deadline", "deadline_plugin", "auto", ""):
            deadline_executable = resolve_nuke_executable_from_deadline(self.config)
            if deadline_executable:
                return deadline_executable
            if configured.lower() in ("deadline", "deadline_plugin"):
                raise FileNotFoundError(
                    "Could not resolve Nuke executable from Deadline Nuke plugin config."
                )
            raise FileNotFoundError("Could not resolve Nuke executable from configured source.")
        return configured

    def _is_executable_available(self, executable: str) -> bool:
        if "/" in executable:
            return Path(executable).exists()
        return shutil.which(executable) is not None

    def _parse_deadline_job_id(self, output: str) -> str | None:
        for line in output.splitlines():
            if line.lower().startswith("jobid="):
                return line.split("=", 1)[1].strip()
            if "job id" in line.lower() and ":" in line:
                return line.split(":", 1)[1].strip()
        return None

    def _job_completed(self, job_json: Path) -> bool:
        try:
            job = json.loads(Path(job_json).read_text(encoding="utf-8"))
        except Exception:
            return False

        marker_path = str(job.get("completion_marker_path") or "").strip()
        if not marker_path or not Path(marker_path).exists():
            return False

        try:
            marker = json.loads(Path(marker_path).read_text(encoding="utf-8"))
        except Exception:
            return False
        return marker.get("status") == "complete"


def _first_output_directory(job: dict) -> str:
    for key in ("exr", "jpg", "thumbnail", "txt"):
        path = job.get("output_paths", {}).get(key)
        if path:
            return str(Path(str(path).replace("{Resolution_WxH}", "Resolution_WxH")).parent)
    return str(Path(job.get("job_json_path", ".")).parent)


def _quote_command_args(args: list[str]) -> str:
    quoted = []
    for arg in args:
        text = str(arg)
        if any(char.isspace() for char in text):
            quoted.append('"' + text.replace('"', '\\"') + '"')
        else:
            quoted.append(text)
    return " ".join(quoted)
