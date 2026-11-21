"""Atomic publication of private mail files."""
import os
from pathlib import Path
import tempfile


def atomic_write(path: Path, data: bytes, *, overwrite: bool, numbered: bool = False) -> Path:
    """Stage once, then replace or exclusively claim a free destination name."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".msmail-export-", suffix=".tmp", delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if overwrite:
            os.replace(temporary, path)
            temporary = None
            return path
        for index in range(1000 if numbered else 1):
            candidate = path if index == 0 else path.with_name(f"{path.stem}-{index}{path.suffix}")
            try:
                os.link(temporary, candidate)
            except FileExistsError:
                if not numbered:
                    raise
            else:
                return candidate
        raise ValueError(f"Could not choose a unique filename for {path.name}")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
