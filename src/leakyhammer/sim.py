"""Builds and runs gem5 simulations of the attack.

A "Simulation" is a fully specified gem5 command plus the directory it writes
to. Each simulation is self-contained ("<out_dir>/sim.log" holds its output
and "<out_dir>/m5out/" gem5's own files), so any number can run in parallel.
"""

import copy
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

from leakyhammer import paths
from leakyhammer.defenses import Defense

MSG_PROCESS_COUNT = 2
"""CPUs for a transmission without noise: the sender and the receiver."""

NOISE_PROCESS_COUNT = 3
"""CPUs for a transmission with noise: sender, receiver, noise generator."""

NOISE_ROW_IDX = 32
"""Row index argument the noise generator is started with."""

# gem5 and cache configuration shared by every simulation, unchanged from the
# LeakyHammer artifact except for the memory size.
_COMMON_FLAGS = (
    "--cpu-type=O3CPU",
    "--sys-clock=1GHz",
    "--cpu-clock=3GHz",
    "--mem-type=Ramulator2",
    # 32 GB because DREAM's sender synthesizes physical addresses up to
    # ~16 GB (two-bank gang collision under DDR5_16Gb_x8). The size only
    # bounds the address space and does not change DRAM timing, so PRAC and
    # RFM results are unaffected.
    "--mem-size=32GB",
    "--caches",
    "--l2cache",
    "--num-l2caches=1",
    "--l1d_size=32kB",
    "--l1i_size=32kB",
    "--l2_size=4MB",
    "--l1d_assoc=8",
    "--l1i_assoc=8",
    "--l2_assoc=16",
    "--cacheline_size=64",
)

GUEST_BIN_DIR_ENV = "LEAKYHAMMER_GUEST_BIN_DIR"
"""If set, guest programs are started by absolute path under this directory
instead of "./<name>" from the binaries directory. See "guest_program"."""

# Environment variables that can redirect gem5's embedded Python away from the
# system interpreter it was linked against (e.g. when launched from a uv env).
_SCRUBBED_ENV = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")


@dataclass
class Simulation:
    """One gem5 run.

    - command (list[str]): the full argument vector.
    - out_dir (Path): directory this run owns; created by "run".
    - config_path (Path): the Ramulator2 config the run uses (the checked-in
      one, or a per-trial copy with overrides applied).
    - programs (list[Path]): the guest programs the run executes.
    - cwd (Path | None): directory to run gem5 from; None means the current
      one. Set when guest programs are named relative to it.
    """

    command: List[str]
    out_dir: Path
    config_path: Path
    programs: List[Path]
    cwd: Optional[Path] = None

    @property
    def log_path(self: "Simulation") -> Path:
        """Returns the file the simulation's output is written to."""
        return self.out_dir / "sim.log"

    @property
    def guest_command(self: "Simulation") -> str:
        """Returns the programs gem5 starts, exactly as the guest sees them."""
        (arg,) = [a for a in self.command if a.startswith("--cmd=")]
        return arg[len("--cmd=") :]

    def shell_command(self: "Simulation") -> str:
        """Returns the command as a single shell line, redirecting output.

        Useful for handing a run to another scheduler (xargs, Slurm).
        """
        log = shlex.quote(str(self.log_path))
        line = f"{shlex.join(self.command)} > {log} 2>&1"
        if self.cwd is not None:
            line = f"cd {shlex.quote(str(self.cwd))} && {line}"
        return line

    def run(self: "Simulation", timeout: Optional[float] = None) -> Path:
        """Runs the simulation to completion and returns its log path.

        Raises "RuntimeError" if gem5 exits non-zero (the log is kept).
        """
        self.out_dir.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV}
        with open(self.log_path, "w", encoding="utf-8") as log:
            proc = subprocess.run(
                self.command,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                cwd=self.cwd,
                timeout=timeout,
                check=False,
            )
        if proc.returncode != 0:
            raise RuntimeError(
                f"gem5 exited with status {proc.returncode}; "
                f"see {self.log_path}"
            )
        return self.log_path


def guest_program(program: Path) -> str:
    """Returns the string gem5 starts a guest program with (its "argv[0]").

    By default "./<name>", run from the binaries directory. The string is
    copied onto the simulated process's stack, and measured results depend on
    its length (PRAC's baseline timing and RFM's 0xFF bit errors shift when it
    gets one byte longer), so it must not depend on where the repository is
    checked out. "LEAKYHAMMER_GUEST_BIN_DIR" instead selects an absolute
    directory, to reproduce a measurement made with a specific path.
    """
    override = os.environ.get(GUEST_BIN_DIR_ENV)
    if override:
        return f"{override.rstrip('/')}/{program.name}"
    return f"./{program.name}"


def _cwd() -> Optional[Path]:
    """Returns the directory gem5 must run from for "guest_program" names."""
    return None if os.environ.get(GUEST_BIN_DIR_ENV) else paths.ATTACK_BIN_DIR


def _gem5_command(
    out_dir: Path,
    num_cpu: int,
    config_path: Path,
    programs: List[Path],
    options: List[str],
) -> List[str]:
    """Returns the gem5 argument vector for a set of guest programs."""
    return [
        str(paths.GEM5_BIN),
        f"--outdir={out_dir / 'm5out'}",
        str(paths.GEM5_SE_SCRIPT),
        f"--num-cpu={num_cpu}",
        *_COMMON_FLAGS,
        f"--ramulator-config={config_path}",
        f"--cmd={';'.join(guest_program(p) for p in programs)}",
        f"--options={';'.join(options)}",
    ]


def effective_config(
    defense: Defense,
    out_dir: Path,
    overrides: Optional[Mapping[str, Any]] = None,
) -> Path:
    """Returns the Ramulator2 config to use, applying plugin overrides.

    With no overrides this is the defense's checked-in config. Otherwise a
    modified copy is written to "<out_dir>/ramulator.yaml", so a sweep over a
    plugin parameter (e.g. DREAM's "threshold") never edits tracked files and
    each trial records exactly the config it ran with.

    A key names a parameter of the defense's own plugin ("threshold"), or, as
    "<Plugin>.<parameter>", of another plugin in the same config
    ("PRAC.abo_threshold" for TPRAC, whose threshold belongs to PRAC). "debug"
    is always accepted, though the tracked configs omit it: every plugin reads
    it, and it must not be a tracked setting.
    """
    if not overrides:
        return defense.config_path
    config = yaml.safe_load(defense.config_path.read_text(encoding="utf-8"))
    config = copy.deepcopy(config)
    plugins: List[Dict[str, Any]] = config["MemorySystem"]["BHDRAMController"][
        "plugins"
    ]
    grouped: Dict[str, Dict[str, Any]] = {}
    for key, value in overrides.items():
        # "PRAC.abo_threshold" names the plugin; a bare name is the defense's.
        impl, _, name = key.rpartition(".")
        impl = impl or (defense.plugin_impl or "")
        if not impl:
            raise ValueError(f"Defense '{defense.name}' has no tunable plugin")
        grouped.setdefault(impl, {})[name] = value
    for impl, values in grouped.items():
        matches = [
            p["ControllerPlugin"]
            for p in plugins
            if p.get("ControllerPlugin", {}).get("impl") == impl
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected one {impl} plugin in {defense.config_path}, "
                f"found {len(matches)}"
            )
        unknown = sorted(set(values) - set(matches[0]) - {"debug"})
        if unknown:
            raise ValueError(
                f"{impl} has no parameter(s) {unknown}; "
                f"known: {sorted(matches[0])}"
            )
        matches[0].update(values)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "ramulator.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def transmission(
    defense: Defense,
    pattern: str,
    msg_bytes: int,
    out_dir: Path,
    noise_rate: Optional[int] = None,
    config_overrides: Optional[Mapping[str, Any]] = None,
    receiver: Optional[Path] = None,
    receiver_args: str = "",
) -> Simulation:
    """Returns a simulation sending "msg_bytes" of a repeated bit pattern.

    - pattern: byte to repeat, as hex (e.g. "0x55").
    - noise_rate: if given, a third process generates background memory
      traffic at this many activations per window; None means no noise.
    - receiver: a program to run instead of the defense's receiver (for
      diagnostics); "receiver_args" are appended to its arguments.
    """
    out_dir = Path(out_dir)
    config = effective_config(defense, out_dir, config_overrides)
    window = defense.txn_period_ns
    args = f"{window} {msg_bytes} {pattern}"
    programs: List[Path] = [defense.sender, receiver or defense.receiver]
    options = [args, f"{args} {receiver_args}".strip()]
    num_cpu = MSG_PROCESS_COUNT
    if noise_rate is not None:
        # The generator runs for 1.5x the time the message takes to send. The
        # period is written as a float ("24000000.0") because the original
        # artifact did: the program only reads the integer part, but the
        # string is copied onto the simulated stack and its length changes
        # the noise runs' results.
        attack_period = window * msg_bytes * 8 * 1.5
        programs.append(paths.ATTACK_BIN_DIR / "mr_noise")
        options.append(f"{attack_period:.1f} {NOISE_ROW_IDX} {noise_rate}")
        num_cpu = NOISE_PROCESS_COUNT
    return Simulation(
        _gem5_command(out_dir, num_cpu, config, programs, options),
        out_dir,
        config,
        programs,
        _cwd(),
    )


def poc(
    defense: Defense,
    out_dir: Path,
    config_overrides: Optional[Mapping[str, Any]] = None,
) -> Simulation:
    """Returns the proof-of-concept simulation (a short text message)."""
    out_dir = Path(out_dir)
    config = effective_config(defense, out_dir, config_overrides)
    programs = [defense.poc_sender, defense.poc_receiver]
    options = [defense.poc_options, defense.poc_options]
    return Simulation(
        _gem5_command(out_dir, MSG_PROCESS_COUNT, config, programs, options),
        out_dir,
        config,
        programs,
        _cwd(),
    )


def hammer(
    defense: Defense,
    out_dir: Path,
    rows: int,
    accesses: int,
    stride: int,
    threads: int,
    config_overrides: Optional[Mapping[str, Any]] = None,
) -> Simulation:
    """Returns a simulation of the stress-test hammer under a Ramulator config.

    One process with "threads" threads, each on its own CPU, each activating
    "rows" rows of one bank round-robin "accesses" times. The Ramulator
    config is the "defense"'s (the "audit" harness borrows another defense's).
    """
    out_dir = Path(out_dir)
    config = effective_config(defense, out_dir, config_overrides)
    programs = [defense.hammer]
    options = [f"{rows} {accesses} {stride} {threads}"]
    return Simulation(
        _gem5_command(out_dir, threads, config, programs, options),
        out_dir,
        config,
        programs,
        _cwd(),
    )


def probe(
    defense: Defense,
    out_dir: Path,
    hammer_rows: int,
    accesses: int,
    probe_rows: int,
    stride: int,
    config_overrides: Optional[Mapping[str, Any]] = None,
    probe_bank: int = 0,
) -> Simulation:
    """Returns a simulation of the latency probe, hammered or idle.

    One thread times "accesses" flushed loads over "probe_rows" rows of one
    bank; a second hammers "hammer_rows" rows of another bank until the probe
    finishes, or, with zero, does nothing. Both runs use two CPUs, so they
    differ only in the hammering. The probe is in bank 0 of its bank group, or
    in "probe_bank" (3 is the hammer's own bank index).
    """
    out_dir = Path(out_dir)
    config = effective_config(defense, out_dir, config_overrides)
    programs = [defense.probe]
    options = [f"{hammer_rows} {accesses} {probe_rows} {stride}"]
    # The default adds no argument, so the guest's stack is as it was.
    if probe_bank:
        options[0] += f" {probe_bank}"
    return Simulation(
        _gem5_command(out_dir, 2, config, programs, options),
        out_dir,
        config,
        programs,
        _cwd(),
    )


def sender_only(
    defense: Defense,
    pattern: str,
    msg_bytes: int,
    out_dir: Path,
    config_overrides: Optional[Mapping[str, Any]] = None,
) -> Simulation:
    """Returns a simulation running only a defense's sender, alone.

    For checking what the sender's own access pattern does to a defense's
    tracker, with no receiver or noise generator contributing activations of
    their own.
    """
    out_dir = Path(out_dir)
    config = effective_config(defense, out_dir, config_overrides)
    programs = [defense.sender]
    options = [f"{defense.txn_period_ns} {msg_bytes} {pattern}"]
    return Simulation(
        _gem5_command(out_dir, 1, config, programs, options),
        out_dir,
        config,
        programs,
        _cwd(),
    )


def latency_profile(defense: Defense, out_dir: Path) -> Simulation:
    """Returns the single-process memory-latency profile simulation."""
    out_dir = Path(out_dir)
    programs = [paths.ATTACK_BIN_DIR / "mr_latency"]
    return Simulation(
        _gem5_command(out_dir, 1, defense.config_path, programs, ["1600 2"]),
        out_dir,
        defense.config_path,
        programs,
        _cwd(),
    )


def program(
    config_path: Path,
    binary: Path,
    args: str,
    out_dir: Path,
    max_insts: int,
    stdin: str = "",
) -> Simulation:
    """Returns a simulation running one ordinary program on one CPU.

    The program is started as "./<name>" from its own directory, which must
    hold its input files, and the run stops after "max_insts" committed
    instructions, so every run of a benchmark does the same amount of work
    whatever the memory system is. "config_path" is any Ramulator2 config,
    including one without a defense. "stdin" names a file beside the program
    for it to read as standard input.
    """
    out_dir = Path(out_dir)
    command = _gem5_command(out_dir, 1, config_path, [binary], [args])
    # The binaries-directory override does not apply: inputs sit beside it.
    command = [
        f"--cmd=./{binary.name}" if a.startswith("--cmd=") else a
        for a in command
    ]
    command.append(f"--maxinsts={max_insts}")
    if stdin:
        command.append(f"--input={stdin}")
    return Simulation(command, out_dir, config_path, [binary], binary.parent)
