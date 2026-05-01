from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .deadline_utils import resolve_nuke_executable_from_deadline


@dataclass(frozen=True)
class RunResult:
    returncode: int
    command: list[str]


class NukeRunner:
    def __init__(self, config: dict):
        self.config = config

    def run(self, job_json: Path) -> RunResult:
        nuke_executable = self._resolve_nuke_executable()
        driver = str(self.config["nuke_driver"])
        command = [nuke_executable, "-t", driver, "--job-json", str(job_json)]
        print("COMMAND:", " ".join(command))

        if not self._is_executable_available(nuke_executable):
            raise FileNotFoundError(
                f"Nuke executable not found: {nuke_executable}. Update config.yaml."
            )

        completed = subprocess.run(command, check=False)
        return RunResult(completed.returncode, command)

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
