import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utils import load_config  # noqa: E402


@pytest.fixture
def cfg():
    c = copy.deepcopy(load_config(ROOT / "config.yaml"))
    c["llm"]["enabled"] = False
    return c
