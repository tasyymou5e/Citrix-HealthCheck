"""Creates the passwords and keys at first start, each in its own Docker volume. Existing ones are kept.

`python tools/init.py hosted-password` stores the owner password of a hosted database, read from the keyboard.
"""

from __future__ import annotations

import getpass
import os
import secrets
import sys
from pathlib import Path

APP = 10001  # the app's user in its container
POSTGRES = 70  # the postgres user in postgres:alpine
ROOT = Path("/secrets")
# path: (bytes of randomness, owner, group, mode)
FILES = {
    "owner/owner_password": (32, POSTGRES, APP, 0o440),
    "app/app_password": (32, APP, APP, 0o400),
    "keys/vault_key": (32, APP, APP, 0o400),
    "keys/hash_key": (32, APP, APP, 0o400),
}


def write(path: Path, value: str, user: int, group: int, mode: int, own: bool) -> None:
    """Whole or not at all: a half-written key would be worse than none."""
    temporary = path.with_name(f".{path.name}.new")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(value + "\n")
        file.flush()
        os.fsync(file.fileno())
    temporary.chmod(mode)
    if own:
        os.chown(temporary, user, group)
    temporary.replace(path)


def create(root: Path = ROOT, own: bool = True) -> None:
    for name, (size, user, group, mode) in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            continue
        write(path, secrets.token_hex(size), user, group, mode, own)
        print(f"Created {name}")


def data_folders() -> None:
    for name in ("anchors", "reports", "logs"):
        folder = Path("/data") / name
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, APP, APP)


def hosted_password() -> None:
    value = getpass.getpass("Owner password of the hosted database: ") if sys.stdin.isatty() else input()
    if not value.strip():
        raise SystemExit("No password was entered. Nothing was changed.")
    write(ROOT / "owner" / "hosted_password", value.strip(), APP, APP, 0o400, True)
    print("Saved. Start the app with: docker compose up -d")


if __name__ == "__main__":
    if sys.argv[1:] == ["hosted-password"]:
        hosted_password()
    elif sys.argv[1:]:
        raise SystemExit("Usage: python tools/init.py [hosted-password]")
    else:
        create()
        data_folders()
