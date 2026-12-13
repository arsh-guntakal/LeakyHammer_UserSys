"""Runs every trial of a row-count-timeline config, in parallel.

Example:
    python -m leakyhammer.experiments.row_count_timeline.run --config dream_r
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Sequence

from leakyhammer import results
from leakyhammer.experiments.row_count_timeline.main import (
    EXPERIMENT,
    load_config,
    run_hammer,
    run_spec,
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
        "-j", type=int, default=5, help="parallel simulations (default 5)"
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    batch = results.batch_dir(EXPERIMENT, args.batch or config.name)
    calls: List[Callable[[], Dict[str, Any]]] = [
        lambda: run_spec(config, batch, args.force)
    ] + [
        lambda r=rows: run_hammer(config, r, batch, args.force)
        for rows in config.rows
    ]
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        records = list(pool.map(lambda call: call(), calls))
    status = 0
    for record in records:
        print(f"{record['trial']}: {record['status']}")
        if record["status"] != "ok":
            print(f"  {record['error']}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
