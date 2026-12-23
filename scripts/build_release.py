"""Generate SHA-256 checksums and Ed25519 signature for release artifacts."""

from __future__ import annotations

import sys
from pathlib import Path

from core.security.crypto import generate_ed25519_keypair, sha256_file, sign_ed25519, verify_ed25519


def main(artifact_paths: list[str], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for raw in artifact_paths:
        p = Path(raw)
        lines.append(f"{sha256_file(p)}  {p.name}")
    checksum_text = "\n".join(lines) + "\n"
    checksum_file = out_dir / "SHA256SUMS.txt"
    checksum_file.write_text(checksum_text, encoding="utf-8")

    priv_pem, pub_pem = generate_ed25519_keypair()
    sig = sign_ed25519(checksum_text.encode("utf-8"), priv_pem)
    assert verify_ed25519(checksum_text.encode("utf-8"), sig, pub_pem)

    (out_dir / "SHA256SUMS.txt.sig").write_bytes(sig)
    (out_dir / "release_ed25519_public.pem").write_bytes(pub_pem)
    print(f"Wrote verified SHA256SUMS.txt + Ed25519 signature to {out_dir}")


if __name__ == "__main__":
    main(sys.argv[2:], Path(sys.argv[1]))
