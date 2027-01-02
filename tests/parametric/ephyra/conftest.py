import os

from tests.parametric.ephyra.utils import CASES_VAR, OPT_IN_VAR, PIPE_VAR

# Ephyra properties are a bug-finding tool, run by hand, never in CI: their tests are collected only on request
if not any(os.environ.get(var) for var in (OPT_IN_VAR, CASES_VAR, PIPE_VAR)):
    collect_ignore_glob = ["test_*.py"]
