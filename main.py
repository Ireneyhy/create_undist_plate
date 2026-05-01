#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from undist_tool.config import load_config
from undist_tool.flowpt_client import ShotgunFunctionFlowPTClient
from undist_tool.job_builder import JobBuilder
from undist_tool.nuke_runner import NukeRunner
from undist_tool.validator import Validator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and run Nuke undistortion jobs from shot/reel data."
    )
    parser.add_argument("--shot", required=True, help="Shot code, e.g. CHJ2_111A_0010.")
    parser.add_argument("--reel", help="Optional reel/plate code. Uses the first reel if omitted.")
    parser.add_argument("--config", default="config.yaml", help="Path to the tool config.")

    parser.add_argument("--version", help="Output version. Omit to auto-pick next v###.")
    parser.add_argument("--outputs", default="exr,jpg,thumbnail,txt", help="Comma-separated outputs: exr,jpg,thumbnail,txt.")
    parser.add_argument(
        "--allow-missing-inputs",
        action="store_true",
        help="Downgrade missing plate/STMap/template checks to warnings.",
    )
    return parser


def load_plate_data(args: argparse.Namespace, config: dict):
    client = ShotgunFunctionFlowPTClient(config=config)
    return client.get_plate_data(args.shot, args.reel)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(Path(args.config))
        plate_data = load_plate_data(args, config)
        outputs = [item.strip() for item in args.outputs.split(",") if item.strip()]

        validator = Validator(config, allow_missing_inputs=args.allow_missing_inputs)
        validation = validator.validate(plate_data, outputs=outputs)
        validation.print()
        if validation.has_errors:
            return 2

        builder = JobBuilder(config)
        job = builder.build(plate_data, version=args.version, outputs=outputs)
        job_json = builder.write_job(job)

        runner = NukeRunner(config)
        result = runner.run(job_json)
        return result.returncode
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
