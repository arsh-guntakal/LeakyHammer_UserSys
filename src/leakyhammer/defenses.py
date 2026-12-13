"""The RowHammer defenses under test and how to attack each one.

A defense is one entry in "DEFENSES". Adding a defense to every experiment is
adding an entry here, plus its Ramulator plugin/config and its attack
sources (see "docs/adding-a-defense.md").
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Set, Tuple

from leakyhammer import paths

ALL_ROLES = ("sender", "receiver", "poc_sender", "poc_receiver")
"""Programs a defense normally provides, as "<role>.cc" in its directory."""


@dataclass(frozen=True)
class Defense:
    """A RowHammer defense and the attack parameters tuned for it.

    - name (str): short lowercase identifier; used in file names and as the
      prefix of the compiled attack programs ("<name>_sender", ...).
    - config_file (str): Ramulator2 YAML file name in "RAMULATOR_CONFIG_DIR".
    - plugin_impl (str | None): the "impl" of the defense's ControllerPlugin
      in that YAML, which "config_overrides" edit. None if the defense has no
      tunable plugin parameters.
    - txn_period_ns (int): sender/receiver window length per transmitted bit.
    - noise_rates (tuple[int, ...]): noise-generator access rates swept in
      the noise experiments (activations per window).
    - poc_options (str): arguments of the proof-of-concept sender and
      receiver, after the program name.
    - poc_message (str | None): text the POC transmits, when it sends text.
    - roles (tuple[str, ...]): the programs the defense has; a legacy
      defense may have no proof of concept.
    - attack_dir (str | None): directory of its sources under "attacks/"
      (default: its name). If that directory holds its own
      "rowhammer-side.cc" the programs build against it instead of
      "attacks/common/" (see "legacy/").
    - legacy_stem (str | None): the defense's name in the original artifact's
      file names, when that differs from "name".
    - defines (tuple[str, ...]): "NAME=VALUE" macros its programs compile with.
    """

    name: str
    config_file: str
    txn_period_ns: int
    noise_rates: Tuple[int, ...]
    poc_options: str
    plugin_impl: Optional[str] = None
    poc_message: Optional[str] = None
    roles: Tuple[str, ...] = ALL_ROLES
    attack_dir: Optional[str] = None
    legacy_stem: Optional[str] = None
    defines: Tuple[str, ...] = ()

    @property
    def source_dir(self: "Defense") -> Path:
        """Returns the directory holding the defense's attack sources."""
        return paths.ATTACK_SRC_DIR / (self.attack_dir or self.name)

    @property
    def config_path(self: "Defense") -> Path:
        """Returns the path of the defense's default Ramulator2 config."""
        return paths.RAMULATOR_CONFIG_DIR / self.config_file

    @property
    def sender(self: "Defense") -> Path:
        """Returns the compiled sender program."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_sender"

    @property
    def receiver(self: "Defense") -> Path:
        """Returns the compiled receiver program."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_receiver"

    @property
    def poc_sender(self: "Defense") -> Path:
        """Returns the compiled proof-of-concept sender program."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_poc_sender"

    @property
    def poc_receiver(self: "Defense") -> Path:
        """Returns the compiled proof-of-concept receiver program."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_poc_receiver"

    @property
    def hammer(self: "Defense") -> Path:
        """Returns the compiled multi-threaded hammering program."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_hammer"

    @property
    def probe(self: "Defense") -> Path:
        """Returns the compiled latency probe (with an optional hammer)."""
        return paths.ATTACK_BIN_DIR / f"{self.name}_probe"


_PRAC_NOISE = (275, 475, 1075, 1975)
"""Endpoints (275, 1975) and the ~88%-intensity knee point (475)."""

_RFM_NOISE = (200, 263, 325)
"""Endpoints (200, 325) and the ~50%-intensity knee point (263)."""

DEFENSES: Dict[str, Defense] = {
    d.name: d
    for d in (
        Defense(
            name="prac",
            config_file="prac.yaml",
            txn_period_ns=100000,
            noise_rates=_PRAC_NOISE,
            poc_options="100000 5 aa",
            poc_message="MICRO",
        ),
        Defense(
            name="rfm",
            config_file="rfm.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 aa",
            poc_message="MICRO",
        ),
        # 20000 ns is the empirically best window for DREAM-C. A 25000 ns
        # window lowered raw rate by 20% and nearly doubled the baseline BER
        # (the receiver's probes self-trigger the shared gang counter), so
        # net capacity dropped from 16.0 to 13.2 Kbps. Do not raise casually.
        Defense(
            name="dream",
            config_file="dream.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
        ),
        # The RFM of the report's baseline row. The commit that measured it
        # (2b847b2) inflated every RFM stall to 5000 cycles, widened the
        # receivers' latency bands and lowered their decision threshold, and
        # was later reverted because it broke the RFM proof of concept. Its
        # programs are kept verbatim in "attacks/legacy/rfm_prerevert" and the
        # inflation is a "timing:" override in "rfm_prerevert.yaml". Do not
        # use it as a model for new defenses.
        Defense(
            name="rfm_prerevert",
            config_file="rfm_prerevert.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="",
            roles=("sender", "receiver"),
            attack_dir="legacy/rfm_prerevert",
            legacy_stem="rfm",
        ),
        # DREAM-R has no attack of its own; it runs the RFM attack's programs
        # as a workload that hammers one bank.
        Defense(
            name="dream_r",
            config_file="dream_r.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 aa",
            plugin_impl="DREAMR",
            poc_message="MICRO",
            attack_dir="rfm",
            legacy_stem="rfm",
        ),
        # DREAM-R's own covert channel: a sender hammering bank group 7, bank
        # index 3, and a receiver probing a single row of bank group 6, the
        # same bank index. A DRFMsb round is unconditional across the 8 banks
        # of a bank index, so the receiver is stalled by rounds the sender
        # triggers, not only its own; see attacks/dream_r/dream_r_attack.hh.
        Defense(
            name="dream_r_channel",
            config_file="dream_r.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="",
            plugin_impl="DREAMR",
            roles=("sender", "receiver"),
            attack_dir="dream_r",
        ),
        # TPRAC is PRAC plus timing-based RFMs, attacked with PRAC's programs
        # unchanged (same sources, same embedded paths), so any difference
        # from PRAC is the defense's.
        Defense(
            name="tprac",
            config_file="tprac.yaml",
            txn_period_ns=100000,
            noise_rates=_PRAC_NOISE,
            poc_options="100000 5 aa",
            plugin_impl="TPRAC",
            poc_message="MICRO",
            attack_dir="prac",
            legacy_stem="prac",
        ),
        Defense(
            name="rrs",
            config_file="rrs.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 aa",
            plugin_impl="RRS",
            poc_message="MICRO",
        ),
        # DREAM-C with sharing 2: the same attack, whose gang arithmetic
        # uses the plugin's table of 32768 entries (set "vertical_sharing: 2").
        Defense(
            name="dream_k2",
            config_file="dream.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
            attack_dir="dream",
            legacy_stem="dream",
            defines=("DREAM_DCT_ENTRIES=32768", "DREAM_PROBE_ROWS=8192"),
        ),
        # DREAM-C with sharing 4: the same attack, whose gang arithmetic uses
        # the plugin's table of 16384 entries ("vertical_sharing: 4") and whose
        # receiver accepts the 1.6 us stall of four DRFMab in a row.
        Defense(
            name="dream_k4",
            config_file="dream.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
            attack_dir="dream",
            legacy_stem="dream",
            defines=(
                "DREAM_DCT_ENTRIES=16384",
                "DREAM_PROBE_ROWS=4096",
                "DREAM_DRFMAB_UPPER_NS=2200",
            ),
        ),
        # DREAM-C with sharing 8: the same attack, whose gang arithmetic uses
        # the plugin's table of 8192 entries ("vertical_sharing: 8") and whose
        # receiver accepts the 3.3 us stall of eight DRFMab in a row.
        Defense(
            name="dream_k8",
            config_file="dream.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
            attack_dir="dream",
            legacy_stem="dream",
            defines=(
                "DREAM_DCT_ENTRIES=8192",
                "DREAM_PROBE_ROWS=2048",
                "DREAM_DRFMAB_UPPER_NS=3800",
            ),
        ),
        # dream_k4 with a window of 100 us instead of 20 us: at sharing 4 only a
        # round or two fits in 20 us, which refresh spikes drown; rounds and
        # refreshes both grow with the window, but their counts separate.
        Defense(
            name="dream_k4_w100",
            config_file="dream.yaml",
            txn_period_ns=100000,
            noise_rates=_RFM_NOISE,
            poc_options="100000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
            attack_dir="dream",
            legacy_stem="dream",
            defines=(
                "DREAM_DCT_ENTRIES=16384",
                "DREAM_PROBE_ROWS=4096",
                "DREAM_DRFMAB_UPPER_NS=2200",
            ),
        ),
        # dream_k8 with a window of 100 us instead of 20 us: at sharing 8 only a
        # round or two fits in 20 us, which refresh spikes drown; rounds and
        # refreshes both grow with the window, but their counts separate.
        Defense(
            name="dream_k8_w100",
            config_file="dream.yaml",
            txn_period_ns=100000,
            noise_rates=_RFM_NOISE,
            poc_options="100000 5 0x00 UTECE",
            plugin_impl="DREAM",
            poc_message="UTECE",
            attack_dir="dream",
            legacy_stem="dream",
            defines=(
                "DREAM_DCT_ENTRIES=8192",
                "DREAM_PROBE_ROWS=2048",
                "DREAM_DRFMAB_UPPER_NS=3800",
            ),
        ),
        # PRAC attacked with the window it had before the back-off threshold
        # became 995 (a RowHammer threshold of 1024). A sender needs about 43 us
        # of hammering to reach 995, so this window cannot raise an alert at
        # the tracked threshold; it is kept as a control and to reproduce the
        # older measurements, which used a threshold of 128.
        Defense(
            name="prac_w25",
            config_file="prac.yaml",
            txn_period_ns=25000,
            noise_rates=_PRAC_NOISE,
            poc_options="25000 5 aa",
            poc_message="MICRO",
            attack_dir="prac",
            legacy_stem="prac",
        ),
        # Hammer harness, not a defense: it reuses prac.yaml only so the
        # simulator has a valid Ramulator config. Its program (attacks/audit)
        # hammers N rows of one bank from several threads as fast as it can so
        # that a defense's own counters can be audited; it is in this registry
        # only so the build and run machinery treats it like any other.
        # Experiments pick the defense under audit with overrides, and its
        # attack parameters mean nothing as a covert channel.
        Defense(
            name="audit",
            config_file="prac.yaml",
            txn_period_ns=20000,
            noise_rates=(),
            poc_options="",
            roles=("hammer", "probe"),
        ),
        # SRS has no attack of its own; it runs RRS's programs, which hammer two
        # rows of one bank until the defense swaps them.
        Defense(
            name="srs",
            config_file="srs.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 aa",
            plugin_impl="SRS",
            poc_message="MICRO",
            attack_dir="rrs",
            legacy_stem="rrs",
        ),
        # SRS with a receiver that accepts the 2 us stall of a single swap (the
        # RRS receiver ignores anything under 3 us, and SRS never queues swaps
        # together, so it cannot see SRS at all).
        Defense(
            name="srs_low",
            config_file="srs.yaml",
            txn_period_ns=20000,
            noise_rates=_RFM_NOISE,
            poc_options="20000 5 aa",
            plugin_impl="SRS",
            poc_message="MICRO",
            attack_dir="rrs",
            legacy_stem="rrs",
            defines=("RRS_SWAP_CAP_NS=1500",),
        ),
    )
}
"""All defenses, keyed by name."""


def get_defense(name: str) -> Defense:
    """Returns the defense called "name" (case-insensitive)."""
    key = name.lower()
    if key not in DEFENSES:
        raise ValueError(
            f"Unknown defense '{name}'; choose from {sorted(DEFENSES)}"
        )
    return DEFENSES[key]


@dataclass(frozen=True)
class Variant:
    """A defense, optionally with plugin parameters overridden.

    - defense (str): name in "DEFENSES".
    - overrides (tuple[tuple[str, Any], ...]): plugin parameter overrides,
      sorted by key (a tuple so the variant is hashable).
    """

    defense: str
    overrides: Tuple[Tuple[str, Any], ...] = ()

    @property
    def spec(self: "Variant") -> Defense:
        """Returns the defense this variant configures."""
        return get_defense(self.defense)

    @property
    def name(self: "Variant") -> str:
        """Returns a file-safe name, e.g. "dream_threshold62"."""
        return "_".join([self.defense] + [f"{k}{v}" for k, v in self.overrides])

    @property
    def label(self: "Variant") -> str:
        """Returns a display label, e.g. "dream[threshold=62]"."""
        if not self.overrides:
            return self.defense
        inner = ",".join(f"{k}={v}" for k, v in self.overrides)
        return f"{self.defense}[{inner}]"


def parse_variant(
    raw: object, extra_keys: Optional[Set[str]] = None
) -> Variant:
    """Validates one "variants" entry of a config and converts it.

    "extra_keys" are additional keys the calling experiment accepts (it reads
    them itself). Unknown keys, unknown defenses, and overrides on a defense
    with no tunable plugin (unless a key names its plugin, "PRAC.abo_threshold")
    all raise "ValueError".
    """
    if not isinstance(raw, Mapping) or "defense" not in raw:
        raise ValueError(f"Each variant needs a 'defense' key, got {raw!r}")
    unknown = set(raw) - {"defense", "overrides"} - (extra_keys or set())
    if unknown:
        raise ValueError(f"Unknown variant key(s) {sorted(unknown)}")
    spec = get_defense(raw["defense"])
    overrides = tuple(sorted((raw.get("overrides") or {}).items()))
    bare = [key for key, _ in overrides if "." not in key]
    if bare and spec.plugin_impl is None:
        raise ValueError(f"Defense '{spec.name}' takes no overrides")
    return Variant(spec.name, overrides)
