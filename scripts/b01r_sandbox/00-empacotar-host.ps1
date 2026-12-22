# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$py = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$baseDir = if ($env:B01R_SBX_ROOT) { $env:B01R_SBX_ROOT } else { Join-Path $env:USERPROFILE "b01r_sbx" }
$env:PYTHONPATH = $repo
& $py -B (Join-Path $repo "tests\synthetic_appcontainer_controller.py") package-host --base-dir $baseDir
exit $LASTEXITCODE
