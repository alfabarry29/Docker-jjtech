"""Submit a single Redis Stream write within separate DNS and operation budgets."""

import ipaddress
import socket
import subprocess
import sys
from time import monotonic

from redis.backoff import NoBackoff
from redis.connection import Connection
from redis.exceptions import RedisError
from redis.retry import Retry

ACCEPTED = 0
NOT_SENT = 2
UNCONFIRMED = 3
DNS_TIMEOUT = 2
OPERATION_TIMEOUT = 8
CONNECT_TIMEOUT = 2
SOCKET_TIMEOUT = 2

# This child only resolves a name. It never has a vote payload or a Redis connection.
RESOLVE = """import socket, sys
print(socket.getaddrinfo(sys.argv[1], 6379, type=socket.SOCK_STREAM)[0][4][0])
"""


class DeadlineSocket(socket.socket):
    def __init__(self, family, deadline):
        super().__init__(family, socket.SOCK_STREAM)
        self.deadline = deadline

    def limit(self, ceiling):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Redis producer operation deadline expired")
        self.settimeout(min(remaining, ceiling))

    def connect(self, address):
        self.limit(CONNECT_TIMEOUT)
        return super().connect(address)

    def sendall(self, data, flags=0):
        self.limit(SOCKET_TIMEOUT)
        return super().sendall(data, flags)

    def recv(self, size, flags=0):
        self.limit(SOCKET_TIMEOUT)
        return super().recv(size, flags)

    def recv_into(self, buffer, nbytes=0, flags=0):
        self.limit(SOCKET_TIMEOUT)
        return super().recv_into(buffer, nbytes, flags)


class DeadlineConnection(Connection):
    """Scope redis-py socket operations to this request's monotonic deadline."""

    def __init__(self, *, deadline, **kwargs):
        self.deadline = deadline
        super().__init__(**kwargs)

    def _connect(self):
        # The resolver already returned a validated address. No second DNS lookup.
        address = ipaddress.ip_address(self.host)
        family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        transport = DeadlineSocket(family, self.deadline)
        try:
            transport.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            transport.connect((str(address), self.port))
            return transport
        except OSError:
            transport.close()
            raise


def enqueue(payload):
    deadline = monotonic() + OPERATION_TIMEOUT
    try:
        resolver = subprocess.run(
            [sys.executable, "-I", "-S", "-c", RESOLVE, "redis"],
            capture_output=True, text=True, timeout=DNS_TIMEOUT, check=True,
        )
        address = str(ipaddress.ip_address(resolver.stdout.strip()))
    except (OSError, subprocess.SubprocessError, ValueError):
        return NOT_SENT
    return write_once(address, payload, deadline)


def write_once(address, payload, deadline):
    connection = DeadlineConnection(
        deadline=deadline, host=address, port=6379, db=0, protocol=2,
        socket_connect_timeout=CONNECT_TIMEOUT, socket_timeout=SOCKET_TIMEOUT,
        retry=Retry(NoBackoff(), 0),
    )
    try:
        try:
            connection.connect()
        except (RedisError, OSError):
            return NOT_SENT

        # Once sending starts, a transport error cannot prove non-execution.
        try:
            connection.send_command("XADD", "votes-stream", "*", "payload", payload)
            acknowledged = connection.read_response()
        except (RedisError, OSError):
            return UNCONFIRMED

        if isinstance(acknowledged, bytes):
            milliseconds, separator, sequence = acknowledged.partition(b"-")
            if separator and milliseconds.isdigit() and sequence.isdigit():
                return ACCEPTED
        return UNCONFIRMED
    finally:
        connection.disconnect()
