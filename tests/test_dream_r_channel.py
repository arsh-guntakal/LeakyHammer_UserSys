"""The DREAM-R covert-channel analysis, and a guard on its receiver.

The unit tests cover the count-decoding analysis (metrics + the plot report).
The integration test runs the DREAM-R receiver in the simulator and asserts it
stays synchronized and emits well-formed output, so a regression in the receiver
(a wrong band or a probe that overruns windows) is caught.
"""

import pytest

from leakyhammer import metrics
from leakyhammer.experiments.noise_sweep import main as ns_main
from leakyhammer.experiments.noise_sweep import plot as ns_plot


@pytest.mark.unit
def test_pattern_bits_repeats_the_byte_most_significant_bit_first() -> None:
    """A data byte repeats through the message, MSB first."""
    assert metrics.pattern_bits("0x55", 8) == "01010101"
    assert metrics.pattern_bits("0x55", 10) == "0101010101"
    assert metrics.pattern_bits("0xAA", 8) == "10101010"
    assert metrics.pattern_bits("0xFF", 4) == "1111"
    assert metrics.pattern_bits("0x00", 4) == "0000"


@pytest.mark.unit
def test_parse_counts_reads_the_counts_line(tmp_path) -> None:
    """A receiver's per-window Counts line parses to ints (-1 = skipped)."""
    log = tmp_path / "sim.log"
    log.write_text("x\n[RECV] Binary: 0101\n[RECV] Counts: 3 0 -1 4\n")
    assert metrics.parse_counts(log) == [3, 0, -1, 4]


@pytest.mark.unit
def test_parse_counts_is_empty_without_a_counts_line(tmp_path) -> None:
    """A receiver that prints no Counts line (e.g. RFM) yields an empty list."""
    log = tmp_path / "sim.log"
    log.write_text("[RECV] Binary: 0101\n")
    assert metrics.parse_counts(log) == []


@pytest.mark.unit
def test_optimal_bit_ber_decodes_an_anticorrelated_channel() -> None:
    """Counts anti-correlated with the bits decode at BER 0 (inverted polarity).

    This is the DREAM-R case: idle windows show high counts, hammered ones low.
    """
    sent = "01010101"
    counts = [5, 0, 5, 0, 5, 0, 5, 0]
    ber, _, polarity = metrics.optimal_bit_ber(counts, sent)
    assert ber == 0.0
    assert polarity == "inverted"


@pytest.mark.unit
def test_optimal_bit_ber_is_half_when_counts_carry_no_information() -> None:
    """Counts independent of the sent bits give BER 0.5 (no usable channel)."""
    sent = "01" * 50
    counts = [2] * 100
    ber, _, _ = metrics.optimal_bit_ber(counts, sent)
    assert ber == 0.5


@pytest.mark.unit
def test_optimal_bit_ber_excludes_resync_skipped_windows() -> None:
    """Windows marked -1 do not count toward the BER."""
    sent = "0101"
    counts = [5, 0, -1, -1]
    ber, _, _ = metrics.optimal_bit_ber(counts, sent)
    assert ber == 0.0


def _write_counts_batch(tmp_path, defense: str, anticorrelated: bool):
    """Builds a one-variant baseline batch with a Counts line per trial."""
    config = ns_main.SweepConfig(
        name="t",
        variants=(ns_main.NoiseVariant(defense),),
        patterns=("0x55", "0xAA"),
        msg_bytes=1,
        baseline=True,
        noise=False,
    )
    batch = tmp_path / "batch"
    for trial in ns_main.trials(config):
        trial_dir = batch / trial.id
        trial_dir.mkdir(parents=True)
        bits = metrics.pattern_bits(trial.pattern, 8)
        if anticorrelated:
            counts = " ".join("0" if b == "1" else "5" for b in bits)
            line = f"[RECV] Counts: {counts}\n"
        else:
            line = "[RECV] Binary: 01010101\n"
        (trial_dir / "sim.log").write_text(line)
    return config, batch


@pytest.mark.unit
def test_optimal_decoder_report_flags_a_leaky_variant(tmp_path) -> None:
    """A variant whose counts carry the bits is reported at a low BER."""
    config, batch = _write_counts_batch(
        tmp_path, "dream_r", anticorrelated=True
    )
    lines = ns_plot.optimal_decoder_report(config, batch)
    assert any("dream_r" in line and "0.000" in line for line in lines)


@pytest.mark.unit
def test_optimal_decoder_report_is_empty_without_counts(tmp_path) -> None:
    """A receiver that dumps no counts produces no table (inert for others)."""
    config, batch = _write_counts_batch(tmp_path, "rfm", anticorrelated=False)
    assert ns_plot.optimal_decoder_report(config, batch) == []


@pytest.mark.integration
@pytest.mark.slow
def test_dream_r_receiver_runs_clean_and_dumps_counts(
    require_simulator, tmp_path
) -> None:
    """The DREAM-R receiver stays synced and emits well-formed counts and bits.

    A wrong band or a probe that overruns its window would show up as a resync,
    a short Binary line, or a missing Counts line. The run also confirms the
    plugin fires DRFMsbs (so the attack path is exercised end to end).
    """
    from leakyhammer import dream_r_trace, sim
    from leakyhammer.defenses import get_defense

    simulation = sim.transmission(get_defense("dream_r"), "0x55", 8, tmp_path)
    log = simulation.run()

    result = metrics.parse_log(log)
    assert result.ok
    assert len(result.sent) == len(result.received) == 64
    assert result.resyncs == 0
    assert result.min_sleep_assert is not None and result.min_sleep_assert > 0

    counts = metrics.parse_counts(log)
    assert len(counts) == 64
    assert dream_r_trace.parse_counter(log, "dream_r_num_drfm") > 0
