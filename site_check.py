#!/usr/bin/env python3
"""
Site Check — асинхронная утилита проверки доступности сайтов.

Проверяет список доменов параллельно, определяет IP, протокол (HTTP/1.1
или HTTP/2) и код ответа, сохраняет отчёт в CSV (utf-8-sig, ';') и
опционально в JSON. Работает из CLI или через интерактивный выбор файла.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import datetime
import json
import logging
import os
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit, urlunsplit
from collections import Counter
import ssl
import certifi
import httpx
import re
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

# Опциональные зависимости
try:
    import h2  # noqa: F401
    HTTP2_AVAILABLE = True
except ImportError:
    HTTP2_AVAILABLE = False

try:
    import dns.asyncresolver
    import dns.exception  # noqa: F401
    DNSPYTHON_AVAILABLE = True
except ImportError:
    DNSPYTHON_AVAILABLE = False


# ---------- Константы и логгер ----------

__version__ = "1.1.1"
DEFAULT_TIMEOUT = 10.0
DEFAULT_CONCURRENCY = 10
DEFAULT_DNS_TIMEOUT = 2.0
DEFAULT_DNS_LIFETIME = 5.0
DEFAULT_MAX_REDIRECTS = 10
DEFAULT_REPORTS_DIR = Path("reports")

SUCCESS_RANGE = range(200, 400)
USER_AGENT = f"SiteCheck/{__version__} (+https://github.com/maxim2347/site-check)"

LOG = logging.getLogger("site_check")


# ---------- Модель результата ----------

@dataclass
class CheckResult:
    site: str
    checked_at: datetime.datetime = field(default_factory=datetime.datetime.now)
    ip: str = "not_found"
    protocol: str = ""
    code: int = 0
    success: bool = False
    error: Optional[str] = None
    final_url: Optional[str] = None
    duration_ms: int = 0


# ---------- Нормализация URL ----------
    """
    Возвращает нормализованный URL или None, если строку нельзя использовать.

    Правила:
      * пустые строки и комментарии (#) — отбрасываются;
      * если схема не указана — подставляется https;
      * IDN → punycode, хост в нижний регистр;
      * нестандартные схемы — отбрасываются;
      * порт сохраняется, если был указан.
    """
# Домен: минимум 2 части через точку, только латиница/цифры/дефис, TLD от 2 символов
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$"
)

def normalize_site(raw: str) -> Optional[str]:
    if raw is None:
        return None
    s = raw.strip()
    if not s or s.startswith("#"):
        return None
    if "://" not in s:
        s = "https://" + s
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = parts.hostname
    if not host:
        return None
    try:
        host_ascii = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, UnicodeDecodeError):
        return None

    # Отсекаем всё, что не похоже на настоящий домен (слова без точек, пробелы, мусор)
    if not DOMAIN_RE.match(host_ascii):
        return None

    netloc = host_ascii
    try:
        if parts.port:
            netloc = f"{host_ascii}:{parts.port}"
    except ValueError:
        return None
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))

def extract_hostname(site: str) -> Optional[str]:
    try:
        host = urlsplit(site).hostname
        return host if host and DOMAIN_RE.match(host) else None
    except ValueError:
        return None


# ---------- Логирование ----------

def setup_logging(debug_log: Optional[Path], verbose: bool, quiet: bool) -> None:
    # Логгер должен пропускать всё, что нужно хотя бы одному хендлеру.
    # Если задан --debug-log, DEBUG-сообщения должны доходить до файла,
    # даже когда -v не указан.
    logger_level = logging.DEBUG if (verbose or debug_log is not None) else logging.INFO
    LOG.setLevel(logger_level)
    LOG.propagate = False   # чтобы сообщения не дублировались через root

    LOG.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")

    if not quiet:
        ch = logging.StreamHandler(sys.stderr)
        ch.setLevel(logging.DEBUG if verbose else logging.WARNING)
        ch.setFormatter(fmt)
        LOG.addHandler(ch)

    if debug_log:
        if debug_log.is_dir():
            raise ValueError(f"{debug_log} это директория, нужен путь к файлу!")

    if debug_log:
        debug_log.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(debug_log, mode="w", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        LOG.addHandler(fh)

# ---------- SSL / CA ----------

CA_EXTENSIONS = ("*.pem", "*.crt", "*.cer")

def build_ssl_context(ca_paths: list[str]) -> ssl.SSLContext:
    """
    Создаёт SSL-контекст: стандартные CA (certifi) + все сертификаты из ca_paths.

    Каждый элемент ca_paths — либо файл с PEM-сертификатом, либо папка,
    из которой загружаются все *.pem/*.crt/*.cer. Ошибки в отдельных
    файлах логируются и не прерывают загрузку остальных.
    """
    ctx = ssl.create_default_context(cafile=certifi.where())

    loaded = 0
    failed: list[tuple[str, str]] = []

    for ca_path in ca_paths:
        p = Path(ca_path).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"Путь к CA не найден: {ca_path}")

        if p.is_dir():
            files: list[Path] = []
            for pattern in CA_EXTENSIONS:
                files.extend(p.glob(pattern))
            files = sorted(set(files))
            if not files:
                raise ValueError(
                    f"В папке {ca_path} нет сертификатов ({', '.join(CA_EXTENSIONS)})"
                )
        elif p.is_file():
            files = [p]
        else:
            raise ValueError(f"Не файл и не папка: {ca_path}")

        for f in files:
            try:
                ctx.load_verify_locations(cafile=str(f))
                loaded += 1
                LOG.debug("Загружен дополнительный CA: %s", f)
            except Exception as exc:  # noqa: BLE001
                failed.append((str(f), str(exc)))
                LOG.warning("Не удалось загрузить CA %s: %s", f, exc)

    if loaded == 0:
        raise RuntimeError(
            f"Не загружено ни одного сертификата "
            f"(пути: {', '.join(ca_paths)}; ошибки: {len(failed)})"
        )

    LOG.info("Дополнительных CA: загружено %d, ошибок %d", loaded, len(failed))
    return ctx

# ---------- DNS ----------

async def get_active_dns() -> str:
    if not DNSPYTHON_AVAILABLE:
        return "dnspython не установлен"
    try:
        resolver = dns.asyncresolver.Resolver()
        nameservers = list(resolver.nameservers or [])
        return ", ".join(nameservers) if nameservers else "Системный по умолчанию"
    except Exception as exc:  # noqa: BLE001
        LOG.debug("Не удалось определить DNS: %s", exc)
        return "Не удалось определить"


async def resolve_ip(
    host: str,
    resolver: Optional["dns.asyncresolver.Resolver"],
    cache: dict[str, str],
    timeout: float,
) -> str:
    if not host:
        return "not_found"
    if host in cache:
        return cache[host]

    loop = asyncio.get_running_loop()

    # 1) Системный getaddrinfo — libc/NSS. Работает с systemd-resolved,
    #    Docker DNS, nscd, /etc/hosts, mDNS. Основной путь.
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, None, family=socket.AF_INET),
            timeout=timeout,
        )
        if infos:
            ip = infos[0][4][0]
            cache[host] = ip
            return ip
    except Exception as exc:  # noqa: BLE001
        LOG.debug(
            "getaddrinfo не смог разрешить %s (%s): %s",
            host, type(exc).__name__, exc,
        )

    # 2) dnspython — резерв, если системный резолвер не справился
    if resolver is not None:
        try:
            answers = await asyncio.wait_for(
                resolver.resolve(host, "A"),
                timeout=timeout,
            )
            ips = [str(r) for r in answers]
            if ips:
                cache[host] = ips[0]
                return ips[0]
        except Exception as exc:  # noqa: BLE001
            LOG.debug(
                "dnspython не смог разрешить %s (%s): %s",
                host, type(exc).__name__, exc,
            )

    return "not_found"


# ---------- HTTP-проверка ----------

async def _attempt(
    client: httpx.AsyncClient, url: str, timeout: float
) -> tuple[Optional[tuple[int, str, str]], Optional[str]]:
    """Одна попытка GET. Тело ответа не читается — соединение сразу закрывается."""

    async def _do() -> tuple[int, str, str]:
        async with client.stream("GET", url, follow_redirects=True) as resp:
            version = getattr(resp, "http_version", "HTTP/1.1") or "HTTP/1.1"
            return resp.status_code, str(resp.url), version.upper()

    try:
        return await asyncio.wait_for(_do(), timeout=timeout), None
    except asyncio.TimeoutError:
        return None, f"Таймаут {timeout:.0f}с"
    except (httpx.RequestError, httpx.TimeoutException) as exc:
         return None, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__


async def check_one(
    site: str,
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    resolver: Optional["dns.asyncresolver.Resolver"],
    ip_cache: dict[str, str],
    attempt_timeout: float,
    dns_timeout: float,
) -> CheckResult:
    async with sem:
        start = datetime.datetime.now()
        result = CheckResult(site=site, checked_at=start)

        # https сначала, http — как fallback
        parts = urlsplit(site)
        candidates = [site]
        if parts.scheme == "https":
            candidates.append(
                urlunsplit(("http", parts.netloc, parts.path, parts.query, ""))
            )

        response_data: Optional[tuple[int, str, str]] = None
        last_error: Optional[str] = None
        for url in candidates:
            LOG.debug("GET %s", url)
            data, err = await _attempt(client, url, attempt_timeout)
            if data is not None:
                response_data = data
                break
            last_error = err

        if response_data is None:
            result.error = last_error or "Не опознан"
            host = extract_hostname(site)
            if host:
                result.ip = await resolve_ip(host, resolver, ip_cache, dns_timeout)
            result.duration_ms = int((datetime.datetime.now() - start).total_seconds() * 1000)
            return result

        code, final_url, http_version = response_data
        result.code = code
        result.success = code in SUCCESS_RANGE
        result.final_url = final_url
        scheme = "HTTPS" if final_url.startswith("https://") else "HTTP"
        result.protocol = f"{scheme} ({http_version})"

        host = extract_hostname(final_url) or extract_hostname(site)
        if host:
            result.ip = await resolve_ip(host, resolver, ip_cache, dns_timeout)

        result.duration_ms = int((datetime.datetime.now() - start).total_seconds() * 1000)
        return result


# ---------- Прогресс ----------

def print_progress(done: int, total: int) -> None:
    percent = (done * 100) // total if total else 100
    bar_len = 40
    filled = percent * bar_len // 100
    bar = "#" * filled + "-" * (bar_len - filled)
    sys.stdout.write(f"\r[{bar}] {percent}% ({done} из {total})")
    sys.stdout.flush()

# ---------- Классификация кодов ответа ----------

def classify_result(r: CheckResult) -> str:
    """
    Категория результата для сводной статистики.

    Возвращает один из ключей:
      * no_response  — ответа нет (timeout, DNS, TLS, сеть);
      * rate_limited — 429 Too Many Requests;
      * 2xx, 3xx, 4xx, 5xx — стандартные классы;
      * other        — 1xx и всё, что не попало выше (редкость).
    """
    if not r.code:
        return "no_response"
    if r.code == 429:
        return "rate_limited"
    if 200 <= r.code < 300:
        return "2xx"
    if 300 <= r.code < 400:
        return "3xx"
    if 400 <= r.code < 500:
        return "4xx"
    if 500 <= r.code < 600:
        return "5xx"
    return "other"

# ---------- Запись отчётов ----------

def write_csv_atomic(
    path: Path,
    results: list[CheckResult],
    meta: dict,
    with_meta: bool = True,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".csv.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            # Метаданные — в первой колонке, каждая строка начинается с '#'
            if with_meta:
                for key, value in meta.items():
                    f.write(f"# {key}: {value}\n")
                # Разделитель: две пустые ячейки, чтобы визуально
                # отделить мету от таблицы
                f.write(";\n")

            writer = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)

            headers = [
                "Дата",
                "Время",
                "Длительность(мс)",
                "Сайт",
                "IP-адрес",
                "Протокол",
                "Код ответа",
                "Класс",
                "Ошибка",
            ]
            # Если есть мета — данные сдвигаются на колонку вправо,
            # чтобы колонка A оставалась «колонкой меты»
            prefix = [""] if with_meta else []

            writer.writerow(prefix + headers)
            for r in results:
                writer.writerow(prefix + [
                    r.checked_at.strftime("%Y-%m-%d"),
                    r.checked_at.strftime("%H:%M:%S"),
                    r.duration_ms,
                    r.site,
                    r.ip,
                    r.protocol or "-",
                    r.code if r.code else "",
                    classify_result(r),
                    r.error or "",
                ])
        os.replace(tmp, path)
    except Exception:
        _safe_unlink(tmp)
        raise


def write_json_atomic(
    path: Path,
    results: list[CheckResult],
    meta: Optional[dict],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {}
    if meta is not None:
        payload["meta"] = meta
    payload["results"] = [
        {
            "site": r.site,
            "datetime": r.checked_at.isoformat(timespec="seconds"),
            "ip": r.ip,
            "protocol": r.protocol,
            "code": r.code,
            "success": r.success,
            "error": r.error,
            "final_url": r.final_url,
            "duration_ms": r.duration_ms,
            "status_class": classify_result(r),
        }
        for r in results
    ]
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        _safe_unlink(tmp)
        raise


def _safe_unlink(p: str) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


# ---------- Загрузка списка сайтов ----------

def load_sites_from_text(text: str) -> list[str]:
    sites: list[str] = []
    seen: set[str] = set()
    # Заменяем запятые и точки с запятой на переносы строк (поддержка CSV)
    for chunk in text.replace(",", "\n").replace(";", "\n").splitlines():
        n = normalize_site(chunk)
        if n and n not in seen:
            seen.add(n)
            sites.append(n)
    return sites

def load_sites_from_file(path: str) -> list[str]:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            with open(path, "r", encoding=enc) as f:
                text = f.read()
        except Exception as exc:  # noqa: BLE001
            LOG.debug(
                "Не удалось прочитать %s в %s (%s): %s",
                path, enc, type(exc).__name__, exc,
            )
            continue

        if "\x00" in text:
            return []

        sites = load_sites_from_text(text)

        if sites and enc != "utf-8-sig":
            try:
                with open(path, "w", encoding="utf-8-sig") as f:
                    f.write(text)
            except Exception as exc:  # noqa: BLE001
                LOG.debug(
                    "Не удалось перекодировать %s (%s): %s",
                    path, type(exc).__name__, exc,
                )

        return sites

    return []


# ---------- Интерактивный выбор файла ----------

def interactive_get_file() -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        try:
            path = filedialog.askopenfilename(
                title="Выберите файл со списком сайтов",
                filetypes=[("Text/CSV", "*.txt *.csv"), ("All files", "*.*")],
            )
        finally:
            root.destroy()
        if path:
            return path
    except Exception as exc:  # noqa: BLE001
        LOG.debug("GUI-диалог недоступен: %s", exc)

    try:
        return input("Введите путь к файлу со списком сайтов: ").strip() or None
    except EOFError:
        return None


# ---------- CLI ----------

def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=f"Site Check v{__version__} — асинхронная проверка доступности сайтов.",
        prog="site_check",
        formatter_class=lambda prog: argparse.ArgumentDefaultsHelpFormatter(
            prog, width=120, max_help_position=40
        ),
    )

    def positive_int(value: str) -> int:
        n = int(value)
        if n < 1:
            raise argparse.ArgumentTypeError("должно быть >= 1")
        return n
    
    src = p.add_mutually_exclusive_group()
    src.add_argument("-f", "--file", help="Файл со списком сайтов (.txt/.csv)")
    src.add_argument("-u", "--urls", help="Список сайтов через запятую или с новой строки")
    p.add_argument("-o", "--output", default=None, help="Путь к CSV-отчёту")
    p.add_argument("--json", action="store_true", help="Дополнительно сохранить JSON-отчёт")
    p.add_argument("-t", "--timeout", type=float, default=DEFAULT_TIMEOUT,
                    help="Таймаут на одну попытку, секунд")
    p.add_argument("-c", "--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY,
                    help="Число одновременных проверок (>= 1)")
    p.add_argument("--limit", type=int, default=0,
                    help="Обрезать список до N сайтов (0 — без ограничения)")
    p.add_argument("--dns-timeout", type=float, default=DEFAULT_DNS_TIMEOUT,
                    help="Таймаут одного DNS-запроса, секунд")
    p.add_argument("--dns-lifetime", type=float, default=DEFAULT_DNS_LIFETIME,
                    help="Общий лимит времени DNS-резолва, секунд")
    p.add_argument("--max-redirects", type=int, default=DEFAULT_MAX_REDIRECTS,
                    help="Максимум редиректов")
    p.add_argument("--user-agent", default=USER_AGENT, help="Заголовок User-Agent")
    p.add_argument("--debug-log", default=None,
                    help="Путь к файлу отладочного лога (по умолчанию нет)")
    p.add_argument("--no-gui", action="store_true",
                    help="Не открывать tkinter-диалог, если файл не задан")
    p.add_argument("--progress", action=argparse.BooleanOptionalAction, default=None, 
                    help="Прогресс-бар (по умолчанию вкл., в -v и -q выкл.)")
    p.add_argument("-v", "--verbose", action="store_true", help="Подробный вывод")
    p.add_argument("-q", "--quiet", action="store_true", help="Только итоги")
    p.add_argument("--version", action="version", version=f"Site Check {__version__}")
    p.add_argument("--insecure", action="store_true",
                    help="Отключить проверку SSL-сертификатов (небезопасно!)")
    p.add_argument("--ca-add", action="append", default=[], metavar="PATH", 
                    help="Файл или папка с дополнительными CA (PEM/CRT/CER). Можно несколько раз.")
    p.add_argument("--meta", action=argparse.BooleanOptionalAction, default=True,
                    help="Включать метаданные в CSV-отчёт (по умолчанию вкл.)",)
    return p.parse_args(argv)

# ---------- Основной сценарий ----------

async def run_async(args: argparse.Namespace) -> int:
    start_time = datetime.datetime.now()
    
    # 1) Загрузка списка
    if args.urls:
        sites = load_sites_from_text(args.urls)
        source = "Ручной ввод"
    elif args.file:
        sites = load_sites_from_file(args.file)
        source = args.file
    else:
        if args.no_gui:
            LOG.error("Не задан --file/--urls и указан --no-gui")
            return 2
        path = interactive_get_file()
        if not path:
            LOG.error("Файл не выбран")
            return 2
        sites = load_sites_from_file(path)
        source = path

    if not sites:
        LOG.error("Список сайтов пуст или все строки отфильтрованы")
        return 2

    original_count = len(sites)
    if args.limit and args.limit > 0 and len(sites) > args.limit:
        LOG.warning("Список обрезан до %d сайтов (было %d)", args.limit, original_count)
        sites = sites[: args.limit]

    # 2) Конфигурация
    dns_servers = await get_active_dns()
    if not args.quiet:
        print("\n[КОНФИГУРАЦИЯ]")
        print(f"    Источник        : {source}")
        print(f"    Всего сайтов    : {len(sites)}"
            + (f" (из {original_count})" if original_count != len(sites) else ""))
        print(f"    DNS             : {dns_servers}")
        print(f"    Таймаут/попытка : {args.timeout:.1f} с")
        print(f"    Конкурентность  : {args.concurrency}")
        print(f"    HTTP/2          : {'да' if HTTP2_AVAILABLE else 'нет (h2 не установлен)'}")
        print(f"    Время запуска   : {start_time.strftime('%Y-%m-%d %H:%M:%S')}")
        print()

    # 3) Resolver и кэш
    resolver = None
   
    if args.progress is None:
        show_progress = not (args.quiet or args.verbose)
    else:
        show_progress = args.progress
    
    if DNSPYTHON_AVAILABLE:
        try:
            resolver = dns.asyncresolver.Resolver()
            resolver.timeout = args.dns_timeout
            resolver.lifetime = args.dns_lifetime
            if not getattr(resolver, "nameservers", None):
                LOG.warning("У dnspython-резолвера нет nameservers — используем только socket")
                resolver = None
        except Exception as exc:  # noqa: BLE001
            LOG.warning("dnspython недоступен, fallback на socket: %s", exc)
            resolver = None
    else:
        LOG.warning("dnspython не установлен — будем использовать системный DNS")

    ip_cache: dict[str, str] = {}
    sem = asyncio.Semaphore(args.concurrency)

    # 3.5) Проверка сертификатов
    if args.insecure:
        if args.ca_add:
            LOG.warning(
                "--insecure отключает проверку сертификатов, "
                "--ca-add игнорируется"
            )
        verify_setting: bool | ssl.SSLContext = False
    elif args.ca_add:
        try:
            verify_setting = build_ssl_context(args.ca_add)
        except (FileNotFoundError, ValueError, RuntimeError) as exc:
            LOG.error("Ошибка --ca-add: %s", exc)
            return 2
    else:
        verify_setting = True

    client_kwargs = dict(
        timeout=httpx.Timeout(args.timeout, connect=min(args.timeout, 5.0)),
        limits=httpx.Limits(
            max_connections=args.concurrency * 2,
            max_keepalive_connections=args.concurrency,
        ),
        headers={"User-Agent": args.user_agent},
        max_redirects=args.max_redirects,
        http2=HTTP2_AVAILABLE,
        verify=verify_setting,
    )

    results: list[Optional[CheckResult]] = [None] * len(sites)
    completed = 0
    lock = asyncio.Lock()

    async def worker(idx: int, site: str) -> None:
        nonlocal completed
        result = await check_one(
            site, client, sem, resolver, ip_cache, args.timeout, args.dns_timeout
        )
        results[idx] = result
        async with lock:
            completed += 1
            current = completed
        if show_progress:
            print_progress(current, len(sites))

    # 4) Запуск
    if not args.quiet:
        print("[ПРОВЕРКА]")
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            await asyncio.gather(*(worker(i, s) for i, s in enumerate(sites)))
    finally:
        if show_progress:
            print()

    end_time = datetime.datetime.now()
    duration = end_time - start_time
    final_results = [r for r in results if r is not None]
    categories = Counter(classify_result(r) for r in final_results)

    # 5) Запись отчёта
    if not args.output:
        ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        args.output = DEFAULT_REPORTS_DIR / f"site-check-report-{ts}.csv"
    output_path = Path(args.output)

    meta = {
        "Источник": source,
        "Всего сайтов": len(sites),
        "Время запуска": start_time.strftime("%Y-%m-%d %H:%M:%S"),
        "Время завершения": end_time.strftime("%Y-%m-%d %H:%M:%S"),
        "Длительность": str(duration).split(".")[0],
        "DNS-серверы": dns_servers,
        "Проверка SSL": (
            "отключена" if args.insecure
            else f"доп. CA: {', '.join(args.ca_add)}" if args.ca_add
            else "стандартная"
        ),
        "Таймаут (сек)": args.timeout,
        "Конкурентность": args.concurrency,
        "Всего проверено": len(final_results),
        "Доступны (2xx)": categories.get("2xx", 0),
        "Перенаправление (3xx)": categories.get("3xx", 0),
        "Ограничение (429)": categories.get("rate_limited", 0),
        "Ошибка клиента (4xx)": categories.get("4xx", 0),
        "Ошибка сервера (5xx)": categories.get("5xx", 0),
        "Нет ответа": categories.get("no_response", 0),
    }
    if categories.get("other", 0):
        meta["Прочее"] = categories["other"]

    try:
        write_csv_atomic(
            output_path, final_results, meta, with_meta=args.meta,
        )
        if args.json:
            write_json_atomic(
                output_path.with_suffix(".json"),
                final_results,
                meta if args.meta else None,
            )
    except Exception as exc:  # noqa: BLE001
        LOG.error("Не удалось записать отчёт: %s", exc)
        return 1

    # 6) Итоги
    if not args.quiet:
        print("\n[ИТОГИ ПРОВЕРКИ]")
        print(f"    Время завершения        : {end_time.strftime('%Y-%m-%d %H:%M:%S')} "
              f"(за {str(duration).split('.')[0]})")
        print(f"    Всего проверено         : {len(final_results)}")
        print(f"      Доступны (2xx)        : {categories.get('2xx', 0)}")
        print(f"      Перенаправление (3xx) : {categories.get('3xx', 0)}")
        print(f"      Ограничение (429)     : {categories.get('rate_limited', 0)}")
        print(f"      Ошибка клиента (4xx)  : {categories.get('4xx', 0)}")
        print(f"      Ошибка сервера (5xx)  : {categories.get('5xx', 0)}")
        print(f"      Нет ответа            : {categories.get('no_response', 0)}")
        if categories.get("other", 0):
            print(f"      Прочее                : {categories['other']}")
        print(f"    Отчёт CSV               : {output_path}")
        if args.json:
            print(f"    Отчёт JSON              : {output_path.with_suffix('.json')}")
    return 0

def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        setup_logging(
        Path(args.debug_log) if args.debug_log else None,
        verbose=args.verbose,
        quiet=args.quiet,
        )
    except (ValueError, OSError) as exc:
        print(f"Ошибка логирования: {exc}", file=sys.stderr)
        return 2
    try:
        return asyncio.run(run_async(args))
    except KeyboardInterrupt:
        LOG.warning("Прервано пользователем")
        return 130

if __name__ == "__main__":
    sys.exit(main())