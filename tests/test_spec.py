"""Staging SPEC benchmarks and reading gem5's statistics."""

import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from leakyhammer import metrics, paths, sim, spec


@pytest.mark.unit
def test_sim_stats_are_read_up_to_the_first_dump(
    tmp_path: Path, sim_stats: Callable[..., str]
) -> None:
    """Numeric statistics are read, and a second dump does not override."""
    path = tmp_path / "stats.txt"
    path.write_text(sim_stats(seconds=0.5, insts=10) + sim_stats(seconds=9.0))
    stats = metrics.parse_sim_stats(path)
    assert stats["simSeconds"] == 0.5 and stats["simInsts"] == 10


@pytest.mark.unit
def test_empty_stats_are_rejected(tmp_path: Path) -> None:
    """A simulation killed before it exited leaves an empty file, an error."""
    path = tmp_path / "stats.txt"
    path.write_text("")
    with pytest.raises(ValueError, match="no statistics"):
        metrics.parse_sim_stats(path)


@pytest.mark.unit
def test_program_runs_from_its_own_directory_with_an_instruction_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A benchmark is one CPU, started as ./name beside its inputs, capped."""
    monkeypatch.setenv(sim.GUEST_BIN_DIR_ENV, "/somewhere/else")
    binary = tmp_path / "work" / "mcf_r"
    s = sim.program(Path("c.yaml"), binary, "inp.in 0", tmp_path / "o", 1000)
    assert "--cmd=./mcf_r" in s.command
    assert "--num-cpu=1" in s.command and "--maxinsts=1000" in s.command
    assert "--options=inp.in 0" in s.command
    assert s.cwd == binary.parent


@pytest.mark.unit
def test_spec_root_needs_an_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing variable or a directory without runcpu is a clear error."""
    monkeypatch.delenv(spec.SPEC_DIR_ENV, raising=False)
    with pytest.raises(ValueError, match=spec.SPEC_DIR_ENV):
        spec.spec_root()
    with pytest.raises(ValueError, match="not a SPEC install"):
        spec.spec_root(str(tmp_path))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "runcpu").write_text("")
    assert spec.spec_root(str(tmp_path)) == tmp_path


@pytest.mark.unit
def test_runcpu_does_not_see_the_callers_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """runcpu gets a minimal environment, never the caller's secrets.

    SPEC writes the environment it starts with into every run directory, so
    with the caller's environment a credential in the shell would be copied
    into files under the install.
    """
    monkeypatch.setenv("HF_TOKEN", "secret")
    seen: Dict[str, Any] = {}

    def fake_run(cmd: List[str], **kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    spec.run_runcpu(tmp_path, ["--action", "build"])
    assert "HF_TOKEN" not in seen["env"] and seen["env"]["SPEC"] == str(
        tmp_path
    )
    assert seen["cwd"] == tmp_path


@pytest.mark.unit
def test_stage_copies_the_program_and_its_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staged directory holds the renamed program and inputs, no logs."""
    root = tmp_path / "spec"
    (root / "config").mkdir(parents=True)
    run = (
        root
        / "benchspec/CPU/505.mcf_r/run"
        / f"run_base_test_{spec.LABEL}.0000"
    )
    run.mkdir(parents=True)
    for name in (
        f"mcf_r_base.{spec.LABEL}",
        "inp.in",
        "speccmds.cmd",
        "inp.out",
    ):
        (run / name).write_text(name)
    (run / "data").mkdir()
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", tmp_path / "staged")
    monkeypatch.setattr(spec, "run_runcpu", lambda root, args: None)
    out = spec.stage(root, "505.mcf_r")
    assert sorted(p.name for p in out.iterdir()) == ["data", "inp.in", "mcf_r"]
    assert (root / "config" / f"{spec.CONFIG_NAME}.cfg").is_file()
