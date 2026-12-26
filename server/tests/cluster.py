"""A Kubernetes cluster for the tests of the chart, a made-up customer in it, and an account that installs."""

from __future__ import annotations

import base64
import datetime
import json
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HERE = Path(__file__).parent
CHART = HERE.parent / "chart"
ROLE = HERE.parent / "installer-role.yaml"

IMAGE = "nx-server"
"""The image of the tests, with the tags `dev`, `next` and `broken`. `build.py` makes them."""


NAMESPACE = "nx-test-server"
"""Where the tests install the chart."""


class Failed(AssertionError):
    """A program ended with an error."""


def run(
    *command: str | Path,
    env: dict[str, str] | None = None,
    text: str | None = None,
    folder: Path | None = None,
    seconds: float = 300,
) -> str:
    """Run a program and return what it printed."""
    done = subprocess.run(
        [str(part) for part in command],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=seconds,
        env={**os.environ, **(env or {})},
        cwd=folder,
        check=False,
    )
    if done.returncode:
        raise Failed(f"{' '.join(map(str, command))}\n{done.stdout}\n{done.stderr}")
    return done.stdout


class Cluster:
    """The cluster, as one account sees it."""

    def __init__(self, kubeconfig: Path | None = None) -> None:
        self._env = {"KUBECONFIG": str(kubeconfig)} if kubeconfig else {}

    def kubectl(self, *arguments: str | Path, text: str | None = None) -> str:
        """Run kubectl."""
        return run("kubectl", *arguments, env=self._env, text=text)

    def helm(self, *arguments: str | Path) -> str:
        """Run helm."""
        return run("helm", *arguments, env=self._env)

    def get(self, namespace: str, kind: str, name: str = "") -> Any:
        """Return one object, or the list of all of this kind."""
        return json.loads(
            self.kubectl("-n", namespace, "get", kind, *filter(None, [name]), "-o", "json")
        )

    def apply(self, namespace: str, *objects: dict[str, Any]) -> None:
        """Make or change objects."""
        text = json.dumps({"apiVersion": "v1", "kind": "List", "items": objects})
        self.kubectl("-n", namespace, "apply", "-f", "-", text=text)

    def new_namespace(self, name: str) -> None:
        """Make an empty namespace that allows only pods without special rights."""
        self.remove_namespace(name)
        self.kubectl("create", "namespace", name)
        level = "restricted" if name != Site.NAMESPACE else "baseline"
        self.kubectl("label", "namespace", name, f"pod-security.kubernetes.io/enforce={level}")
        # Kubernetes makes this account a moment later, and refuses pods until then.
        account = ("--for=create", "serviceaccount/default", "--timeout=60s")
        self.kubectl("-n", name, "wait", *account)

    def remove_namespace(self, name: str) -> None:
        """Remove a namespace with everything in it."""
        # The pods go first. Otherwise Kubernetes looks at the namespace again only after half of the time that a pod
        # may take to end. For a gateway with its open answers these are five minutes.
        self.kubectl("-n", name, "delete", "deployments,jobs,pods", "--all", "--wait")
        self.kubectl("delete", "namespace", name, "--ignore-not-found", "--wait")


class Site:
    """The made-up customer: a database and a storage outside of the installation, with their own certificates."""

    NAMESPACE = "nx-test-outside"
    DATABASE = f"postgres.{NAMESPACE}.svc"
    STORAGE = f"storage.{NAMESPACE}.svc"
    MODEL = f"model.{NAMESPACE}.svc"
    """Only `test_upgrade.py` starts it."""

    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.authority, certificate, key = _certificates([self.DATABASE, self.STORAGE, self.MODEL])
        cluster.new_namespace(self.NAMESPACE)
        cluster.apply(self.NAMESPACE, secret("certs", {"tls.crt": certificate, "tls.key": key}))
        cluster.kubectl("-n", self.NAMESPACE, "apply", "-f", HERE / "outside.yaml")
        self.wait()
        for bucket in ("made-up-files", "made-up-backups"):
            self.weed(f"s3.bucket.create -name {bucket}")

    def wait(self) -> None:
        """Wait until both answer."""
        ready = ("wait", "--for=condition=Ready", "--timeout=120s")
        self.cluster.kubectl("-n", self.NAMESPACE, *ready, "pod/postgres", "pod/storage")

    def sql(self, statement: str, database: str = "postgres") -> str:
        """Run a statement as the administrator of the database."""
        psql = ("psql", "-U", "postgres", "-d", database, "-tAc", statement)
        return self.cluster.kubectl("-n", self.NAMESPACE, "exec", "postgres", "--", *psql).strip()

    def weed(self, command: str) -> str:
        """Run a command of SeaweedFS."""
        shell = ("sh", "-c", f"echo '{command}' | weed shell -master=127.0.0.1:9333")
        return self.cluster.kubectl("-n", self.NAMESPACE, "exec", "storage", "--", *shell)

    def new_database(self, name: str) -> None:
        """Make an empty database with a user of the same name."""
        self.sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        self.sql(f"DROP ROLE IF EXISTS {name}")
        self.sql(f"CREATE ROLE {name} LOGIN PASSWORD 'made-up-{name}'")
        self.sql(f"CREATE DATABASE {name} OWNER {name}")


class Installation:
    """One installation of the chart, made by an account that has only the rights of `installer-role.yaml`."""

    def __init__(self, site: Site, namespace: str, folder: Path, *, name: str = "nx") -> None:
        self.site, self.namespace, self.name = site, namespace, name
        self.chart = CHART
        self.image = [f"image.repository={IMAGE}", "image.tag=dev", "image.pullPolicy=Never"]
        self.files: list[Path] = []
        self.scheme = "http"
        self.authority = ""
        """Who signed the certificate of the server, once `encrypt` gave it one."""
        self.database = f"{namespace}_{name}".replace("-", "_")
        self.token = f"made-up-token-of-{namespace}-{name}-0123456789"
        self.account = Cluster(_account(site.cluster, namespace, folder))
        site.new_database(self.database)
        self.secrets()
        authority = {"ca.crt": site.authority}
        self.account.apply(
            namespace,
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "company"},
                "data": authority,
            },
        )

    @property
    def object(self) -> str:
        """The name of its objects."""
        return f"{self.name}-nx-server"

    def secrets(self, **changed: str) -> None:
        """Write the secret that the installation uses."""
        values = {
            "token": self.token,
            "encryption-key": "bWFkZSB1cCBmb3IgdGhlIHRlc3RzIG9ubHksIDMyLi4=",
            "gateway-key": f"made-up-gateway-key-of-{self.namespace}-{self.name}",
            "database-password": f"made-up-{self.database}",
            "storage-access-key": "made-up-key",
            "storage-secret-key": "made-up-secret",
            "backup-access-key": "made-up-key",
            "backup-secret-key": "made-up-secret",
            "backup-key": "a made-up key for the backups of the tests",
            "setup-code": "a made-up code for the first setup",
        }
        values.update({name.replace("_", "-"): value for name, value in changed.items()})
        self.account.apply(self.namespace, secret(f"{self.name}-secrets", values))

    def encrypt(self) -> str:
        """Give the pods a certificate of their own. Returns the setting that uses it."""
        both = (self.object, f"{self.object}-gateway")
        names = [*both, *(f"{it}.{self.namespace}.svc" for it in both)]
        self.authority, certificate, key = _certificates(names)
        own = secret(f"{self.name}-own-tls", {"tls.crt": certificate, "tls.key": key})
        self.account.apply(self.namespace, {**own, "type": "kubernetes.io/tls"})
        self.scheme = "https"
        return f"tls.secretName={self.name}-own-tls"

    def values(self, *more: str) -> list[str]:
        """The settings, all of them documented in `values.yaml`."""
        settings = [
            *self.image,
            f"secretName={self.name}-secrets",
            f"database.host={Site.DATABASE}",
            f"database.name={self.database}",
            f"database.user={self.database}",
            "storage.bucket=made-up-files",
            f"storage.endpoint=https://{Site.STORAGE}",
            "ca.configMap=company",
            "data.size=1Gi",
            *more,
        ]
        files = [part for file in self.files for part in ("-f", str(file))]
        return files + [part for setting in settings for part in ("--set", setting)]

    def helm(self, *arguments: str) -> str:
        """Run helm in the namespace, as the account that installs."""
        return self.account.helm("-n", self.namespace, *arguments)

    def install(self, *more: str) -> str:
        """Install or upgrade, and wait until the server is ready."""
        wait = ("--install", "--wait", "--timeout", "150s")
        try:
            return self.helm("upgrade", self.name, str(self.chart), *wait, *self.values(*more))
        except Failed as error:
            pods = ("logs", "-l", f"app.kubernetes.io/instance={self.name}", "--all-containers")
            said = self.account.kubectl("-n", self.namespace, *pods, "--tail=60", "--ignore-errors")
            raise Failed(f"{error}\n{said}") from None

    def uninstall(self) -> None:
        """Remove the installation."""
        self.helm("uninstall", self.name, "--wait")

    def status(self) -> str:
        """What Helm says about it, such as `deployed` or `failed`."""
        return str(json.loads(self.helm("status", self.name, "-o", "json"))["info"]["status"])

    def call(self, path: str, body: Any = None, method: str | None = None) -> tuple[int, Any]:
        """Call the API of the server. Returns the status and the answer. A text is sent as a file."""
        code = (
            "import json, ssl, sys, urllib.error, urllib.request as r\n"
            "address, token, body, method = json.load(sys.stdin)\n"
            "kind = 'octet-stream' if isinstance(body, str) else 'json'\n"
            "head = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/' + kind}\n"
            "text = body if isinstance(body, str) else json.dumps(body)\n"
            "data = None if body is None else text.encode()\n"
            "ask = r.Request(address, data, head, method=method)\n"
            # The certificate has no name for this way in, which only the tests take.
            "try: answer = r.urlopen(ask, timeout=20, context=ssl._create_unverified_context())\n"
            "except urllib.error.HTTPError as error: answer = error\n"
            "print(json.dumps([answer.status, json.loads(answer.read() or 'null')]))\n"
        )
        # Calling from inside works in every cluster. The account that installs may not do this.
        python = ("exec", "-i", f"deploy/{self.object}", "--", "python", "-I", "-c", code)
        text = json.dumps([f"{self.scheme}://127.0.0.1:8000{path}", self.token, body, method])
        status, answer = json.loads(
            self.site.cluster.kubectl("-n", self.namespace, *python, text=text)
        )
        return int(status), answer

    def pod(self, component: str = "engine") -> dict[str, Any]:
        """The only pod of a part, `engine` or `gateway`."""
        pods = self.account.get(self.namespace, "pod")["items"]
        label = "app.kubernetes.io/component"
        [pod] = [it for it in pods if it["metadata"]["labels"].get(label) == component]
        return dict(pod)

    def log(self, what: str, *more: str) -> str:
        """The log of a deployment or a job."""
        return self.account.kubectl("-n", self.namespace, "logs", what, *more)


def eventually[T](look: Callable[[], T], good: Callable[[T], bool], *, seconds: float = 90) -> None:
    """Wait until something is true."""
    end = time.monotonic() + seconds
    while True:
        try:
            last: object = look()
            if good(last):  # type: ignore[arg-type]
                return
        except Failed as error:
            last = error
        if time.monotonic() > end:
            raise AssertionError(f"still {last}")
        time.sleep(1)


def secret(name: str, values: dict[str, str]) -> dict[str, Any]:
    """A Kubernetes secret."""
    data = {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name}, "data": data}


def _account(cluster: Cluster, namespace: str, folder: Path) -> Path:
    """Make an account with the rights of `installer-role.yaml`, and return its kubeconfig."""
    cluster.kubectl("-n", namespace, "apply", "-f", ROLE)
    has = cluster.get(namespace, "serviceaccount")["items"]
    if not any(it["metadata"]["name"] == "installer" for it in has):
        cluster.kubectl("-n", namespace, "create", "serviceaccount", "installer")
        binding = ("--role=nx-installer", f"--serviceaccount={namespace}:installer")
        cluster.kubectl("-n", namespace, "create", "rolebinding", "installer", *binding)
    token = cluster.kubectl(
        "-n", namespace, "create", "token", "installer", "--duration=3h"
    ).strip()
    config = yaml.safe_load(cluster.kubectl("config", "view", "--raw", "--minify"))
    config["users"][0]["user"] = {"token": token}
    file = folder / f"{namespace}.yaml"
    file.write_text(yaml.safe_dump(config), encoding="utf-8")
    file.chmod(0o600)
    return file


def _certificates(names: list[str]) -> tuple[str, str, str]:
    """Return a made-up authority, and a certificate with its key for these names. All in PEM."""
    now = datetime.datetime.now(datetime.UTC)

    def certificate(
        name: str, key: ec.EllipticCurvePrivateKey, issuer: str, signer: ec.EllipticCurvePrivateKey
    ) -> x509.Certificate:
        as_name = [
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, it)]) for it in (name, issuer)
        ]
        its = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
        builder = (
            x509.CertificateBuilder()
            .subject_name(as_name[0])
            .issuer_name(as_name[1])
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(hours=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(
                x509.BasicConstraints(ca=name == issuer, path_length=None), critical=True
            )
            .add_extension(its, critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                critical=False,
            )
        )
        if name != issuer:
            alternative = x509.SubjectAlternativeName([x509.DNSName(it) for it in names])
            builder = builder.add_extension(alternative, critical=False)
        return builder.sign(signer, hashes.SHA256())

    authority_key, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    authority = certificate("Made-up company", authority_key, "Made-up company", authority_key)
    server = certificate(names[0], key, "Made-up company", authority_key)
    pem = serialization.Encoding.PEM
    private = key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return authority.public_bytes(pem).decode(), server.public_bytes(pem).decode(), private.decode()
