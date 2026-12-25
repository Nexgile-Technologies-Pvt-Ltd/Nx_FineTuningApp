"""Sign in with SAML 2.0: the browser carries our question to the provider and the signed answer back.

`signxml` checks the signature. From then on only the part that it returns is read, because
that is what the provider signed. An answer can hold a second, made-up statement beside the
signed one, and reading the wrong one is the usual mistake. What is checked follows the SAML
2.0 profiles, section 4.1.4.3. Where the sources are: docs/decisions/E20.6.md.
"""

from __future__ import annotations

import base64
import binascii
import secrets
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from nx_engine.contracts.security import SecurityError
from nx_engine.modules.security.identity.provider import (
    CLOCK_TOLERANCE,
    Answer,
    Certificate,
    Refusal,
    SignInRefusedError,
    Start,
    clean_groups,
    clean_name,
    wrong,
)

if TYPE_CHECKING:
    from lxml.etree import _Element as Element

LARGEST = 1_000_000
SAML = "urn:oasis:names:tc:SAML:2.0:"
P, A, M = f"{{{SAML}protocol}}", f"{{{SAML}assertion}}", f"{{{SAML}metadata}}"
DS = "{http://www.w3.org/2000/09/xmldsig#}"
BY_REDIRECT, BY_POST = f"{SAML}bindings:HTTP-Redirect", f"{SAML}bindings:HTTP-POST"
SUCCESS = f"{SAML}status:Success"
BEARER = f"{SAML}cm:bearer"
CHANGES_EACH_TIME = f"{SAML}nameid-format:transient"
SHORTEST_RSA_KEY = 2048


class MetadataError(SecurityError):
    """The text that an admin pasted cannot be used. Nothing was saved."""

    code = "security.metadata_not_usable"
    next_step = (
        "Copy the whole metadata file of this app from your login service. The setup guide says "
        "where it is."
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class SamlSettings:
    entity_id: str
    """What the provider calls itself."""
    sign_in_url: str
    certificates: Sequence[str]
    """PEM. Two or more at the same time are fine, so that a change needs no break."""
    groups_attribute: str = "groups"
    name_attribute: str = "name"
    email_attribute: str = "email"


@dataclass(frozen=True, slots=True, kw_only=True)
class Ours:
    """What the provider has to know about this server."""

    entity_id: str
    answer_url: str


class Saml:
    """Implements `Provider`."""

    def __init__(self, settings: SamlSettings, ours: Ours) -> None:
        self._settings = settings
        self._ours = ours
        self._certificates = [
            x509.load_pem_x509_certificate(it.encode()) for it in settings.certificates
        ]

    def certificates(self) -> Sequence[Certificate]:
        return [described(it) for it in self._certificates]

    def start(self, state: str, now: datetime) -> Start:
        question_id = f"_{secrets.token_hex(20)}"
        question = _question(question_id, self._settings.sign_in_url, self._ours, now)
        packed = zlib.compress(question, wbits=-15)
        query = urlencode({"SAMLRequest": base64.b64encode(packed).decode(), "RelayState": state})
        place = self._settings.sign_in_url
        return Start(f"{place}{'&' if urlsplit(place).query else '?'}{query}", {"id": question_id})

    def finish(self, form: Mapping[str, str], asked: Mapping[str, str], now: datetime) -> Answer:
        try:
            text = base64.b64decode(form["SAMLResponse"], validate=False)
        except (KeyError, binascii.Error):
            raise wrong("The answer of the login service is not complete.") from None
        answer = _parse(text)
        if answer is None or answer.tag != f"{P}Response":
            raise wrong("This is not an answer of a login service.")
        self._check_outside(answer, asked["id"])
        statement = self._signed_statement(answer, now)
        return self._read(statement, asked["id"], now)

    def _check_outside(self, answer: Element, question_id: str) -> None:
        """The outer part may be unsigned, so what it says can only refuse, and never let in."""
        status = answer.find(f"{P}Status/{P}StatusCode")
        value = status.get("Value") if status is not None else None
        if value != SUCCESS:
            inner = status.find(f"{P}StatusCode") if status is not None else None
            why = (inner.get("Value") if inner is not None else None) or value
            raise SignInRefusedError(
                Refusal.PROVIDER_REFUSED,
                "The login service did not sign you in "
                f"({clean_name((why or '?').rpartition(':')[2], '?')[:80]}).",
            )
        if answer.get("Destination") not in (None, self._ours.answer_url):
            raise wrong("The answer is meant for another address.")
        if answer.get("InResponseTo") != question_id:
            # Also when the provider starts by itself: then nobody here asked for it.
            raise wrong("The answer belongs to another sign-in.")

    def _signed_statement(self, answer: Element, now: datetime) -> Element:
        if answer.find(f"{A}EncryptedAssertion") is not None:
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED, "The login service encrypts its answer a second time."
            )
        inside = answer.findall(f"{A}Assertion")
        if len(inside) != 1:
            raise wrong("The answer does not hold exactly one statement.")
        if answer.find(f"{DS}Signature") is None:
            signed = self._verified(inside[0], now)
        else:
            whole = self._verified(answer, now)
            if whole.tag != f"{P}Response" or len(whole.findall(f"{A}Assertion")) != 1:
                raise wrong("The login service signed something else.")
            signed = whole.find(f"{A}Assertion")
        if signed is None or signed.tag != f"{A}Assertion":
            raise wrong("The login service signed something else.")
        return signed

    def _verified(self, element: Element, now: datetime) -> Element:
        """The signed part, read again from the bytes that were signed."""
        from lxml import etree  # only the team server has these two
        from signxml.algorithms import DigestAlgorithm as Digest
        from signxml.algorithms import SignatureMethod as Method
        from signxml.exceptions import SignXMLException
        from signxml.verifier import SignatureConfiguration, XMLVerifier

        rules = SignatureConfiguration(
            location="./",
            signature_methods=frozenset(
                {
                    Method.RSA_SHA256, Method.RSA_SHA384, Method.RSA_SHA512,
                    Method.SHA256_RSA_MGF1, Method.SHA384_RSA_MGF1, Method.SHA512_RSA_MGF1,
                    Method.ECDSA_SHA256, Method.ECDSA_SHA384, Method.ECDSA_SHA512,
                }
            ),
            digest_algorithms=frozenset({Digest.SHA256, Digest.SHA384, Digest.SHA512}),
        )  # fmt: skip
        good = [it for it in self._certificates if is_valid(it, now)]
        if not good:
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED,
                "The certificate of the login service has ended.",
                next_step="Ask an admin of this server to add the new certificate.",
            )
        failure: Exception | None = None
        for certificate in good:
            try:
                found = XMLVerifier().verify(
                    etree.tostring(element, with_tail=False),
                    x509_cert=certificate,
                    expect_config=rules,
                    id_attribute="ID",
                    parser=_parser(),
                )
            except (SignXMLException, etree.LxmlError, ValueError, TypeError) as error:
                failure = error
                continue
            assert not isinstance(found, list)
            signed = found.signed_xml
            if signed is None or signed.get("ID") != element.get("ID"):
                # Good, but for another part of the answer. Somebody has moved it.
                raise wrong("The login service signed something else.")
            return signed
        raise wrong(
            "The answer is not signed by the login service, or somebody changed it."
        ) from failure

    def _read(self, statement: Element, question_id: str, now: datetime) -> Answer:
        if _text(statement.find(f"{A}Issuer")) != self._settings.entity_id:
            raise wrong("The answer comes from another login service.")
        self._check_conditions(statement, now)
        subject = statement.find(f"{A}Subject")
        if subject is None:
            raise wrong("The answer names nobody.")
        self._check_delivery(subject, question_id, now)
        name_id = subject.find(f"{A}NameID")
        who = _text(name_id)
        if name_id is None or not who:
            raise wrong("The answer names nobody.")
        if name_id.get("Format") == CHANGES_EACH_TIME:
            raise SignInRefusedError(
                Refusal.NOT_SUPPORTED,
                "The login service gives you a new name each time, so nobody could tell who did what.",
            )
        ends = [
            _time(it.get("SessionNotOnOrAfter"))
            for it in statement.findall(f"{A}AuthnStatement")
            if it.get("SessionNotOnOrAfter")
        ]
        found = self._attributes(statement)
        settings = self._settings
        email = clean_name(next(iter(found.get(settings.email_attribute, ())), None), "") or None
        name = next(iter(found.get(settings.name_attribute, ())), None)
        how = statement.find(f"{A}AuthnStatement/{A}AuthnContext/{A}AuthnContextClassRef")
        return Answer(
            subject=who,
            name=clean_name(name, email or who),
            email=email,
            groups=clean_groups(found.get(settings.groups_attribute, ())),
            until=min((it for it in ends if it), default=None),
            how=_text(how).rpartition(":")[2][:100] or None,
        )

    def _check_conditions(self, statement: Element, now: datetime) -> None:
        conditions = statement.find(f"{A}Conditions")
        if conditions is None:
            raise wrong("The answer does not say for whom it is.")
        _check_times(conditions, now)
        audiences = conditions.findall(f"{A}AudienceRestriction")
        known = {f"{A}AudienceRestriction", f"{A}OneTimeUse", f"{A}ProxyRestriction"}
        if any(it.tag not in known for it in conditions):
            raise wrong("The answer has a condition that this app does not know.")
        if not audiences or any(
            self._ours.entity_id not in [_text(it) for it in part.findall(f"{A}Audience")]
            for part in audiences
        ):
            raise wrong("The answer is meant for another app.")

    def _check_delivery(self, subject: Element, question_id: str, now: datetime) -> None:
        for way in subject.findall(f"{A}SubjectConfirmation"):
            data = way.find(f"{A}SubjectConfirmationData")
            if (
                way.get("Method") == BEARER
                and data is not None
                and data.get("InResponseTo") == question_id
                and data.get("Recipient") == self._ours.answer_url
                and data.get("NotOnOrAfter")
            ):
                _check_times(data, now)
                return
        raise wrong("The answer belongs to another sign-in.")

    @staticmethod
    def _attributes(statement: Element) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for attribute in statement.iterfind(f"{A}AttributeStatement/{A}Attribute"):
            values = [_text(it) for it in attribute.findall(f"{A}AttributeValue")]
            for name in {attribute.get("Name"), attribute.get("FriendlyName")} - {None}:
                found.setdefault(str(name), []).extend(values)
        return found


# -- metadata ------------------------------------------------------------------------------ #


def read_metadata(text: str) -> SamlSettings:
    """The address and the certificates from the file that a provider offers."""
    root = _parse(text.encode())
    if root is None or root.tag not in (f"{M}EntityDescriptor", f"{M}EntitiesDescriptor"):
        raise MetadataError("This is not the metadata of a login service.")
    services = (
        [root] if root.tag == f"{M}EntityDescriptor" else root.findall(f"{M}EntityDescriptor")
    )
    services = [it for it in services if it.find(f"{M}IDPSSODescriptor") is not None]
    if len(services) != 1:
        raise MetadataError(f"The metadata describes {len(services)} login services, and not one.")
    entity_id = services[0].get("entityID")
    descriptor = services[0].find(f"{M}IDPSSODescriptor")
    assert descriptor is not None
    places = [
        it.get("Location")
        for it in descriptor.findall(f"{M}SingleSignOnService")
        if it.get("Binding") == BY_REDIRECT
    ]
    if not entity_id or not places or not places[0]:
        raise MetadataError("The metadata has no address for signing in with a redirect.")
    certificates = [
        "".join(_text(it).split())
        for key in descriptor.findall(f"{M}KeyDescriptor")
        if key.get("use") in (None, "signing")
        for it in key.iter(f"{DS}X509Certificate")
    ]
    settings = SamlSettings(entity_id=entity_id, sign_in_url=places[0], certificates=certificates)
    return checked(settings)


def checked(settings: SamlSettings) -> SamlSettings:
    """The same settings with certificates in one form. Raises when something is not usable."""
    place = urlsplit(settings.sign_in_url)
    if place.scheme != "https" or not place.hostname:
        raise MetadataError("The address for signing in is not encrypted.")
    found: dict[str, None] = {}
    for text in settings.certificates:
        certificate = _certificate(text)
        found[certificate.public_bytes(serialization.Encoding.PEM).decode()] = None
    if not found:
        raise MetadataError("The metadata holds no certificate, so no answer could be checked.")
    return replace(settings, certificates=tuple(found))


def _certificate(text: str) -> x509.Certificate:
    try:
        if "-----BEGIN" in text:
            certificate = x509.load_pem_x509_certificate(text.strip().encode())
        else:
            certificate = x509.load_der_x509_certificate(base64.b64decode(text, validate=True))
        key = certificate.public_key()
    except ValueError as error:  # also binascii.Error
        raise MetadataError("One of the certificates cannot be read.") from error
    if isinstance(key, rsa.RSAPublicKey) and key.key_size < SHORTEST_RSA_KEY:
        raise MetadataError(
            f"A certificate has a key of {key.key_size} bits. That is too short to be safe.",
            next_step="Make a new certificate in your login service, with at least 2048 bits.",
        )
    if not isinstance(key, rsa.RSAPublicKey | ec.EllipticCurvePublicKey):
        raise MetadataError("A certificate has a kind of key that this app does not know.")
    return certificate


def described(certificate: x509.Certificate) -> Certificate:
    return Certificate(
        fingerprint=certificate.fingerprint(hashes.SHA256()).hex(),
        ends_at=certificate.not_valid_after_utc,
    )


def is_valid(certificate: x509.Certificate, now: datetime) -> bool:
    return certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc


def our_metadata(ours: Ours) -> bytes:
    """What an admin gives the provider, so that nobody has to copy addresses by hand."""
    from lxml import etree

    root = etree.Element(f"{M}EntityDescriptor", {"entityID": ours.entity_id}, {"md": M[1:-1]})
    service = etree.SubElement(
        root,
        f"{M}SPSSODescriptor",
        {
            "AuthnRequestsSigned": "false",
            "WantAssertionsSigned": "true",
            "protocolSupportEnumeration": f"{SAML}protocol",
        },
    )
    etree.SubElement(
        service,
        f"{M}AssertionConsumerService",
        {"Binding": BY_POST, "Location": ours.answer_url, "index": "0", "isDefault": "true"},
    )
    return _bytes(root)


# -- XML ------------------------------------------------------------------------------------ #


def _parser() -> Any:
    from lxml import etree

    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
        remove_comments=False, remove_pis=False,
    )  # fmt: skip


def _parse(text: bytes) -> Element | None:
    """The root, or None. A document type is refused, because entities can read files and
    fill the memory."""
    from lxml import etree

    if len(text) > LARGEST:
        return None
    try:
        root: Element = etree.fromstring(text, _parser())
    except (etree.LxmlError, ValueError):
        return None
    return None if root.getroottree().docinfo.doctype else root


def _text(element: Element | None) -> str:
    """All text, also around a comment. A name that is cut at a comment is another person."""
    return "" if element is None else "".join(element.itertext(with_tail=False)).strip()


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        raise wrong("The answer has a time that cannot be read.") from None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _check_times(element: Element, now: datetime) -> None:
    begin, end = _time(element.get("NotBefore")), _time(element.get("NotOnOrAfter"))
    if (begin and now < begin - CLOCK_TOLERANCE) or (end and now >= end + CLOCK_TOLERANCE):
        raise SignInRefusedError(
            Refusal.TOO_LATE,
            "The answer of the login service is not valid at this time. Its clock and the clock "
            "of this server may differ.",
        )


def _question(question_id: str, place: str, ours: Ours, now: datetime) -> bytes:
    from lxml import etree

    root = etree.Element(
        f"{P}AuthnRequest",
        {
            "ID": question_id,
            "Version": "2.0",
            "IssueInstant": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Destination": place,
            "ProtocolBinding": BY_POST,
            "AssertionConsumerServiceURL": ours.answer_url,
        },
        {"samlp": P[1:-1], "saml": A[1:-1]},
    )
    etree.SubElement(root, f"{A}Issuer").text = ours.entity_id
    return _bytes(root)


def _bytes(root: Element) -> bytes:
    from lxml import etree

    text: bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    return text
