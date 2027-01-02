"""MIT License
Copyright (c) 2017 Michał Bultrowicz
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import socket
import time
from utils._logger import logger


def wait_for_port(port: int, host: str = "localhost", timeout: float = 5.0) -> bool:
    """Wait until a port starts accepting TCP connections.

    Args:
        port: Port number.
        host: Host address on which the port should exist.
        timeout: In seconds. How long to wait for the port to accept a connection.

    Returns:
        True when the port accepts a connection, False when `timeout` elapses first.

    """
    deadline = time.perf_counter() + timeout
    while True:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            remaining_seconds = deadline - time.perf_counter()
            if remaining_seconds <= 0:
                logger.error(f"Waited too long for the port {port} on host {host} to start accepting connections.")
                return False
            time.sleep(min(0.5, remaining_seconds))
