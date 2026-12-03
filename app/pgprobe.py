"""
Прямая проверка входа в PostgreSQL по сетевому протоколу (без драйвера).

Зачем: на Windows с русской локалью сервер отправляет сообщения об ошибках
входа в кодировке CP1251 (``lc_messages = Russian_Russia.1251``) ещё до
согласования кодировки клиента. Драйвер asyncpg не может их декодировать
и сообщает лишь «connection was closed in the middle of operation», скрывая
настоящую причину (например, неверный пароль). Проба выполняет тот же
вход — StartupMessage и аутентификацию (SCRAM-SHA-256, MD5 или открытый
пароль) — и читает ответ сервера в UTF-8 или CP1251.
"""
import asyncio
import base64
import hashlib
import hmac
import secrets
import struct
from typing import Dict, Optional, Tuple

_PROTOCOL_3_0 = 196608

#: Пояснения к кодам SQLSTATE, возникающим при входе.
SQLSTATE_HINTS = {
    "28P01": "Неверный пароль: исправьте пароль в DATABASE_URL в файле .env.",
    "28000": "Сервер отклонил вход: пользователь не существует или подключение запрещено правилами pg_hba.conf.",
    "3D000": "База данных не существует — выполните python -m app.cli setup, она будет создана.",
    "53300": "Превышено максимальное число подключений к серверу.",
    "57P03": "Сервер ещё запускается или останавливается — повторите позже.",
}


def _decode(raw: bytes) -> str:
    """Декодирует текст сервера: UTF-8, иначе CP1251 (русская Windows)."""
    for enc in ("utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _parse_error(body: bytes) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for part in body.split(b"\0"):
        if part:
            fields[chr(part[0])] = _decode(part[1:])
    return fields


def _msg(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload) + 4) + payload


class _Scram:
    """Клиентская часть SCRAM-SHA-256 (RFC 5802/7677)."""

    def __init__(self, password: str):
        self.password = password.encode("utf-8")
        self.nonce = base64.b64encode(secrets.token_bytes(18)).decode()
        self.first_bare = f"n=,r={self.nonce}"

    def first(self) -> bytes:
        data = ("n,," + self.first_bare).encode()
        return b"SCRAM-SHA-256\0" + struct.pack("!i", len(data)) + data

    def final(self, server_first: str) -> bytes:
        attrs = dict(item.split("=", 1) for item in server_first.split(","))
        salted = hashlib.pbkdf2_hmac("sha256", self.password, base64.b64decode(attrs["s"]), int(attrs["i"]))
        client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
        stored_key = hashlib.sha256(client_key).digest()
        without_proof = f"c=biws,r={attrs['r']}"
        auth_message = f"{self.first_bare},{server_first},{without_proof}".encode()
        signature = hmac.new(stored_key, auth_message, hashlib.sha256).digest()
        proof = bytes(a ^ b for a, b in zip(client_key, signature))
        return f"{without_proof},p={base64.b64encode(proof).decode()}".encode()


async def probe_login(host: str, port: int, user: str, password: Optional[str], database: str,
                      timeout: float = 10.0) -> Tuple[bool, str, Optional[str]]:
    """
    Выполняет вход без шифрования. Возвращает (успех, текст ответа сервера, SQLSTATE).
    """
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except Exception as exc:
        return False, f"нет TCP-соединения: {type(exc).__name__}: {exc}", None
    password = password or ""
    scram: Optional[_Scram] = None
    try:
        params = f"user\0{user}\0database\0{database}\0\0".encode("utf-8")
        writer.write(struct.pack("!II", len(params) + 8, _PROTOCOL_3_0) + params)
        await writer.drain()
        while True:
            head = await asyncio.wait_for(reader.readexactly(5), timeout)
            kind, length = head[:1], struct.unpack("!I", head[1:])[0]
            body = await asyncio.wait_for(reader.readexactly(length - 4), timeout)
            if kind == b"E":
                f = _parse_error(body)
                return False, f"{f.get('S', 'ОШИБКА')}: {f.get('M', '')} (код {f.get('C', '?')})", f.get("C")
            if kind == b"Z":  # ReadyForQuery — вход выполнен
                return True, "вход выполнен успешно", None
            if kind != b"R":
                continue  # ParameterStatus, BackendKeyData, NoticeResponse
            code = struct.unpack("!I", body[:4])[0]
            if code == 0:
                continue  # AuthenticationOk, ждём ReadyForQuery
            if code == 3:  # открытый пароль
                writer.write(_msg(b"p", password.encode() + b"\0"))
            elif code == 5:  # MD5
                inner = hashlib.md5((password + user).encode()).hexdigest()
                outer = hashlib.md5(inner.encode() + body[4:8]).hexdigest()
                writer.write(_msg(b"p", ("md5" + outer).encode() + b"\0"))
            elif code == 10:  # SASL: список механизмов
                if b"SCRAM-SHA-256" not in body:
                    return False, "сервер требует неподдерживаемый механизм SASL", None
                scram = _Scram(password)
                writer.write(_msg(b"p", scram.first()))
            elif code == 11 and scram is not None:  # SASLContinue
                writer.write(_msg(b"p", scram.final(body[4:].decode())))
            elif code == 12:  # SASLFinal
                continue
            else:
                return False, f"сервер запросил неподдерживаемый способ входа (код {code})", None
            await writer.drain()
    except asyncio.IncompleteReadError:
        return False, "сервер закрыл соединение, не прислав сообщения", None
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}", None
    finally:
        writer.close()
