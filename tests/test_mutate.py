"""tools/mutate: a spec is validated and a bad mutant is refused."""

from importlib import machinery, util
from pathlib import Path
from types import ModuleType
from typing import Any, Dict

import pytest
import yaml

from leakyhammer import paths


def _load_tool() -> ModuleType:
    """Imports tools/mutate, which has no ".py" suffix."""
    path = str(paths.REPO_ROOT / "tools" / "mutate")
    loader = machinery.SourceFileLoader("mutate_tool", path)
    spec = util.spec_from_loader("mutate_tool", loader)
    assert spec is not None
    module = util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.mark.unit
def test_a_spec_without_mutants_is_rejected(tmp_path: Path) -> None:
    """A spec missing "mutants" raises a ValueError naming the key."""
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump({"header": "h", "tests": ["t"]}))
    with pytest.raises(ValueError, match="mutants"):
        _load_tool().load_spec(path)


@pytest.mark.unit
def test_a_mutant_whose_text_is_absent_is_refused_before_tests_run() -> None:
    """Replacement text that is not in the header is an error, not a kill."""
    spec: Dict[str, Any] = {
        "header": (
            "gem5/ext/ramulator2/ramulator2/src/dram_controller/impl/plugin/"
            "srs_core.h"
        ),
        "tests": ["tests/does_not_exist.py"],
        "mutants": [],
    }
    mutant = {"name": "nowhere", "old": "no such text anywhere", "new": "x"}
    with pytest.raises(ValueError, match="occurs 0 times"):
        _load_tool().run_mutant(spec, mutant)


@pytest.mark.unit
def test_every_shipped_spec_loads_and_its_files_exist() -> None:
    """Each tests/mutants spec names a header and tests that are present."""
    tool = _load_tool()
    for path in sorted((paths.REPO_ROOT / "tests" / "mutants").glob("*.yaml")):
        spec = tool.load_spec(path)
        assert (paths.REPO_ROOT / spec["header"]).exists(), path
        for test in spec["tests"]:
            assert (paths.REPO_ROOT / test).exists(), (path, test)
