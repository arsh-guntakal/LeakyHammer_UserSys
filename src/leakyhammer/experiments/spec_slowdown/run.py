"""Runs every benchmark under every defense a config lists, in parallel.

Example:
    python -m leakyhammer.experiments.spec_slowdown.run --config default -j 30
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Sequence

from leakyhammer import paths, results
from leakyhammer.experiments.spec_slowdown.main import (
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
        "-j", "--jobs", type=int, default=4, help="parallel runs"
    )
    parser.add_argument(
        "--timeout", type=float, default=None, help="host seconds per run"
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    # A drawn-only benchmark has nothing staged; that is not a failed trial.
    staged = [
        b for b in config.benchmarks if (paths.SPEC_BIN_DIR / b.name).is_dir()
    ]
    for b in config.benchmarks:
        if b not in staged:
            print(f"{b.name}: skipped, not staged (tools/stage-spec)")
    trials = [(b, d) for b in staged for d in config.defenses]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        records = list(
            pool.map(
                lambda t: run_trial(
                    t[0],
                    t[1],
                    config.max_insts,
                    batch,
                    args.force,
                    args.timeout,
                ),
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
