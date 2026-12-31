# 构建 OpenViking 个人版安装程序
# 用法：powershell -ExecutionPolicy Bypass -File scripts\build.ps1
# 前置：已准备 build\runtime（便携 Python + Node + 离线依赖 + installer 引擎 + marketplace.zip）
param(
    [string]$InnoCompiler = "",
    [string]$Compression = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root "build\runtime"
$dist = Join-Path $root "build\dist"
$appDist = Join-Path $dist "app"

# 更新日志随程序发布给使用者看：当前版本没写说明就不打包（中英文双份均需覆盖）
$version = (Get-Content (Join-Path $root "app\VERSION") -Raw).Trim()
$changelog = Get-Content (Join-Path $root "app\更新日志.md") -Raw -Encoding UTF8
if ($changelog -notmatch "(?m)^## $([regex]::Escape($version))\s*[（(]") {
    throw "app\更新日志.md 缺少 $version 版本的说明，请先补充再打包"
}
$changelogEnPath = Join-Path $root "app\CHANGELOG.md"
if (Test-Path $changelogEnPath) {
    $changelogEn = Get-Content $changelogEnPath -Raw -Encoding UTF8
    if ($changelogEn -notmatch "(?m)^## $([regex]::Escape($version))\s*[（(]") {
        throw "app\CHANGELOG.md 缺少 $version 版本的英文说明，请先补充再打包"
    }
}

if (-not (Test-Path (Join-Path $runtime "python\python.exe"))) {
    throw "缺少 build\runtime\python\python.exe，请先准备便携运行时"
}

if (-not $InnoCompiler) {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    $InnoCompiler = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $InnoCompiler) { throw "未找到 Inno Setup 6（ISCC.exe）" }

Write-Host "[1/4] 校验便携运行时（补丁 + 隔离模式导入冒烟测试）..."
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
& (Join-Path $runtime "python\python.exe") -s (Join-Path $root "scripts\prepare_runtime.py") --runtime $runtime --remove-orphans
if ($LASTEXITCODE -ne 0) { throw "运行时校验失败，已中断打包（见上方报错）" }
# 刷新依赖版本清单（docs 下）；只是记录，失败不阻断打包
& (Join-Path $runtime "python\python.exe") -s -B (Join-Path $root "scripts\generate_versions.py")
if ($LASTEXITCODE -ne 0) { Write-Warning "依赖版本清单未更新（见上方报错）" }

Write-Host "[2/4] 组装应用文件..."
# 由 docs 下的手册重新生成程序内的「使用指南」页
& (Join-Path $runtime "python\python.exe") -s -B (Join-Path $root "scripts\build_guide.py")
if ($LASTEXITCODE -ne 0) { throw "使用指南生成失败" }
if (Test-Path $dist) { Remove-Item $dist -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Path $appDist -Force | Out-Null
Copy-Item (Join-Path $root "app\*") $appDist -Recurse -Force
# 应用图标：放入 app\assets，供托盘、窗口、快捷方式使用
$assetsDist = Join-Path $appDist "assets"
New-Item -ItemType Directory -Path $assetsDist -Force | Out-Null
Copy-Item (Join-Path $root "assets\openviking.ico") (Join-Path $assetsDist "openviking.ico") -Force

Write-Host "[3/4] 编译启动器..."

# 编译 C# 启动器（使用 .NET Framework 自带 csc.exe，无需额外依赖）
$csc = @(
    "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $csc) { throw "未找到 csc.exe（需要 .NET Framework 4）" }
$iconArg = Join-Path $root "assets\openviking.ico"
& $csc /nologo /target:winexe /win32icon:"$iconArg" /out:"$dist\OpenViking.exe" /reference:System.Windows.Forms.dll (Join-Path $root "packaging\launcher.cs")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path "$dist\OpenViking.exe")) { throw "启动器编译失败" }

Write-Host "[4/4] Inno Setup 生成安装包..."
# 运行时指纹写进安装包：升级时运行时没变就跳过。须在所有改动运行时的步骤之后计算
& (Join-Path $runtime "python\python.exe") -s -B (Join-Path $root "scripts\runtime_fingerprint.py") --runtime $runtime --output (Join-Path $dist "runtime-id.txt")
if ($LASTEXITCODE -ne 0) { throw "运行时指纹计算失败" }
$isccArgs = @()
if ($Compression) { $isccArgs += "/DCompressionLevel=$Compression" }
$isccArgs += (Join-Path $root "packaging\openviking-personal.iss")
& $InnoCompiler @isccArgs
if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }

# 留一份本版本的程序快照，下个版本写更新日志时和它对比（工程没有提交历史）
$snapshot = Join-Path $root "build\release-snapshots\$version"
if (Test-Path $snapshot) { Remove-Item $snapshot -Recurse -Force }
New-Item -ItemType Directory -Path $snapshot -Force | Out-Null
Copy-Item (Join-Path $root "app\*") $snapshot -Recurse -Force
Get-ChildItem $snapshot -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Get-ChildItem (Join-Path $root "dist\OpenViking-personal-setup-*.exe") | ForEach-Object {
    Write-Host ("完成: {0} ({1:N1} MB)" -f $_.FullName, ($_.Length / 1MB))
}
