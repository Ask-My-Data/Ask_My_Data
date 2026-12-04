"""Files only the current account can read: traces and sessions hold questions, SQL and data rows.

Directories are created with mode 700 and files with mode 600, whatever the umask.
"""

import contextlib
import os
import tempfile
from pathlib import Path


def private_dir(directory: Path) -> None:
    """Create `directory` if needed and make it accessible to its owner only."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)  # `mkdir` does not change an existing directory, and the umask applies


def write_private(path: Path, data: str) -> None:
    """Replace the content of `path` in one step, as a file only its owner can read.

    The data is written to a new temporary file in the same directory, then renamed over `path`:
    a crash never leaves half a file. The temporary file is created with `O_EXCL` and mode 600,
    so a file or symlink planted at its name is never followed or reused, and the rename
    replaces a symlink at `path` instead of writing through it.
    """
    private_dir(path.parent)
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())  # the data is on disk before the rename makes it visible
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
