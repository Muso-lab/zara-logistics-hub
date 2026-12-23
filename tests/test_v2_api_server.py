import json
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import src.firestore_sync as fs_sync
import src.v2_api_server as api_srv


def _mock_token_verifier(monkeypatch, role_by_token):
    def fake_verify(token, allowed_roles=("admin", "ufficio"), timeout=12):
        if token not in role_by_token:
            raise ValueError("Invalid token")
        info = role_by_token[token]
        if allowed_roles and info["role"] not in allowed_roles:
            raise PermissionError(f"Role '{info['role']}' not authorized")
        return {**info, "id_token": token}

    monkeypatch.setattr(api_srv, "verify_firebase_id_token", fake_verify)


def test_health_and_auth_rbac(monkeypatch):
    client = TestClient(api_srv.app)

    r_health = client.get("/api/v2/health")
    assert r_health.status_code == 200
    assert r_health.json()["service"] == "zara-import-api"

    # Missing Bearer header -> 401
    r_noauth = client.get("/api/v2/status")
    assert r_noauth.status_code == 401

    _mock_token_verifier(
        monkeypatch,
        {
            "tok-banchina": {"uid": "u1", "email": "banchina@zara.lacchi.local", "role": "banchina", "label": "Banchina"},
            "tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"},
        },
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)
    monkeypatch.setattr(api_srv, "get_extranet_credentials", lambda: ("ext_user", "ext_pass"))
    monkeypatch.setattr(
        api_srv,
        "get_stores_df",
        lambda: pd.DataFrame([{"store_id": "3680", "store_name": "P.DI ROMA", "scorporo_profumi": "SI"}]),
    )

    # Disallowed role -> 403
    r_banchina = client.get("/api/v2/status", headers={"Authorization": "Bearer tok-banchina"})
    assert r_banchina.status_code == 403

    # Allowed role -> 200
    r_ufficio = client.get("/api/v2/status", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_ufficio.status_code == 200
    body = r_ufficio.json()
    assert body["actor"]["role"] == "ufficio"
    assert body["extranet_user"] == "ext_user"
    assert body["perfume_stores"] == [{"store_id": "3680", "store_name": "P.DI ROMA"}]


def test_fetch_perfumes_and_credentials_rbac(monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {
            "tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"},
            "tok-admin": {"uid": "u3", "email": "admin@zara.lacchi.local", "role": "admin", "label": "Admin"},
        },
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)

    import src.perfume_inbox as perfume_mod

    monkeypatch.setattr(
        perfume_mod,
        "fetch_latest_perfumes_from_email",
        lambda: {"status": "ok", "subject": "Profumi W50", "perfumes": {"3680": 120}},
    )

    r_perf = client.post("/api/v2/perfumes/fetch-email", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_perf.status_code == 200
    assert r_perf.json()["perfumes"]["3680"] == 120

    saved_creds = {}
    fs_creds = {}
    monkeypatch.setattr(api_srv, "set_extranet_credentials", lambda u, p: saved_creds.update({"u": u, "p": p}))
    monkeypatch.setattr(
        api_srv,
        "push_extranet_credentials_to_firestore",
        lambda u, p, id_token=None, updated_by="admin": fs_creds.update({"u": u, "p": p, "tok": id_token}) or {"status": "ok"},
    )

    # Ufficio cannot update credentials -> 403
    r_u_cred = client.put(
        "/api/v2/extranet/credentials",
        headers={"Authorization": "Bearer tok-ufficio"},
        json={"username": "u", "password": "p"},
    )
    assert r_u_cred.status_code == 403

    # Admin can update credentials -> 200
    r_a_cred = client.put(
        "/api/v2/extranet/credentials",
        headers={"Authorization": "Bearer tok-admin"},
        json={"username": "new_ext", "password": "secret"},
    )
    assert r_a_cred.status_code == 200
    assert saved_creds == {"u": "new_ext", "p": "secret"}
    assert fs_creds == {"u": "new_ext", "p": "secret", "tok": "tok-admin"}


def test_upload_sse_and_file_download(tmp_path, monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {"tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"}},
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)
    monkeypatch.setattr(api_srv, "OUTPUT_DIR", tmp_path)

    run_dir = tmp_path / "run_55_2026-12-10"
    run_dir.mkdir(parents=True)
    sintesi_path = run_dir / "Sintesi_Operativa.xlsx"
    sintesi_path.write_bytes(b"PK-FAKE-XLSX")

    captured_kwargs = {}

    def fake_run_pipeline(**kwargs):
        captured_kwargs.update(kwargs)
        return {
            "run_id": 55,
            "run_date": kwargs["run_date"],
            "cycle_type": kwargs["cycle_type"],
            "totals": {"total_bultos": 500, "total_volume": 42.5, "total_weight": 7500, "total_pedane": 23},
            "exported_files": {"sintesi": sintesi_path},
            "gcs_upload": {"status": "ok", "uploaded_count": 4},
            "firestore_sync": {"status": "ok", "bolle_upserted": 12, "bolle_protected_spuntato": 1},
            "new_stores_alert": [],
        }

    monkeypatch.setattr(api_srv, "run_pipeline", fake_run_pipeline)

    resp = client.post(
        "/api/v2/import/upload",
        headers={"Authorization": "Bearer tok-ufficio"},
        data={
            "run_date": "2026-12-10",
            "cycle_type": "GIOV-DOM",
            "notes": "Test upload SSE",
            "perfume_corrections_json": json.dumps({"3680": 50}),
            "send_email": "false",
        },
        files=[("files", ("TOTAL.xls", b"dummy-xls-bytes", "application/vnd.ms-excel"))],
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]

    # Parse SSE frames
    events = []
    for block in resp.text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev_type = None
        ev_data = None
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_type = line[6:].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[5:].strip())
        if ev_type:
            events.append((ev_type, ev_data))

    assert any(ev == "progress" for ev, _ in events)
    done_events = [d for ev, d in events if ev == "done"]
    assert len(done_events) == 1
    done_payload = done_events[0]
    assert done_payload["run_id"] == 55
    assert done_payload["available_files"] == ["sintesi"]
    assert done_payload["totals"]["total_bultos"] == 500
    assert captured_kwargs["firestore_id_token"] == "tok-ufficio"
    assert captured_kwargs["perfume_corrections"] == {"3680": 50.0}

    # Valid file download
    r_dl = client.get("/api/v2/runs/55/files/sintesi", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_dl.status_code == 200
    assert r_dl.content == b"PK-FAKE-XLSX"

    # Invalid file key -> 400
    r_bad = client.get("/api/v2/runs/55/files/unknown_key", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_bad.status_code == 400


def test_sync_with_explicit_id_token_skips_password_signin(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")
    monkeypatch.delenv("FIREBASE_V2_SYNC_EMAIL", raising=False)
    monkeypatch.delenv("FIREBASE_V2_SYNC_PASSWORD", raising=False)

    def fail_signin(*args, **kwargs):
        raise AssertionError("_sign_in_firebase must not be called when id_token is supplied")

    monkeypatch.setattr(fs_sync, "_sign_in_firebase", fail_signin)
    monkeypatch.setattr(
        fs_sync,
        "_load_local_run_snapshot",
        lambda **kwargs: (
            {"id": 88, "run_date": "2026-12-10", "cycle_type": "LUN-MER"},
            {},
            {},
            ["2026-12-11"],
        ),
    )
    monkeypatch.setattr(fs_sync, "_fs_get_doc", lambda *args, **kwargs: None)
    monkeypatch.setattr(fs_sync, "_fs_query_bolle_by_dates", lambda *args, **kwargs: {})
    seen_tokens = []
    monkeypatch.setattr(
        fs_sync,
        "_fs_patch_doc",
        lambda base, tok, *args, **kwargs: seen_tokens.append(tok) or {},
    )

    res = fs_sync.sync_run_to_firestore(run_id=88, id_token="caller-id-token")
    assert res["status"] == "ok"
    assert res["run_id"] == 88
    assert seen_tokens == ["caller-id-token", "caller-id-token"]


def test_email_config_get_and_put_admin_only(monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {
            "tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"},
            "tok-admin": {"uid": "u3", "email": "admin@zara.lacchi.local", "role": "admin", "label": "Admin"},
        },
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)

    state = {
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "smtp_user": "traffico@lacchi.com",
        "smtp_password": "initial-existing-password",
        "default_to": "a@lacchi.com",
        "default_cc": "b@lacchi.com",
        "sender_name": "Logistica Zara Hub",
    }
    monkeypatch.setattr(api_srv, "get_email_config", lambda: dict(state))
    monkeypatch.setattr(api_srv, "save_email_config", lambda new_cfg: state.update(new_cfg))
    monkeypatch.setattr(
        api_srv,
        "push_email_config_to_firestore",
        lambda new_cfg, id_token=None, updated_by="admin": {"status": "ok"},
    )

    import src.perfume_inbox as perfume_mod
    imap_saved = {}
    monkeypatch.setattr(perfume_mod, "save_perfume_inbox_config", lambda d: imap_saved.update(d) or d)

    # Ufficio blocked (403)
    assert client.get("/api/v2/email/config", headers={"Authorization": "Bearer tok-ufficio"}).status_code == 403
    assert client.put("/api/v2/email/config", headers={"Authorization": "Bearer tok-ufficio"}, json={}).status_code == 403

    # Admin GET never leaks password
    r_get = client.get("/api/v2/email/config", headers={"Authorization": "Bearer tok-admin"})
    assert r_get.status_code == 200
    assert "smtp_password" not in r_get.json()
    assert r_get.json()["has_password"] is True
    assert r_get.json()["smtp_user"] == "traffico@lacchi.com"

    # Admin PUT updates password & syncs IMAP
    r_put1 = client.put(
        "/api/v2/email/config",
        headers={"Authorization": "Bearer tok-admin"},
        json={"smtp_password": "new-app-password-xyz", "default_to": "new@lacchi.com"},
    )
    assert r_put1.status_code == 200
    assert r_put1.json()["cloud_sync_ok"] is True
    assert state["smtp_password"] == "new-app-password-xyz"
    assert state["default_to"] == "new@lacchi.com"
    assert imap_saved["imap_password"] == "new-app-password-xyz"

    # Blank password keeps existing password
    r_put2 = client.put(
        "/api/v2/email/config",
        headers={"Authorization": "Bearer tok-admin"},
        json={"smtp_password": "   ", "default_cc": "cc@lacchi.com"},
    )
    assert r_put2.status_code == 200
    assert state["smtp_password"] == "new-app-password-xyz"
    assert state["default_cc"] == "cc@lacchi.com"


def test_email_test_delete_run_and_planner_endpoints(tmp_path, monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {
            "tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"},
            "tok-admin": {"uid": "u3", "email": "admin@zara.lacchi.local", "role": "admin", "label": "Admin"},
        },
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)
    monkeypatch.setattr(api_srv, "OUTPUT_DIR", tmp_path)

    # 1. Test Email (admin only)
    monkeypatch.setattr(api_srv, "get_email_config", lambda: {"smtp_host": "smtp.gmail.com", "smtp_port": 587})
    monkeypatch.setattr(api_srv, "send_test_email", lambda rcpt, smtp_config=None: (True, f"Sent to {rcpt}"))
    assert client.post("/api/v2/email/test", headers={"Authorization": "Bearer tok-ufficio"}, json={"recipient": "a@b.it"}).status_code == 403
    r_test = client.post("/api/v2/email/test", headers={"Authorization": "Bearer tok-admin"}, json={"recipient": "a@b.it"})
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is True

    # 2. Delete Run (admin only)
    del_calls = []
    monkeypatch.setattr(api_srv, "delete_run_from_firestore", lambda rid, id_token=None: del_calls.append((rid, id_token)) or {"status": "ok"})
    monkeypatch.setattr(api_srv, "delete_run", lambda rid: del_calls.append(("sqlite", rid)))
    assert client.delete("/api/v2/runs/9", headers={"Authorization": "Bearer tok-ufficio"}).status_code == 403
    r_del = client.delete("/api/v2/runs/9", headers={"Authorization": "Bearer tok-admin"})
    assert r_del.status_code == 200
    assert (9, "tok-admin") in del_calls
    assert ("sqlite", 9) in del_calls

    # 3. Planner Compare & Export Excel
    monkeypatch.setattr(
        api_srv,
        "fetch_bolle_from_firestore",
        lambda dates, id_token=None: [
            {
                "id_store": "3534",
                "punto_vendita": "ZARA",
                "tipo_cons": "STD",
                "data_consegna": "2026-12-12",
                "colli_abbigl": 100,
                "colli_calzat": 10,
                "colli_ecom": 2,
                "colli_others": 3,
                "colli_vario": 0,
                "prev_abbigl": 95,
                "prev_calzat": 10,
                "prev_ecom": 2,
                "prev_others": 3,
                "prev_totale": 110,
                "stringa": "",
            }
        ],
    )
    monkeypatch.setattr(api_srv, "get_run_details", lambda rid: {"planning_results": pd.DataFrame()})
    monkeypatch.setattr(
        api_srv,
        "get_stores_df",
        lambda: pd.DataFrame([{"store_id": "3534", "giro": "ZA14", "sdoppiamento_b9": "NO"}]),
    )

    fake_planner_df = pd.DataFrame(
        [
            {
                "store_code": "3534",
                "store_name": "ROMA EST",
                "brand": "ZARA",
                "delivery_day": "2026-12-12",
                "total_planned_crts": 110.0,
                "total_received_crts": 115.0,
                "planned_textile": 95.0,
                "received_textile": 100.0,
                "planned_shoes": 10.0,
                "received_shoes": 10.0,
                "planned_others": 3.0,
                "received_others": 3.0,
                "planned_ecom": 2.0,
                "received_ecom": 2.0,
                "intershops": "",
            }
        ]
    )
    monkeypatch.setattr(api_srv, "compute_planning_roma", lambda df_p, df_a, df_stores=None: fake_planner_df.copy())

    r_cmp = client.post(
        "/api/v2/planner/compare",
        headers={"Authorization": "Bearer tok-ufficio"},
        json={"run_id": 9, "run_date": "2026-12-07", "dates": ["2026-12-12"]},
    )
    assert r_cmp.status_code == 200
    cmp_body = r_cmp.json()
    assert cmp_body["run_date"] == "2026-12-07"
    assert cmp_body["totals"]["tot_plan"] == 110.0
    assert cmp_body["totals"]["tot_rec"] == 115.0
    assert cmp_body["totals"]["delta_tot"] == 5.0
    assert cmp_body["rows"][0]["delta_crts"] == 5.0

    captured_export_dates = []

    def fake_export_planner(df_planner, output_path, template_path=None, delivery_date=None, df_stores=None):
        captured_export_dates.append(delivery_date)
        Path(output_path).write_bytes(b"PK-FAKE-PLANNER-XLSX")
        return Path(output_path)

    monkeypatch.setattr(api_srv, "export_planner_roma", fake_export_planner)
    r_xls = client.post(
        "/api/v2/planner/export-excel",
        headers={"Authorization": "Bearer tok-ufficio", "Origin": "https://zara-hub-lacchi.web.app"},
        json={"run_id": 9, "run_date": "2026-12-07", "dates": ["2026-12-12"]},
    )
    assert r_xls.status_code == 200
    assert r_xls.content == b"PK-FAKE-PLANNER-XLSX"
    assert "Planning_ITX_RM_07-12-2026.xlsx" in r_xls.headers.get("content-disposition", "")
    assert "Content-Disposition" in r_xls.headers.get("access-control-expose-headers", "")
    assert captured_export_dates == ["2026-12-12"]

    monkeypatch.setattr(api_srv, "create_tms_xml_zip_bytes", lambda recs: b"PK-FAKE-XML-ZIP")
    r_zip = client.post(
        "/api/v2/planner/export-xml-zip",
        headers={"Authorization": "Bearer tok-ufficio", "Origin": "https://zara-hub-lacchi.web.app"},
        json={"run_id": 9, "run_date": "2026-12-07", "dates": ["2026-12-12"]},
    )
    assert r_zip.status_code == 200
    assert r_zip.content == b"PK-FAKE-XML-ZIP"
    assert "TMS_XML_Ciclo_07-12-2026.zip" in r_zip.headers.get("content-disposition", "")


def test_upload_dry_run_simulation_and_planner_lavorazione(tmp_path, monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {"tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"}},
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)
    monkeypatch.setattr(api_srv, "OUTPUT_DIR", tmp_path)

    sim_id = "sim_20261222_120000_000001"
    sim_dir = tmp_path / sim_id
    sim_dir.mkdir(parents=True)
    sim_sintesi = sim_dir / "Sintesi_Operativa.xlsx"
    sim_sintesi.write_bytes(b"PK-SIM-XLSX")

    captured = {}

    def fake_run_pipeline(**kwargs):
        captured.update(kwargs)
        df_spunta = pd.DataFrame(
            [
                {
                    "is_store": True,
                    "is_barra9": 0,
                    "giro": "ZA4",
                    "store_code": "3680",
                    "brand": "ZARA",
                    "store_name": "ROM-P.DI ROMA",
                    "mc": 20.0,
                    "pedane": 11,
                    "textile_attesi": 180,
                    "shoes_attesi": 20,
                    "ecom_attesi": 10,
                    "other_attesi": 10,
                    "is_new": False,
                },
                {
                    "is_store": True,
                    "is_barra9": 1,
                    "giro": "ZA4",
                    "store_code": "3680B",
                    "brand": "ZARA",
                    "store_name": "ROM-P.DI ROMA",
                    "mc": 8.5,
                    "pedane": 7,
                    "textile_attesi": 0,
                    "shoes_attesi": 0,
                    "ecom_attesi": 0,
                    "other_attesi": 0,
                    "is_new": False,
                },
            ]
        )
        return {
            "run_id": 0,
            "dry_run": True,
            "sim_id": sim_id,
            "run_date": kwargs["run_date"],
            "cycle_type": kwargs["cycle_type"],
            "totals": {"total_bultos": 220, "total_volume": 28.5, "total_weight": 3100, "total_pedane": 18},
            "df_spunta": df_spunta,
            "exported_files": {"sintesi": sim_sintesi},
            "gcs_upload": {"status": "simulation", "uploaded_count": 0},
            "firestore_sync": {"status": "simulation"},
            "new_stores_alert": [],
        }

    def fail_email(*args, **kwargs):
        raise AssertionError("Email must NEVER be sent in dry_run simulation mode")

    monkeypatch.setattr(api_srv, "run_pipeline", fake_run_pipeline)
    monkeypatch.setattr(api_srv, "_send_optional_operativa_email", fail_email)

    resp = client.post(
        "/api/v2/import/upload",
        headers={"Authorization": "Bearer tok-ufficio"},
        data={
            "run_date": "2026-12-22",
            "cycle_type": "LUN-MER",
            "send_email": "true",
            "dry_run": "true",
        },
        files=[("files", ("TOTAL.xls", b"dummy-xls-bytes", "application/vnd.ms-excel"))],
    )
    assert resp.status_code == 200
    assert captured["dry_run"] is True

    events = []
    for block in resp.text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev_type = None
        ev_data = None
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_type = line[6:].strip()
            elif line.startswith("data:"):
                ev_data = json.loads(line[5:].strip())
        if ev_type:
            events.append((ev_type, ev_data))

    done_payload = next(d for ev, d in events if ev == "done")
    assert done_payload["dry_run"] is True
    assert done_payload["sim_id"] == sim_id
    assert done_payload["run_id"] == 0
    assert done_payload["available_files"] == ["sintesi"]
    assert done_payload["giro_summary"][0]["giro"] == "ZA4"
    assert done_payload["giro_summary"][0]["stores_count"] == 1
    assert done_payload["giro_summary"][0]["mc"] == 28.5
    assert len(done_payload["store_rows"]) == 2

    # Download simulation preview file
    r_dl = client.get(f"/api/v2/simulations/{sim_id}/files/sintesi", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_dl.status_code == 200
    assert r_dl.content == b"PK-SIM-XLSX"

    # Reject invalid sim_id (traversal / bad format)
    r_bad_sim = client.get("/api/v2/simulations/not_valid_id/files/sintesi", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_bad_sim.status_code == 400

    # Planner compare treats lavorazione store (3680) as 100% compliant
    monkeypatch.setattr(
        api_srv,
        "fetch_bolle_from_firestore",
        lambda dates, id_token=None: [
            {
                "id_store": "3680",
                "punto_vendita": "ZARA",
                "tipo_cons": "STD",
                "data_consegna": "2026-12-20",
                "colli_abbigl": 70,
                "colli_calzat": 5,
                "colli_ecom": 4,
                "colli_others": 0,
                "colli_vario": 0,
                "prev_abbigl": 200,
                "prev_calzat": 15,
                "prev_ecom": 5,
                "prev_others": 0,
                "prev_totale": 220,
                "stringa": "",
            }
        ],
    )
    monkeypatch.setattr(api_srv, "get_run_details", lambda rid: {"planning_results": pd.DataFrame()})
    monkeypatch.setattr(
        api_srv,
        "get_stores_df",
        lambda: pd.DataFrame(
            [{"store_id": "3680", "giro": "ZA4", "sdoppiamento_b9": "SI", "lavorazione": "SI TESSILE"}]
        ),
    )
    fake_lav_df = pd.DataFrame(
        [
            {
                "store_code": "3680",
                "store_name": "ROM-P.DI ROMA",
                "brand": "ZARA",
                "delivery_day": "2026-12-20",
                "total_planned_crts": 220.0,
                "total_received_crts": 79.0,
                "planned_textile": 200.0,
                "received_textile": 70.0,
                "planned_shoes": 15.0,
                "received_shoes": 5.0,
                "planned_others": 0.0,
                "received_others": 0.0,
                "planned_ecom": 5.0,
                "received_ecom": 4.0,
                "intershops": "",
            }
        ]
    )
    monkeypatch.setattr(api_srv, "compute_planning_roma", lambda df_p, df_a, df_stores=None: fake_lav_df.copy())

    r_cmp = client.post(
        "/api/v2/planner/compare",
        headers={"Authorization": "Bearer tok-ufficio"},
        json={"run_id": 14, "run_date": "2026-12-18", "dates": ["2026-12-20"]},
    )
    assert r_cmp.status_code == 200
    body = r_cmp.json()
    assert body["rows"][0]["is_lavorazione"] is True
    assert body["rows"][0]["total_received_crts"] == 220.0
    assert body["rows"][0]["received_textile"] == 200.0
    assert body["rows"][0]["delta_crts"] == 0.0
    assert body["totals"]["delta_tot"] == 0.0


def test_planner_email_send_and_config_fields(tmp_path, monkeypatch):
    client = TestClient(api_srv.app)
    _mock_token_verifier(
        monkeypatch,
        {
            "tok-banchina": {"uid": "u1", "email": "banchina@zara.lacchi.local", "role": "banchina", "label": "Banchina"},
            "tok-ufficio": {"uid": "u2", "email": "ufficio@zara.lacchi.local", "role": "ufficio", "label": "Ufficio"},
            "tok-admin": {"uid": "u3", "email": "admin@zara.lacchi.local", "role": "admin", "label": "Admin"},
        },
    )
    monkeypatch.setattr(api_srv, "_ensure_db_ready", lambda force_pull=False, id_token=None: None)
    monkeypatch.setattr(api_srv, "OUTPUT_DIR", tmp_path)

    state = {
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "smtp_user": "traffico@lacchi.com",
        "smtp_password": "pw",
        "default_to": "ops@lacchi.com",
        "default_cc": "",
        "planner_to": "",
        "planner_cc": "",
        "planner_auto_enabled": True,
    }
    monkeypatch.setattr(api_srv, "get_email_config", lambda: dict(state))
    monkeypatch.setattr(api_srv, "save_email_config", lambda new_cfg: state.update(new_cfg))
    monkeypatch.setattr(api_srv, "push_email_config_to_firestore", lambda *a, **kw: {"status": "ok"})
    import src.perfume_inbox as perfume_mod
    monkeypatch.setattr(perfume_mod, "save_perfume_inbox_config", lambda d: d)

    # Admin updates planner recipients & toggle
    r_put = client.put(
        "/api/v2/email/config",
        headers={"Authorization": "Bearer tok-admin"},
        json={
            "planner_to": "p1@inditex.com, p2@inditex.com",
            "planner_cc": "cc@lacchi.com",
            "planner_auto_enabled": False,
        },
    )
    assert r_put.status_code == 200
    assert r_put.json()["planner_to"] == "p1@inditex.com, p2@inditex.com"
    assert r_put.json()["planner_cc"] == "cc@lacchi.com"
    assert r_put.json()["planner_auto_enabled"] is False

    # Ufficio can read planner email settings (no secrets)
    r_ps = client.get("/api/v2/planner/email-settings", headers={"Authorization": "Bearer tok-ufficio"})
    assert r_ps.status_code == 200
    assert r_ps.json()["planner_to"] == "p1@inditex.com, p2@inditex.com"
    assert "smtp_password" not in r_ps.json()

    # Banchina blocked
    assert client.post("/api/v2/planner/send-email", headers={"Authorization": "Bearer tok-banchina"}, json={}).status_code == 403

    # Mock planner builder & export
    fake_df = pd.DataFrame(
        [
            {
                "store_code": "3534",
                "store_name": "ROMA EST",
                "brand": "ZARA",
                "delivery_day": "2026-12-23",
                "total_planned_crts": 100.0,
                "total_received_crts": 100.0,
                "delta_crts": 0.0,
                "is_lavorazione": False,
            }
        ]
    )
    monkeypatch.setattr(
        api_srv,
        "_build_planner_dataframe",
        lambda req, tok: (fake_df, pd.DataFrame(), [], "2026-12-23", "sqlite_run", "2026-12-22"),
    )
    monkeypatch.setattr(
        api_srv,
        "export_planner_roma",
        lambda df_planner, output_path, **kw: Path(output_path).write_bytes(b"PK-PLANNER") and Path(output_path),
    )

    # Empty recipients -> 400
    r_empty = client.post(
        "/api/v2/planner/send-email",
        headers={"Authorization": "Bearer tok-ufficio"},
        json={"run_id": 14, "dates": ["2026-12-23"], "to_recipients": "   "},
    )
    assert r_empty.status_code == 400

    # Valid send
    sent = {}

    def fake_send(**kw):
        sent.update(kw)
        return True, "Inviata OK"

    monkeypatch.setattr(api_srv, "send_operativa_email", fake_send)
    r_ok = client.post(
        "/api/v2/planner/send-email",
        headers={"Authorization": "Bearer tok-ufficio"},
        json={"run_id": 14, "run_date": "2026-12-22", "dates": ["2026-12-23", "2026-12-24"], "body_note": "Chiusura OK"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True
    assert r_ok.json()["filename"] == "Planning_ITX_RM_22-12-2026.xlsx"
    assert sent["recipients"] == ["p1@inditex.com", "p2@inditex.com"]
    assert sent["cc_recipients"] == ["cc@lacchi.com"]
    assert "Chiusura OK" in sent["body_text"]


def test_auto_planner_email_cycle_resolution_and_runner(tmp_path, monkeypatch):
    from datetime import date
    import src.auto_planner_email as ape

    # Tuesday 2026-12-22 -> closed GIOV-DOM (Dom 2026-12-20 / Lun 2026-12-21)
    tue = ape.resolve_closed_cycle_for_planner(date(2026, 12, 22))
    assert tue["cycle_type"] == "GIOV-DOM"
    assert tue["date_b0"] == "2026-12-20"
    assert tue["date_b9"] == "2026-12-21"

    # Friday 2026-12-25 -> closed LUN-MER (Mer 2026-12-23 / Gio 2026-12-24)
    fri = ape.resolve_closed_cycle_for_planner(date(2026, 12, 25))
    assert fri["cycle_type"] == "LUN-MER"
    assert fri["date_b0"] == "2026-12-23"
    assert fri["date_b9"] == "2026-12-24"

    monkeypatch.setattr(ape, "init_db", lambda: None)
    monkeypatch.setattr(ape, "init_bolle_tables", lambda: None)
    monkeypatch.setattr(ape, "pull_all_from_firestore", lambda **kw: {"status": "ok"})
    monkeypatch.setattr(ape, "OUTPUT_DIR", tmp_path)

    # Skipped when planner_to is empty
    monkeypatch.setattr(ape, "get_email_config", lambda: {"planner_to": "", "planner_auto_enabled": True})
    out_no_rcpt = ape.execute_auto_planner_email(target_date=date(2026, 12, 22), force=False)
    assert out_no_rcpt["status"] == "skipped"
    assert out_no_rcpt["reason"] == "no_planner_recipients"

    # Skipped when disabled in settings
    monkeypatch.setattr(ape, "get_email_config", lambda: {"planner_to": "a@b.com", "planner_auto_enabled": False})
    out_disabled = ape.execute_auto_planner_email(target_date=date(2026, 12, 22), force=False)
    assert out_disabled["status"] == "skipped"
    assert out_disabled["reason"] == "disabled_in_settings"

    # Full ok execution when configured
    monkeypatch.setattr(
        ape,
        "get_email_config",
        lambda: {"planner_to": "p1@inditex.com,p2@inditex.com", "planner_cc": "c@lacchi.com", "planner_auto_enabled": True},
    )
    monkeypatch.setattr(
        ape,
        "find_matching_run_for_cycle",
        lambda cyc, b0, b9: {"id": 16, "run_date": "2026-12-18", "cycle_type": cyc, "delivery_date_b0": b0, "delivery_date_b9": b9},
    )
    monkeypatch.setattr(
        ape,
        "fetch_bolle_from_firestore",
        lambda dates, id_token=None: [
            {
                "id_store": "3534",
                "punto_vendita": "ZARA",
                "tipo_cons": "STD",
                "data_consegna": "2026-12-20",
                "colli_abbigl": 50,
                "colli_calzat": 0,
                "colli_ecom": 0,
                "colli_others": 0,
                "colli_vario": 0,
                "prev_abbigl": 50,
                "prev_calzat": 0,
                "prev_ecom": 0,
                "prev_others": 0,
                "prev_totale": 50,
                "stringa": "",
            }
        ],
    )
    monkeypatch.setattr(ape, "get_run_details", lambda rid: {"planning_results": pd.DataFrame()})
    monkeypatch.setattr(ape, "get_stores_df", lambda: pd.DataFrame([{"store_id": "3534", "giro": "ZA14", "lavorazione": "NO"}]))
    monkeypatch.setattr(
        ape,
        "export_planner_roma",
        lambda df_planner, output_path, **kw: Path(output_path).write_bytes(b"PK-AUTO-PLANNER") and Path(output_path),
    )
    sent_auto = {}
    monkeypatch.setattr(ape, "send_operativa_email", lambda **kw: sent_auto.update(kw) or (True, "OK"))

    out_ok = ape.execute_auto_planner_email(target_date=date(2026, 12, 22), force=False)
    assert out_ok["status"] == "ok"
    assert out_ok["email_ok"] is True
    assert out_ok["filename"] == "Planning_ITX_RM_18-12-2026.xlsx"
    assert sent_auto["recipients"] == ["p1@inditex.com", "p2@inditex.com"]
    assert sent_auto["cc_recipients"] == ["c@lacchi.com"]
