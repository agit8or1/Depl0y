"""The security-critical dependencies are at patched versions and still do their jobs.

Covers the libraries raised by the 2026-12-12 dependency audit: Pillow (QR codes for
2FA enrolment, image overlay), cryptography (Fernet secrets at rest, X.509 parsing for
TLS pinning, Paramiko keys) and pyasn1 (BER/DER decoding).
"""
import base64
import datetime
import io
import pathlib
import socket
import ssl
import threading
import zlib
from importlib.metadata import version
from pathlib import Path

import pytest
from packaging.version import Version

# Lowest versions without known advisories (OSV, 2026-12-12). Keep in step with
# backend/requirements.in.
FLOORS = {"pillow": "13.0.0", "pyasn1": "0.6.5", "cryptography": "50.0.0", "requests": "2.33.0"}


@pytest.mark.parametrize("dist,floor", sorted(FLOORS.items()))
def test_installed_version_is_patched(dist, floor):
    assert Version(version(dist)) >= Version(floor), f"{dist} {version(dist)} < {floor}"


def test_lock_pins_install_tools():
    """A venv may supply older tools even when application dependencies install cleanly."""
    lock = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(encoding="utf-8")
    lines = lock.replace("\\\n", " ").splitlines()
    for name, minimum in (("pip", "26.2"), ("setuptools", "84.1.0")):
        pins = [line.split() for line in lines if line.startswith(f"{name}==")]
        assert len(pins) == 1, f"expected one universal {name} pin"
        pin, *hashes = pins[0]
        assert Version(pin.split("==")[1]) >= Version(minimum)
        assert hashes and all(item.startswith("--hash=sha256:") for item in hashes)


# ── Pillow ───────────────────────────────────────────────────────────────────

def test_pillow_roundtrips_common_formats():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (64, 32), "white")
    ImageDraw.Draw(img).text((2, 2), "depl0y", fill="black", font=ImageFont.load_default())
    for fmt in ("PNG", "JPEG", "GIF", "TIFF", "BMP", "WEBP"):
        buf = io.BytesIO()
        img.save(buf, fmt)
        buf.seek(0)
        with Image.open(buf) as back:
            back.load()
            assert back.size == (64, 32), fmt


def test_pillow_decompression_bomb_guard_is_active():
    from PIL import Image

    assert Image.MAX_IMAGE_PIXELS, "decompression-bomb protection was disabled"
    buf = io.BytesIO()
    Image.new("1", (8, 8)).save(buf, "PNG")
    data = bytearray(buf.getvalue())
    # Rewrite the IHDR dimensions to 100000 x 100000 (10^10 pixels) with a valid CRC;
    # Pillow must refuse before decoding.
    data[16:24] = (100000).to_bytes(4, "big") * 2
    data[29:33] = zlib.crc32(bytes(data[12:29])).to_bytes(4, "big")
    with pytest.raises(Image.DecompressionBombError):
        Image.open(io.BytesIO(bytes(data)))


def test_app_does_not_use_pillow_imagemath():
    # CVE-2026-137940 (no fixed release yet) is accepted in
    # scripts/security/audit-allowlist.json only because ImageMath is never used.
    app = pathlib.Path(__file__).resolve().parents[1] / "app"
    sources = list(app.rglob("*.py"))
    assert sources, "no application sources found"
    users = [str(f.relative_to(app)) for f in sources if "ImageMath" in f.read_text(encoding="utf-8")]
    assert users == []


def test_qr_code_png_for_2fa_enrolment():
    import qrcode
    from PIL import Image

    # Same calls as app/api/auth.py (2FA setup).
    qr = qrcode.QRCode(version=1, box_size=10, border=5)
    qr.add_data("otpauth://totp/Depl0y:admin?secret=JBSWY3DPEHPK3PXP&issuer=Depl0y")
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as img:
        assert img.format == "PNG" and img.size[0] > 100


# ── cryptography ─────────────────────────────────────────────────────────────

def test_fernet_secrets_at_rest_roundtrip():
    from app.core.security import decrypt_data, encrypt_data

    token = encrypt_data("proxmox-api-secret")
    assert token != "proxmox-api-secret"
    assert decrypt_data(token) == "proxmox-api-secret"


def _self_signed(cn="bmc.test"):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
            .sign(key, hashes.SHA256()))
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return cert, cert.public_bytes(serialization.Encoding.PEM), key_pem


def test_tls_probe_reads_and_fingerprints_a_live_certificate(tmp_path):
    """End to end: a local TLS server, app.services.tls_trust.probe() against it."""
    from cryptography.hazmat.primitives import hashes
    from app.services import tls_trust

    cert, cert_pem, key_pem = _self_signed()
    (tmp_path / "c.pem").write_bytes(cert_pem)
    (tmp_path / "k.pem").write_bytes(key_pem)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def serve():
        for _ in range(4):  # probe() handshakes up to three times
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                with sctx.wrap_socket(conn, server_side=True):
                    pass
            except (ssl.SSLError, OSError):
                pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        pr = tls_trust.probe("127.0.0.1", port, timeout=5)
    finally:
        srv.close()
    assert pr.fingerprint == cert.fingerprint(hashes.SHA256()).hex()
    assert pr.subject == "CN=bmc.test" and pr.issuer == "CN=bmc.test"
    assert pr.dns_names == ["bmc.test"]
    assert pr.not_after is not None
    assert not pr.ca_valid_for_host and not pr.ca_chain_valid  # self-signed is never CA-valid


def test_paramiko_keys_sign_and_verify():
    import paramiko

    for key in (paramiko.Ed25519Key.generate() if hasattr(paramiko.Ed25519Key, "generate") else None,
                paramiko.ECDSAKey.generate(), paramiko.RSAKey.generate(2048)):
        if key is None:
            continue
        msg = key.sign_ssh_data(b"payload", "rsa-sha2-256" if isinstance(key, paramiko.RSAKey) else None)
        msg.rewind()
        assert key.verify_ssh_sig(b"payload", msg)


# ── pyasn1 ───────────────────────────────────────────────────────────────────

def test_pyasn1_der_roundtrip_and_rejects_truncated_input():
    from pyasn1.codec.der import decoder, encoder
    from pyasn1.error import PyAsn1Error
    from pyasn1.type import namedtype, univ

    class Pair(univ.Sequence):
        componentType = namedtype.NamedTypes(
            namedtype.NamedType("n", univ.Integer()),
            namedtype.NamedType("s", univ.OctetString()))

    p = Pair()
    p["n"] = 42
    p["s"] = b"depl0y"
    der = encoder.encode(p)
    back, rest = decoder.decode(der, asn1Spec=Pair())
    assert rest == b"" and int(back["n"]) == 42 and bytes(back["s"]) == b"depl0y"
    with pytest.raises(PyAsn1Error):
        decoder.decode(der[:-2], asn1Spec=Pair())
