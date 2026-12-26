import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "agent-core"))
    from evolve_tool_io import run_tool_main
    from host_file_path import run
    from paths import AgentPaths

    paths = AgentPaths.discover(start=Path(__file__).resolve().parents[4])
    run_tool_main(lambda payload: run(Path(__file__).resolve().parent.name, payload, paths=paths))
