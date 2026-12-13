# DREAM-R covert channel: independent rerun

An independent rerun of the DREAM-R LeakyHammer measurement described in
[`../dream-r.md`](../dream-r.md) ("Does DREAM-R leak a covert channel?"), with
the figures for the report.

## How it was run

- Code: branch `covert_channel/dream_r` at `9ffe327`.
- Host: UT ECE LRC machine `peach`, in the project container (podman), built
  with `tools/build`.
- Sweep: `python -m leakyhammer.experiments.noise_sweep.run --config
  dream_r_channel -j 48 --batch dream_r_rerun`. That is 48 trials: four data
  patterns (0x00, 0x55, 0xAA, 0xFF) of 100 bytes each, `dream_r.yaml`
  (T_RH 1024, MINT), a 20 us transmission window, and these variants:
  - `dream_r`: DRFMsb enabled. Run with no noise and at noise rates 600, 325,
    200 and 100 ns.
  - `dream_r_atm_threshold1000000000_mint_window100000000`: control, with the
    tracker disabled so no DRFMsb fires. Same noise rates.
  - `nomitig`: no mitigation. No noise only.
  - `rfm`: reference channel. No noise only.
- All 48 trials finished with status `ok`. The BERs match `../dream-r.md`
  exactly; the simulation is deterministic.

## Results (`summary.csv`)

| Noise (ns between accesses) | None | 600 | 325 | 200 | 100 |
|---|---|---|---|---|---|
| BER, DRFMsb on (all patterns) | 0.324 | 0.321 | 0.309 | 0.300 | 0.302 |
| BER, DRFMsb on (0x55/0xAA) | 0.272 | 0.319 | 0.289 | 0.296 | 0.286 |
| Capacity, DRFMsb on (Kbps) | 4.6 | 4.7 | 5.4 | 5.9 | 5.8 |
| DRFMsb commands (sum of 4 patterns) | 40,736 | 47,480 | 51,952 | 57,840 | 68,200 |
| BER, DRFMsb disabled | 0.500 | 0.500 | 0.500 | 0.500 | 0.500 |

Two reference rows, both without noise:

- No mitigation: BER 0.500.
- RFM: BER 0.177, 16.3 Kbps.

How capacity is computed:

- Capacity = raw rate × (1 − H(mean BER over all four patterns)).
- The raw rate is 49.9 Kbps, taken from the measured transmission time.
- `../dream-r.md` uses 48.8 Kbps, so its capacities are about 0.1 Kbps lower.

## Is it signal or noise?

The test uses the receiver's per-window probe counts for the alternating
patterns, 800 windows each:

| Variant | Pattern | Hits, sender hammering | Hits, sender idle | Difference | z |
|---|---|---|---|---|---|
| DRFMsb on | 0x55 | 4.55 | 3.65 | +0.90 | 16.4 |
| DRFMsb on | 0xAA | 4.54 | 3.69 | +0.84 | 15.4 |
| DRFMsb disabled | 0x55 | 3.10 | 3.11 | −0.01 | −0.3 |
| DRFMsb disabled | 0xAA | 3.10 | 3.11 | 0.00 | −0.2 |

With the DRFMsb enabled, the sender adds about one extra stalled probe per
window, about 16 standard errors from zero. With it disabled there is no
difference. The leak therefore comes from the DRFMsb:

- One DRFMsb stalls the same bank index in all 8 bank groups.
- The receiver sits in bank group 0, bank 3, and the sender in bank group 7,
  bank 3.
- So the receiver sees the sender's stalls, but not the sender's row-buffer
  contention.

**Conclusion.** DREAM-R opens a weak but statistically clear covert channel:
about 4.6 Kbps in this configuration, against 16.3 Kbps for RFM. It survives
every noise level tested, and it disappears when the DRFMsb is disabled.

Why the channel is weak:

- A DRFMsb stall lasts only about 240 ns.
- MINT samples rows at random, so the sender controls how many mitigations
  happen, but not exactly when.

0xFF decodes at chance (BER 0.56 without noise). The cause is the receiver's
fixed threshold under constant hammering, not the defense (see
`../dream-r.md`).

## Figures (`figures/`, single-column, PDF and PNG)

- `dream_r_windows`: receiver probe hits per 20 us window for 0x55, for the
  first 48 windows. Shaded windows are the ones where the sender hammers.
  - Top panel: DRFMsb enabled. The count rises in the sender's windows.
  - Bottom panel: DRFMsb disabled. The count is flat.
- `dream_r_sweep`: across the noise rates, the mean BER with the DRFMsb enabled
  and disabled (left axis), and the DRFMsb commands (right axis).

## Files

- `data/<trial>/`: `result.json` and `sim.log` for each of the 48 trials.
  `sim.log` holds the `[RECV] Counts:` line and the plugin's `dream_r_num_drfm`.
- `summary.csv`: the table above, per variant and noise rate.
- `plot_figures.py`: regenerates `summary.csv` and `figures/` from `data/`:
  `python docs/fidelity/dream-r-rerun/plot_figures.py`.
