# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$py = if ($env:B01R_PY) { $env:B01R_PY } else { "python" }
$stateDir = if ($env:B01R_STATE_DIR) { $env:B01R_STATE_DIR } else { "C:\coopera_b01r_sbx" }
$reportDir = if ($env:B01R_REPORT_DIR) { $env:B01R_REPORT_DIR } else { Join-Path $env:TEMP "coopera_b01r_relatorios" }
$mode = if ($env:B01R_MODE) { $env:B01R_MODE } else { "auto" }
$env:PYTHONPATH = $repo
& $py -B (Join-Path $repo "tests\synthetic_appcontainer_controller.py") verify-cleanup --state-dir $stateDir --report-dir $reportDir --mode $mode
exit $LASTEXITCODE
