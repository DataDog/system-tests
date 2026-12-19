"""Thin wrapper: run utils/_context/_image_mirror.py directly.

    python utils/scripts/resolve-mirror-contexts.py utils/build/docker/<library>/<weblog>.Dockerfile

Prints the named build contexts pinning a Dockerfile's mirrored FROM images to their locked digest,
for `docker buildx build --build-context`. Prints nothing unless USE_IMAGE_MIRROR is enabled.
Running the module directly avoids importing the `utils` package, which needs the full venv.
"""

import os
import sys
from pathlib import Path

_REAL = Path(__file__).resolve().parents[1] / "_context" / "_image_mirror.py"
os.execv(sys.executable, [sys.executable, str(_REAL), *sys.argv[1:]])  # noqa: S606
