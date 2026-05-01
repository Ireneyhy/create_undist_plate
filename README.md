# Create Undist Plate

CLI-first scaffold for an undistortion plate pipeline. It builds a validated job JSON from shot/reel data, then runs a Nuke template headlessly.

## MVP Command

```bash
python3 main.py --shot CHJ2_111A_0010
```

Before rendering, ensure the upstream launcher has exported the environment variables referenced by `config.yaml`. The tool does not provide path defaults; unresolved placeholders such as `{K_SHOW}` or `{K_PIPELINE_API_MODULES_PATH}` fail during config loading.

Nuke can be resolved from the Deadline Nuke plugin settings:

```yaml
nuke_executable: deadline
nuke_version: "16.0"
global_deadline_path: "$K_GLOBAL_DEADLINE_PATH"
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

The transient job JSON log is written under the tool directory at `log/{Shotcode}_{InputPlateName}_undist_v###.job.json`.

## FlowPT / ShotGrid Data

The tool reads FlowPT data through the studio `shotgun_function` module. The plate path always comes from the configured ShotGrid reel field, `sg_platefilepath` by default. The tool will prepend the resolved `pipeline_api_modules_path` to `sys.path` before importing the studio modules. In the standard launch path, `config.yaml` points this at `{K_PIPELINE_API_MODULES_PATH}`.

Plate paths from FlowPT are normalized through the studio `path_mappings.replace()` utility before validation/rendering. This handles cases where PM enters a Windows path but the render runs on Linux, or vice versa.

```yaml
use_studio_path_mappings: true
pipeline_api_modules_path: "$K_PIPELINE_API_MODULES_PATH"
```

STMap fields in FlowPT may be filename-only. A value like:

```text
ARRIAlexa35Extream_LEITZPRIME_25_25mm
```

resolves to:

```text
{K_SHOW}/DistortionPlate/STmap/ARRIAlexa35Extream/ARRIAlexa35Extream_LEITZPRIME_25_25mm.exr
```

Configure the exact custom field codes in `config.yaml`:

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
