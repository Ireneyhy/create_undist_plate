# Create Undist Plate

CLI-first scaffold for an undistortion plate pipeline. It builds a validated job JSON from shot/reel data, then runs a Nuke template headlessly.

> **Note:** This tool integrates with a studio VFX pipeline. It expects ShotGrid/FlowPT access through an in-house `shotgun_function` module and path-mapping utilities (located via `K_PIPELINE_API_MODULES_PATH`), a launcher that exports the studio environment variables, and a Nuke template. It is published as a reference implementation and is not runnable standalone without those pipeline components.

## Dark UI

```bash
python3 main.py
```

The UI uses PySide6 when available and falls back to PySide2. It loads shots and reels from the ShotGrid project identified by `K_PRJ_NAME`, then lets the user filter shots, select a reel/plate, choose output toggles, validate, create job JSON, and optionally run Nuke.

## CLI Command

```bash
python3 main.py --shot SHOW_010A_0010
```

Plate Read node colorspace is selected at run time. The UI exposes a dropdown with `ACES2065-1` and `ACEScg`; the CLI accepts `--colorspace ACES2065-1` or `--colorspace ACEScg`.

Render target is selected at run time. The UI offers `Render locally` and `Submit to Deadline`; the CLI accepts `--target local` or `--target deadline`. Both targets first prepare and save the final `.nk` scene locally. Local render renders that saved scene directly; Deadline submission sends the saved scene to the Deadline Nuke plugin.

Output versions are always auto-incremented from the existing EXR publish folders; there is no manual version entry.

By default, the tool loads `${K_SHOW}/Tools/config/create_undist_plate_config.yaml`. Before rendering, ensure the upstream launcher has exported the studio environment variables. The tool derives show and studio paths from `K_SHOW`, `K_TOOLS_ROOT`, `K_PIPELINE_API_MODULES_PATH`, and `K_GLOBAL_DEADLINE_PATH` instead of storing those paths in YAML.

Only `nuke_version` is stored in the show config. The runner resolves the local installed Nuke executable automatically, for example `/opt/Nuke16.0v8/Nuke16.0` on Linux, `C:/Program Files/Nuke16.0v*/Nuke16.0.exe` on Windows, or `/Applications/Nuke16.0v*.app/...` on macOS. If a local install cannot be found, it falls back to the Deadline Nuke plugin executable config for the same version.

```yaml
nuke_version: "16.0"
```

The output paths are controlled by `output_templates` in the show config. If that section is omitted, the tool uses these defaults:

```yaml
output_templates:
  exr: "{output_root}/{shot}/EXR/{plate_name}_undist_{version}/{resolution}/{plate_name}_undist_{version}.%08d.exr"
  jpg: "{output_root}/{shot}/JPEG/{plate_name}_undist_{version}/{resolution}/{plate_name}_undist_{version}.%08d.jpg"
  thumbnail: "{output_root}/{shot}/Thmb/{plate_name}_thmb.jpg"
  txt: "{output_root}/{shot}/{plate_name}_undist_{version}.txt"
  nk: "{output_root}/nk/{shot}_{plate_name}_undist_{version}.nk"
  job_json: "{tool_root}/_logs/{shot}_{plate_name}_undist_{version}.job.json"
```

Available placeholders are `{k_show}`, `{output_root}`, `{tool_root}`, `{shot}`, `{shot_output_code}`, `{reel}`, `{plate_name}`, `{version}`, `{version_number}`, `{resolution}`, and `{Resolution_WxH}`.

The transient job JSON log is written under the tool directory at `_logs/{Shotcode}_{InputPlateName}_undist_v###.job.json`.

The `{Resolution}` folder is left as a placeholder in the job JSON and resolved inside Nuke from the Write node input format immediately before rendering. This keeps path naming aligned with Nuke's own format evaluation instead of reading EXR header windows before launch.

## FlowPT / ShotGrid Data

The tool reads FlowPT data through the studio `shotgun_function` module. In the UI, the project is resolved from `K_PRJ_NAME` first, with `flowpt.project_code`, `PRJ_CODE`, or `K_PRJ_CODE` as fallbacks for CLI compatibility. The plate path always comes from the configured ShotGrid reel field, `sg_platefilepath` by default. The tool prepends `K_PIPELINE_API_MODULES_PATH` to `sys.path` before importing the studio modules.

Plate paths from FlowPT are always normalized through the studio `path_mappings.replace()` utility before validation/rendering. This handles cases where PM enters a Windows path but the render runs on Linux, or vice versa.

STMap paths are derived from reel metadata instead of a direct STMap field. The reel links to a Lens entity; the tool reads `sg_lens_name` from that Lens entity. The filename is:

```text
{camera_name}_{lens_name}_{focal_length_integer}mm.exr
```

For example, camera `CameraModel`, lens name `LensModel_25`, and focal length `25.0` resolves to:

```text
{K_SHOW}/DistortionPlate/STmap/CameraModel/CameraModel_LensModel_25_25mm.exr
```

Configure the exact custom field codes in the show config:

```yaml
flowpt:
  project_code: ""                 # blank uses PRJ_CODE or K_PRJ_CODE
  reel_shot_link_field: shot_sg_reels_shots
  reel_plate_path_field: sg_platefilepath
  reel_camera_field: sg_camera
  reel_lens_field: sg_lens_serial_link
  reel_focal_length_field: sg_focal_length
  lens_lens_name_field: sg_lens_name
  lens_serial_field: sg_lens_serial
```

## Data Flow

```text
FlowPT data -> validation -> job JSON -> Nuke driver -> EXR/JPG outputs
```
