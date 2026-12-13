"""Staging SPEC benchmarks and reading gem5's statistics."""

import shlex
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
    _speccmds(run, [f"-o o -e e ../r/mcf_r_base.{spec.LABEL} inp.in 0"])
    for name in (f"mcf_r_base.{spec.LABEL}", "inp.in", "inp.out"):
        (run / name).write_text(name)
    (run / "data").mkdir()
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", tmp_path / "staged")
    monkeypatch.setattr(spec, "run_runcpu", lambda root, args: None)
    out = spec.stage(root, "505.mcf_r")
    assert sorted(p.name for p in out.iterdir()) == [
        "args.txt",
        "data",
        "inp.in",
        "mcf_r",
        "stdin.txt",
    ]
    assert (root / "config" / f"{spec.CONFIG_NAME}.cfg").is_file()


def _speccmds(path: Path, lines: List[str]) -> Path:
    """Writes a run directory's "speccmds.cmd" with an environment preamble."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "speccmds.cmd").write_text(
        "-E CC gcc\n-r\n-N C\n-C /run\n" + "\n".join(lines) + "\n"
    )
    return path


@pytest.mark.unit
def test_first_command_gives_the_program_and_its_arguments(
    tmp_path: Path,
) -> None:
    """The first run's program file name and arguments are returned."""
    run = _speccmds(
        tmp_path,
        [
            "-o a.out -e a.err ../run/mcf_r_base.lhgem5 inp.in 0",
            "-o b.out -e b.err ../run/mcf_r_base.lhgem5 other.in 1",
        ],
    )
    assert spec.first_command(run) == ("mcf_r_base.lhgem5", "inp.in 0", "")


@pytest.mark.unit
def test_first_command_reads_stdin_and_keeps_quoted_arguments(
    tmp_path: Path,
) -> None:
    """A run fed from a file names it, and a quoted argument stays whole."""
    run = _speccmds(
        tmp_path,
        ["-i in.txt -o o -e e ../r/cpugcc_r_base.lhgem5 'a b' -O3"],
    )
    program, arguments, stdin = spec.first_command(run)
    assert (program, stdin) == ("cpugcc_r_base.lhgem5", "in.txt")
    assert shlex.split(arguments) == ["a b", "-O3"]


@pytest.mark.unit
def test_stage_names_the_program_after_the_benchmark_whatever_it_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A benchmark whose program has another name (gcc_r) is still found.

    gcc_r builds "cpugcc_r_base.<label>", not "gcc_r_base.<label>", so naming
    by the benchmark's prefix left the staged directory without a program.
    """
    root = tmp_path / "spec"
    (root / "config").mkdir(parents=True)
    run = (
        root
        / "benchspec/CPU/502.gcc_r/run"
        / f"run_base_test_{spec.LABEL}.0000"
    )
    _speccmds(run, [f"-o o -e e ../r/cpugcc_r_base.{spec.LABEL} t1.c -O3"])
    (run / f"cpugcc_r_base.{spec.LABEL}").write_text("binary")
    monkeypatch.setattr(paths, "SPEC_BIN_DIR", tmp_path / "staged")
    monkeypatch.setattr(spec, "run_runcpu", lambda root, args: None)
    out = spec.stage(root, "502.gcc_r")
    assert (out / "gcc_r").read_text() == "binary"
    assert (out / spec.ARGS_FILE).read_text().strip() == "t1.c -O3"
