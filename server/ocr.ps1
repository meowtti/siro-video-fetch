# siro-video-fetch ocr.ps1 - Windows built-in OCR (Windows.Media.Ocr) for the images in ONE folder.
# Fixed script shipped inside the extension. The server runs it as
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ocr.ps1 -Dir <abs> -Lang ko -Pattern *.jpg -Out <json> [-Limit n]
#   powershell.exe ... -File ocr.ps1 -ListLanguages
# with validated arguments only. Needs Windows PowerShell 5.1 (.NET Framework, WinRT projection) on Windows 10/11.
# This file is ASCII only on purpose (PowerShell 5.1 reads BOM-less scripts in the ANSI code page).
#
# stdout (UTF-8, one record per line):
#   maxdim <n>            OcrEngine.MaxImageDimension
#   lang <tag>            recognizer language (used language, or every available one with -ListLanguages)
#   available <t1,t2..>   installed OCR languages (when the requested one is missing)
#   total <n>             number of images that will be read
#   progress <i>/<n>
#   skip <file> <reason>  image skipped (too_large WxH)
#   fail <file> <msg>     image could not be read
#   done <withText> <skipped> <failed>
#   error <code> <detail> codes: bad_args, no_dir, no_images, lang_missing, winrt, fatal
# Exit codes: 0 ok, 2 bad arguments / nothing to do, 3 OCR language not installed, 4 WinRT/OCR not available, 1 other error
param(
  [string]$Dir = '',
  [string]$Lang = 'ko',
  [string]$Pattern = '*.jpg',
  [string]$Out = '',
  [int]$Limit = 0,
  [switch]$ListLanguages
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Write our own UTF-8 (no BOM) stream to stdout so the console code page never matters.
$utf8 = New-Object System.Text.UTF8Encoding($false)
try { [Console]::OutputEncoding = $utf8 } catch { }
$stdout = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), $utf8)
$stdout.AutoFlush = $true
$stdout.NewLine = "`n"
function Say([string]$s) { $stdout.WriteLine($s) }
function OneLine([string]$s) { if ($null -eq $s) { return '' }; return ($s -replace '[\r\n\t]+', ' ').Trim() }

function JStr([string]$s) {
  if ($null -eq $s) { return 'null' }
  if ($s -notmatch '[\\"\x00-\x1f]') { return '"' + $s + '"' }
  $sb = New-Object System.Text.StringBuilder ($s.Length + 8)
  [void]$sb.Append('"')
  foreach ($ch in $s.ToCharArray()) {
    $c = [int]$ch
    if ($c -eq 34) { [void]$sb.Append('\"') }
    elseif ($c -eq 92) { [void]$sb.Append('\\') }
    elseif ($c -eq 10) { [void]$sb.Append('\n') }
    elseif ($c -eq 13) { [void]$sb.Append('\r') }
    elseif ($c -eq 9) { [void]$sb.Append('\t') }
    elseif ($c -lt 32) { [void]$sb.Append(('\u{0:x4}' -f $c)) }
    else { [void]$sb.Append($ch) }
  }
  [void]$sb.Append('"')
  return $sb.ToString()
}
function Num($v) { return ([int][Math]::Floor([double]$v + 0.5)).ToString([Globalization.CultureInfo]::InvariantCulture) }

function Load-WinRT {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Foundation.IAsyncOperation`1, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
  $null = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType = WindowsRuntime]
  $null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime]
  $script:AsTaskOp = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
  } | Select-Object -First 1
  if ($null -eq $script:AsTaskOp) { throw 'WindowsRuntimeSystemExtensions.AsTask<T>(IAsyncOperation<T>) not found' }
}

function Await($op, [Type]$type) {
  $task = $script:AsTaskOp.MakeGenericMethod($type).Invoke($null, @($op))
  [void]$task.Wait(-1)
  return $task.Result
}

function Get-Engine([string]$tag) {
  $engine = $null
  try { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag)) } catch { $engine = $null }
  if ($null -ne $engine) { return $engine }
  # "ko" -> an installed recognizer with the same primary language (ko-KR)
  $primary = $tag.Split('-')[0].ToLowerInvariant()
  foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
    if ($l.LanguageTag.Split('-')[0].ToLowerInvariant() -eq $primary) {
      $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l)
      if ($null -ne $engine) { return $engine }
    }
  }
  return $null
}

function Format-Result([string]$name, [int]$w, [int]$h, $res) {
  $lineParts = New-Object System.Collections.Generic.List[string]
  $texts = New-Object System.Collections.Generic.List[string]
  foreach ($ln in $res.Lines) {
    $wordParts = New-Object System.Collections.Generic.List[string]
    $x1 = [double]::MaxValue; $y1 = [double]::MaxValue; $x2 = [double]::MinValue; $y2 = [double]::MinValue
    foreach ($wd in $ln.Words) {
      $r = $wd.BoundingRect
      $wordParts.Add('{"text":' + (JStr $wd.Text) + ',"x":' + (Num $r.X) + ',"y":' + (Num $r.Y) + ',"w":' + (Num $r.Width) + ',"h":' + (Num $r.Height) + '}')
      if ($r.X -lt $x1) { $x1 = [double]$r.X }
      if ($r.Y -lt $y1) { $y1 = [double]$r.Y }
      if (($r.X + $r.Width) -gt $x2) { $x2 = [double]$r.X + $r.Width }
      if (($r.Y + $r.Height) -gt $y2) { $y2 = [double]$r.Y + $r.Height }
    }
    $box = ''
    if ($wordParts.Count -gt 0) { $box = ',"x":' + (Num $x1) + ',"y":' + (Num $y1) + ',"w":' + (Num ($x2 - $x1)) + ',"h":' + (Num ($y2 - $y1)) }
    $texts.Add([string]$ln.Text)
    $lineParts.Add('{"text":' + (JStr $ln.Text) + $box + ',"words":[' + ($wordParts -join ',') + ']}')
  }
  return '{"file":' + (JStr $name) + ',"width":' + $w + ',"height":' + $h + ',"text":' + (JStr ($texts -join "`n")) + ',"lines":[' + ($lineParts -join ',') + ']}'
}

try {
  # ---- arguments (checked again here even though the server already validated them) ----
  if (-not $ListLanguages) {
    if ($Lang -notmatch '^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$') { Say 'error bad_args lang'; exit 2 }
    if ($Pattern -notmatch '^[A-Za-z0-9_.*?-]{1,64}$' -or $Pattern -notmatch '\.(jpe?g|png|bmp|tiff?|gif)$') { Say 'error bad_args pattern'; exit 2 }
    if ($Limit -lt 0 -or $Limit -gt 20000) { Say 'error bad_args limit'; exit 2 }
    if (-not $Dir -or -not [IO.Path]::IsPathRooted($Dir)) { Say 'error bad_args dir'; exit 2 }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { Say 'error no_dir'; exit 2 }
    if (-not $Out -or $Out -notmatch '\.json(\.part)?$') { Say 'error bad_args out'; exit 2 }
    $dirFull = [IO.Path]::GetFullPath($Dir).TrimEnd('\', '/')
    $outParent = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Out)).TrimEnd('\', '/')
    if (-not [string]::Equals($dirFull, $outParent, [StringComparison]::OrdinalIgnoreCase)) { Say 'error bad_args out_not_in_dir'; exit 2 }
  }

  # ---- WinRT ----
  try { Load-WinRT } catch { Say ('error winrt ' + (OneLine $_.Exception.Message)); exit 4 }
  $maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension
  Say ('maxdim ' + $maxDim)

  if ($ListLanguages) {
    foreach ($l in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) { Say ('lang ' + $l.LanguageTag) }
    exit 0
  }

  $engine = Get-Engine $Lang
  if ($null -eq $engine) {
    $avail = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
    Say ('error lang_missing ' + $Lang)
    Say ('available ' + ($avail -join ','))
    exit 3
  }
  Say ('lang ' + $engine.RecognizerLanguage.LanguageTag)

  # ---- files: top folder only, name order ----
  $names = @(Get-ChildItem -LiteralPath $Dir -File | Where-Object { $_.Name -like $Pattern } | ForEach-Object { $_.Name })
  if ($names.Count -eq 0) { Say 'error no_images'; exit 2 }
  [Array]::Sort($names, [StringComparer]::Ordinal)
  if ($Limit -gt 0 -and $names.Count -gt $Limit) { $names = $names[0..($Limit - 1)] }
  $total = $names.Count
  Say ('total ' + $total)

  $sb = New-Object System.Text.StringBuilder
  [void]$sb.Append('[')
  $i = 0; $withText = 0; $skipped = 0; $failed = 0
  foreach ($name in $names) {
    $i++
    $full = [IO.Path]::Combine($dirFull, $name)
    $entry = $null; $stream = $null; $bmp = $null
    try {
      $sf = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($full)) ([Windows.Storage.StorageFile])
      $stream = Await ($sf.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
      $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
      $w = [int]$dec.PixelWidth; $h = [int]$dec.PixelHeight
      if ($w -gt $maxDim -or $h -gt $maxDim) {
        $entry = '{"file":' + (JStr $name) + ',"skipped":"too_large","width":' + $w + ',"height":' + $h + ',"max":' + $maxDim + '}'
        $skipped++
        Say ('skip ' + $name + ' too_large ' + $w + 'x' + $h)
      } else {
        $bmp = Await ($dec.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        $entry = Format-Result $name $w $h $res
        if ($res.Lines.Count -gt 0) { $withText++ }
      }
    } catch {
      $msg = OneLine $_.Exception.GetBaseException().Message
      $entry = '{"file":' + (JStr $name) + ',"error":' + (JStr $msg) + '}'
      $failed++
      Say ('fail ' + $name + ' ' + $msg)
    } finally {
      if ($null -ne $bmp) { try { $bmp.Dispose() } catch { } }
      if ($null -ne $stream) { try { $stream.Dispose() } catch { } }
    }
    if ($i -gt 1) { [void]$sb.Append(",`n") }
    [void]$sb.Append($entry)
    Say ('progress ' + $i + '/' + $total)
  }
  [void]$sb.Append("]`n")
  [IO.File]::WriteAllText($Out, $sb.ToString(), $utf8)
  Say ('done ' + $withText + ' ' + $skipped + ' ' + $failed)
  exit 0
} catch {
  Say ('error fatal ' + (OneLine $_.Exception.GetBaseException().Message))
  exit 1
}
