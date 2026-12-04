# 🔄 Сборка site-check (Windows + Astra Linux)

Проект собирается в автономные исполняемые файлы для **Windows** и **Astra Linux** с помощью `PyInstaller`. Номер версии автоматически извлекается из переменной `__version__` в файле `site_check.py`.

---

## 1. Требования к окружению

### Общие требования
* **Python 3.10+** (в Astra Linux 1.7 стандартный Python 3.7 может потребовать сборки более новой версии Python или использования совместимого окружения).
* Зависимости проекта (`requirements.txt`):
  * `httpx[http2]>=0.27`
  * `dnspython>=2.4`
* Инструмент сборки: `pyinstaller` (устанавливается в виртуальное окружение).

### Дополнительно для Astra Linux
Для корректной упаковки модуля `tkinter` и работы PyInstaller в системе должны быть установлены системные пакеты:
```bash
sudo apt update
sudo apt install -y python3-tk binutils
```

### Дополнительно для кросс-сборки из Windows через VM
* Установленный **Oracle VirtualBox**.
* Настроенная виртуальная машина с **Astra Linux**, проброшенным SSH-портом (например, `127.0.0.1:2222 -> 22`) и авторизацией по SSH-ключу без пароля.
* Беспарольный `sudo` для команды выключения ВМ (`/sbin/shutdown`) у пользователя сборки.

---

## 2. Подготовка виртуального окружения (первый запуск)

Перед первой сборкой создайте виртуальное окружение в корне проекта:

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
deactivate
```

**Astra Linux (Bash):**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt pyinstaller
deactivate
```

---

## 3. Автоматическая сборка скриптами

### 3.1. Сборка под Windows
Скрипт `scripts/build_windows.ps1` активирует `.venv`, при наличии интернета обновляет зависимости из PyPI, собирает `.exe`, проверяет его запуск (`--help`), генерирует `.sha256` и сверяет контрольную сумму.

```powershell
# Обычная сборка
.\scripts\build_windows.ps1

# Сборка с предварительной очисткой build/, dist/ и *.spec
.\scripts\build_windows.ps1 -Clean

# Сборка без проверки и обновления зависимостей
.\scripts\build_windows.ps1 -SkipDeps
```
**Результат:** `dist\site-check-windows-<версия>.exe` и `dist\site-check-windows-<версия>.exe.sha256`.

---

### 3.2. Сборка непосредственно в Astra Linux
Скрипт `scripts/build_astra.sh` собирает бинарный файл, проверяет динамические библиотеки через `ldd`, упаковывает бинарник в архив `.tar.gz` и создает `.sha256` для обоих файлов.

```bash
chmod +x scripts/build_astra.sh

# Обычная сборка
./scripts/build_astra.sh

# Сборка с очисткой кэша и артефактов
./scripts/build_astra.sh --clean

# Сборка без обновления зависимостей (офлайн-режим)
./scripts/build_astra.sh --skip-deps
```
**Результат в директории `dist/`:**
* `site-check-astra-<версия>` (+ `.sha256`)
* `site-check-astra-<версия>-linux-x86_64.tar.gz` (+ `.sha256`)

---

### 3.3. Автоматическая сборка для Astra Linux с хоста Windows (через VirtualBox)
Скрипт `scripts/build_astra_vm.ps1` автоматически запускает виртуальную машину в фоновом режиме (`headless`), ждёт поднятия SSH, копирует исходники, запускает `build_astra.sh`, забирает готовые артефакты в локальную папку `dist-astra/`, сверяет хеши и выключает ВМ.

#### Настройка конфигурации
1. Скопируйте шаблон конфигурации (файл `build_astra_vm.local.psd1` добавлен в `.gitignore` и не попадает в репозиторий):
   ```powershell
   Copy-Item .\scripts\build_astra_vm.local.example.psd1 .\scripts\build_astra_vm.local.psd1
   ```
2. Укажите параметры вашей виртуальной машины в `scripts/build_astra_vm.local.psd1`:
   ```powershell
   @{
       VMName    = "имя-вашей-вм-в-virtualbox"
       VMUser    = "astra"
       VMHost    = "127.0.0.1"
       VMPort    = 2222
       RemoteDir = "/home/astra/site-check"
       KeyPath   = "C:\Users\username\.ssh\astra"
   }
   ```

#### Запуск сборки
```powershell
# Стандартный цикл (запуск ВМ -> сборка -> скачивание в dist-astra/ -> выключение ВМ)
.\scripts\build_astra_vm.ps1

# С очисткой на ВМ и пропуском pip install
.\scripts\build_astra_vm.ps1 -Clean -SkipDeps

# Не выключать ВМ после завершения сборки
.\scripts\build_astra_vm.ps1 -KeepRunning
```
*(Любой параметр из конфига также можно переопределить при запуске, например: `-VMName "other-vm" -VMPort 2223`).*

---

## 4. Ручная сборка (без использования скриптов)

### Windows
```powershell
.\.venv\Scripts\Activate.ps1
pyinstaller --onefile --console --name site-check-windows --collect-all tkinter site_check.py --noconfirm
Get-FileHash .\dist\site-check-windows.exe -Algorithm SHA256
```

### Astra Linux
```bash
source .venv/bin/activate
pyinstaller --onefile --console --name site-check-astra --collect-all tkinter site_check.py --noconfirm

# Проверка зависимостей и генерация контрольной суммы
ldd dist/site-check-astra
cd dist
tar -czvf site-check-astra-linux-x86_64.tar.gz site-check-astra
sha256sum site-check-astra > site-check-astra.sha256
sha256sum site-check-astra-linux-x86_64.tar.gz > site-check-astra-linux-x86_64.tar.gz.sha256
```
