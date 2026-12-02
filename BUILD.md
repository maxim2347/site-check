# 🔄 Повторная сборка site-check (Windows + Astra Linux)

## 0. Общие правила

- Сборка выполняется **на каждой ОС отдельно** (кросс-компиляции нет).
- Перед сборкой обновляем код: `git pull`.
- Если менялся `requirements.txt` — обновляем зависимости в venv. Если нет — можно пропустить.
- Имя итогового файла: `site-check-windows-<VERSION>.exe` и `site-check-astra-<VERSION>`.
- При странном поведении после обновления — удаляем `build/` и `dist/` и собираем заново.

Версию берём из последнего git-тега (например, `v1.1.0` → `1.1.0`). Если тега нет — задаём вручную.

---

## 1. Windows (папка проекта `site-check`)

Открываем **PowerShell** и переходим в папку проекта:

```powershell
cd C:\path\to\site-check
```

### 1.1. Обновляем код и версию

```powershell
git pull
$VERSION = (git describe --tags --abbrev=0) -replace '^v',''
# если тегов нет — задайте вручную, например: $VERSION = "1.1.0"
Write-Host "Собираем версию: $VERSION"
```

### 1.2. Активируем venv и обновляем зависимости (при необходимости)

```powershell
.\.venv\Scripts\activate
# только если менялся requirements.txt:
pip install -r requirements.txt
```

### 1.3. (Опционально) чистая сборка

Если хотите гарантированно избавиться от старых артефактов:

```powershell
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
```

### 1.4. Сборка

```powershell
pyinstaller --onefile --console --name "site-check-windows-$VERSION" --collect-all tkinter site_check.py --noconfirm
```

Результат: `dist\site-check-windows-<VERSION>.exe`.

### 1.5. Проверка

```powershell
.\dist\site-check-windows-$VERSION.exe --help
```

Затем — тест на «чистой» Windows без Python (запустить `.exe`, выполнить базовую проверку сайта).

---

## 2. Astra Linux (папка проекта `/home/astra/site-check`)

Работаем **от пользователя `astra`** (не root). Открываем терминал:

```bash
cd /home/astra/site-check
```

### 2.1. Обновляем код и версию

```bash
git pull
VERSION=$(git describe --tags --abbrev=0 | sed 's/^v//')
# если тегов нет — задайте вручную: VERSION="1.1.0"
echo "Собираем версию: $VERSION"
```

### 2.2. Активируем venv и обновляем зависимости (при необходимости)

```bash
source .venv/bin/activate
python --version   # должно быть 3.11.x, не 3.7.3
# только если менялся requirements.txt:
pip install -r requirements.txt
```

### 2.3. (Опционально) чистая сборка

```bash
rm -rf build dist
```

### 2.4. Сборка

```bash
pyinstaller --onefile --console --name "site-check-astra-${VERSION}" --collect-all tkinter site_check.py --noconfirm
```

Результат: `dist/site-check-astra-<VERSION>`.

### 2.5. Проверка зависимостей и запуска

```bash
ldd "dist/site-check-astra-${VERSION}" | grep "not found"   # пусто = ок
"dist/site-check-astra-${VERSION}" --help
```

### 2.6. Упаковка в архив

```bash
tar -czvf "site-check-astra-${VERSION}-linux-x86_64.tar.gz" -C dist "site-check-astra-${VERSION}"
tar -tzvf "site-check-astra-${VERSION}-linux-x86_64.tar.gz"   # проверка: внутри один файл
```

Затем — тест на «чистой» Astra (без вашего venv и желательно без Python 3.11):

```bash
tar -xzvf site-check-astra-<VERSION>-linux-x86_64.tar.gz
chmod +x site-check-astra-<VERSION>
./site-check-astra-<VERSION> --help
```

---

## 3. Чек-лист перед публикацией

- Windows: `.exe` собран и запускается на чистой системе.
- Astra: `ldd` без `not found`, бинарник запускается на чистой Astra.
- Имена файлов содержат ось и версию: `site-check-windows-<VERSION>.exe`, `site-check-astra-<VERSION>` (+ архив `...-linux-x86_64.tar.gz`).
- Версия совпадает с git-тегом.
- Оба артефакта прикреплены к GitHub Release (или переданы заказчику).