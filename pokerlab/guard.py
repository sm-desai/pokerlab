"""Post-session guard: refuse to run while the ACR client is running (SPEC §0.1)."""
from __future__ import annotations

import subprocess
import sys

MESSAGE = "Close ACR before running PokerLab."


def running_processes() -> list[str]:
    """Full command paths of every running process (macOS/Linux `ps`)."""
    out = subprocess.run(["ps", "-Ao", "comm="], capture_output=True, text=True, check=False).stdout
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def _names_for(proc: str) -> set[str]:
    """Executable basename plus any `<Name>.app` bundle in the path, lower-cased."""
    names = {proc.rsplit("/", 1)[-1].lower()}
    for part in proc.split("/"):
        if part.endswith(".app"):
            names.add(part[:-4].lower())
    return names


def acr_running(process_names: list[str], procs: list[str] | None = None) -> bool:
    wanted = {n.lower() for n in process_names}
    for proc in procs if procs is not None else running_processes():
        if _names_for(proc) & wanted:
            return True
    return False


def check(process_names: list[str], procs: list[str] | None = None) -> None:
    """Exit with the standard message if ACR is running."""
    if acr_running(process_names, procs):
        print(MESSAGE, file=sys.stderr)
        sys.exit(1)
