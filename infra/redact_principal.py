# Makes a real sign-in header safe to commit: swaps every UUID, name, email and opaque value for an invented one.
# Run by hand once on Thursday (see infra/README.md); its output becomes a second test fixture.
# Without it the only way to add a real header as a fixture would be editing it by hand, which risks leaking real values.
import base64
import json
import re
import sys
import uuid

UUID_ANYWHERE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
EMAIL_LIKE = re.compile(r"[^\s@]+@[^\s@]+")

# Claim values that are safe to keep as they are: dates, protocol version, how the person signed in.
KEEP_VALUE_FOR = {"iat", "nbf", "exp", "ver", "amr", "http://schemas.microsoft.com/claims/authnmethodsreferences"}

# What an invented value looks like, by the last part of the claim name.
INVENTED_BY_ENDING = {
    "given_name": "Sam",
    "givenname": "Sam",
    "family_name": "Example",
    "surname": "Example",
    "name": "Sam Example",
}
INVENTED_EMAIL = "sam.example@example.invalid"

# Fixed seed so the same input always gives the same output.
SEED = uuid.UUID("5d0c7f4e-3b1a-4e29-9c8d-6a2f1b7e0d35")


class Invented:
    """Hands out the same invented UUID every time the same real UUID is seen."""

    def __init__(self):
        self.seen = {}

    def uuid_for(self, real):
        key = real.lower()
        if key not in self.seen:
            self.seen[key] = str(uuid.uuid5(SEED, "invented-" + str(len(self.seen))))
        return self.seen[key]

    def swap_uuids_in(self, text):
        return UUID_ANYWHERE.sub(lambda match: self.uuid_for(match.group(0)), text)


def load_principal(text):
    """Accept either the base64 header or the decoded JSON."""
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    return json.loads(base64.b64decode(text, validate=True).decode("utf-8"))


def last_part(claim_type):
    return claim_type.rsplit("/", 1)[-1].lower()


def redact_claim(claim, invented, replaced_types):
    """One claim with its value made safe. Records the claim type if the value was replaced."""
    claim_type, value = claim["typ"], claim["val"]
    if claim_type in KEEP_VALUE_FOR or last_part(claim_type) in KEEP_VALUE_FOR:
        return {"typ": claim_type, "val": value}
    if EMAIL_LIKE.search(value) or last_part(claim_type) in ("preferred_username", "upn", "unique_name", "email"):
        replaced_types.add(claim_type)
        return {"typ": claim_type, "val": INVENTED_EMAIL}
    if last_part(claim_type) in INVENTED_BY_ENDING:
        replaced_types.add(claim_type)
        return {"typ": claim_type, "val": INVENTED_BY_ENDING[last_part(claim_type)]}
    if UUID_ANYWHERE.search(value):
        return {"typ": claim_type, "val": invented.swap_uuids_in(value)}
    replaced_types.add(claim_type)
    return {"typ": claim_type, "val": "redacted"}


def redact_principal(principal):
    """The whole principal with every claim value made safe. Returns (result, replaced claim types)."""
    invented = Invented()
    replaced_types = set()
    claims = [redact_claim(claim, invented, replaced_types) for claim in principal["claims"]]
    result = {key: principal[key] for key in ("auth_typ", "name_typ", "role_typ") if key in principal}
    result["claims"] = claims
    return result, sorted(replaced_types)


def main():
    text = open(sys.argv[1]).read() if len(sys.argv) > 1 else sys.stdin.read()
    result, replaced_types = redact_principal(load_principal(text))
    print(json.dumps(result, indent=2))
    print("Replaced values for: " + ", ".join(replaced_types), file=sys.stderr)


if __name__ == "__main__":
    main()
