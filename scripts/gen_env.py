"""Create .env from .env.example with fresh secrets and an RS256 key pair.

Usage:
    pip install cryptography
    python scripts/gen_env.py           # refuses to overwrite an existing .env
    python scripts/gen_env.py --force   # overwrite (then also reset the postgres volume)
    python scripts/gen_env.py --deploy .env.railway   # for a public deployment: also random
                                                      # passwords (databases, HQ, demo users) and DEBUG=0
"""

import base64
import secrets
import sys
from pathlib import Path

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    sys.exit("Missing dependency: run  pip install cryptography  and try again.")

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / ".env.example"
TARGET = ROOT / ".env"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


DEPLOY_PASSWORDS = [
    "POSTGRES_PASSWORD",
    "ADMIN_DB_PASSWORD",
    "CATALOG_DB_PASSWORD",
    "INVENTORY_DB_PASSWORD",
    "ORDER_DB_PASSWORD",
    "ANALYTICS_DB_PASSWORD",
    "BOOTSTRAP_ADMIN_PASSWORD",
    "DEMO_PASSWORD",
]


def main() -> None:
    deploy = "--deploy" in sys.argv
    target = ROOT / sys.argv[sys.argv.index("--deploy") + 1] if deploy else TARGET
    if target.exists() and "--force" not in sys.argv:
        sys.exit(f"{target.name} already exists. Use --force to overwrite it.")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    values = {
        "DJANGO_SECRET_KEY": secrets.token_urlsafe(40),
        "SERVICE_TOKEN": secrets.token_urlsafe(32),
        "JWT_PRIVATE_KEY_B64": b64(private_pem),
        "JWT_PUBLIC_KEY_B64": b64(public_pem),
    }

    if deploy:
        values |= {name: secrets.token_urlsafe(18) for name in DEPLOY_PASSWORDS} | {"DEBUG": "0"}

    lines, written = [], set()
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        name = line.split("=", 1)[0].strip()
        if not line.startswith("#") and "=" in line and name in values:
            line = f"{name}={values[name]}"
            written.add(name)
        lines.append(line)
    lines += [f"{name}={value}" for name, value in values.items() if name not in written]

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {target}")


if __name__ == "__main__":
    main()
