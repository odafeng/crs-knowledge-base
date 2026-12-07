"""Identity fingerprints for colorectal surgeon applications (ADR-0022, H10 #168).

An application is granted automatically only when nobody else has applied as the same person. Two combinations count
as the same person: the same real name at the same hospital, or the same real name with the same last three
certificate digits. The digits alone do not: one in a thousand people share them.

The details themselves are deleted once the maintainer decides, so what is kept to recognise a repeat is a keyed
HMAC-SHA256 of each normalised combination (app.surgeon_identity_fingerprints). The key (GUTHUB_IDENTITY_PEPPER) lives
only in Secret Manager: with the table alone, names cannot be tested against the digests. The key is never logged.
"""

import hashlib
import hmac

from guthub_api.surgeon_roster import hospital_of, normalize


def _text(value: str) -> str:
    """Full-width to half-width, no whitespace, 臺 as 台, and case folded."""
    return normalize(value).casefold()


def _hospital(value: str) -> str:
    """A hospital in surgeon_roster.HOSPITALS by its one label, so 台北榮總 and 臺北榮民總醫院 are the same."""
    entry = hospital_of(value)
    return _text(entry.label) if entry else _text(value)


def fingerprints(key: str, real_name: str, hospital: str, certificate_digits: str) -> list[bytes]:
    """The (name, hospital) and (name, digits) fingerprints, each prefixed so the two can never collide."""
    name = _text(real_name)
    combos = (("name+hospital", name, _hospital(hospital)), ("name+digits", name, _text(certificate_digits)))
    return [hmac.new(key.encode(), "\x1f".join(combo).encode(), hashlib.sha256).digest() for combo in combos]
