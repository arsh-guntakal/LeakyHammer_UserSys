"""Runs every trial of an idle-vs-hammered config, in parallel.

Example:
    python -m leakyhammer.experiments.idle_vs_hammered.run --config default
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Sequence

from leakyhammer import results
from leakyhammer.experiments.idle_vs_hammered.main import (
    CASES,
    EXPERIMENT,
    load_config,
    run_trial,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command-line entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", required=True, help="config name or YAML path"
    )
    parser.add_argument(
        "--batch", default=None, help="batch name (default: config name)"
    )
    parser.add_argument(
        "-j", type=int, default=4, help="parallel simulations (default 4)"
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    trials = [(c, k) for c in config.defenses for k in CASES]
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        records = list(
            pool.map(
                lambda t: run_trial(config, t[0], t[1], batch, args.force),
                trials,
            )
        )
    status = 0
    for record in records:
        print(f"{record['trial']}: {record['status']}")
        if record["status"] != "ok":
            print(f"  {record['error']}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
