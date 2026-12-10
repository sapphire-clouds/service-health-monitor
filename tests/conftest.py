import logging
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _TestHandler(BaseHTTPRequestHandler):
    routes = {"/ok": 200, "/error": 500, "/slow": 200}

    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
        status = self.routes.get(self.path, 404)
        body = b"hello"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class _QuietServer(ThreadingHTTPServer):
    # The slow route writes to sockets the client already gave up on.
    def handle_error(self, request, client_address):
        pass


@pytest.fixture
def http_server():
    """A local threaded HTTP server. Yields its base URL, e.g. http://127.0.0.1:12345."""
    server = _QuietServer(("127.0.0.1", 0), _TestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def tcp_listener():
    """A local TCP server that accepts connections and closes them straight away."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen()
    stop = threading.Event()

    def accept_loop():
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
                conn.close()
            except OSError:
                continue

    thread = threading.Thread(target=accept_loop, daemon=True)
    thread.start()
    yield server.getsockname()[1]
    stop.set()
    thread.join()
    server.close()


@pytest.fixture
def closed_port():
    """A port number on localhost that nothing is listening on."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(autouse=True)
def reset_healthmon_logger():
    """Undo setup_logging after each test so handlers do not leak and files are closed."""
    yield
    logger = logging.getLogger("healthmon")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)
    logger.propagate = True
