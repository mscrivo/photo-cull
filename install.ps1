# Installs or updates photo-cull for the current user. No administrator rights needed. Paste into PowerShell:
#   irm https://raw.githubusercontent.com/mscrivo/photo-cull/main/install.ps1 | iex
# To install from a zip you already have: .\install.ps1 -Zip C:\path\to\photo-cull.zip

function Install-PhotoCull {
    param([string]$Zip)
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # Windows PowerShell downloads very slowly with the progress bar on
    $app = Join-Path $env:LOCALAPPDATA 'Programs\photo-cull'
    $tmp = Join-Path ([IO.Path]::GetTempPath()) "photo-cull-$([guid]::NewGuid())"
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        if (-not $Zip) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            $release = Invoke-RestMethod 'https://api.github.com/repos/mscrivo/photo-cull/releases/latest'
            Write-Host "Downloading photo-cull $($release.tag_name)..."
            $Zip = Join-Path $tmp 'photo-cull.zip'
            Invoke-WebRequest $release.zipball_url -OutFile $Zip -UseBasicParsing
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory((Resolve-Path $Zip).Path, (Join-Path $tmp 'files'))
        $new = Get-ChildItem (Join-Path $tmp 'files') -Recurse -Filter photo-cull.cmd | Select-Object -First 1
        if (-not $new) { throw 'The download does not contain photo-cull.' }

        New-Item -ItemType Directory $app -Force | Out-Null
        # clear out the old version, but keep the Python environment so an update is quick
        Get-ChildItem $app -Force | Where-Object Name -ne '.venv' | Remove-Item -Recurse -Force
        Get-ChildItem $new.DirectoryName -Force | Copy-Item -Destination $app -Recurse -Force

        $shell = New-Object -ComObject WScript.Shell
        foreach ($place in 'Programs', 'Desktop') {
            $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) 'photo-cull.lnk'))
            $link.TargetPath = Join-Path $app 'photo-cull.cmd'
            $link.WorkingDirectory = $app
            $link.IconLocation = Join-Path $app 'photo-cull.ico'
            $link.Save()
        }
        $version = (Select-String -Path (Join-Path $app 'pyproject.toml') -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
        Write-Host "photo-cull $version is installed. Start it from your desktop or the Start menu." -ForegroundColor Green
    }
    finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}

Install-PhotoCull @args
