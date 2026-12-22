# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
param([switch]$Independent)
$ErrorActionPreference = 'Stop'
. C:\pkg\repo\scripts\b01r_sandbox\00-guest-env.ps1
$env:PYTHONPATH = 'C:\pkg\repo'
$probeArgs = @()
if ($Independent) { $probeArgs += '--independent' }
& $env:B01R_PY -B -m tests.experimental_creation_entry @probeArgs
exit $LASTEXITCODE
