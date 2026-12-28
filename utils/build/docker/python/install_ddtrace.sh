#!/bin/bash

set -eu

cd /binaries

export CMAKE_BUILD_PARALLEL_LEVEL=$(nproc)
PYTHON_VERSION=$(python --version | sed -E 's/Python ([0-9]+)\.([0-9]+)\.[0-9]+/cp\1\2/')

# Only the ddtrace wheels select how ddtrace is installed. binaries/ can also hold wheels of its
# dependencies that are not on PyPI (e.g. an unreleased ddtrace-native, named ddtrace_native-*.whl);
# pip takes them from there with --find-links.
if [ $(ls python-load-from-local | wc -l) = 1 ]; then
    echo "Using local dd-trace-py set in PYTHONPATH"
    echo "Installing remaining dependencies from the official ddtrace package"
    pip install ddtrace
elif [ "$(ls ddtrace-*.whl | wc -l)" = "1" ]; then
    path=$(readlink -f $(ls ddtrace-*.whl))
    echo "Install ddtrace from ${path}"
    pip install --find-links /binaries "ddtrace @ file://${path}"
elif [ $(ls python-load-from-s3 | wc -l) = 1 ]; then
    GIT_REF=$(cat python-load-from-s3)
    echo "Install ddtrace from S3, git ref: ${GIT_REF}"
    # Try to fetch `metadata.txt` and save it so test output can display it, but don't fail if we cannot
    # This includes commit sha, pipeline id, etc that was used to build the artifact
    curl -sf --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors -o metadata.txt https://dd-trace-py-builds.s3.amazonaws.com/${GIT_REF}/metadata.txt || true
    if [ -s metadata.txt ]; then
        cat metadata.txt
    fi
    # Install from S3 bucket
    # NOTE: Artifacts age out after 2 weeks, if this fails then you need to first run the dd-trace-py GitLab CI for the desired commit again
    # NOTE: Must have `--no-index` otherwise `pip` will look for the highest available version between S3 and PyPI
    pip download --no-index --no-deps --find-links https://dd-trace-py-builds.s3.amazonaws.com/${GIT_REF}/index.html --pre ddtrace
    pip install ./*.whl
elif [ $(ls python-load-from-pip | wc -l) = 1 ]; then
    echo "Install ddtrace from $(cat python-load-from-pip)"
    pip install "$(cat python-load-from-pip)"
elif [ $(ls ddtrace-*.whl | wc -l) = 0 ]; then
    echo "Install ddtrace from pypi"
    pip install ddtrace
elif [ "$(ls ddtrace-*$PYTHON_VERSION*.whl | wc -l)" = "1" ]; then
    path=$(readlink -f $(ls ddtrace-*$PYTHON_VERSION*.whl))
    echo "Install ddtrace from ${path} (selected automatically)"
    echo "In the system-tests CI see (python,dev)/Get parameters/Get dev artifacts for exact ref"
    pip install --find-links /binaries "ddtrace @ file://${path}"
else
    echo "ERROR: Found several usable wheel files in binaries/, abort."
    exit 1
fi

# read by build.sh, to label the image with it, like the healthcheck reports it. A tracer mounted at runtime overrides it
python -c "import ddtrace; open('/binaries/SYSTEM_TESTS_LIBRARY_VERSION', 'w').write(ddtrace.__version__)"
