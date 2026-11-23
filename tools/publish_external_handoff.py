"""Register an already-created local candidate commit; this never promotes it."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent-core"))

from self_evolution_external_handoff import pin_external_candidate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stable-root", required=True, type=Path,
                        help="path to the stable Git checkout (not the experiment)")
    parser.add_argument("--commit", required=True,
                        help="full hash of the local one-commit candidate")
    args = parser.parse_args()
    try:
        candidate = pin_external_candidate(args.stable_root, args.commit)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"候选未登记：{str(error)!r}", file=sys.stderr)
        return 1
    print(f"已登记外部候选「{candidate.title}」 ({candidate.commit})；稳定区尚未改动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
