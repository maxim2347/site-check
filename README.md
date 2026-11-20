# Site Check

Асинхронная утилита командной строки для параллельной проверки доступности
веб-ресурсов. Читает список доменов из файла или аргумента, определяет
IP-адрес, протокол (HTTP/1.1 или HTTP/2) и код ответа, сохраняет отчёт
в CSV (совместим с Excel) и опционально в JSON.

## Возможности

- Параллельная проверка доменов через `asyncio` + `httpx.AsyncClient`
  с настраиваемым числом одновременных запросов.
- Резолвинг A-записей через `dnspython` с кэшем и таймаутами,
  fallback на системный `socket.getaddrinfo`.
- Автоматический выбор схемы: сначала `https://`, при неудаче — `http://`.
- Следование редиректам, определение итогового протокола и версии HTTP.
- Нормализация входных данных: комментарии `#`, пустые строки, IDN/Punycode,
  дедупликация, значения без схемы автоматически получают `https://`.
- Стриминговые запросы — тело ответа не скачивается, только заголовки.
- Атомарная запись отчётов: временный файл + `os.replace`.
- CSV в `utf-8-sig` с разделителем `;` — корректно открывается в Excel.
- Опциональный JSON-отчёт для автоматизации.
- Логирование через `logging`, режим `--debug-log` и `--verbose`.
- Интерактивный выбор файла через `tkinter` (если доступен) или ввод пути.
- CLI-флаги для использования в cron, CI и systemd.

## Требования

- **Python 3.10+**
- **Обязательные зависимости:** `httpx`, `dnspython`
- **Опционально:** `h2` (поддержка HTTP/2), `tkinter` (GUI-диалог выбора файла)

## Установка

```bash
git clone https://github.com/maxim2347/site-check.git
cd site-check

python3 -m venv .venv
source .venv/bin/activate        # Linux/macOS
# .venv\Scripts\activate         # Windows

pip install --upgrade pip
pip install -r requirements.txt
```

`requirements.txt`:

```text
httpx[http2]>=0.27
dnspython>=2.4
```

Если `tkinter` не установлен в системе — это не критично, скрипт предложит
ввести путь вручную. Для установки:

- Debian/Ubuntu: `sudo apt install python3-tk`
- Fedora/RHEL: `sudo dnf install python3-tkinter`
- Arch: `sudo pacman -S tk`
- macOS (Homebrew): `brew install python-tk`

## Использование

### Проверка из файла

```bash
python site_check.py -f sites.txt
```

По умолчанию создаётся файл `site-check-report-YYYY-MM-DD_HH-MM-SS.csv`
в текущей директории.

### Проверка списка URL из аргумента

```bash
python site_check.py -u "example.com,https://ya.ru,httpbin.org"
```

### С лимитом, JSON и в тихом режиме

```bash
python site_check.py -f sites.txt -o report.csv --limit 100 --json -q
```

### Подробный лог

```bash
python site_check.py -f sites.txt -v --debug-log debug.log
```

### Интерактивный режим (GUI)

```bash
python site_check.py
```

Откроется окно выбора файла. Если `tkinter` недоступен — скрипт попросит
ввести путь в терминале.

### Без GUI (для cron/CI)

```bash
python site_check.py --no-gui -f /etc/site-check/sites.txt \
    -o /var/log/site-check/report.csv -q
```

## Флаги командной строки

| Флаг | По умолчанию | Описание |
|---|---|---|
| `-f, --file` | — | Файл со списком сайтов (`.txt`/`.csv`) |
| `-u, --urls` | — | Список URL через запятую или с новой строки |
| `-o, --output` | `site-check-report-<ts>.csv` | Путь к CSV-отчёту |
| `--json` | выкл | Дополнительно сохранить JSON |
| `-t, --timeout` | `10.0` | Таймаут одной HTTP-попытки, сек |
| `-c, --concurrency` | `20` | Число одновременных проверок |
| `--limit` | `0` | Обрезать список до N (0 — без лимита) |
| `--dns-timeout` | `2.0` | Таймаут одного DNS-запроса, сек |
| `--dns-lifetime` | `5.0` | Общий лимит DNS-резолва, сек |
| `--max-redirects` | `10` | Максимум редиректов |
| `--user-agent` | `SiteCheck/1.0 ...` | Заголовок `User-Agent` |
| `--debug-log` | — | Путь к отладочному логу |
| `--no-gui` | выкл | Не открывать `tkinter` |
| `-v, --verbose` | выкл | Подробный вывод |
| `-q, --quiet` | выкл | Только итоги |
| `--version` | — | Версия |
| `-h, --help` | — | Справка |

## Формат входного файла

`sites.txt` или `sites.csv` — по одному хосту в строке:

```text
# Комментарии и пустые строки игнорируются
example.com
https://ya.ru
http://httpbin.org/status/404
xn--80ak6aa92e.com
```

Правила нормализации:

- строка без схемы получает `https://`;
- IDN-домены автоматически превращаются в punycode;
- дубликаты удаляются;
- строки, начинающиеся с `#`, пропускаются;
- невалидные хосты отбрасываются.

## Формат выходных файлов

### CSV (`report.csv`)

- Кодировка: **UTF-8 with BOM** (`utf-8-sig`) — корректно открывается в Excel.
- Разделитель: `;`.
- В начале файла — шапка из строк `# ключ: значение` (источник, время
  запуска/завершения, длительность, DNS-серверы, счётчики).
- Колонки:

  `Дата;Время;Сайт;IP-адрес;Протокол;Код ответа;Ошибка;Длительность, мс`

### JSON (`report.json`, при `--json`)

```json
{
  "meta": {
    "Источник": "sites.txt",
    "Всего сайтов": 3,
    "Успешных": 2,
    "Ошибочных": 1
  },
  "results": [
    {
      "site": "https://example.com/",
      "datetime": "2026-11-20T12:30:45",
      "ip": "93.184.216.34",
      "protocol": "HTTPS (HTTP/2)",
      "code": 200,
      "success": true,
      "error": null,
      "final_url": "https://example.com/",
      "duration_ms": 187
    }
  ]
}
```

## Пример запуска

```text
[КОНФИГУРАЦИЯ]
    Источник        : sites.txt
    Всего сайтов    : 3
    DNS             : 1.1.1.1, 8.8.8.8
    Таймаут/попытка : 10.0 с
    Конкурентность  : 20
    HTTP/2          : да
    Время запуска   : 2026-11-20 12:30:00

[ПРОВЕРКА]
[########################################] 100% (3 из 3)

[ИТОГИ ПРОВЕРКИ]
    Время завершения  : 2026-11-20 12:30:02 (за 0:00:02)
    Проверено сайтов  : 3
    Успешных ответов  : 2
    Ошибочных случаев : 1
    Отчёт CSV         : site-check-report-2026-11-20_12-30-00.csv
```

## Запуск по расписанию

Cron — каждый час:

```cron
0 * * * * cd /opt/site-check && /opt/site-check/.venv/bin/python \
  site_check.py --no-gui -f sites.txt \
  -o /var/log/site-check/report-$(date +\%Y\%m\%d-\%H).csv -q \
  >> /var/log/site-check/cron.log 2>&1
```

Systemd — unit-файл с теми же аргументами в `ExecStart`, `Restart=on-failure`,
`Type=oneshot` + `OnCalendar=hourly` в `.timer`.

## Ограничения

- Утилита не блокирует приватные, loopback и link-local IP — это осознанно,
  поскольку оператор сам решает, какие хосты проверять. **Если вы оборачиваете
  её в публичный веб-сервис, добавьте SSRF-фильтр на уровне API.**
- Нет retry для временных сетевых сбоев (можно добавить флагом при необходимости).
- Параллелизм ограничен семафором в рамках одного процесса; при запуске
  нескольких экземпляров суммарная нагрузка складывается.

## Лицензия

MIT — см. файл `LICENSE`.
