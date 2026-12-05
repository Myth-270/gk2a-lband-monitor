"""Live VCDU outputs for external decoders.

  UDP: one 892-byte VCDU per datagram to host:port (default 127.0.0.1:5002)
  TCP: clients connect to port 5001 and receive raw 892-byte VCDUs
"""
from __future__ import annotations

import socket
import threading


class UdpSender:
    def __init__(self, target: str = "127.0.0.1:5002"):
        host, port = target.rsplit(":", 1)
        self.addr = (host, int(port))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = 0

    def __call__(self, vcdu: bytes) -> None:
        try:
            self.sock.sendto(vcdu, self.addr)
            self.sent += 1
        except OSError:
            pass

    def close(self) -> None:
        self.sock.close()


class TcpServer:
    """Broadcast VCDUs to every connected TCP client (Open Satellite Project style)."""

    def __init__(self, port: int = 5001, host: str = "127.0.0.1"):
        self.clients: list[socket.socket] = []
        self.lock = threading.Lock()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(4)
        self.port = port
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self.lock:
                self.clients.append(c)

    @property
    def n_clients(self) -> int:
        return len(self.clients)

    def __call__(self, vcdu: bytes) -> None:
        with self.lock:
            dead = []
            for c in self.clients:
                try:
                    c.sendall(vcdu)
                except OSError:
                    dead.append(c)
            for c in dead:
                self.clients.remove(c)
                c.close()

    def close(self) -> None:
        self.srv.close()
        with self.lock:
            for c in self.clients:
                c.close()
            self.clients.clear()
