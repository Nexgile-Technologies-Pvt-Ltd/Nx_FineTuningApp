"""A made-up OIDC and a made-up SAML provider, which can also lie."""

from __future__ import annotations

import base64
import json
import secrets
import time
import zlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from lxml import etree
from signxml.algorithms import DigestAlgorithm, SignatureConstructionMethod, SignatureMethod
from signxml.signer import XMLSigner

SAML = "urn:oasis:names:tc:SAML:2.0:"
NAMES = {
    "samlp": f"{SAML}protocol",
    "saml": f"{SAML}assertion",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
}


def make_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY, OTHER_KEY = make_key(), make_key()


class OidcService:
    """Answers at https://login.example.com."""

    issuer = "https://login.example.com"

    def __init__(self) -> None:
        self.client_id = "nx-app"
        self.client_secret: str | None = "made-up-client-secret"
        self.key, self.key_id = KEY, "key-1"
        self.named_keys = {self.key_id: self.key}
        self.people: dict[str, dict[str, Any]] = {}
        self.codes: dict[str, tuple[str, dict[str, str]]] = {}
        self.is_down = False
        self.names_itself = False
        self.described: dict[str, Any] = {}
        self.change_claims: Callable[[dict[str, Any]], None] = lambda claims: None
        self.make_token: Callable[[dict[str, Any]], str] = self._sign
        self.asked: list[str] = []

    def add(self, subject: str, **claims: Any) -> str:
        self.people[subject] = claims
        return subject

    def sign_in(self, url: str, subject: str) -> dict[str, str]:
        """What the person does on the login page. Returns what the browser brings back."""
        place = urlsplit(url)
        assert f"{place.scheme}://{place.netloc}{place.path}" == f"{self.issuer}/authorize"
        asked = {name: values[0] for name, values in parse_qs(place.query).items()}
        assert asked["client_id"] == self.client_id
        code = secrets.token_urlsafe()
        self.codes[code] = subject, asked
        named = {"iss": self.issuer} if self.names_itself else {}
        return {"code": code, "state": asked["state"], **named}

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if self.is_down:
            return httpx.Response(503)
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self._description())
        if request.url.path == "/keys":
            return httpx.Response(200, json={"keys": [self._named(it) for it in self.named_keys]})
        if request.url.path == "/token":
            return self._token(request)
        return httpx.Response(404)

    def _description(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/keys",
            "authorization_response_iss_parameter_supported": self.names_itself,
            **self.described,
        }

    def _named(self, key_id: str) -> dict[str, Any]:
        found = jwt.algorithms.RSAAlgorithm.to_jwk(self.named_keys[key_id].public_key())
        return {**json.loads(found), "kid": key_id, "use": "sig"}

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
        given = request.headers.get("authorization", "")
        both = f"{self.client_id}:{self.client_secret}"
        wanted = f"Basic {base64.b64encode(both.encode()).decode()}"
        if self.client_secret and given != wanted:
            return httpx.Response(401, json={"error": "invalid_client"})
        subject, asked = self.codes.pop(form["code"], ("", {}))
        digest = hashes.Hash(hashes.SHA256())
        digest.update(form["code_verifier"].encode())
        challenge = base64.urlsafe_b64encode(digest.finalize()).rstrip(b"=").decode()
        if not asked or asked["code_challenge"] != challenge:
            return httpx.Response(400, json={"error": "invalid_grant"})
        assert form["redirect_uri"] == asked["redirect_uri"]
        now = int(time.time())
        claims = {
            "iss": self.issuer, "aud": self.client_id, "sub": subject, "nonce": asked["nonce"],
            "iat": now, "exp": now + 300, **self.people[subject],
        }  # fmt: skip
        self.change_claims(claims)
        return httpx.Response(200, json={"id_token": self.make_token(claims)})

    def _sign(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self.key, "RS256", headers={"kid": self.key_id})


def make_certificate(
    key: rsa.RSAPrivateKey, *, begins: timedelta = timedelta(days=-1), ends: timedelta
) -> x509.Certificate:
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Login service (made up)")])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + begins)
        .not_valid_after(now + ends)
        .sign(key, hashes.SHA256())
    )


class SamlService:
    """Answers at https://saml.example.com."""

    entity_id = "https://saml.example.com/name"

    def __init__(self) -> None:
        self.key = KEY
        self.certificate = make_certificate(KEY, ends=timedelta(days=365))
        self.named = [self.certificate]
        self.signs = "assertion"
        self.digest = DigestAlgorithm.SHA256
        self.method = SignatureMethod.RSA_SHA256
        self.values: dict[str, Any] = {}
        """Replaces a value in the answer, by its name in `_statement`."""
        self.change: Callable[[etree._Element], None] = lambda answer: None
        """Changes the answer before it is signed."""
        self.lie: Callable[[etree._Element], None] = lambda answer: None
        """Changes the answer after it is signed, as an attacker would."""

    def metadata(self) -> str:
        keys = "".join(
            '<KeyDescriptor use="signing"><KeyInfo xmlns="http://www.w3.org/2000/09/xmldsig#">'
            f"<X509Data><X509Certificate>{_plain(it)}</X509Certificate></X509Data></KeyInfo>"
            "</KeyDescriptor>"
            for it in self.named
        )
        return (
            f'<EntityDescriptor xmlns="{SAML}metadata" entityID="{self.entity_id}">'
            f'<IDPSSODescriptor protocolSupportEnumeration="{SAML}protocol">{keys}'
            f'<SingleSignOnService Binding="{SAML}bindings:HTTP-POST" '
            'Location="https://saml.example.com/post"/>'
            f'<SingleSignOnService Binding="{SAML}bindings:HTTP-Redirect" '
            'Location="https://saml.example.com/sign-in?app=nx"/>'
            "</IDPSSODescriptor></EntityDescriptor>"
        )

    def sign_in(self, url: str, subject: str, **attributes: list[str]) -> dict[str, str]:
        place = urlsplit(url)
        assert f"{place.netloc}{place.path}" == "saml.example.com/sign-in"
        asked = {name: values[0] for name, values in parse_qs(place.query).items()}
        assert asked["app"] == "nx"
        question = etree.fromstring(
            zlib.decompress(base64.b64decode(asked["SAMLRequest"]), wbits=-15)
        )
        answer = self._answer(question, subject, attributes)
        return {
            "SAMLResponse": base64.b64encode(etree.tostring(answer)).decode(),
            "RelayState": asked["RelayState"],
        }

    def _answer(
        self, question: etree._Element, subject: str, attributes: dict[str, list[str]]
    ) -> etree._Element:
        now = datetime.now(UTC)
        values = {
            "in_response_to": question.get("ID"),
            "destination": question.get("AssertionConsumerServiceURL"),
            "recipient": question.get("AssertionConsumerServiceURL"),
            "audience": question.findtext("saml:Issuer", namespaces=NAMES),
            "issuer": self.entity_id,
            "status": f"{SAML}status:Success",
            "begin": now - timedelta(seconds=30),
            "end": now + timedelta(minutes=5),
            "session_end": now + timedelta(hours=4),
            "format": f"{SAML}nameid-format:persistent",
            **self.values,
        }
        rows = "".join(
            f'<saml:Attribute Name="{name}">'
            + "".join(f"<saml:AttributeValue>{it}</saml:AttributeValue>" for it in found)
            + "</saml:Attribute>"
            for name, found in attributes.items()
        )
        times = {name: _time(values[name]) for name in ("begin", "end", "session_end")}
        text = f"""
        <samlp:Response xmlns:samlp="{NAMES["samlp"]}" xmlns:saml="{NAMES["saml"]}" ID="_answer"
            Version="2.0" IssueInstant="{_time(now)}" Destination="{values["destination"]}"
            InResponseTo="{values["in_response_to"]}">
          <saml:Issuer>{values["issuer"]}</saml:Issuer>
          <samlp:Status><samlp:StatusCode Value="{values["status"]}"/></samlp:Status>
          <saml:Assertion ID="_statement" Version="2.0" IssueInstant="{_time(now)}">
            <saml:Issuer>{values["issuer"]}</saml:Issuer>
            <saml:Subject>
              <saml:NameID Format="{values["format"]}">{subject}</saml:NameID>
              <saml:SubjectConfirmation Method="{SAML}cm:bearer">
                <saml:SubjectConfirmationData InResponseTo="{values["in_response_to"]}"
                    NotOnOrAfter="{times["end"]}" Recipient="{values["recipient"]}"/>
              </saml:SubjectConfirmation>
            </saml:Subject>
            <saml:Conditions NotBefore="{times["begin"]}" NotOnOrAfter="{times["end"]}">
              <saml:AudienceRestriction><saml:Audience>{values["audience"]}</saml:Audience>
              </saml:AudienceRestriction>
            </saml:Conditions>
            <saml:AuthnStatement AuthnInstant="{_time(now)}"
                SessionNotOnOrAfter="{times["session_end"]}">
              <saml:AuthnContext><saml:AuthnContextClassRef
                >{SAML}ac:classes:PasswordProtectedTransport</saml:AuthnContextClassRef>
              </saml:AuthnContext>
            </saml:AuthnStatement>
            <saml:AttributeStatement>{rows}</saml:AttributeStatement>
          </saml:Assertion>
        </samlp:Response>"""
        answer = etree.fromstring(text.strip())
        self.change(answer)
        if self.signs in ("assertion", "both"):
            statement = answer.find("saml:Assertion", NAMES)
            assert statement is not None
            _replace(statement, self._signed(statement))
        if self.signs in ("answer", "both"):
            answer = self._signed(answer)
        self.lie(answer)
        return answer

    def _signed(self, element: etree._Element) -> etree._Element:
        """The signature comes after the issuer, as the schema wants it."""
        place = etree.Element(
            f"{{{NAMES['ds']}}}Signature", {"Id": "placeholder"}, {"ds": NAMES["ds"]}
        )
        element.insert(1, place)
        signer = XMLSigner(
            method=SignatureConstructionMethod.enveloped,
            signature_algorithm=self.method,
            digest_algorithm=self.digest,
            c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#",  # type: ignore[arg-type]
        )
        return signer.sign(
            etree.fromstring(etree.tostring(element)),
            key=self.key,
            cert=[self.certificate],
            reference_uri=element.get("ID"),
            id_attribute="ID",
        )


def _replace(old: etree._Element, new: etree._Element) -> None:
    parent = old.getparent()
    assert parent is not None
    new.tail = old.tail
    parent.replace(old, new)


def _plain(certificate: x509.Certificate) -> str:
    return base64.b64encode(certificate.public_bytes(serialization.Encoding.DER)).decode()


def _time(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
