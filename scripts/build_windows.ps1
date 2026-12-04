<#
.SYNOPSIS
    Сборка site-check для Windows с версией из site_check.py.
.DESCRIPTION
    Собирает автономный .exe через PyInstaller. Версия берётся из __version__
    в site_check.py и подставляется в имя файла.
.PARAMETER Clean
    Удалить build/ и dist/ перед сборкой.
.PARAMETER SkipDeps
    Не обновлять зависимости из requirements.txt.
.EXAMPLE
    .\scripts\build_windows.ps1
    .\scripts\build_windows.ps1 -Clean
#>
param(
    [switch]$Clean,
    [switch]$SkipDeps
)

$ErrorActionPreference = "Stop"
$VenvActivated = $false

try {
    # 1. Корень проекта (родитель папки scripts)
    $Root = Split-Path -Parent $PSScriptRoot
    Set-Location $Root

    # 2. Извлекаем версию из site_check.py
    $VersionLine = Select-String -Path "site_check.py" -Pattern '^__version__\s*=\s*["'']([^"'']+)["'']' | Select-Object -First 1
    if (-not $VersionLine) {
        Write-Error "Не удалось найти __version__ в site_check.py"
        exit 1
    }
    $Version = $VersionLine.Matches[0].Groups[1].Value
    Write-Host "Версия: $Version" -ForegroundColor Cyan

    # 3. Активируем venv
    if (Test-Path ".\.venv\Scripts\Activate.ps1") {
        . .\.venv\Scripts\Activate.ps1
        $VenvActivated = $true
        Write-Host "Активирован venv" -ForegroundColor Green
    }

    # 4. Обновляем зависимости (если не отключено и есть сеть)
    if (-not $SkipDeps) {
        $client = New-Object System.Net.Sockets.TcpClient
        $hasNet = $client.BeginConnect("pypi.org", 443, $null, $null).AsyncWaitHandle.WaitOne(1500, $false) -and $client.Connected
        $client.Close()

        if ($hasNet) {
            Write-Host "Обновление зависимостей..." -ForegroundColor Cyan
            python -m pip install -r requirements.txt
        } else {
            Write-Host "Нет доступа к PyPI, пропускаем обновление зависимостей" -ForegroundColor Yellow
        }
    }

    # 5. Очистка артефактов
    if ($Clean) {
        Write-Host "Очистка build/, dist/ и .spec..." -ForegroundColor Cyan
        Remove-Item -Recurse -Force build, dist, *.spec -ErrorAction SilentlyContinue
    }

    # 6. Сборка
    $ExeName = "site-check-windows-$Version"
    Write-Host "Сборка: $ExeName.exe" -ForegroundColor Cyan

    python -m PyInstaller `
        --onefile `
        --console `
        --name $ExeName `
        --specpath build `
        --collect-all tkinter `
        site_check.py `
        --noconfirm

    if ($LASTEXITCODE -ne 0) {
        Write-Error "PyInstaller завершился с ошибкой"
        exit $LASTEXITCODE
    }

    # 7. Проверка запуска
    $ExePath = Join-Path "dist" "$ExeName.exe"
    if (-not (Test-Path $ExePath)) {
        Write-Error "Ожидаемый файл не найден: $ExePath"
        exit 1
    }
    & $ExePath --help | Out-Host

    # 8. Генерация и верификация контрольной суммы (аналог sha256sum -c)
    Write-Host "Генерация и проверка контрольной суммы..." -ForegroundColor Cyan
    $Hash = (Get-FileHash -Path $ExePath -Algorithm SHA256).Hash.ToLower()
    $ChecksumFile = "$ExePath.sha256"
    
    # Записываем в формате GNU (LF без BOM), чтобы файл читался и в Astra Linux
    $ChecksumContent = "$Hash  $ExeName.exe`n"
    [System.IO.File]::WriteAllText((Join-Path (Get-Location) $ChecksumFile), $ChecksumContent)

    # Читаем созданный .sha256 и сверяем (как sha256sum -c)
    $SavedLine = (Get-Content -Path $ChecksumFile -TotalCount 1).Trim()
    $ExpectedHash, $TargetFile = $SavedLine -split '\s+', 2
    $ActualHash = (Get-FileHash -Path (Join-Path "dist" $TargetFile) -Algorithm SHA256).Hash.ToLower()

    if ($ActualHash -eq $ExpectedHash) {
        Write-Host "${TargetFile}: ЦЕЛ (SHA256 совпал)" -ForegroundColor Green
    } else {
        Write-Error "${TargetFile}: ПОВРЕЖДЕН (ожидался $ExpectedHash, получен $ActualHash)"
        exit 1
    }
}
finally {
    # Сработает при любом исходе (успех, ошибка или Ctrl+C)
    if ($VenvActivated -and (Get-Command deactivate -ErrorAction SilentlyContinue)) {
        deactivate
        Write-Host "venv деактивирован" -ForegroundColor DarkGray
    }
}