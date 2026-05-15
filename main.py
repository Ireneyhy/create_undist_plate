#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from undist_tool.config import default_config_path, load_config
from undist_tool.flowpt_client import ShotgunFunctionFlowPTClient, preload_shotgun_function
from undist_tool.job_builder import JobBuilder
from undist_tool.nuke_runner import NukeRunner
from undist_tool.validator import Validator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and run Nuke undistortion jobs from shot/reel data."
    )
    parser.add_argument("--shot", help="Shot code, e.g. CHJ2_111A_0010.")
    parser.add_argument("--reel", help="Optional reel/plate code. Uses the first reel if omitted.")
    parser.add_argument(
        "--config",
        default=str(default_config_path()),
        help="Path to the tool config. Defaults to ${K_SHOW}/Tools/config/create_undist_plate_config.yaml.",
    )

    parser.add_argument("--outputs", default="exr,jpg,thumbnail,txt", help="Comma-separated outputs: exr,jpg,thumbnail,txt.")
    parser.add_argument(
        "--target",
        choices=("local", "deadline"),
        default="local",
        help="Render locally or submit to Deadline.",
    )
    parser.add_argument(
        "--colorspace",
        choices=("ACES2065-1", "ACEScg"),
        default="ACES2065-1",
        help="Plate Read node colorspace.",
    )
    return parser


def load_plate_data(args: argparse.Namespace, config: dict):
    client = ShotgunFunctionFlowPTClient(config=config)
    return client.get_plate_data(args.shot, args.reel)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(raw_argv)

    try:
        if not raw_argv:
            config = load_config(Path(args.config))
            preload_shotgun_function(config)
            from undist_tool.ui import run_ui

            return run_ui(default_config=args.config)

        if not args.shot:
            parser.error("--shot is required for command-line rendering.")

        config = load_config(Path(args.config))
        config["plate_colorspace"] = args.colorspace
        plate_data = load_plate_data(args, config)
        outputs = [item.strip() for item in args.outputs.split(",") if item.strip()]

        validator = Validator(config)
        validation = validator.validate(plate_data, outputs=outputs)
        validation.print()
        if validation.has_errors:
            return 2

        builder = JobBuilder(config)
        job = builder.build(plate_data, version=None, outputs=outputs)
        job_json = builder.write_job(job)

        runner = NukeRunner(config)
        if args.target == "deadline":
            result = runner.submit_to_deadline(job_json)
            return result.returncode
        result = runner.run(job_json)
        return result.returncode
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
