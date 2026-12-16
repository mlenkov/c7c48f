#!/usr/bin/env python3
"""Запуск MAIS MCP с бесшовным обновлением.

Слушающий сокет принадлежит не процессу, а systemd (`mais-mcp.socket`) или
создаётся здесь с `SO_REUSEPORT`. Поэтому при `systemctl restart` старый
процесс дорабатывает запросы, новый уже принимает соединения, а очередь
подключений не теряется: клиент не видит `connection refused`.

Без systemd (локально) сокет создаётся на `MAIS_MCP_HOST:MAIS_MCP_PORT`
(по умолчанию `127.0.0.1:18773`) с `SO_REUSEPORT`, если ОС поддерживает.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18773
DEFAULT_THREADS = 16
BACKLOG = 1024


def _systemd_socket() -> socket.socket | None:
    """Сокет, переданный systemd (LISTEN_FDS/LISTEN_PID), если он есть."""
    try:
        count = int(os.environ.get("LISTEN_FDS", "0") or 0)
        pid = int(os.environ.get("LISTEN_PID", "0") or 0)
    except ValueError:
        return None
    if count < 1 or pid != os.getpid():
        return None
    start = int(os.environ.get("LISTEN_FDS_START", "3") or 3)
    # Дублируем fd: владение оригиналом остаётся у systemd-окружения.
    return socket.socket(fileno=os.dup(start))


def listening_socket() -> socket.socket:
    """Готовый слушающий сокет: от systemd или новый с SO_REUSEPORT."""
    inherited = _systemd_socket()
    if inherited is not None:
        return inherited
    host = os.environ.get("MAIS_MCP_HOST", DEFAULT_HOST)
    port = int(os.environ.get("MAIS_MCP_PORT", str(DEFAULT_PORT)))
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        # Два процесса могут слушать один порт во время перезапуска.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((host, port))
    sock.listen(BACKLOG)
    return sock


def main() -> int:
    from app import app

    from waitress import serve

    threads = int(os.environ.get("MAIS_MCP_THREADS", str(DEFAULT_THREADS)))
    serve(app, sockets=[listening_socket()], threads=threads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
