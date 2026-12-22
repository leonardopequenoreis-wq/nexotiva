# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
$env:B01R_PY = "C:\pkg\python\python.exe"
$env:B01R_STATE_DIR = "C:\coopera_b01r_sbx"
$env:B01R_REPORT_DIR = "C:\out\relatorios"
if (Test-Path "C:\pkg\host_session_binding.json") { $env:B01R_HOST_SESSION_ID = (Get-Content "C:\pkg\host_session_binding.json" -Raw | ConvertFrom-Json).host_session_id }
Set-Location "C:\pkg\repo"
Write-Host "Guest pronto. Execute 01..05 em C:\pkg\repo\scripts\b01r_sandbox"
