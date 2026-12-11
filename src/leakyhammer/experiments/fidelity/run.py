"""Runs every trial of a fidelity config, in parallel.

Example:
    python -m leakyhammer.experiments.fidelity.run --config prac -j 4
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from leakyhammer import results
from leakyhammer.experiments.fidelity.main import (
    EXPERIMENT,
    VARIANTS,
    FidelityConfig,
    load_config,
    run_hammer,
    run_protocol,
    run_timeline,
)


def jobs(
    config: FidelityConfig, batch: Path, force: bool
) -> List[Callable[[], Dict[str, Any]]]:
    """Returns one callable per trial of "config"."""
    calls: List[Callable[[], Dict[str, Any]]] = [
        lambda r=rows, v=variant: run_hammer(config, v, r, batch, force)
        for rows in config.rows
        for variant in VARIANTS
    ]
    if config.protocol != "none":
        calls.append(lambda: run_protocol(config, batch, force))
    calls.append(lambda: run_timeline(config, batch, force))
    return calls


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
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        records = list(
            pool.map(lambda call: call(), jobs(config, batch, args.force))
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
