"""Write SHA-256 checksums for release files and sign the list with Ed25519.

    python scripts/build_release.py OUT_DIR FILE...

Set ``JARVIS_RELEASE_KEY`` to the path of your private key (PEM) to sign with it. Without it a new key is made for
this run only. A signature from such a key detects damage, but not tampering: anyone can replace the files, the
checksums, the signature, and the public key together.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.hazmat.primitives import serialization  # noqa: E402

from core.security.crypto import generate_ed25519_keypair, sha256_file, sign_ed25519, verify_ed25519  # noqa: E402


def _public_from(private_pem: bytes) -> bytes:
    key = serialization.load_pem_private_key(private_pem, password=None)
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    out_dir = Path(argv[0])
    files = [Path(raw) for raw in argv[1:]]
    out_dir.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{sha256_file(path)}  {path.name}\n" for path in files)
    (out_dir / "SHA256SUMS.txt").write_text(text, encoding="utf-8")

    key_path = os.environ.get("JARVIS_RELEASE_KEY", "").strip()
    if key_path:
        private = Path(key_path).read_bytes()
        public = _public_from(private)
    else:
        private, public = generate_ed25519_keypair()
        print("No JARVIS_RELEASE_KEY: signed with a one-off key, which does not prove who made these files.")
    signature = sign_ed25519(text.encode("utf-8"), private)
    if not verify_ed25519(text.encode("utf-8"), signature, public):
        print("The signature does not verify.", file=sys.stderr)
        return 1
    (out_dir / "SHA256SUMS.txt.sig").write_bytes(signature)
    (out_dir / "release_ed25519_public.pem").write_bytes(public)
    print(f"Wrote SHA256SUMS.txt, its signature, and the public key to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
