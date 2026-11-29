#!/usr/bin/env python3
# Refresh the explicitly mapped fictional People records from the home Microsoft directory.
# Run by an operator with Azure CLI access; the portal itself never receives a Graph credential.
# Without a checked mapping, unrelated directory users could be linked to the wrong customer.

"""Operator commands: inventory MANIFEST, provision MANIFEST, refresh MANIFEST EXPORT, import MANIFEST EXPORT.

Manifest JSON has tenant_id, domain and people. Each person has customer_ref, person_ref,
person_id, display_name, upn, active (boolean), optional existing_object_id and
optional portrait_path. All UUIDs and identifiers are checked before changes.
The export is a private 0600 JSON file and must not be committed.
"""
import argparse
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

GRAPH = "https://graph.microsoft.com/v1.0/"
MAX_PHOTO = 256 * 1024
REF = re.compile(r"^[A-Z]{2}-[A-Z0-9]+$")
DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
ALIAS = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class ProfileError(Exception):
    pass


def valid_uuid(value):
    return str(uuid.UUID(value))


def load_manifest(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data["tenant_id"] = valid_uuid(data["tenant_id"])
    domain = data["domain"].lower()
    if not DOMAIN.fullmatch(domain) or "." not in domain:
        raise ProfileError("Invalid directory domain.")
    data["domain"] = domain
    people = data["people"]
    if not isinstance(people, list) or not people:
        raise ProfileError("The manifest must contain people.")
    refs, ids, upns, objects = set(), set(), set(), set()
    for person in people:
        person["person_id"] = valid_uuid(person["person_id"])
        if not REF.fullmatch(person["customer_ref"]) or not REF.fullmatch(person["person_ref"]):
            raise ProfileError("A customer or person reference is invalid.")
        if not isinstance(person["active"], bool):
            raise ProfileError("Each person must declare whether their snapshot record is active.")
        name = person["display_name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 256 or any(ord(c) < 32 for c in name):
            raise ProfileError("A display name is invalid.")
        person["upn"] = person["upn"].lower()
        alias, separator, suffix = person["upn"].partition("@")
        if not separator or suffix != domain or not ALIAS.fullmatch(alias):
            raise ProfileError("A user principal name is outside the manifest domain.")
        key = (person["customer_ref"], person["person_ref"])
        if key in refs or person["person_id"] in ids or person["upn"] in upns:
            raise ProfileError("The manifest contains duplicate person keys, IDs or usernames.")
        refs.add(key)
        ids.add(person["person_id"])
        upns.add(person["upn"])
        if person.get("existing_object_id"):
            person["existing_object_id"] = valid_uuid(person["existing_object_id"])
            if person["existing_object_id"] in objects:
                raise ProfileError("An existing identity is assigned twice.")
            objects.add(person["existing_object_id"])
        if person.get("portrait_path") and not isinstance(person["portrait_path"], str):
            raise ProfileError("A source portrait path must be text.")
    return data


def photo_type(body):
    if not body or len(body) > MAX_PHOTO:
        return None
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def az_json(args):
    result = subprocess.run(["az", *args, "--only-show-errors", "-o", "json"],
                            check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward the directory token to a redirect target."""

    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


class Graph:
    def __init__(self, tenant):
        account = az_json(["account", "show"])
        if valid_uuid(account["tenantId"]) != tenant:
            raise ProfileError("The Azure CLI tenant does not match the manifest.")
        token = az_json(["account", "get-access-token", "--resource", "https://graph.microsoft.com/"])
        if valid_uuid(token["tenant"]) != tenant:
            raise ProfileError("The Graph token tenant does not match the manifest.")
        self.token = token["accessToken"]
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, path, body=None, content_type="application/json", missing=False):
        if body is not None and content_type == "application/json":
            body = json.dumps(body).encode()
        request = urllib.request.Request(
            GRAPH + path, method=method, data=body,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": content_type},
        )
        for attempt in range(3):
            try:
                with self.opener.open(request, timeout=20) as response:
                    return response.read(MAX_PHOTO + 1), response.headers.get_content_type()
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and missing:
                    return None, None
                if method == "GET" and exc.code in (429, 502, 503, 504) and attempt < 2:
                    time.sleep(min(5, 1 + attempt * 2))
                    continue
                raise ProfileError(f"Microsoft Graph returned HTTP {exc.code}.") from None
            except (urllib.error.URLError, TimeoutError):
                if method == "GET" and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                raise ProfileError("Microsoft Graph could not complete the request.") from None

    def user(self, upn):
        path = "users/" + urllib.parse.quote(upn, safe="") + "?$select=id,userPrincipalName,displayName,employeeId,accountEnabled"
        body, _ = self.request("GET", path, missing=True)
        return json.loads(body) if body else None

    def photo(self, object_id):
        body, content_type = self.request("GET", f"users/{object_id}/photos/96x96/$value", missing=True)
        if body is None:
            return None, None
        detected = photo_type(body)
        if detected is None or content_type not in (detected, "image/jpg", "application/octet-stream"):
            raise ProfileError("Graph returned an invalid profile image.")
        return body, detected


def verified_user(graph, person, create):
    user = graph.user(person["upn"])
    if user is None and person.get("existing_object_id"):
        raise ProfileError("An explicitly mapped existing account was not found.")
    if user is None and create:
        password = secrets.token_urlsafe(32) + "aA1!"
        graph.request("POST", "users", {
            "accountEnabled": False, "displayName": person["display_name"],
            "mailNickname": person["upn"].split("@", 1)[0],
            "userPrincipalName": person["upn"], "employeeId": person["person_ref"],
            "passwordProfile": {"forceChangePasswordNextSignIn": True, "password": password},
        })
        user = graph.user(person["upn"])
        if user is None:
            raise ProfileError("A newly created account could not be read back.")
    if user is None:
        return None
    if user["userPrincipalName"].lower() != person["upn"]:
        raise ProfileError("The returned directory identity differs from the manifest.")
    object_id = valid_uuid(user["id"])
    existing = person.get("existing_object_id")
    if existing:
        if existing != object_id:
            raise ProfileError("An existing directory identity did not match its approved mapping.")
    elif user.get("employeeId") != person["person_ref"] or user.get("accountEnabled") is not False:
        raise ProfileError("An existing username is not an owned disabled demo identity.")
    return user


def save_private(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".directory-profiles-", dir=target.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def inventory(graph, manifest):
    totals = {"existing": 0, "missing": 0, "with_photo": 0, "without_photo": 0}
    for person in manifest["people"]:
        user = verified_user(graph, person, create=False)
        if user is None:
            totals["missing"] += 1
            continue
        totals["existing"] += 1
        body, _ = graph.photo(valid_uuid(user["id"]))
        totals["with_photo" if body else "without_photo"] += 1
    print(json.dumps(totals))


def provision(graph, manifest):
    created = 0
    existing = 0
    for person in manifest["people"]:
        found = graph.user(person["upn"])
        verified_user(graph, person, create=True)
        if found is None:
            created += 1
        else:
            existing += 1
    print(json.dumps({"created": created, "existing": existing, "success": created + existing}))


def refresh(graph, manifest, output):
    profiles = []
    for index, person in enumerate(manifest["people"], 1):
        user = verified_user(graph, person, create=True)
        object_id = valid_uuid(user["id"])
        image, image_type = graph.photo(object_id)
        if image is None and person.get("portrait_path"):
            source = Path(person["portrait_path"]).read_bytes()
            if photo_type(source) != "image/jpeg":
                raise ProfileError("A source portrait must be a small JPEG.")
            graph.request("PUT", f"users/{object_id}/photo/$value", source, "image/jpeg")
            # Photo sizes are generated asynchronously. Retry only the safe read.
            for attempt in range(5):
                image, image_type = graph.photo(object_id)
                if image is not None:
                    break
                if attempt < 4:
                    time.sleep(2)
        if image is None:
            raise ProfileError(f"Profile {index} has no directory photo.")
        profiles.append({"customer_ref": person["customer_ref"], "person_ref": person["person_ref"],
                         "person_id": person["person_id"], "object_id": object_id,
                         "display_name": user["displayName"], "photo_type": image_type,
                         "photo": base64.b64encode(image).decode("ascii")})
        print(f"Profiles refreshed: {index}/{len(manifest['people'])}", flush=True)
    save_private(output, {"tenant_id": manifest["tenant_id"], "profiles": profiles})
    print("Directory export written with private permissions.")


def import_profiles(manifest, path):
    import psycopg

    exported = json.loads(Path(path).read_text(encoding="utf-8"))
    if valid_uuid(exported["tenant_id"]) != manifest["tenant_id"]:
        raise ProfileError("The export tenant does not match the manifest.")
    rows = exported["profiles"]
    expected = {(p["customer_ref"], p["person_ref"]): p for p in manifest["people"]}
    if len(rows) != len(expected):
        raise ProfileError("The export does not contain the complete manifest.")
    updates = []
    seen = set()
    for row in rows:
        key = (row["customer_ref"], row["person_ref"])
        person = expected.get(key)
        if person is None or key in seen or valid_uuid(row["person_id"]) != person["person_id"]:
            raise ProfileError("The export contains a missing, duplicate or mismatched person.")
        seen.add(key)
        body = base64.b64decode(row["photo"], validate=True)
        if photo_type(body) != row["photo_type"]:
            raise ProfileError("The export contains an invalid image.")
        name = row["display_name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 256:
            raise ProfileError("The export contains an invalid display name.")
        object_id = valid_uuid(row["object_id"])
        if person.get("existing_object_id") and object_id != person["existing_object_id"]:
            raise ProfileError("The export identity does not match the approved existing identity.")
        updates.append((person, object_id, name, body, row["photo_type"]))
    if len({entry[1] for entry in updates}) != len(updates):
        raise ProfileError("The export assigns a directory identity more than once.")
    with psycopg.connect(os.environ["OWNER_DATABASE_URL"], connect_timeout=8) as conn:
        conn.execute("SET LOCAL ROLE portal_ops")
        for person, object_id, name, body, content_type in updates:
            result = conn.execute(
                """UPDATE people p SET directory_tenant_id = %s, directory_object_id = %s,
                   directory_display_name = %s, directory_photo = %s, directory_photo_type = %s
                   FROM customers c WHERE p.customer_id = c.customer_id
                   AND c.reference = %s AND p.reference = %s AND p.person_id = %s
                   RETURNING p.person_id""",
                (manifest["tenant_id"], object_id, name, body, content_type,
                 person["customer_ref"], person["person_ref"], person["person_id"]),
            ).fetchone()
            if result is None and person["active"]:
                raise ProfileError("An active person did not match the expected customer and ID.")
            if result is None:
                conflict = conn.execute(
                    """SELECT 1 FROM people p JOIN customers c ON c.customer_id = p.customer_id
                       WHERE p.person_id = %s OR (c.reference = %s AND p.reference = %s)""",
                    (person["person_id"], person["customer_ref"], person["person_ref"]),
                ).fetchone()
                if conflict:
                    raise ProfileError("An inactive person conflicts with an existing record.")
    print(f"Directory profiles imported for up to {len(updates)} checked people.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("inventory", "provision", "refresh", "import"):
        sub = commands.add_parser(command)
        sub.add_argument("manifest")
        if command in ("refresh", "import"):
            sub.add_argument("export")
    args = parser.parse_args()
    try:
        manifest = load_manifest(args.manifest)
        if args.command == "import":
            import_profiles(manifest, args.export)
        else:
            graph = Graph(manifest["tenant_id"])
            if args.command == "inventory":
                inventory(graph, manifest)
            elif args.command == "provision":
                provision(graph, manifest)
            else:
                refresh(graph, manifest, args.export)
    except Exception as exc:
        if isinstance(exc, ProfileError):
            print(f"Directory profiles stopped: {exc}", file=sys.stderr)
        else:
            print(f"Directory profiles stopped: invalid input or operation failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
