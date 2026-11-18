"""TLS material for one worker.

A certificate authority signs two certificates, one for the worker's side and one for the
control server's, and then its private key is thrown away: nothing more can ever be
signed by it. So the control server trusts exactly one worker per CA (it pins the CA; the
worker's address is not known when the certificates are made, so host names are not
checked), and the worker accepts only the control server's certificate.

Each worker gets two such CAs (`WorkerKeys`), so that each control-side service holds
only the key it needs:
- `docker`: the worker's Docker API. Its client key is for the admin service only (it
  runs the agents); kept on a volume the gateway does not mount.
- `uplink`: the relay's uplink port. Its client key is for the gateway only (it dials the
  relay). With it, nothing but the relay can be reached: not the worker's Docker.
"""

import datetime as dt
import ssl
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

WORKER_NAME = "worker"
CONTROL_NAME = "control"


@dataclass(frozen=True)
class WorkerCerts:
    ca_cert: bytes
    server_cert: bytes
    server_key: bytes
    client_cert: bytes
    client_key: bytes

    def control_files(self) -> dict[str, bytes]:
        """What the control server keeps (to talk to the worker)."""
        return {"ca.pem": self.ca_cert, "cert.pem": self.client_cert, "key.pem": self.client_key}

    def worker_files(self) -> dict[str, bytes]:
        """What the worker gets (to accept only the control server)."""
        return {"ca.pem": self.ca_cert, "server-cert.pem": self.server_cert,
                "server-key.pem": self.server_key}  # fmt: skip


@dataclass(frozen=True)
class WorkerKeys:
    docker: WorkerCerts
    uplink: WorkerCerts

    def relay_files(self) -> dict[str, bytes]:
        return self.uplink.worker_files()


def make_worker_keys(worker_id: str, days: int = 7) -> WorkerKeys:
    return WorkerKeys(docker=make_worker_certs(f"{worker_id}-docker", days),
                      uplink=make_worker_certs(f"{worker_id}-uplink", days))  # fmt: skip


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _pem_key(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_worker_certs(worker_id: str, days: int = 7) -> WorkerCerts:
    now = dt.datetime.now(dt.UTC)
    start, end = now - dt.timedelta(minutes=5), now + dt.timedelta(days=days)
    ca_key = _key()
    ca_name = _name(f"fishbowl-ca-{worker_id}")
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
        .sign(ca_key, hashes.SHA256())
    )

    def leaf(cn: str, usage, signer) -> tuple[bytes, bytes]:
        key = _key()
        cert = (
            x509.CertificateBuilder()
            .subject_name(_name(cn))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
            .sign(signer, hashes.SHA256())
        )
        return cert.public_bytes(serialization.Encoding.PEM), _pem_key(key)

    server_cert, server_key = leaf(WORKER_NAME, ExtendedKeyUsageOID.SERVER_AUTH, ca_key)
    client_cert, client_key = leaf(CONTROL_NAME, ExtendedKeyUsageOID.CLIENT_AUTH, ca_key)
    del ca_key  # never written anywhere: nothing more can be signed
    return WorkerCerts(
        ca_cert=ca.public_bytes(serialization.Encoding.PEM),
        server_cert=server_cert,
        server_key=server_key,
        client_cert=client_cert,
        client_key=client_key,
    )


def write_files(directory: Path, files: dict[str, bytes]) -> None:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, data in files.items():
        path = directory / name
        path.write_bytes(data)
        path.chmod(0o600)


def client_context(cert_dir: Path) -> ssl.SSLContext:
    """The control server's side: trust only this worker's CA, present our certificate."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=str(cert_dir / "ca.pem"))
    ctx.load_cert_chain(str(cert_dir / "cert.pem"), str(cert_dir / "key.pem"))
    ctx.check_hostname = False  # the CA is this worker's alone: pinning it is the check
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx
