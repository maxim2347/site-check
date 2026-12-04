#!/usr/bin/env bash
#
# Сборка site-check для Astra Linux с версией из site_check.py.
# Использование:
#   ./scripts/build_astra.sh            # обычная сборка
#   ./scripts/build_astra.sh --clean    # с очисткой build/ dist/
#   ./scripts/build_astra.sh --skip-deps # не обновлять зависимости
#
set -euo pipefail

# 1. Корень проекта
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# 2. Разбор аргументов
CLEAN=false
SKIP_DEPS=false
for arg in "$@"; do
    case "$arg" in
        --clean) CLEAN=true ;;
        --skip-deps) SKIP_DEPS=true ;;
        *) echo "Неизвестный аргумент: $arg" >&2; exit 1 ;;
    esac
done

# 3. Извлекаем версию из site_check.py
VERSION=$(grep -oP '^__version__\s*=\s*"\K[^"]+' site_check.py | head -n1)
if [[ -z "$VERSION" ]]; then
    echo "Ошибка: не удалось найти __version__ в site_check.py" >&2
    exit 1
fi
echo "Версия: $VERSION"

# 4. Активируем venv, если он есть
if [[ -f ".venv/bin/activate" ]]; then
    # shellcheck disable=SC1091
    source .venv/bin/activate
    echo "Активирован venv"
else
    echo "venv не найден, используем системный Python"
fi

# 5. Проверка версии Python (должна быть >= 3.10)
PY_VER=$(python -c 'import sys; print(".".join(map(str, sys.version_info[:2])))')
echo "Python: $PY_VER"
if ! python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "Предупреждение: нужен Python 3.10+ (сейчас $PY_VER)" >&2
    #exit 1 - если 
fi

# 6. Обновляем зависимости (если не отключено)
if [[ "$SKIP_DEPS" == false ]]; then
    echo "Обновление зависимостей..."
    pip install -r requirements.txt
fi

# 7. Очистка артефактов (если запрошено)
if [[ "$CLEAN" == true ]]; then
    echo "Очистка build/ и dist/..."
    rm -rf build dist
fi

# 8. Сборка
NAME="site-check-astra-${VERSION}"
echo "Сборка: $NAME"

pyinstaller \
    --onefile \
    --console \
    --name "$NAME" \
    --collect-all tkinter \
    site_check.py \
    --noconfirm

# 9. Проверка ldd
BIN="dist/$NAME"
if [[ ! -f "$BIN" ]]; then
    echo "Ошибка: файл не найден: $BIN" >&2
    exit 1
fi
echo "--- Проверка ldd ---"
if ldd "$BIN" | grep -q "not found"; then
    echo "Обнаружены неразрешённые зависимости:" >&2
    ldd "$BIN" | grep "not found" >&2
    exit 1
fi
echo "ldd: OK"

# 10. Упаковка в tar.gz
ARCHIVE="dist/${NAME}-linux-x86_64.tar.gz"
echo "Упаковка: $ARCHIVE"
tar -czvf "$ARCHIVE" -C dist "$NAME"

# 11. Контрольная сумма (генерируем внутри dist/, чтобы в .sha256 не попадал префикс пути "dist/")
ARCHIVE_NAME="${NAME}-linux-x86_64.tar.gz"

echo "Генерация и проверка контрольных сумм..."
(
    cd dist
    sha256sum "$NAME" > "$NAME.sha256"
    sha256sum "$ARCHIVE_NAME" > "$ARCHIVE_NAME.sha256"

    # Сразу проверяем целостность (аналог проверки на стороне клиента)
    sha256sum -c "$NAME.sha256"
    sha256sum -c "$ARCHIVE_NAME.sha256"
)

echo
echo "Готово:"
echo "  Бинарник:     dist/$NAME"
echo "  Архив:        dist/$ARCHIVE_NAME"
echo "  SHA Бинарник: dist/$NAME.sha256"
echo "  SHA Архив:    dist/$ARCHIVE_NAME.sha256"