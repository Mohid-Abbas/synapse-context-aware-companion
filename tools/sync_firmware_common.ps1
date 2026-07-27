# Sync shared C++ headers into each sketch folder.
# Arduino IDE 2.x cannot include files outside the sketch directory, so we
# copy. Run this after every edit to firmware/common/*.h.
#
# Usage from the repo root:
#   powershell -ExecutionPolicy Bypass -File tools\sync_firmware_common.ps1

$root  = Split-Path -Parent $PSScriptRoot
$src   = Join-Path $root 'firmware\common'
$dests = @('firmware\locket', 'firmware\bracelet') |
         ForEach-Object { Join-Path $root $_ }

foreach ($dst in $dests) {
    if (-not (Test-Path $dst)) {
        New-Item -ItemType Directory -Force -Path $dst | Out-Null
    }
    Get-ChildItem -Path $src -Filter *.h | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination $dst -Force
        Write-Host ("Synced {0,-20} -> {1}" -f $_.Name, $dst)
    }
}
Write-Host "Done."
