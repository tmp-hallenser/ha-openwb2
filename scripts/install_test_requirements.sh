#!/bin/sh
# Install requirements_test.txt together with the versions that the pinned Home
# Assistant was made for. Without them, indirect packages such as habluetooth get
# newer than Home Assistant can handle, and all tests fail.
#
# Usage: scripts/install_test_requirements.sh <python> <install command ...>
set -eu
python=$1
shift
cd "$(dirname "$0")/.."

"$@" "$(grep '^homeassistant==' requirements_test.txt)"
versions=$("$python" -c 'from importlib.util import find_spec
from pathlib import Path
print(Path(find_spec("homeassistant").origin).with_name("package_constraints.txt"))')
"$@" -r requirements_test.txt -c "$versions"
