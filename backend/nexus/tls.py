"""Certificats de l'interface. Lancé par scripts/https.sh dans un conteneur sans réseau, jamais par le serveur NEXUS.

/https      : lu par nginx (cert.pem, key.pem)      /ca : clé de l'autorité locale, montée nulle part ailleurs
/public     : certificats seuls, pour que NEXUS affiche la date d'expiration
"""
import ipaddress
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

NGINX = 101  # utilisateur de l'image nginx-unprivileged
NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def names(raw: str) -> list[x509.GeneralName]:
    out: list[x509.GeneralName] = []
    for n in dict.fromkeys(x.strip().lower() for x in raw.split(",") if x.strip()):
        try:
            out.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            if not NAME.match(n) or re.fullmatch(r"[\d.]+", n):
                raise ValueError(f"nom refusé : {n}") from None
            out.append(x509.DNSName(n))
    if not out:
        raise ValueError("aucune adresse à protéger")
    return out


def free(p: Path) -> None:
    if p.exists():
        os.chmod(p, 0o600)  # Windows refuse de remplacer ou d'effacer un fichier en lecture seule


def write(p: Path, data: bytes, mode: int, uid: int | None = None) -> None:
    """Remplacement en une fois : nginx ne voit jamais un fichier à moitié écrit."""
    t = p.with_name(p.name + ".tmp")
    t.unlink(missing_ok=True)
    fd = os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    if uid is not None and hasattr(os, "chown"):
        os.chown(t, uid, uid)
    os.chmod(t, mode)
    free(p)
    os.replace(t, p)


def pem(k) -> bytes:
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def authority(ca: Path, sans: list[x509.GeneralName]):
    """Autorité limitée aux adresses demandées : même volée, elle ne pourrait pas imiter un autre site."""
    allow = [x509.IPAddress(ipaddress.ip_network(s.value)) if isinstance(s, x509.IPAddress) else s for s in sans]
    if (ca / "ca.key").is_file():
        k = serialization.load_pem_private_key((ca / "ca.key").read_bytes(), None)
        c = x509.load_pem_x509_certificate((ca / "ca.pem").read_bytes())
        done = c.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees or []
        if all(a in done for a in allow) and c.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(400):
            return k, c, False
    k, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"NEXUS autorité locale {now:%Y-%m-%d}")])
    c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(1)).not_valid_after(now + timedelta(3650))
         .add_extension(x509.BasicConstraints(True, 0), True).add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
         .add_extension(x509.NameConstraints(allow, None), True).add_extension(x509.SubjectKeyIdentifier.from_public_key(k.public_key()), False).sign(k, hashes.SHA256()))
    write(ca / "ca.key", pem(k), 0o400)
    write(ca / "ca.pem", c.public_bytes(serialization.Encoding.PEM), 0o444)
    return k, c, True


def issue(ca: Path, sans: list[x509.GeneralName]) -> tuple[bytes, bytes, bytes, bool]:
    ck, cc, new = authority(ca, sans)
    k, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
    c = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NEXUS MEGA STORE")])).issuer_name(cc.subject).public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - timedelta(1)).not_valid_after(now + timedelta(397)).add_extension(x509.SubjectAlternativeName(sans), False).add_extension(x509.BasicConstraints(False, None), True)
         .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ck.public_key()), False).sign(ck, hashes.SHA256()))
    root = cc.public_bytes(serialization.Encoding.PEM)
    return c.public_bytes(serialization.Encoding.PEM) + root, pem(k), root, new


def custom(cert: bytes, key: bytes) -> tuple[bytes, bytes]:
    """Certificat fourni par la personne : contrôlé avant d'être posé."""
    chain, k = x509.load_pem_x509_certificates(cert), serialization.load_pem_private_key(key, None)
    raw = [x.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) for x in (chain[0], k)]
    if raw[0] != raw[1]:
        raise ValueError("la clé ne correspond pas au certificat")
    now = datetime.now(timezone.utc)
    if not chain[0].not_valid_before_utc <= now < chain[0].not_valid_after_utc:
        raise ValueError("le certificat est expiré ou pas encore valable")
    return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain), pem(k)


def main(argv: list[str], root: Path = Path("/")) -> int:
    out, ca, pub, src = root / "https", root / "ca", root / "public", root / "source"
    try:
        if argv[0] == "local":
            cert, key, auth, new = issue(ca, names(argv[1]))
        else:
            (cert, key), auth, new = custom((src / "cert.pem").read_bytes(), (src / "key.pem").read_bytes()), b"", False
    except (ValueError, TypeError, OSError) as e:
        print(f"ERREUR : {e}", file=sys.stderr)
        return 1
    write(out / "key.pem", key, 0o400, NGINX)
    write(out / "cert.pem", cert, 0o444)
    write(pub / "cert.pem", cert, 0o444)
    if auth:
        write(pub / "ca.pem", auth, 0o444)
    else:
        free(pub / "ca.pem")
        (pub / "ca.pem").unlink(missing_ok=True)
    c = x509.load_pem_x509_certificates(cert)[0]
    print(f"Certificat valable jusqu'au {c.not_valid_after_utc:%d/%m/%Y}." + (" Nouvelle autorité locale : installez-la sur vos appareils." if new else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
