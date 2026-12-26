# keepawake.ps1 - siro-video-fetch (process_video): keep Windows from going to sleep while a batch runs.
# The screen may still turn off (ES_DISPLAY_REQUIRED is NOT used).
# ASCII only on purpose: Windows PowerShell 5.1 reads a BOM-less script as ANSI.
#
# Usage (the extension starts it; no user input reaches this script):
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File keepawake.ps1 -ParentPid <node pid>
#
# Output lines (stdout, read by the server):
#   ok <previous state>         SetThreadExecutionState(ES_CONTINUOUS|ES_SYSTEM_REQUIRED) succeeded
#   error <code> <detail>       failed (exit code 2 bad args / 4 Add-Type / 5 API call)
#   parent_gone                 the extension process is gone -> clear the request and exit
#   bye                         normal end (max hours reached)
# The server ends this process (taskkill /T /F) when the batch finishes or is cancelled.
# The request belongs to this thread, so Windows drops it as soon as this process ends.

param(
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

if ($IntervalSec -lt 5 -or $IntervalSec -gt 600) { Say 'error bad_args interval'; exit 2 }
if ($MaxHours -lt 1 -or $MaxHours -gt 168) { Say 'error bad_args max_hours'; exit 2 }
if ($ParentPid -lt 0) { Say 'error bad_args parent_pid'; exit 2 }

try {
  $sig = '[DllImport("kernel32.dll", SetLastError = true)] public static extern uint SetThreadExecutionState(uint esFlags);'
  Add-Type -MemberDefinition $sig -Name 'Power' -Namespace 'SiroKeepAwake' | Out-Null
} catch {
  Say ('error addtype ' + ($_.Exception.Message -replace '[\r\n]+', ' '))
  exit 4
}

# ES_CONTINUOUS = 0x80000000, ES_SYSTEM_REQUIRED = 0x00000001 (decimal to avoid Int32 hex overflow in PS 5.1)
$ES_CONTINUOUS = [uint32]2147483648
$KEEP = [uint32]2147483649

try {
  $prev = [SiroKeepAwake.Power]::SetThreadExecutionState($KEEP)
} catch {
  Say ('error api ' + ($_.Exception.Message -replace '[\r\n]+', ' '))
  exit 5
}
if ($prev -eq 0) { Say 'error api SetThreadExecutionState returned 0'; exit 5 }
Say ('ok ' + $prev)

$deadline = (Get-Date).AddHours($MaxHours)
$reason = 'bye'
try {
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds $IntervalSec
    if ($ParentPid -gt 0) {
      $pp = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue
      if (-not $pp) { $reason = 'parent_gone'; break }
    }
    # renew (harmless; keeps the request even if something reset it)
    [void][SiroKeepAwake.Power]::SetThreadExecutionState($KEEP)
  }
} finally {
  try { [void][SiroKeepAwake.Power]::SetThreadExecutionState($ES_CONTINUOUS) } catch { }
}
Say $reason
exit 0
