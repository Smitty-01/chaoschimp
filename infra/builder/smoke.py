"""Run inside an isolated Python 3.12 container with the builder and bundle mounted."""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

if __name__ != "__main__":
    raise RuntimeError("Use the isolated smoke-test command")
archive = Path("/bundle/flight.tar.gz").read_bytes()
sha = hashlib.sha256(archive).hexdigest()
source = (
    Path("/builder/bootstrap.py.tftpl")
    .read_text()
    .replace("${sha}", sha)
    .replace("${bucket}", "test-only")
)
module = {"__name__": "smoke"}
exec(compile(source, "bootstrap.py", "exec"), module)
dest = Path("/tmp/flight")
module["unpack"](archive, dest)
print("unpacked", sha, flush=True)
for n in (1, 2):
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "flight_api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--log-level",
            "warning",
        ],
        cwd=dest,
        env=dict(os.environ, FLIGHT_STORE="sandbox", PYTHONPATH=str(dest / "vendor")),
    ) as proc:
        try:
            for _ in range(40):
                if proc.poll() is not None:
                    raise RuntimeError("service failed")
                try:
                    assert module["probe"]()
                    print("probe pass", n)
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise TimeoutError()
        finally:
            proc.terminate()
