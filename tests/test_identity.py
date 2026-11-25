# Tests for sign-in: the header parser, the tenant allow-list, the local shim and its guard, and the bare sign-in app (experiment mode).
# Run by pytest (and by check.sh); every file in tests/fixtures/principal_*.json is tested automatically.
# Without it a mistake in who-is-this-person logic could ship unnoticed, and that logic protects every customer's data.
import base64
import copy
import importlib.util
import json
import pathlib
import sys

import pytest
from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import identity  # noqa: E402
from app.main import create_app  # noqa: E402

FIXTURE_FILES = sorted((ROOT / "tests" / "fixtures").glob("principal_*.json"))
SYNTHETIC = ROOT / "tests" / "fixtures" / "principal_synthetic.json"

# Invented IDs used by the tests below. They belong to nobody.
TENANT_A = "a41d7e90-2c68-4f35-b8d1-5e0c93f27a64"
OBJECT_A = "e7c05b2a-91d3-4f68-a2b4-0d6f83c1594e"
TENANT_B = "0c8e5a17-6b3d-4d92-8f40-7a1e2b9c6d58"
OBJECT_B = "5f2a9d04-c1e7-4b63-9d85-3e0b7a46f1c2"

TENANT_LONG = "http://schemas.microsoft.com/identity/claims/tenantid"
OBJECT_LONG = "http://schemas.microsoft.com/identity/claims/objectidentifier"


# ---------- helpers ----------


def encode(principal):
    """A principal dictionary as the base64 header text."""
    return base64.b64encode(json.dumps(principal).encode("utf-8")).decode("ascii")


def principal_with(*claims):
    """A principal holding exactly these (type, value) claims."""
    return {
        "auth_typ": "aad",
        "name_typ": "name",
        "role_typ": "roles",
        "claims": [{"typ": typ, "val": val} for typ, val in claims],
    }


def good_header():
    return encode(principal_with((TENANT_LONG, TENANT_A), (OBJECT_LONG, OBJECT_A)))


def synthetic():
    return json.loads(SYNTHETIC.read_text())


def refused_reason(header):
    with pytest.raises(identity.IdentityError) as caught:
        identity.read_identity_from_header(header)
    return caught.value.reason


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    """Every test starts with none of the portal's settings present."""
    for name in ("ENV", "PORTAL_ALLOWED_TENANTS", "PORTAL_LOCAL_IDENTITY", "WEBSITE_SITE_NAME", "PORTAL_EXPERIMENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENV", "test")


def client_for(monkeypatch, **settings):
    """A test client for a freshly built app with the given settings. These tests cover the bare
    sign-in app, which is now the experiment mode, so PORTAL_EXPERIMENT is 1 unless a test says
    otherwise; the real portal's request flow is tested in test_request_flow.py."""
    settings.setdefault("PORTAL_EXPERIMENT", "1")
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    return TestClient(create_app(), raise_server_exceptions=False)


# ---------- fixtures: every file in tests/fixtures is checked ----------


def test_there_is_at_least_the_synthetic_fixture():
    assert SYNTHETIC in FIXTURE_FILES


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda path: path.name)
def test_every_fixture_parses(path):
    who = identity.read_identity_from_header(encode(json.loads(path.read_text())))
    assert identity.UUID_PATTERN.fullmatch(who.tenant_id)
    assert identity.UUID_PATTERN.fullmatch(who.object_id)
    assert who.tenant_id != who.object_id


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda path: path.name)
def test_every_fixture_has_the_documented_shape(path):
    principal = json.loads(path.read_text())
    assert set(principal) == {"auth_typ", "name_typ", "role_typ", "claims"}
    assert all(set(claim) == {"typ", "val"} for claim in principal["claims"])


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda path: path.name)
def test_no_fixture_holds_a_real_looking_email(path):
    for claim in json.loads(path.read_text())["claims"]:
        if "@" in claim["val"]:
            assert claim["val"].endswith("@example.invalid")


def test_synthetic_fixture_gives_the_expected_identity():
    who = identity.read_identity_from_header(encode(synthetic()))
    assert (who.tenant_id, who.object_id, who.first_name) == (TENANT_A, OBJECT_A, "Morgan")


# ---------- parser: accepted shapes ----------


def test_mapped_names_are_accepted():
    who = identity.read_identity_from_header(good_header())
    assert (who.tenant_id, who.object_id) == (TENANT_A, OBJECT_A)


def test_short_names_are_accepted():
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A)))
    who = identity.read_identity_from_header(header)
    assert (who.tenant_id, who.object_id) == (TENANT_A, OBJECT_A)


def test_mixed_mapped_and_short_names_with_the_same_value_are_accepted():
    header = encode(principal_with((TENANT_LONG, TENANT_A), ("tid", TENANT_A), ("oid", OBJECT_A)))
    assert identity.read_identity_from_header(header).tenant_id == TENANT_A


def test_ids_are_lower_cased():
    header = encode(principal_with(("tid", TENANT_A.upper()), ("oid", OBJECT_A.upper())))
    who = identity.read_identity_from_header(header)
    assert (who.tenant_id, who.object_id) == (TENANT_A, OBJECT_A)


def test_the_record_is_frozen():
    who = identity.read_identity_from_header(good_header())
    with pytest.raises(Exception):
        who.tenant_id = TENANT_B


def test_the_record_holds_only_tenant_object_and_first_name():
    assert [name for name in identity.Identity.__dataclass_fields__] == ["tenant_id", "object_id", "first_name"]


# ---------- parser: first name ----------


def test_first_name_comes_from_given_name_when_present():
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("name", "Kim Longname"), ("given_name", "Jo")))
    assert identity.read_identity_from_header(header).first_name == "Jo"


def test_first_name_falls_back_to_first_word_of_name():
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("name", "Kim Longname")))
    assert identity.read_identity_from_header(header).first_name == "Kim"


def test_missing_name_gives_empty_first_name_not_an_error():
    assert identity.read_identity_from_header(good_header()).first_name == ""


def test_first_name_is_trimmed_and_capped():
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("given_name", "  " + "x" * 200 + "\n")))
    assert len(identity.read_identity_from_header(header).first_name) == identity.MAX_FIRST_NAME_CHARS


def test_email_and_upn_never_become_the_identity():
    # A hostile header that tries to pass an email as the only identity is refused: no tenant and object, no sign-in.
    header = encode(principal_with(("preferred_username", "someone@example.invalid"), ("upn", "someone@example.invalid")))
    assert refused_reason(header) == "tenant_missing"


def test_changing_name_and_email_does_not_change_the_identity():
    first = principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("name", "One Person"), ("preferred_username", "a@example.invalid"))
    second = principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("name", "Other Name"), ("preferred_username", "b@example.invalid"))
    one = identity.read_identity_from_header(encode(first))
    two = identity.read_identity_from_header(encode(second))
    assert (one.tenant_id, one.object_id) == (two.tenant_id, two.object_id)


# ---------- parser: refusals ----------


def test_missing_header_is_refused_and_flagged_as_missing():
    for value in (None, ""):
        with pytest.raises(identity.IdentityError) as caught:
            identity.read_identity_from_header(value)
        assert caught.value.missing


def test_bad_base64_is_refused():
    assert refused_reason("!!!not base64!!!") == "header_not_base64"


def test_bad_json_is_refused():
    assert refused_reason(base64.b64encode(b"{not json").decode()) == "header_not_json"


def test_invalid_utf8_is_refused():
    assert refused_reason(base64.b64encode(b"\xff\xfe\x00").decode()) == "header_not_json"


@pytest.mark.parametrize("body", [b"[]", b"42", b'"text"', b"null"])
def test_json_that_is_not_an_object_is_refused(body):
    assert refused_reason(base64.b64encode(body).decode()) == "header_wrong_shape"


@pytest.mark.parametrize(
    "claims",
    [
        None,
        "claims",
        {"typ": "tid", "val": TENANT_A},
        ["tid"],
        [{"typ": "tid"}],
        [{"val": TENANT_A}],
        [{"typ": "tid", "val": 5}],
        [{"typ": 5, "val": TENANT_A}],
        [{"typ": "tid", "val": None}],
    ],
)
def test_wrong_claims_shapes_are_refused(claims):
    principal = {"auth_typ": "aad", "claims": claims}
    assert refused_reason(encode(principal)) == "claims_wrong_shape"


def test_missing_claims_list_is_refused():
    assert refused_reason(encode({"auth_typ": "aad"})) == "claims_wrong_shape"


def test_non_text_auth_type_is_refused():
    principal = principal_with(("tid", TENANT_A), ("oid", OBJECT_A))
    principal["auth_typ"] = 7
    assert refused_reason(encode(principal)) == "header_wrong_shape"


def test_missing_tenant_is_refused():
    assert refused_reason(encode(principal_with(("oid", OBJECT_A)))) == "tenant_missing"


def test_missing_object_id_is_refused():
    assert refused_reason(encode(principal_with(("tid", TENANT_A)))) == "object_missing"


def test_empty_claims_list_is_refused():
    assert refused_reason(encode(principal_with())) == "tenant_missing"


def test_conflicting_duplicate_tenant_is_refused():
    header = encode(principal_with(("tid", TENANT_A), (TENANT_LONG, TENANT_B), ("oid", OBJECT_A)))
    assert refused_reason(header) == "tenant_conflict"


def test_conflicting_duplicate_object_id_is_refused():
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("oid", OBJECT_B)))
    assert refused_reason(header) == "object_conflict"


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-uuid",
        "",
        TENANT_A.replace("-", ""),
        "{" + TENANT_A + "}",
        "urn:uuid:" + TENANT_A,
        TENANT_A + "\n",
        " " + TENANT_A,
        TENANT_A[:-1],
        TENANT_A + "0",
        "a41d7e90-2c68-4f35-b8d1-5e0c93f27a6g",
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_non_uuid_tenant_values_are_refused(bad):
    header = encode(principal_with(("tid", bad), ("oid", OBJECT_A)))
    assert refused_reason(header) == "tenant_not_uuid"


def test_non_uuid_object_value_is_refused():
    header = encode(principal_with(("tid", TENANT_A), ("oid", "not-a-uuid")))
    assert refused_reason(header) == "object_not_uuid"


def test_oversize_header_is_refused_before_decoding():
    header = "A" * (identity.MAX_HEADER_CHARS + 1)
    assert refused_reason(header) == "header_too_big"


def test_header_just_under_the_limit_is_still_read():
    padding = [("filler", "x" * 100)] * 150
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), *padding))
    assert len(header) < identity.MAX_HEADER_CHARS
    assert identity.read_identity_from_header(header).tenant_id == TENANT_A


def test_too_many_claims_are_refused():
    many = [("filler", "1")] * (identity.MAX_CLAIMS + 1)
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), *many))
    assert refused_reason(header) == "claims_wrong_shape"


def test_a_required_claim_is_what_decides_not_the_order_of_claims():
    principal = copy.deepcopy(synthetic())
    principal["claims"].reverse()
    assert identity.read_identity_from_header(encode(principal)).tenant_id == TENANT_A


# ---------- tenant allow-list ----------


def test_empty_or_unset_allow_list_allows_nobody(monkeypatch):
    assert identity.tenant_is_allowed(TENANT_A) is False
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", "")
    assert identity.tenant_is_allowed(TENANT_A) is False
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", " , ,, ")
    assert identity.tenant_is_allowed(TENANT_A) is False


def test_listed_tenant_is_allowed_and_others_are_not(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", TENANT_A)
    assert identity.tenant_is_allowed(TENANT_A) is True
    assert identity.tenant_is_allowed(TENANT_B) is False


def test_allow_list_is_comma_separated_and_whitespace_tolerant(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", "  " + TENANT_A + " ,\t" + TENANT_B + "  ,")
    assert identity.tenant_is_allowed(TENANT_A) is True
    assert identity.tenant_is_allowed(TENANT_B) is True


def test_allow_list_ignores_case_in_both_directions(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", TENANT_A.upper())
    assert identity.tenant_is_allowed(TENANT_A) is True
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", TENANT_A)
    assert identity.tenant_is_allowed(TENANT_A.upper()) is True


def test_allow_list_needs_a_whole_match_not_a_part(monkeypatch):
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", TENANT_A)
    assert identity.tenant_is_allowed(TENANT_A[:8]) is False
    assert identity.tenant_is_allowed(TENANT_A + "0") is False


def test_allow_list_is_never_logged_or_shown(monkeypatch, caplog):
    client = client_for(monkeypatch, PORTAL_ALLOWED_TENANTS=TENANT_B)
    with caplog.at_level("DEBUG"):
        reply = client.get("/", headers={identity.PRINCIPAL_HEADER: good_header()})
    assert TENANT_B not in reply.text
    assert TENANT_B not in caplog.text


# ---------- local shim and its guard ----------

SHIM_TWO_USERS = (
    "customer_a=" + TENANT_A + ":" + OBJECT_A + ":Alex;"
    "customer_b=" + TENANT_B + ":" + OBJECT_B + ":Bo;"
)


def test_shim_serves_the_identity_when_env_is_local(monkeypatch):
    client = client_for(monkeypatch, ENV="local", PORTAL_LOCAL_IDENTITY=TENANT_A + ":" + OBJECT_A + ":Alex")
    reply = client.get("/")
    assert reply.status_code == 200
    assert "Alex" in reply.text


def test_shim_switches_between_invented_users_with_a_cookie(monkeypatch):
    client = client_for(monkeypatch, ENV="local", PORTAL_LOCAL_IDENTITY=SHIM_TWO_USERS)
    assert "Alex" in client.get("/").text
    switched = client.get("/local/switch/customer_b", follow_redirects=False)
    assert switched.status_code == 303
    assert "Bo" in client.get("/").text
    assert client.get("/local/switch/nobody", follow_redirects=False).status_code == 404


def test_shim_ignores_an_unknown_cookie_label(monkeypatch):
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", SHIM_TWO_USERS)
    who = identity.who_is_calling({}, {identity.LOCAL_COOKIE: "made_up"})
    assert who.first_name == "Alex"


def test_app_refuses_to_start_when_shim_is_on_and_website_site_name_is_set(monkeypatch):
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", TENANT_A + ":" + OBJECT_A + ":Alex")
    monkeypatch.setenv("WEBSITE_SITE_NAME", "some-site")
    with pytest.raises(RuntimeError):
        create_app()


def test_app_starts_with_website_site_name_when_there_is_no_shim(monkeypatch):
    monkeypatch.setenv("WEBSITE_SITE_NAME", "some-site")
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", TENANT_A + ":" + OBJECT_A + ":Alex")
    create_app()


@pytest.mark.parametrize("env", ["test", "prod", "", "LOCAL", "local "])
def test_shim_is_ignored_entirely_outside_env_local(monkeypatch, env):
    client = client_for(monkeypatch, ENV=env, PORTAL_LOCAL_IDENTITY=TENANT_A + ":" + OBJECT_A + ":Alex")
    assert identity.shim_is_enabled() is False
    assert client.get("/").status_code == 401
    assert client.get("/local/switch/user1", follow_redirects=False).status_code == 404


def test_shim_does_not_override_the_real_header_outside_local(monkeypatch):
    client = client_for(monkeypatch, ENV="test", PORTAL_LOCAL_IDENTITY=SHIM_TWO_USERS)
    header = encode(principal_with(("tid", TENANT_B), ("oid", OBJECT_B), ("given_name", "Header")))
    reply = client.get("/", headers={identity.PRINCIPAL_HEADER: header})
    assert "Header" in reply.text
    assert "Alex" not in reply.text


@pytest.mark.parametrize(
    "setting",
    ["nonsense", TENANT_A + ":" + OBJECT_A, "x:y:z", TENANT_A + ":not-a-uuid:Alex", "Bad Label=" + TENANT_A + ":" + OBJECT_A + ":Alex"],
)
def test_badly_written_shim_setting_stops_the_app_starting(monkeypatch, setting):
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("PORTAL_LOCAL_IDENTITY", setting)
    with pytest.raises(RuntimeError, match="PORTAL_LOCAL_IDENTITY"):
        create_app()


# ---------- the bare sign-in app (experiment mode) ----------


def test_healthz_needs_no_sign_in(monkeypatch):
    client = client_for(monkeypatch)
    reply = client.get("/healthz")
    assert reply.status_code == 200
    assert reply.json() == {"status": "ok"}


def test_healthz_with_a_trailing_slash_does_not_redirect(monkeypatch):
    reply = client_for(monkeypatch).get("/healthz/", follow_redirects=False)
    assert reply.status_code == 200


def test_home_without_a_header_is_401(monkeypatch):
    reply = client_for(monkeypatch).get("/")
    assert reply.status_code == 401
    assert reply.headers["cache-control"] == "private, no-store"


def test_home_with_a_garbled_header_is_403_with_no_detail(monkeypatch):
    reply = client_for(monkeypatch).get("/", headers={identity.PRINCIPAL_HEADER: "garbage!!"})
    assert reply.status_code == 403
    assert "base64" not in reply.text.lower()


def test_home_shows_the_parsed_identity_with_no_store(monkeypatch):
    client = client_for(monkeypatch, PORTAL_ALLOWED_TENANTS=TENANT_A)
    reply = client.get("/", headers={identity.PRINCIPAL_HEADER: encode(synthetic())})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "private, no-store"
    assert "Morgan" in reply.text
    assert identity.mask_object_id(OBJECT_A) in reply.text
    assert "yes" in reply.text


def test_home_says_no_for_a_tenant_not_on_the_list(monkeypatch):
    client = client_for(monkeypatch, PORTAL_ALLOWED_TENANTS=TENANT_B)
    reply = client.get("/", headers={identity.PRINCIPAL_HEADER: encode(synthetic())})
    assert reply.status_code == 200
    assert "<th>Tenant allowed</th><td>no</td>" in reply.text


def test_home_never_shows_full_ids_or_email(monkeypatch):
    client = client_for(monkeypatch, PORTAL_ALLOWED_TENANTS=TENANT_A, PORTAL_EXPERIMENT="1")
    reply = client.get("/", headers={identity.PRINCIPAL_HEADER: encode(synthetic())})
    for secret in (TENANT_A, OBJECT_A, "example.invalid", "Example"):
        assert secret not in reply.text


def test_home_escapes_a_hostile_first_name(monkeypatch):
    header = encode(principal_with(("tid", TENANT_A), ("oid", OBJECT_A), ("given_name", "<script>x</script>")))
    reply = client_for(monkeypatch).get("/", headers={identity.PRINCIPAL_HEADER: header})
    assert "<script>" not in reply.text


def test_claim_types_are_shown_only_in_experiment_mode_and_never_their_values(monkeypatch):
    header = {identity.PRINCIPAL_HEADER: encode(synthetic())}
    plain = client_for(monkeypatch, PORTAL_EXPERIMENT="0").get("/", headers=header)
    assert "Claim types" not in plain.text
    experiment = client_for(monkeypatch, PORTAL_EXPERIMENT="1").get("/", headers=header)
    assert "Claim types" in experiment.text
    assert TENANT_LONG in experiment.text
    assert "pwd" not in experiment.text


def test_raw_principal_route_exists_only_in_experiment_mode(monkeypatch):
    header = {identity.PRINCIPAL_HEADER: good_header()}
    assert client_for(monkeypatch, PORTAL_EXPERIMENT="0").get("/experiment/principal", headers=header).status_code == 404
    reply = client_for(monkeypatch, PORTAL_EXPERIMENT="1").get("/experiment/principal", headers=header)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "private, no-store"


def test_a_crash_gives_a_generic_500_with_no_detail(monkeypatch):
    web = create_app()

    def explode():
        raise ValueError("secret detail about the database")

    web.add_api_route("/boom", explode, methods=["GET"])
    reply = TestClient(web, raise_server_exceptions=False).get("/boom")
    assert reply.status_code == 500
    assert "secret detail" not in reply.text
    assert "Traceback" not in reply.text
    assert reply.headers["cache-control"] == "private, no-store"


def test_app_is_built_with_debug_off_and_no_api_docs():
    web = create_app()
    assert web.debug is False
    client = TestClient(web)
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


# ---------- the redaction helper ----------


def load_redactor():
    spec = importlib.util.spec_from_file_location("redact_principal", ROOT / "infra" / "redact_principal.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_redaction_removes_names_emails_ids_and_opaque_values_but_keeps_structure():
    real_looking = {
        "auth_typ": "aad",
        "name_typ": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
        "role_typ": "roles",
        "claims": [
            {"typ": "iss", "val": "https://login.microsoftonline.com/" + TENANT_B + "/v2.0"},
            {"typ": "aud", "val": OBJECT_B},
            {"typ": "name", "val": "Pat Realname"},
            {"typ": "preferred_username", "val": "pat.realname@contoso.example"},
            {"typ": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname", "val": "Pat"},
            {"typ": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier", "val": "OpaqueSubject123"},
            {"typ": "ipaddr", "val": "203.0.113.9"},
            {"typ": TENANT_LONG, "val": TENANT_B},
            {"typ": OBJECT_LONG, "val": OBJECT_B},
            {"typ": "ver", "val": "2.0"},
        ],
    }
    redactor = load_redactor()
    result, _ = redactor.redact_principal(real_looking)
    text = json.dumps(result)
    for leaked in (TENANT_B, OBJECT_B, "Realname", "Pat", "contoso", "OpaqueSubject123", "203.0.113.9"):
        assert leaked not in text
    assert [claim["typ"] for claim in result["claims"]] == [claim["typ"] for claim in real_looking["claims"]]
    who = identity.read_identity_from_header(encode(result))
    assert who.tenant_id != TENANT_B and who.object_id != OBJECT_B
    assert who.first_name == "Sam"


def test_redaction_maps_the_same_real_id_to_the_same_invented_id():
    redactor = load_redactor()
    claims = [{"typ": "a", "val": TENANT_B}, {"typ": "b", "val": "x/" + TENANT_B + "/y"}]
    result, _ = redactor.redact_principal({"claims": claims})
    first = result["claims"][0]["val"]
    assert first != TENANT_B
    assert result["claims"][1]["val"] == "x/" + first + "/y"


def test_redaction_accepts_the_base64_header_too():
    redactor = load_redactor()
    assert redactor.load_principal(encode(synthetic()))["auth_typ"] == "aad"


@pytest.mark.parametrize("depth", [24, 10000])
def test_nested_sign_in_header_uses_the_same_403_page(monkeypatch, depth):
    client = client_for(monkeypatch, PORTAL_EXPERIMENT="0")
    nested = b"[" * depth + b"0" + b"]" * depth
    valid = json.dumps(synthetic()).encode()
    raw = valid[:-1] + b', "extra":' + nested + b"}"
    header = base64.b64encode(raw).decode()
    assert len(header) < identity.MAX_HEADER_CHARS
    refused = client.get("/", headers={identity.PRINCIPAL_HEADER: "garbage!!"})
    reply = client.get("/", headers={identity.PRINCIPAL_HEADER: header})
    assert (reply.status_code, reply.content) == (403, refused.content)
