# monitor.ps1 - siro-video-fetch (v1.5): read-only system info for the OCR lanes and the batch temperature log.
# ASCII only on purpose: Windows PowerShell 5.1 reads a BOM-less script as ANSI.
# It only READS (CIM/WMI queries). It changes nothing and needs no admin rights.
#
# Usage (the extension starts it; no user input reaches this script):
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File monitor.ps1 -Mode gpus
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File monitor.ps1 -Mode watch -IntervalSec 30 -ParentPid <node pid>
#
# Output lines (stdout, read by the server):
#   gpu name=<..>|vendor=<..>|status=<..>|ram=<bytes>|driver=<..>|pnp=<..>   (Mode gpus, one per video controller)
#   temps cpu=<total cpu %> zones=<zone>:<celsius>;<zone>:<celsius>        (Mode watch, every IntervalSec)
#   note <what> <detail>        something could not be read (the rest still works)
#   error <code> <detail>       failed (exit code 2 bad args / 5 query)
#   parent_gone                 the extension process is gone -> exit
#   ok / bye                    normal end
# CPU temperature: Windows has no standard non-admin CPU die sensor. The ACPI thermal zones
# (Win32_PerfFormattedData_Counters_ThermalZoneInformation) are the closest readable value;
# on many laptops one zone follows the CPU package. Some PCs expose none (then zones= is empty).

param(
  [string]$Mode = 'gpus',
  [int]$ParentPid = 0,
  [int]$IntervalSec = 30,
  [int]$MaxHours = 96
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Say([string]$s) {
  [Console]::Out.WriteLine($s)
  [Console]::Out.Flush()
}
function Clean($v) {
  if ($null -eq $v) { return '' }
  return ([string]$v -replace '[\r\n|=;]+', ' ').Trim()
}

if ($Mode -ne 'gpus' -and $Mode -ne 'watch') { Say 'error bad_args mode'; exit 2 }
if ($IntervalSec -lt 5 -or $IntervalSec -gt 600) { Say 'error bad_args interval'; exit 2 }
if ($MaxHours -lt 1 -or $MaxHours -gt 168) { Say 'error bad_args max_hours'; exit 2 }
if ($ParentPid -lt 0) { Say 'error bad_args parent_pid'; exit 2 }

if ($Mode -eq 'gpus') {
  try {
    $vc = @(Get-CimInstance -ClassName Win32_VideoController)
  } catch {
    Say ('error query ' + (Clean $_.Exception.Message))
    exit 5
  }
  foreach ($g in $vc) {
    Say ('gpu name=' + (Clean $g.Name) + '|vendor=' + (Clean $g.AdapterCompatibility) + '|status=' + (Clean $g.Status) +
      '|ram=' + (Clean $g.AdapterRAM) + '|driver=' + (Clean $g.DriverVersion) + '|pnp=' + (Clean $g.PNPDeviceID))
  }
  Say 'ok'
  exit 0
}

# Mode watch
$thermalNoted = $false
$cpuNoted = $false
$deadline = (Get-Date).AddHours($MaxHours)
$reason = 'bye'
while ((Get-Date) -lt $deadline) {
  $cpu = ''
  try {
    $p = Get-CimInstance -ClassName Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
    if ($p) { $cpu = [string]$p.PercentProcessorTime }
  } catch {
    if (-not $cpuNoted) { Say ('note cpu ' + (Clean $_.Exception.Message)); $cpuNoted = $true }
  }
  $zones = @()
  try {
    $tz = @(Get-CimInstance -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation)
    foreach ($z in $tz) {
      $k = $null
      if ($z.HighPrecisionTemperature) { $k = [double]$z.HighPrecisionTemperature / 10.0 }
      elseif ($z.Temperature) { $k = [double]$z.Temperature }
      if ($k -and $k -gt 200) {
        $c = [math]::Round($k - 273.15, 1)
        $name = (Clean $z.Name) -replace '^\\_TZ\.', ''
        $zones += ($name + ':' + $c.ToString([System.Globalization.CultureInfo]::InvariantCulture))
      }
    }
    if ($zones.Count -eq 0 -and -not $thermalNoted) { Say 'note thermal no_zones'; $thermalNoted = $true }
  } catch {
    if (-not $thermalNoted) { Say ('note thermal ' + (Clean $_.Exception.Message)); $thermalNoted = $true }
  }
  Say ('temps cpu=' + $cpu + ' zones=' + ($zones -join ';'))
  Start-Sleep -Seconds $IntervalSec
  if ($ParentPid -gt 0) {
    $pp = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue
    if (-not $pp) { $reason = 'parent_gone'; break }
  }
}
Say $reason
exit 0
