"""Bind Uvicorn to the configured interfaces."""

import socket
from threading import Event

import uvicorn

_SHUTDOWN_SECONDS = 5


def _listen(host, port):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            # Keep a separate listener for each configured address.
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)

        listener.bind((host, port))
        listener.listen()
    except OSError:
        listener.close()
        raise

    return listener


class _Server:
    def __init__(self, app, hosts, port):
        self._sockets = []
        try:
            for host in hosts:
                listener = _listen(host, port)
                self._sockets.append(listener)
                port = listener.getsockname()[1]
        except OSError:
            self.server_close()
            raise

        self._port = port
        self._running = Event()
        self._done = Event()
        self._server = uvicorn.Server(uvicorn.Config(
            app, host=hosts[0], port=port, log_config=None, access_log=False,
            proxy_headers=False, ws="none", timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
        ))

    @property
    def server_port(self):
        return self._port

    def serve_forever(self):
        self._running.set()
        try:
            self._server.run(sockets=self._sockets)
        finally:
            self._done.set()

    def shutdown(self):
        self._server.should_exit = True
        if self._running.is_set():
            self._done.wait()

    def server_close(self):
        for listener in self._sockets:
            listener.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.server_close()


def bind_app(app, hosts, port):
    return _Server(app, hosts, port)
