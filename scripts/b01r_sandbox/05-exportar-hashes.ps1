# Copyright 2026 Leonardo Pequeno Reis. SPDX-License-Identifier: Apache-2.0
$ErrorActionPreference = "Stop"
$dir = $env:B01R_REPORT_DIR
$sums = Join-Path $dir "SHA256SUMS.txt"
Remove-Item $sums -ErrorAction SilentlyContinue
$files = Get-ChildItem $dir -File | Get-FileHash -Algorithm SHA256
$files | ForEach-Object { $_.Hash.ToLower() + "  " + (Split-Path $_.Path -Leaf) } | Set-Content -Encoding ascii $sums
Get-Content $sums
exit 0
