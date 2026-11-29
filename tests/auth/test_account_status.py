# Exercises disabled accounts at the database and HTTP boundaries.
# Pytest runs these against synthetic identities in its disposable database.
# Without them a disabled session could still reach protected data or receive a new cookie.
import uuid

from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from tests.auth.test_owner_auth import owner_setup, sign_in
from tests.conftest import as_ops
from tests.web.test_request_flow import header_for


def test_status(monkeypatch, owner_conn, customers):
    tenant, obj = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv("PORTAL_ALLOWED_TENANTS", str(tenant))
    monkeypatch.delenv("PORTAL_LOCAL_IDENTITY", raising=False)
    client = TestClient(create_app(), raise_server_exceptions=False)
    headers = header_for(tenant, obj, "Alex")
    assert client.get("/me", headers=headers).status_code == 200
    with as_ops(owner_conn):
        row = owner_conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [obj]).fetchone()
        user_id = row["user_id"]
        db.assign_user_to_customer(owner_conn, user_id, customers["A"])
        assert db.set_user_disabled(owner_conn, user_id, True)
        db.insert_audit(owner_conn, "account state", "account disabled", "/admin/users/{user_id}", tenant, obj, target_id=user_id)
        assert not db.set_user_disabled(owner_conn, user_id, True)
    for path in ("/", "/orders", "/admin", "/me", "/me/photo"):
        assert client.get(path, headers=headers).status_code == 403
    assert client.post("/switch", headers={**headers, "Origin": "http://testserver"}, data={}).status_code == 403
    assert "Alex" not in client.get("/privacy", headers=headers).text
    assert "Alex" not in client.get("/does-not-exist", headers=headers).text
    with as_ops(owner_conn):
        assert db.set_user_disabled(owner_conn, user_id, False)
        assert not db.set_user_disabled(owner_conn, user_id, False)
        assert not db.set_user_disabled(owner_conn, uuid.uuid4(), True)
    assert client.get("/me", headers=headers).status_code == 200


def test_disabled_password_account_rejects_login_and_existing_session(owner_setup, owner_conn):
    client, config, password = owner_setup
    assert sign_in(client, config, password).status_code == 303
    assert client.get("/me").status_code == 200
    with as_ops(owner_conn):
        user_id = owner_conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [config["object_id"]]).fetchone()["user_id"]
        assert db.set_user_disabled(owner_conn, user_id, True)
    assert client.get("/me").status_code == 403
    response = sign_in(client, config, password)
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
