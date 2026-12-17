# Assemble the desktop app's bundled resources for Windows (x64) into desktop\build\resources\:
#
#   python\      python-build-standalone CPython (install_only_stripped, pruned) + lean locked backend dependencies
#   node\        node.exe (OTP_NODE) for the plan-index and trace readers
#   app\         backend\ (with the built frontend in backend\static), rules\, mcp\ (scripts only),
#                frontend\ (src/lib + src/suites + minimal pure-JS runtime node_modules), desktop\otp_desktop_entry.py
#   mcp-server\  self-contained opentakeoff-mcp package (OTP_MCP_BUNDLE_DIR)
#   dwg2dxf\     trimmed single-file MIT ACadSharp DWG -> DXF reader
#
# Then:  cd desktop\src-tauri; cargo tauri build --bundles nsis --config tauri.bundle.conf.json
#
# Usage: powershell -ExecutionPolicy Bypass -File desktop\scripts\assemble-resources.ps1 [-SkipFrontendBuild]
# Downloads are verified against the publisher's SHA-256 sums. Nothing here reads or writes secrets.
param([switch]$SkipFrontendBuild)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
# A native command that fails stops the script (PowerShell 7.3+; Windows PowerShell 5.1 ignores it, hence the
# explicit exit-code checks below as well). Before, tar failed and the next line ran against a missing python.exe.
$PSNativeCommandUseErrorActionPreference = $true

function Assert-Exit([string]$What) {
  if ($LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)" }
}

$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
$Desktop = Join-Path $Root "desktop"
$Out = Join-Path $Desktop "build\resources"
$Cache = Join-Path $Desktop "build\downloads"
$PatchTool = Join-Path $Desktop "scripts\make_patch_release.py"
$Versions = @{}
Get-Content (Join-Path $Desktop "scripts\versions.env") | Where-Object { $_ -match '^\s*([A-Z_]+)=(.*)$' } | ForEach-Object {
  $Versions[$Matches[1]] = $Matches[2].Trim()
}
$Target = "x86_64-pc-windows-msvc"

foreach ($tool in "uv", "npm", "git") {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "missing tool: $tool" }
}

# Windows' own tar (bsdtar, in System32 since Windows 10 1803), whatever shell or PATH runs this script. Started from
# Git Bash (the workflows' `shell: bash`), `tar` was GNU tar from Git's /usr/bin, which reads "D:\..." as host:path,
# a remote archive ("Cannot connect to D: resolve failed"). Another tar on PATH only if that file is missing; a GNU
# tar then gets --force-local (bsdtar does not take that option).
$Tar = if ($env:SystemRoot) { Join-Path $env:SystemRoot "System32\tar.exe" } else { $null }
if (-not $Tar -or -not (Test-Path -LiteralPath $Tar)) {
  $found = Get-Command tar -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $found) { throw "missing tool: tar" }
  $Tar = $found.Source
  Write-Warning "no $env:SystemRoot\System32\tar.exe: using $Tar"
}
$TarFlags = @()
if (((& $Tar --version) | Select-Object -First 1) -match 'GNU tar') { $TarFlags = @("--force-local") }
Assert-Exit "$Tar --version"
function Invoke-Tar {
  & $Tar @TarFlags @args
  Assert-Exit "tar $($args -join ' ')"
}

function Fetch([string]$Url, [string]$Name) {
  New-Item -ItemType Directory -Force -Path $Cache | Out-Null
  $dest = Join-Path $Cache $Name
  if (-not (Test-Path $dest) -or (Get-Item $dest).Length -eq 0) {
    Invoke-WebRequest -Uri $Url -OutFile "$dest.part" -UseBasicParsing
    Move-Item -Force "$dest.part" $dest
  }
  return $dest
}

function Verify([string]$File, [string]$SumsFile, [string]$Name) {
  $line = Get-Content $SumsFile | Where-Object { $_ -match "\s\*?$([regex]::Escape($Name))$" } | Select-Object -First 1
  if (-not $line) { throw "no checksum for $Name in $SumsFile" }
  $expected = ($line -split '\s+')[0].ToLower()
  $actual = (Get-FileHash -Algorithm SHA256 $File).Hash.ToLower()
  if ($actual -ne $expected) { Remove-Item -Force $File; throw "checksum mismatch for ${Name}: $actual != $expected" }
}

Write-Host "== target $Target; output $Out"
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force -Path (Join-Path $Out "app") | Out-Null

# ---- Python ---------------------------------------------------------------------------------------------
$pbs = "cpython-$($Versions.PYTHON_VERSION)+$($Versions.PBS_RELEASE)-$Target-install_only_stripped.tar.gz"
$pbsBase = if ($Versions.PBS_BASE_URL) { $Versions.PBS_BASE_URL } else { "https://github.com/astral-sh/python-build-standalone/releases/download" }
$sums = Fetch "$pbsBase/$($Versions.PBS_RELEASE)/SHA256SUMS" "pbs-$($Versions.PBS_RELEASE)-SHA256SUMS"
$archive = Fetch "$pbsBase/$($Versions.PBS_RELEASE)/$pbs" $pbs
Verify $archive $sums $pbs
Invoke-Tar -xzf $archive -C $Out
$Py = Join-Path $Out "python\python.exe"
if (-not (Test-Path -LiteralPath $Py)) { throw "no $Py after unpacking $archive" }
& $Py -c "import sys; assert sys.version_info[:2] == (3, 12), sys.version"
Assert-Exit "the bundled Python 3.12 check"
$Site = (& $Py -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
Assert-Exit "reading the bundled Python's site-packages"
Write-Host "== installing the locked dependencies into $Site"
uv pip install --python $Py --target $Site --require-hashes --no-deps --only-binary :all: -r (Join-Path $Desktop "requirements.lock")
if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }
Write-Host "== pruning non-runtime bloat from bundled python and site-packages"
& $Py $PatchTool prune-python --python-dir (Join-Path $Out "python")
Assert-Exit "prune-python"

# ---- Node.js --------------------------------------------------------------------------------------------
$nodeName = "node-v$($Versions.NODE_VERSION)-win-x64"
$nodeSums = Fetch "https://nodejs.org/dist/v$($Versions.NODE_VERSION)/SHASUMS256.txt" "node-v$($Versions.NODE_VERSION)-SHASUMS256.txt"
$nodeZip = Fetch "https://nodejs.org/dist/v$($Versions.NODE_VERSION)/$nodeName.zip" "$nodeName.zip"
Verify $nodeZip $nodeSums "$nodeName.zip"
$nodeTmp = Join-Path $Cache "node-extract"
if (Test-Path $nodeTmp) { Remove-Item -Recurse -Force $nodeTmp }
Expand-Archive -Path $nodeZip -DestinationPath $nodeTmp
New-Item -ItemType Directory -Force -Path (Join-Path $Out "node") | Out-Null
Copy-Item (Join-Path $nodeTmp "$nodeName\node.exe"), (Join-Path $nodeTmp "$nodeName\LICENSE") (Join-Path $Out "node")
$NodeDir = Join-Path $Out "node"
& (Join-Path $NodeDir "node.exe") --version
Assert-Exit "bundled node --version"

# ---- Application files ----------------------------------------------------------------------------------
if (-not $SkipFrontendBuild) {
  Write-Host "== building the frontend (into backend\static)"
  Push-Location (Join-Path $Root "frontend")
  npm ci --no-audit --no-fund; Assert-Exit "npm ci (frontend)"
  npm run build; Assert-Exit "npm run build (frontend)"
  Pop-Location
}
if (-not (Test-Path (Join-Path $Root "backend\static\index.html"))) { throw "backend\static has no built frontend" }

Write-Host "== copying tracked runtime app files (backend, rules, mcp scripts, frontend/src/lib + suites)"
Push-Location $Root
$list = Join-Path $Cache "app-files.txt"
$files = @(git ls-files backend rules mcp frontend/src/lib frontend/src/suites |
  Where-Object { $_ -notmatch '^(backend/tests/|mcp/test/)' -and $_ -notmatch '\.env$' })
Assert-Exit "git ls-files"
if ($files.Count -eq 0) { throw "git ls-files listed no app files" }
# LF line ends, no BOM: Set-Content wrote CRLF on Windows, and GNU tar takes the "\r" as part of each name.
[System.IO.File]::WriteAllText($list, (($files -join "`n") + "`n"), [System.Text.Encoding]::ASCII)
$appTar = Join-Path $Cache "app-files.tar"
Invoke-Tar -cf $appTar -T $list
Pop-Location
Invoke-Tar -xf $appTar -C (Join-Path $Out "app")
Copy-Item -Recurse (Join-Path $Root "backend\static") (Join-Path $Out "app\backend\static")
New-Item -ItemType Directory -Force -Path (Join-Path $Out "app\desktop") | Out-Null
Copy-Item (Join-Path $Desktop "python\otp_desktop_entry.py") (Join-Path $Out "app\desktop")
Copy-Item (Join-Path $Root "LICENSE"), (Join-Path $Root "THIRD-PARTY-NOTICES.md") (Join-Path $Out "app")

Write-Host "== installing minimal pure-JS Node runtime deps for app\frontend (skipping duplicate app\mcp\node_modules)"
$FeApp = Join-Path $Out "app\frontend"
& $Py $PatchTool write-minimal-frontend-pkg `
  --lock (Join-Path $Root "frontend\package-lock.json") `
  --pkg (Join-Path $Root "frontend\package.json") `
  --out (Join-Path $FeApp "package.json")
Assert-Exit "write-minimal-frontend-pkg"
$env:PATH = "$NodeDir;$env:PATH"
npm --prefix $FeApp install --omit=dev --omit=optional --ignore-scripts --no-audit --no-fund --no-package-lock
Assert-Exit "npm install (minimal app\frontend)"
& $Py $PatchTool prune-node-modules --dir (Join-Path $FeApp "node_modules")
Assert-Exit "prune-node-modules (app\frontend)"

if ($env:OTP_DOOR_MODEL_URL) {
  Write-Host "== optional door-detector ONNX weights from OTP_DOOR_MODEL_URL"
  $DoorModel = (Get-Content (Join-Path $Root "backend\door_detect_settings.json") -Raw | ConvertFrom-Json).model
  $DoorFile = ($DoorModel.file -split "/")[-1]
  Fetch $env:OTP_DOOR_MODEL_URL $DoorFile
  $DoorCached = Join-Path $Cache $DoorFile
  if ((Get-FileHash -Algorithm SHA256 $DoorCached).Hash.ToLower() -ne $DoorModel.sha256) { Remove-Item -Force $DoorCached; throw "door model sha256 mismatch" }
  New-Item -ItemType Directory -Force -Path (Join-Path $Out "app\models\door-detector") | Out-Null
  Copy-Item $DoorCached (Join-Path $Out "app\models\door-detector\")
} else {
  Write-Host "== skipping optional external door-detector weights (using local vector + Claude/Gemini vision)"
}

Write-Host "== the opentakeoff-mcp server: self-contained copy for offline use (backend gets OTP_MCP_BUNDLE_DIR)"
$McpSrc = if ($env:OTP_MCP_SOURCE) { $env:OTP_MCP_SOURCE } else { Join-Path $Root "mcp" }
$McpBuild = Join-Path $McpSrc "scripts\build-package.mjs"
if (Test-Path $McpBuild) {
  node $McpBuild --out (Join-Path $Out "mcp-server") --with-deps
  if ($LASTEXITCODE -ne 0) { throw "building the bundled MCP server failed" }
  & (Join-Path $NodeDir "node.exe") --check (Join-Path $Out "mcp-server\index.js")
  if ($LASTEXITCODE -ne 0) { throw "the bundled MCP server does not parse" }
} else {
  Write-Warning "$McpBuild not found: no bundled MCP server (Settings offers npx only)"
}

Write-Host "== bundling trimmed dwg2dxf.exe (MIT ACadSharp DWG -> DXF reader)"
$DwgProj = Join-Path $Root "backend\reading\dwg2dxf\Dwg2Dxf.csproj"
$DwgOut = Join-Path $Out "dwg2dxf"
if (Test-Path $DwgProj) {
  if (Get-Command dotnet -ErrorAction SilentlyContinue) {
    New-Item -ItemType Directory -Force -Path $DwgOut | Out-Null
    dotnet publish $DwgProj -c Release -r win-x64 --self-contained true `
      /p:PublishSingleFile=true /p:EnableCompressionInSingleFile=true `
      /p:PublishTrimmed=true /p:TrimMode=partial /p:JsonSerializerIsReflectionEnabledByDefault=true `
      /p:DebugType=none /p:DebugSymbols=false /p:RestoreLockedMode=false -o $DwgOut
    Assert-Exit "dotnet publish Dwg2Dxf"
    Get-ChildItem -Path $DwgOut -Filter "*.pdb" -ErrorAction SilentlyContinue | Remove-Item -Force
    $DwgExe = Join-Path $DwgOut "dwg2dxf.exe"
    if (-not (Test-Path -LiteralPath $DwgExe)) {
      $AltExe = Join-Path $DwgOut "Dwg2Dxf.exe"
      if (Test-Path -LiteralPath $AltExe) { Move-Item -Force $AltExe $DwgExe }
    }
    if (-not (Test-Path -LiteralPath $DwgExe)) { throw "missing $DwgExe after dotnet publish" }
    & $DwgExe --version
    Assert-Exit "bundled dwg2dxf.exe --version"
    Copy-Item (Join-Path $Root "backend\reading\dwg2dxf\notices\ACadSharp-LICENSE.txt") $DwgOut -Force
  } else {
    Write-Warning "dotnet SDK not found: skipping bundled dwg2dxf.exe (users can still use ODA File Converter or DXF/PDF)"
  }
}

Write-Host "== precompiling bytecode"
# Best effort, as in assemble-resources.sh (`|| true`): a file that does not compile is compiled at first import.
& { $PSNativeCommandUseErrorActionPreference = $false; & $Py -m compileall -q -j 0 (Join-Path $Out "app\backend") $Site | Out-Null }

$commit = (git -C $Root rev-parse HEAD).Trim()
Assert-Exit "git rev-parse HEAD"
$buildInfoArgs = @(
  $PatchTool, "write-build-info",
  "--resources", $Out,
  "--lock", (Join-Path $Desktop "requirements.lock"),
  "--commit", $commit,
  "--target", $Target,
  "--python", "$($Versions.PYTHON_VERSION)+$($Versions.PBS_RELEASE)",
  "--node", $Versions.NODE_VERSION,
  "--tauri-conf", (Join-Path $Desktop "src-tauri\tauri.conf.json")
)
if ($env:VERSION -and $env:VERSION.Trim()) {
  $buildInfoArgs += @("--version", $env:VERSION.Trim())
}
& $Py @buildInfoArgs
Assert-Exit "write-build-info"
Write-Host "== done. Next: cd desktop\src-tauri; cargo tauri build --bundles nsis --config tauri.bundle.conf.json"
