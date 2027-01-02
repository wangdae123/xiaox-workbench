$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw '此脚本适用于 Windows。' }

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venv = Join-Path $repo '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$env:PYTHONUTF8 = '1'

function Invoke-Checked([string] $Program, [string[]] $Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "命令失败（退出码 $LASTEXITCODE）：$Program" }
}

function Install-Package([string] $Id, [string[]] $Options = @()) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (!$winget) { throw "缺少 Windows 应用安装程序（WinGet），请安装或更新后再运行。缺少的依赖：$Id" }
    Invoke-Checked $winget.Source (@('install', '--exact', '--id', $Id, '--source', 'winget',
        '--silent', '--accept-source-agreements', '--accept-package-agreements') + $Options)
}

function Find-Python312 {
    $pythonPaths = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:ProgramFiles 'Python312\python.exe'),
        (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    )
    foreach ($candidate in $pythonPaths) {
        if (!$candidate -or $candidate -like '*\Microsoft\WindowsApps\*' -or !(Test-Path -LiteralPath $candidate)) { continue }
        $version = & $candidate -c 'import sys; print(sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32)'
        if ($LASTEXITCODE -eq 0 -and $version -eq 'True') { return $candidate }
    }
    return $null
}

function Find-JavaHome {
    $javac = Get-Command javac.exe -ErrorAction SilentlyContinue
    $javaHomes = @($env:JAVA_HOME, [Environment]::GetEnvironmentVariable('JAVA_HOME', 'Machine'))
    if ($javac) { $javaHomes += (Join-Path (Split-Path $javac.Source) '..') }
    $javaHomes += @(Get-ChildItem (Join-Path $env:ProgramFiles 'Eclipse Adoptium\jdk-*') -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -ExpandProperty FullName)
    foreach ($candidate in $javaHomes) {
        if (!$candidate -or !(Test-Path -LiteralPath (Join-Path $candidate 'bin\javac.exe'))) { continue }
        $release = Get-Content -Raw -LiteralPath (Join-Path $candidate 'release') -ErrorAction SilentlyContinue
        if ($release -match '(?m)^JAVA_VERSION="(\d+)' -and [int] $Matches[1] -ge 17) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    return $null
}

if (!(Test-Path -LiteralPath $python)) {
    $systemPython = Find-Python312
    if (!$systemPython) {
        Install-Package 'Python.Python.3.12' @('--architecture', 'x64', '--scope', 'user')
        $systemPython = Find-Python312
    }
    if (!$systemPython) { throw '找不到 64 位 Python 3.12。请完成安装后重试。' }
    Invoke-Checked $systemPython @('-m', 'venv', $venv)
}

$javaHome = Find-JavaHome
if (!$javaHome) {
    Install-Package 'EclipseAdoptium.Temurin.21.JDK' @('--architecture', 'x64')
    $javaHome = Find-JavaHome
}
if (!$javaHome) { throw '找不到 JDK 17 或更高版本。请完成安装后重试。' }
$env:JAVA_HOME = $javaHome
[IO.File]::WriteAllText((Join-Path $venv 'java-home.txt'), $javaHome, $utf8)

if (!(Test-Path -LiteralPath (Join-Path $env:ProgramFiles '7-Zip\7z.exe')) -and
    !(Get-Command 7z.exe, 7zz.exe -ErrorAction SilentlyContinue)) {
    Install-Package '7zip.7zip' @('--architecture', 'x64')
}
if (!(Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\msvcp140.dll'))) {
    Install-Package 'Microsoft.VCRedist.2015+.x64'
}

Write-Host '正在准备小X的 Python 环境、本地 OCR 和图纸查找…'
Invoke-Checked $python @('-m', 'pip', '--disable-pip-version-check', 'install', '--only-binary=:all:',
    '-r', (Join-Path $repo 'requirements-windows.txt'))
$env:PYTHONPATH = Join-Path $repo 'processors'
Invoke-Checked $python @('-B', '-c', 'import drawing_lookup, lookup_report, room_geometry; from windows_pdf_reader import ocr_engine; ocr_engine()')

Write-Host '正在准备设备清单的离线 XLS 导出…'
$mavenName = 'apache-maven-3.9.12'
$mavenRoot = Join-Path $venv $mavenName
$mavenConfig = Join-Path $mavenRoot 'bin\m2.conf'
if (!(Test-Path -LiteralPath $mavenConfig)) {
    $stage = Join-Path $venv ('maven-download-' + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $stage | Out-Null
    try {
        $archive = Join-Path $stage 'maven.zip'
        $url = 'https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.9.12/apache-maven-3.9.12-bin.zip'
        $expected = '0ef0d074761a55e7b982fd7f2cd6ea2da028289c73156ebd488c0513efbff8a64ac5bc0c11c3b8bbced930ce15238ecef344b0e065ae54f7cdca8c86cf39e736'
        Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing
        if ((Get-FileHash -Algorithm SHA512 -LiteralPath $archive).Hash -ne $expected) { throw 'Maven 下载校验失败。' }
        Expand-Archive -LiteralPath $archive -DestinationPath $stage
        Move-Item -LiteralPath (Join-Path $stage $mavenName) -Destination $mavenRoot
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}

$target = Join-Path $repo 'processors\poi\target'
$dependencies = Join-Path $target 'dependencies.txt'
$mavenBoot = Get-ChildItem -LiteralPath (Join-Path $mavenRoot 'boot') -Filter 'plexus-classworlds-*.jar' -File
$java = Join-Path $javaHome 'bin\java.exe'
# Keep launcher arguments ASCII. Some Windows JDK versions decode arguments
# with the system code page while still supporting a Unicode working directory.
$relativeMaven = ".venv/$mavenName"
Push-Location -LiteralPath $repo
try {
    Invoke-Checked $java @('-classpath', "$relativeMaven/boot/$($mavenBoot.Name)",
        "-Dclassworlds.conf=$relativeMaven/bin/m2.conf", "-Dmaven.home=$relativeMaven",
        '-Dmaven.multiModuleProjectDirectory=.', '-Dmaven.repo.local=.venv/maven-repository',
        'org.codehaus.plexus.classworlds.launcher.Launcher', '-B', '-q', '-f', 'processors/poi/pom.xml', 'compile',
        'org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath', '-Dmdep.outputFile=target/dependencies.txt')
} finally {
    Pop-Location
}
$classpath = (Join-Path $target 'classes') + ';' + [IO.File]::ReadAllText($dependencies).Trim()
[IO.File]::WriteAllText((Join-Path $target 'poi-classpath.txt'), $classpath, $utf8)

$panel = Join-Path $repo 'panel'
$descriptor = ConvertTo-Json -Compress -InputObject @{ workspace = $repo }
[IO.File]::WriteAllText((Join-Path $panel 'runtime.json'), $descriptor, $utf8)
Write-Host "`n小X 依赖安装完成。请在 DeepSeek Harness 中安装并启用以下插件目录："
Write-Host $panel
