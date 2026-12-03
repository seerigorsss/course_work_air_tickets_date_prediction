"""
Резервное копирование и восстановление базы данных (ТЗ п. 4.1.1.2, 4.2.3).

Используются штатные утилиты PostgreSQL ``pg_dump`` / ``pg_restore``
(формат custom, только схема ``flights``). Копии сохраняются в каталог
``BACKUP_DIR``; автоматические копии создаются фоновой задачей не реже
одного раза в сутки, хранятся последние ``BACKUP_KEEP`` штук.
"""
import asyncio
import datetime as dt
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from sqlalchemy import text

from app.config import BASE_DIR, get_settings
from app.database import SCHEMA, connection_url, dispose_engine, get_sessionmaker
from app.errors import NotFoundError, ServiceUnavailableError, ValidationFailed
from app.schemas.admin import BackupOut

logger = logging.getLogger("airtickets.backup")

_NAME_RE = re.compile(r"^airtickets_(auto|manual)_\d{8}_\d{6}\.dump$")

#: Признак выполняющегося восстановления (фоновые задачи приостанавливаются).
maintenance = {"active": False}


def backup_dir() -> Path:
    """Каталог копий (относительный путь отсчитывается от корня проекта)."""
    path = Path(get_settings().backup_dir)
    if not path.is_absolute():
        path = BASE_DIR / path
    path.mkdir(parents=True, exist_ok=True)
    return path


async def server_major_version() -> Optional[int]:
    """Основная версия сервера PostgreSQL (например, 18) или None, если узнать не удалось."""
    try:
        async with get_sessionmaker()() as session:
            num = await session.scalar(text("SELECT current_setting('server_version_num')::int"))
        return int(num) // 10000
    except Exception:
        return None


def _versioned_dirs(major: int) -> List[Path]:
    """Типичные каталоги установки утилит PostgreSQL заданной версии."""
    if sys.platform.startswith("win"):
        roots = dict.fromkeys(r for r in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                                          r"C:\Program Files") if r)
        return [Path(r) / "PostgreSQL" / str(major) / "bin" for r in roots] + [Path(fr"C:\PostgreSQL\{major}\bin")]
    return [Path(f"/usr/lib/postgresql/{major}/bin"), Path(f"/usr/pgsql-{major}/bin"),
            Path(f"/Library/PostgreSQL/{major}/bin"), Path(f"/opt/homebrew/opt/postgresql@{major}/bin"),
            Path(f"/usr/local/opt/postgresql@{major}/bin")]


def _tool(name: str, major: Optional[int] = None) -> str:
    """
    Полный путь к утилите PostgreSQL. Порядок поиска: каталог PG_BIN_DIR,
    каталог установки той же версии, что и сервер (pg_dump новее сервера
    создаёт копии с параметрами, неизвестными старому серверу; на Windows
    утилиты по умолчанию отсутствуют в PATH), затем PATH.
    """
    settings = get_settings()
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    candidates = [Path(settings.pg_bin_dir) / exe] if settings.pg_bin_dir else []
    if major:
        candidates += [d / exe for d in _versioned_dirs(major)]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if not found:
        raise ServiceUnavailableError(
            f"Утилита {name} не найдена. Установите клиент PostgreSQL или укажите каталог с ней в PG_BIN_DIR "
            r"(например, C:\Program Files\PostgreSQL\18\bin)",
            code="pg_tools_missing",
        )
    return found


def _connection_args() -> Tuple[List[str], dict]:
    """Аргументы подключения и окружение (пароль передаётся через PGPASSWORD)."""
    url = connection_url()
    args = ["-h", url.host or "localhost", "-p", str(url.port or 5432), "-U", url.username or "postgres"]
    env = dict(os.environ)
    # не ждать блокировок бесконечно: при занятости таблиц операция завершится ошибкой
    env["PGOPTIONS"] = "-c lock_timeout=30000"
    ssl_mode = url.query.get("ssl") or url.query.get("sslmode")
    if isinstance(ssl_mode, str) and "PGSSLMODE" not in env:
        env["PGSSLMODE"] = ssl_mode
    if url.password:
        env["PGPASSWORD"] = url.password
    return args + ["-d", url.database or "postgres"], env


def _run(cmd: List[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)


def _info(path: Path) -> BackupOut:
    stat = path.stat()
    return BackupOut(
        name=path.name,
        size_bytes=stat.st_size,
        created_at=dt.datetime.fromtimestamp(stat.st_mtime, tz=dt.timezone.utc),
        automatic="_auto_" in path.name,
    )


def list_backups() -> List[BackupOut]:
    """Список резервных копий, новые — первыми."""
    files = [p for p in backup_dir().iterdir() if p.is_file() and _NAME_RE.match(p.name)]
    return [_info(p) for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)]


def backup_path(name: str) -> Path:
    """Путь к файлу копии с проверкой имени (защита от обхода каталогов)."""
    if not _NAME_RE.match(name):
        raise ValidationFailed("Некорректное имя файла резервной копии")
    path = backup_dir() / name
    if not path.exists():
        raise NotFoundError("Резервная копия не найдена")
    return path


async def create_backup(automatic: bool = False) -> BackupOut:
    """Создаёт резервную копию БД."""
    kind = "auto" if automatic else "manual"
    name = f"airtickets_{kind}_{dt.datetime.now():%Y%m%d_%H%M%S}.dump"
    path = backup_dir() / name
    args, env = _connection_args()
    cmd = [_tool("pg_dump", await server_major_version()), *args, "-Fc", "-n", SCHEMA, "-f", str(path)]
    result = await asyncio.to_thread(_run, cmd, env)
    if result.returncode != 0:
        path.unlink(missing_ok=True)
        raise ServiceUnavailableError(f"Ошибка pg_dump: {result.stderr.strip()[:500]}", code="backup_failed")
    if automatic:
        _cleanup_auto(get_settings().backup_keep)
    return _info(path)


def _cleanup_auto(keep: int) -> None:
    """Удаляет старые автоматические копии сверх лимита."""
    auto = [b for b in list_backups() if b.automatic]
    for old in auto[keep:]:
        (backup_dir() / old.name).unlink(missing_ok=True)


async def restore_backup(name: str) -> str:
    """
    Восстанавливает БД из копии. Выполняется в одной транзакции
    (``--single-transaction``): при ошибке исходные данные сохраняются.
    """
    path = backup_path(name)
    args, env = _connection_args()
    cmd = [_tool("pg_restore", await server_major_version()), *args, "--clean", "--if-exists", "--no-owner",
           "--no-privileges",
           "--single-transaction", str(path)]
    maintenance["active"] = True
    try:
        # закрываем соединения пула, чтобы не удерживать блокировки таблиц
        await dispose_engine()
        result = await asyncio.to_thread(_run, cmd, env)
    finally:
        maintenance["active"] = False
    if result.returncode != 0:
        raise ServiceUnavailableError(f"Ошибка pg_restore: {result.stderr.strip()[:500]}", code="restore_failed")
    message = f"База данных восстановлена из копии {name}"
    # копия могла быть создана предыдущей версией системы — приводим БД к текущей версии
    from app.migrate import upgrade_database

    try:
        info = await upgrade_database()
        if info["schema"] or info["demo_history"]:
            message += "; структура и демонстрационные данные обновлены до текущей версии"
    except Exception as exc:  # noqa: BLE001 — восстановление уже выполнено, сообщаем о проблеме
        logger.exception("Не удалось обновить БД после восстановления")
        message += f". Внимание: не удалось обновить БД до текущей версии ({exc}); выполните python -m app.cli upgrade"
    return message


def delete_backup(name: str) -> None:
    backup_path(name).unlink()


def last_auto_backup_time():
    """Время последней автоматической копии (или None)."""
    auto = [b for b in list_backups() if b.automatic]
    return auto[0].created_at if auto else None
