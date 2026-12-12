"""Staging benchmarks from a licensed SPEC CPU2017 install for gem5.

SPEC CPU2017 is proprietary, so nothing of it is committed: the install is
found through "LEAKYHAMMER_SPEC_DIR", its own build tools compile the
benchmarks, and the binaries and inputs are copied to "build/spec-binaries/"
(gitignored). The staged programs are static, so the simulated machine needs
no libraries.
"""

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from leakyhammer import paths

SPEC_DIR_ENV = "LEAKYHAMMER_SPEC_DIR"
"""Environment variable naming the root of a SPEC CPU2017 install."""

CONFIG_NAME = "leakyhammer-gem5"
"""Name of the SPEC config this module writes into the install."""

LABEL = "lhgem5"
"""Tag SPEC puts in the names of the binaries built with that config."""

_CONFIG = """\
# Written by leakyhammer.spec: static x86-64 builds for gem5.
label = {label}
iterations = 1
reportable = 0
tune = base
preenv = 0
output_format = txt
makeflags = --jobs={jobs}

default:
   CC  = gcc -std=c99 -m64
   CXX = g++ -m64
   FC  = gfortran -m64
   CC_VERSION_OPTION  = -v
   CXX_VERSION_OPTION = -v
   FC_VERSION_OPTION  = -v
   EXTRA_PORTABILITY = -DSPEC_LP64

500.perlbench_r:
   PORTABILITY = -DSPEC_LINUX_X64

521.wrf_r:
   CPORTABILITY = -DSPEC_CASE_FLAG
   FPORTABILITY = -fconvert=big-endian

523.xalancbmk_r:
   PORTABILITY = -DSPEC_LINUX

527.cam4_r:
   PORTABILITY = -DSPEC_CASE_FLAG

526.blender_r:
   PORTABILITY = -funsigned-char -DSPEC_LINUX -D_GNU_SOURCE

default=base:
   OPTIMIZE = -static -O3 -fno-unsafe-math-optimizations \
      -fno-tree-loop-vectorize -fpermissive -fno-stack-protector

intrate,intspeed=base:
   EXTRA_COPTIMIZE = -fno-strict-aliasing -fgnu89-inline
"""
"""The SPEC config; the compiler is the system "gcc", never "$CC"."""

_NOT_STAGED = (".cmd", ".out", ".err")
"""Suffixes of the run directory's bookkeeping files, which are not inputs."""


def spec_root(override: Optional[str] = None) -> Path:
    """Returns the SPEC install root, from "override" or the environment."""
    value = override or os.environ.get(SPEC_DIR_ENV)
    if not value:
        raise ValueError(
            f"Set {SPEC_DIR_ENV} to a SPEC CPU2017 install (the directory "
            "holding 'bin/runcpu' and 'benchspec/')"
        )
    root = Path(value)
    if not (root / "bin" / "runcpu").is_file():
        raise ValueError(f"No 'bin/runcpu' under {root}; not a SPEC install")
    return root


def runcpu_env(root: Path) -> Dict[str, str]:
    """Returns the environment "runcpu" runs with.

    SPEC records the environment it was started with in the files of every run
    directory, so it gets a minimal one, not the caller's (which may hold
    credentials).
    """
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": os.environ.get("HOME", "/tmp"),
        "LC_ALL": "C",
        "SPEC": str(root),
    }


def run_runcpu(root: Path, args: List[str]) -> None:
    """Runs SPEC's "runcpu" from the install root; raises if it fails."""
    subprocess.run(
        [
            "bash",
            "-c",
            '. ./shrc >/dev/null 2>&1 && exec runcpu "$@"',
            "bash",
            *args,
        ],
        cwd=root,
        env=runcpu_env(root),
        check=True,
    )


def short_name(benchmark: str) -> str:
    """Returns "mcf_r" for "505.mcf_r"."""
    return benchmark.split(".", 1)[1]


ARGS_FILE = "args.txt"
"""File in a staged directory holding the program's command-line arguments."""

STDIN_FILE = "stdin.txt"
"""File in a staged directory naming the file the program reads as stdin."""


def first_command(run_dir: Path) -> Tuple[str, str, str]:
    """Returns the program file, arguments and stdin file of the first run.

    SPEC lists the commands of a workload in "speccmds.cmd"; each run line is
    "[-i <stdin>] -o <stdout> -e <stderr> <program> <arguments>". The stdin file
    is empty when the program reads none.
    """
    for line in (run_dir / "speccmds.cmd").read_text().splitlines():
        if not line.startswith(("-o ", "-i ")):
            continue
        tokens = shlex.split(line)
        index, stdin = 0, ""
        while tokens[index] in ("-o", "-e", "-i"):
            if tokens[index] == "-i":
                stdin = tokens[index + 1]
            index += 2
        arguments = shlex.join(tokens[index + 1 :])
        return Path(tokens[index]).name, arguments, stdin
    raise ValueError(f"{run_dir}: no run commands in speccmds.cmd")


def stage(root: Path, benchmark: str, jobs: int = 8) -> Path:
    """Builds a benchmark and copies it with its test inputs; returns the dir.

    The result is "build/spec-binaries/<short name>/" holding the program,
    named after the benchmark, and everything it reads.
    """
    config = root / "config" / f"{CONFIG_NAME}.cfg"
    config.write_text(_CONFIG.format(label=LABEL, jobs=jobs), encoding="utf-8")
    common = ["--config", CONFIG_NAME, "--tune", "base", "--size", "test"]
    run_runcpu(root, [*common, "--action", "build", benchmark])
    setup = [*common, "--iterations", "1", "--action", "setup", benchmark]
    run_runcpu(root, setup)

    name = short_name(benchmark)
    runs = root / "benchspec" / "CPU" / benchmark / "run"
    (run_dir,) = sorted(runs.glob(f"run_base_test_{LABEL}.*"))[-1:]
    program, arguments, stdin = first_command(run_dir)
    out = paths.SPEC_BIN_DIR / name
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for item in run_dir.iterdir():
        if item.name.endswith(_NOT_STAGED):
            continue
        target = out / (name if item.name == program else item.name)
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
    (out / ARGS_FILE).write_text(arguments + "\n", encoding="utf-8")
    (out / STDIN_FILE).write_text(stdin + "\n", encoding="utf-8")
    return out
