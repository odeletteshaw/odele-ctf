"""File inspection shared by binary workflows."""

from pathlib import Path


def find_elf(workdir: Path) -> Path | None:
    for path in sorted(workdir.iterdir()):
        if path.is_file():
            with path.open("rb") as stream:
                if stream.read(4) == b"\x7fELF":
                    return path
    return None
