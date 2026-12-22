param(
  [Parameter(Mandatory = $true)][string]$JsonPath,
  [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
$src = (Resolve-Path -LiteralPath $JsonPath).Path
if ([string]::IsNullOrWhiteSpace($OutputPath)) {
  $OutputPath = [IO.Path]::ChangeExtension($src, ".scc")
}
$data = Get-Content -LiteralPath $src -Raw -Encoding UTF8 | ConvertFrom-Json
$json = $data | ConvertTo-Json -Depth 100
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::Open($OutputPath, [IO.Compression.ZipArchiveMode]::Create)
try {
  $utf8 = New-Object System.Text.UTF8Encoding($false)
  foreach ($item in @(
      @{ Name = "rulepack.json"; Body = $json },
      @{ Name = "manifest.json"; Body = '{"format":"mujian.cleaning-pack","format_version":1}' }
    )) {
    $entry = $zip.CreateEntry($item.Name, [IO.Compression.CompressionLevel]::Optimal)
    $stream = $entry.Open()
    $writer = New-Object System.IO.StreamWriter($stream, $utf8)
    $writer.Write($item.Body)
    $writer.Dispose()
  }
} finally {
  $zip.Dispose()
}
Write-Host "已生成：$OutputPath"
