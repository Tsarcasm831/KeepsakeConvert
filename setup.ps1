# Sets up KeepsakeConvert: the free conversion programs, then its own Python packages.
# Safe to run again. It never restarts the computer.
param([switch]$Shortcut)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$programs = @(
    @{ Name = 'Visual C++ runtime'; Id = 'Microsoft.VCRedist.2015+.x64'; Paths = @("$env:WINDIR\System32\vcruntime140_1.dll"); Override = '/quiet /norestart' },
    @{ Name = 'LibreOffice'; Id = 'TheDocumentFoundation.LibreOffice'; Paths = @("$env:ProgramFiles\LibreOffice\program\soffice.com"); Custom = '/norestart REBOOT=ReallySuppress' },
    @{ Name = 'Calibre'; Id = 'calibre.calibre'; Paths = @("$env:ProgramFiles\Calibre2\ebook-convert.exe"); Custom = '/norestart REBOOT=ReallySuppress' },
    @{ Name = 'Pandoc'; Id = 'JohnMacFarlane.Pandoc'; Paths = @("$env:LOCALAPPDATA\Pandoc\pandoc.exe", "$env:ProgramFiles\Pandoc\pandoc.exe"); Custom = '/norestart REBOOT=ReallySuppress' },
    @{ Name = 'Tesseract'; Id = 'tesseract-ocr.tesseract'; Paths = @("$env:ProgramFiles\Tesseract-OCR\tesseract.exe") }
)
$missing = @($programs | Where-Object { -not ($_.Paths | Where-Object { Test-Path $_ }) })
if ($missing) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Host 'Windows Package Manager (winget) is missing. Install "App Installer" from the Microsoft Store, then run this again.'
        exit 1
    }
    Write-Host "This will download and install: $(($missing | ForEach-Object { $_.Name }) -join ', ')."
    Write-Host 'Save your open work first, as with any installation.'
    if ((Read-Host 'Continue? (y/n)') -notmatch '^y') { exit 1 }
    foreach ($program in $missing) {
        Write-Host "Installing $($program.Name)..."
        $options = @('install', '--id', $program.Id, '-e', '--source', 'winget', '--accept-package-agreements', '--accept-source-agreements')
        if ($program.Override) { $options += @('--override', $program.Override) }
        if ($program.Custom) { $options += @('--custom', $program.Custom) }
        & winget @options
        if (-not ($program.Paths | Where-Object { Test-Path $_ })) { Write-Host "$($program.Name) could not be installed. The formats that need it will be unavailable." }
    }
}
# A private copy of Python, straight from python.org's own package and checked before use.
# It lives in the runtime folder and does not touch any other Python on this computer.
$python = "$PSScriptRoot\runtime\python.exe"
$version = '3.14.11'

function Get-Checked([string]$Name, [string]$Url, [string]$Sha256, [scriptblock]$Use) {
    # Download, compare with the checksum recorded here, and only then unpack.
    $work = Join-Path ([IO.Path]::GetTempPath()) ('setup-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory $work | Out-Null
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -UseBasicParsing $Url -OutFile "$work\file.zip"
        if ((Get-FileHash "$work\file.zip" -Algorithm SHA256).Hash -ne $Sha256) { throw "The $Name download is not the expected file, so it was not used." }
        Expand-Archive "$work\file.zip" "$work\package"
        & $Use "$work\package"
    } finally { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue }
}

if (-not (Test-Path $python) -or (& $python -c 'import platform; print(platform.python_version())') -ne $version) {
    Write-Host "Downloading Python $version (about 15 MB)..."
    Get-Checked 'Python' "https://api.nuget.org/v3-flatcontainer/python/$version/python.$version.nupkg" '8a4fa1ea5416120d30b6488ac4757cd0ccca3f132e3b7da22d696ccad30090ae' {
        param($package)
        if (Test-Path "$PSScriptRoot\runtime") { Remove-Item "$PSScriptRoot\runtime" -Recurse -Force }
        Copy-Item "$package\tools" "$PSScriptRoot\runtime" -Recurse
    }
}
$ffmpeg = "$PSScriptRoot\engines\ffmpeg"
if (-not (Test-Path "$ffmpeg\ffmpeg.exe") -or -not (Test-Path "$ffmpeg\ffprobe.exe")) {
    Write-Host 'Downloading FFmpeg 9.1, for video and audio (about 120 MB)...'
    Get-Checked 'FFmpeg' 'https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip' 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd' {
        param($package)
        New-Item -ItemType Directory -Force $ffmpeg | Out-Null
        Get-ChildItem $package -Recurse -File | Where-Object { $_.Name -in 'ffmpeg.exe', 'ffprobe.exe', 'LICENSE' } | Copy-Item -Destination $ffmpeg
    }
}
& $python -m pip --version *> $null
if ($LASTEXITCODE) { & $python -m ensurepip *> $null }
& $python -m pip install --disable-pip-version-check --no-warn-script-location -q --only-binary=:all: --require-hashes -r requirements.lock
if ($LASTEXITCODE) { Write-Host 'The Python packages could not be installed. Check the internet connection and run this again.'; exit 1 }
if ($Shortcut) {
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'KeepsakeConvert.lnk'))
    $link.TargetPath = "$PSScriptRoot\KeepsakeConvert.bat"
    $link.WorkingDirectory = $PSScriptRoot
    $link.WindowStyle = 7
    $link.Save()
}
Write-Host 'KeepsakeConvert is ready. Double-click KeepsakeConvert.bat to open it.'
