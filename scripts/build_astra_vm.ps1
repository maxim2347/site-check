param(
    [string]$VMName,
    [string]$VMUser,
    [string]$VMHost,
    [int]$VMPort,
    [string]$RemoteDir,
    [string]$KeyPath,
    [switch]$Clean,
    [switch]$SkipDeps,
    [switch]$KeepRunning # Если вдруг понадобится оставить ВМ включённой
)

$ErrorActionPreference = "Stop"
$LocalProject = Split-Path -Parent $PSScriptRoot

# Читаем конфиг
$ConfigPath = Join-Path $PSScriptRoot "build_astra_vm.local.psd1"
if (-not (Test-Path $ConfigPath)) {
    Write-Error "Не найден файл конфигурации: $ConfigPath. Скопируйте build_astra_vm.local.example.psd1 и заполните его."
    exit 1
}
$Cfg = Import-PowerShellDataFile -Path $ConfigPath

# Берем из конфига, если не передано через параметры запуска
if (-not $VMName)    { $VMName    = $Cfg.VMName }
if (-not $VMUser)    { $VMUser    = $Cfg.VMUser }
if (-not $VMHost)    { $VMHost    = $Cfg.VMHost }
if (-not $VMPort)    { $VMPort    = $Cfg.VMPort }
if (-not $RemoteDir) { $RemoteDir = $Cfg.RemoteDir }
if (-not $KeyPath)   { $KeyPath   = $Cfg.KeyPath }

Write-Host "=== Автоматическая сборка на Astra VM ===" -ForegroundColor Cyan

# Находим VBoxManage.exe (т.к. VirtualBox не добавляет себя в PATH по умолчанию)
$VBoxManage = if (Get-Command "VBoxManage" -ErrorAction SilentlyContinue) {
    "VBoxManage"
} elseif ($env:VBOX_MSI_INSTALL_PATH -and (Test-Path "$env:VBOX_MSI_INSTALL_PATH\VBoxManage.exe")) {
    "$env:VBOX_MSI_INSTALL_PATH\VBoxManage.exe"
} elseif (Test-Path "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe") {
    "C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
} else {
    Write-Error "Не найден VBoxManage.exe. Убедитесь, что Oracle VirtualBox установлен."
    exit 1
}

# 1. Запуск VM в headless-режиме (если не запущена)
$vmState = & $VBoxManage showvminfo $VMName --machinereadable | Select-String 'VMState="(.+)"'
if ($vmState -notmatch 'running') {
    Write-Host "Запуск VM '$VMName'..."
    & $VBoxManage startvm $VMName --type headless
} else {
    Write-Host "VM уже запущена."
}

try {
    # 2. Ожидание доступности SSH (тихая и быстрая проверка через TcpClient)
    Write-Host "Ожидание SSH на ${VMHost}:${VMPort}..." -NoNewline
    $timeout = 120
    $elapsed = 0
    $sshReady = $false

    while ($elapsed -lt $timeout) {
        $tcp = New-Object System.Net.Sockets.TcpClient
        try {
            $async = $tcp.BeginConnect($VMHost, $VMPort, $null, $null)
            if ($async.AsyncWaitHandle.WaitOne(1000, $false) -and $tcp.Connected) {
                $sshReady = $true
                Write-Host " OK!" -ForegroundColor Green
                break
            }
        } catch {}
        finally { $tcp.Close() }

        Write-Host "." -NoNewline
        Start-Sleep -Seconds 3
        $elapsed += 3
    }

    if (-not $sshReady) { Write-Host ""; Write-Error "SSH не стал доступен за $timeout секунд."; exit 1 }

    # Общие аргументы для SSH и SCP
    $sshArgs = @("-i", $KeyPath, "-p", $VMPort, "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes")
    $scpArgs = @("-i", $KeyPath, "-P", $VMPort, "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes")

    # 3. Создание удалённой директории и копирование проекта
    Write-Host "Копирование файлов проекта на VM..."
    & ssh @sshArgs "${VMUser}@${VMHost}" "mkdir -p ${RemoteDir}"

    & scp -r @scpArgs "$LocalProject\site_check.py" "$LocalProject\requirements.txt" "$LocalProject\scripts" "${VMUser}@${VMHost}:${RemoteDir}/"

    # 4. Запуск сборки на удалённой машине
    Write-Host "Запуск сборки на VM..."
    $buildArgs = @()
    if ($Clean) { $buildArgs += "--clean" }
    if ($SkipDeps) { $buildArgs += "--skip-deps" }
    $argsString = $buildArgs -join " "

    $remoteCommand = "cd ${RemoteDir} && sed -i 's/\r$//' scripts/build_astra.sh && chmod +x scripts/build_astra.sh && ./scripts/build_astra.sh ${argsString}"
    & ssh @sshArgs "${VMUser}@${VMHost}" $remoteCommand
    if ($LASTEXITCODE -ne 0) { Write-Error "Сборка на VM завершилась с ошибкой."; exit 1 }

    # 5. Получение результатов
    Write-Host "Копирование результатов обратно..."
    $LocalDist = Join-Path (Get-Location) "dist-astra"
    New-Item -ItemType Directory -Force -Path $LocalDist | Out-Null

    & scp -r @scpArgs "${VMUser}@${VMHost}:${RemoteDir}/dist/*" $LocalDist

    # 6. Проверка контрольных сумм
    Write-Host "Проверка контрольных сумм..."
    Get-ChildItem -Path $LocalDist -Filter "*.sha256" | ForEach-Object {
        $expected = (Get-Content $_.FullName).Split(" ")[0]
        $actual = (Get-FileHash -Path ($_.FullName -replace '\.sha256$', '') -Algorithm SHA256).Hash.ToLower()
        if ($expected -eq $actual) {
            Write-Host "OK: $(Split-Path $_.Name -Leaf)" -ForegroundColor Green
        } else {
            Write-Warning "НЕ СОВПАДАЕТ: $(Split-Path $_.Name -Leaf)"
        }
    }

    Write-Host "=== Сборка завершена успешно ===" -ForegroundColor Green
}
finally {
    # 7. Корректное выключение VM
    if (-not $KeepRunning) {
        $currentState = & $VBoxManage showvminfo $VMName --machinereadable | Select-String 'VMState="(.+)"'
        if ($currentState -match 'running') {
            Write-Host "Выключение VM '$VMName'..." -ForegroundColor Yellow
            & ssh @sshArgs "${VMUser}@${VMHost}" "sudo shutdown -h now" 2>$null

            # Ожидание полного завершения работы VM
            $shutdownTimeout = 60
            $shutdownElapsed = 0
            while ($shutdownElapsed -lt $shutdownTimeout) {
                $stateCheck = & $VBoxManage showvminfo $VMName --machinereadable | Select-String 'VMState="poweroff"'
                if ($stateCheck) {
                    Write-Host "VM успешно выключена." -ForegroundColor Green
                    break
                }
                Start-Sleep -Seconds 3
                $shutdownElapsed += 3
            }
            if ($shutdownElapsed -ge $shutdownTimeout) {
                Write-Warning "VM не успела выключиться за $shutdownTimeout секунд."
            }
        }
    }
}
