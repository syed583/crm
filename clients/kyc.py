"""What a client has to give for verification, and sending it for review as soon as everything is there."""

from __future__ import annotations

from .models import Client, KYCDocument

Type = KYCDocument.Type
ID_FRONT = (Type.PASSPORT, Type.NATIONAL_ID, Type.DRIVING_LICENCE)
TWO_SIDED = (Type.NATIONAL_ID, Type.DRIVING_LICENCE)

# (form field, document type, what the person is asked to do), in the order the camera asks
FACE_STEPS = (
    ("face_front", Type.SELFIE, "Look straight at the camera"),
    ("face_left", Type.FACE_LEFT, "Turn your head to the LEFT"),
    ("face_right", Type.FACE_RIGHT, "Turn your head to the RIGHT"),
    ("face_up", Type.FACE_UP, "Look UP"),
    ("face_down", Type.FACE_DOWN, "Look DOWN"),
)
FACE_TYPES = tuple(doc_type for _, doc_type, _ in FACE_STEPS)


def done(client: Client) -> dict[str, bool]:
    """Which parts are in. A document the team rejected does not count."""
    have = set(client.documents.exclude(status=KYCDocument.Status.REJECTED).values_list("doc_type", flat=True))
    return {
        "identity": Type.PASSPORT in have or (bool(have & set(TWO_SIDED)) and Type.ID_BACK in have),
        "address": Type.PROOF_OF_ADDRESS in have,
        "bank": Type.BANK_STATEMENT in have,
        "face": set(FACE_TYPES) <= have,
    }


NAMES = {"identity": "your ID (front and back)", "address": "proof of address", "bank": "a bank statement", "face": "the face check"}


def missing(client: Client) -> list[str]:
    from .onboarding import missing as application_missing
    return [NAMES[part] for part, ok in done(client).items() if not ok] + application_missing(client)


def submit_if_complete(client: Client, *, request=None) -> bool:
    """A first application goes to the team by itself once nothing is missing."""
    from .services import submit_kyc
    if client.kyc_status != Client.KYC.NOT_STARTED or missing(client):
        return False
    submit_kyc(client, request=request)
    return True
