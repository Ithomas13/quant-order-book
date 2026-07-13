#!/usr/bin/env bash
# Builds the pybind11 extension module (lob_py) without CMake — this machine
# doesn't have it installed, and for one binding file a direct compiler
# invocation is simpler and just as reproducible.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

VENV_PY="research/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
    echo "research/.venv not found — run: python3 -m venv research/.venv && research/.venv/bin/pip install -r research/requirements.txt -r python/requirements.txt" >&2
    exit 1
fi

PYBIND_INCLUDES=$("$VENV_PY" -m pybind11 --includes)
EXT_SUFFIX=$("$VENV_PY" -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")

PLATFORM_FLAGS="-fPIC"
if [ "$(uname)" = "Darwin" ]; then
    # macOS extension modules resolve Python symbols at dlopen time rather than
    # link time; Linux's default ELF undefined-symbol handling doesn't need this.
    PLATFORM_FLAGS="$PLATFORM_FLAGS -undefined dynamic_lookup"
fi

mkdir -p python/build
c++ -std=c++17 -O3 -Wall -Wextra -shared $PLATFORM_FLAGS \
    -Iinclude $PYBIND_INCLUDES \
    python/lob_bindings.cpp -o "python/lob_py${EXT_SUFFIX}"

echo "Built python/lob_py${EXT_SUFFIX}"
