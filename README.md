# Create Undist Plate

CLI-first scaffold for an undistortion plate pipeline. It builds a validated job JSON from shot/reel data, then runs a Nuke template headlessly.

## Dark UI

```bash
python3 main.py
```

The UI uses PySide6 when available and falls back to PySide2. It loads shots and reels from the ShotGrid project identified by `K_PRJ_NAME`, then lets the user filter shots, select a reel/plate, choose output toggles, validate, create job JSON, and optionally run Nuke.

## CLI Command

```bash
python3 main.py --shot CHJ2_111A_0010
```

Plate Read node colorspace is selected at run time. The UI exposes a dropdown with `ACES2065-1` and `ACEScg`; the CLI accepts `--colorspace ACES2065-1` or `--colorspace ACEScg`.

Render target is selected at run time. The UI offers `Render locally` and `Submit to Deadline`; the CLI accepts `--target local` or `--target deadline`. Deadline submission uses a single CommandLine task that runs the same Nuke driver as local rendering.

Output versions are always auto-incremented from the existing EXR publish folders; there is no manual version entry.

By default, the tool loads `show_configs/{K_PRJ_CODE.lower()}_config.yaml` from the tool root. Before rendering, ensure the upstream launcher has exported the studio environment variables. The tool derives show and studio paths from `K_SHOW`, `K_TOOLS_ROOT`, `K_PIPELINE_API_MODULES_PATH`, and `K_GLOBAL_DEADLINE_PATH` instead of storing those paths in YAML.

Nuke can be resolved from the Deadline Nuke plugin settings:

```yaml
nuke_executable: deadline
nuke_version: "16.0"
```

The resolver uses `K_GLOBAL_DEADLINE_PATH/CallDeadlineCommand.py` to query the active Deadline repository plugin path, then reads `Nuke.param` for the matching `RenderExecutable##_#` entry. Set `nuke_executable` to an explicit path if you need to override Deadline.

The output paths follow the v4 requirements document:

```text
{K_SHOW}/DistortionPlate/UndistPlate/{Shotcode}/EXR/{InputPlateName}_undist_v###/{Resolution}/{InputPlateName}_undist_v###.%08d.exr
{K_SHOW}/DistortionPlate/UndistPlate/{Shotcode}/JPEG/{InputPlateName}_undist_v###/{Resolution}/{InputPlateName}_undist_v###.%08d.jpg
{K_SHOW}/DistortionPlate/UndistPlate/{Shotcode}/Thmb/{InputPlateName}_thmb.jpg
{K_SHOW}/DistortionPlate/UndistPlate/{Shotcode}/{InputPlateName}_undist_v###.txt
{K_SHOW}/DistortionPlate/UndistPlate/nk/{Shotcode}_{InputPlateName}_undist_v###.nk
```

The transient job JSON log is written under the tool directory at `_logs/{Shotcode}_{InputPlateName}_undist_v###.job.json`.

The `{Resolution}` folder is left as a placeholder in the job JSON and resolved inside Nuke from the Write node input format immediately before rendering. This keeps path naming aligned with Nuke's own format evaluation instead of reading EXR header windows before launch.

## FlowPT / ShotGrid Data

The tool reads FlowPT data through the studio `shotgun_function` module. In the UI, the project is resolved from `K_PRJ_NAME` first, with `flowpt.project_code`, `PRJ_CODE`, or `K_PRJ_CODE` as fallbacks for CLI compatibility. The plate path always comes from the configured ShotGrid reel field, `sg_platefilepath` by default. The tool prepends `K_PIPELINE_API_MODULES_PATH` to `sys.path` before importing the studio modules.

Plate paths from FlowPT are always normalized through the studio `path_mappings.replace()` utility before validation/rendering. This handles cases where PM enters a Windows path but the render runs on Linux, or vice versa.

STMap fields in FlowPT may be filename-only. A value like:

```text
ARRIAlexa35Extream_LEITZPRIME_25_25mm
```

resolves to:

```text
{K_SHOW}/DistortionPlate/STmap/ARRIAlexa35Extream/ARRIAlexa35Extream_LEITZPRIME_25_25mm.exr
```

Configure the exact custom field codes in the show config, for example `show_configs/chj2_config.yaml`:

```yaml
flowpt:
  project_code: ""                 # blank uses PRJ_CODE or K_PRJ_CODE
  reel_shot_link_field: shot_sg_reels_shots
  reel_plate_path_field: sg_platefilepath
  reel_stmap_field: sg_stmap
```

## Data Flow

```text
FlowPT data -> validation -> job JSON -> Nuke driver -> EXR/JPG outputs
```
