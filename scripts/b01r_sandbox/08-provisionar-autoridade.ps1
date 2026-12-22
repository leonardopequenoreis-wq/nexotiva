# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
param([Parameter(Mandatory=$true)][ValidateSet('T1','P0','P1','P2','P0-profile','P1-profile','PA-profile','P2-profile','PA-environment','PA-access','T-pipe','PA-chain','PA-chain-collision','PA-chain-tampered','PA-chain-cng')][string]$Case)
$ErrorActionPreference = 'Stop'
. C:\pkg\repo\scripts\b01r_sandbox\00-guest-env.ps1
$env:PYTHONPATH = 'C:\pkg\repo'
& $env:B01R_PY -B -m tests.experimental_authority_guest_runner --case $Case
exit $LASTEXITCODE
