import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import src.firestore_sync as fs_sync
from src.bolle_manager import init_bolle_tables
from src.db import get_connection, init_db


def _seed_test_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "test_fs_sync.db"
    init_db(db_path=db_file)
    init_bolle_tables(db_path=db_file)

    with get_connection(db_path=db_file) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO stores (store_id, store_name, brand, giro, attivo, vettore, tipo_mezzo, indirizzo, sdoppiamento_b9)
            VALUES ('3534', 'ROMA EST', 'ZARA', 'ZA14', 'SI', 'LACCHI SPA', 'MOTRICE 18 PLT', 'Via Collatina', 'NO')
            ON CONFLICT(store_id) DO UPDATE SET giro = 'ZA14', indirizzo = 'Via Collatina'
            """
        )
        cur.execute(
            """
            INSERT INTO stores (store_id, store_name, brand, giro, attivo, vettore, tipo_mezzo, indirizzo, sdoppiamento_b9)
            VALUES ('16723', 'COLLESTRADA', 'ZARA', 'ZA10', 'SI', 'LACCHI SPA', 'MOTRICE 18 PLT', 'Via Perugia', 'SI')
            ON CONFLICT(store_id) DO UPDATE SET giro = 'ZA10', indirizzo = 'Via Perugia'
            """
        )
        cur.execute(
            """
            INSERT INTO runs (id, run_date, cycle_type, created_at, status, notes, total_bultos, total_volume, total_weight, total_pedane)
            VALUES (42, '2026-12-10', 'GIOV-DOM', '2026-12-10 14:00:00', 'COMPLETED', 'Test run 42', 120, 12.5, 1800, 8)
            """
        )
        # Discrepant-ready forecast update for already checked 3534 STD, plus unchecked 16723 DOPPIA
        cur.execute(
            """
            INSERT INTO bolle (
                id, access_id, data, data_consegna, id_store, punto_vendita, store_name, tipo_cons,
                vettore, tipo_mezzo, colli_abbigl, colli_calzat, colli_ecom, colli_others, colli_vario,
                prev_abbigl, prev_calzat, prev_ecom, prev_others, prev_totale, spuntato
            ) VALUES
            (101, 1001, '2026-12-10', '2026-12-12', '3534', 'ZARA', 'ROMA EST', 'STD',
             'LACCHI SPA', 'MOTRICE', 90, 10, 5, 2, 0, 90, 10, 5, 2, 107, 0),
            (102, 1002, '2026-12-10', '2026-12-13', '16723', 'ZARA', 'COLLESTRADA', 'DOPPIA',
             'LACCHI SPA', 'FURGONE 8', 10, 3, 0, 0, 0, 10, 3, 0, 0, 13, 0)
            """
        )
        conn.commit()
    return db_file


def test_sync_skips_when_credentials_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")
    monkeypatch.delenv("FIREBASE_V2_SYNC_EMAIL", raising=False)
    monkeypatch.delenv("FIREBASE_V2_SYNC_PASSWORD", raising=False)
    monkeypatch.setattr(fs_sync, "CLOUD_CONFIG_FILE", tmp_path / "missing_cloud_cfg.json")
    monkeypatch.setattr("src.db.get_app_setting", lambda k, default="": "", raising=False)

    mock_post = MagicMock()
    monkeypatch.setattr(fs_sync.requests, "post", mock_post)

    res = fs_sync.sync_run_to_firestore(run_id=42, db_path=tmp_path / "unused.db")
    assert res["status"] == "skipped"
    assert res["reason"] == "disabled_or_missing_credentials"
    mock_post.assert_not_called()


def test_to_fs_value_and_bolla_normalization():
    assert fs_sync._to_fs_value(True) == {"booleanValue": True}
    assert fs_sync._to_fs_value(1) == {"integerValue": "1"}
    assert fs_sync._to_fs_value(0) == {"integerValue": "0"}
    assert fs_sync._to_fs_value(2.5) == {"doubleValue": 2.5}
    assert fs_sync._to_fs_value(None) == {"nullValue": None}

    # Excluded store 9999 & 7672
    assert fs_sync.build_bolla_payload({"id_store": "9999", "data_consegna": "2026-12-12"}) is None
    assert fs_sync.build_bolla_payload({"id_store": "7672", "data_consegna": "2026-12-12"}) is None
    assert fs_sync.build_bolla_payload({"id_store": "3534", "data_consegna": "2099-01-01"}) is None

    built = fs_sync.build_bolla_payload(
        {
            "id": 77,
            "id_store": "16723.0",
            "data_consegna": "2026-12-13",
            "tipo_cons": "/9 DOPPIA",
            "colli_abbigl": 6000,
            "colli_calzat": -5,
            "note": "x" * 1500,
            "spuntato": 1,
        },
        store_map={"16723": {"giro": "ZA10", "indirizzo": "Via Roma 1"}},
    )
    assert built is not None
    doc_id, payload, raw_id = built
    assert doc_id == "2026-12-13_16723_DOPPIA"
    assert raw_id == 77
    assert payload["colli_abbigl"] == 5000
    assert payload["colli_calzat"] == 0
    assert payload["tot_colli"] == 5000
    assert len(payload["note"]) == 1000
    assert payload["giro"] == "ZA10"
    assert payload["indirizzo_destino"] == "Via Roma 1"
    assert payload["spuntato"] == 1


def test_sync_protects_spuntato_1_and_cleans_stale_unchecked(tmp_path, monkeypatch):
    db_file = _seed_test_db(tmp_path)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")
    monkeypatch.setenv("FIREBASE_V2_SYNC_EMAIL", "ufficio@zara.lacchi.local")
    monkeypatch.setenv("FIREBASE_V2_SYNC_PASSWORD", "testpass")
    monkeypatch.setattr(fs_sync, "_compute_run_delivery_dates", lambda r_dt, cyc: ["2026-12-12", "2026-12-13"])

    patches = []
    deletes = []

    def fake_post(url, headers=None, json=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        if "identitytoolkit" in url:
            resp.json.return_value = {"idToken": "tok-123"}
        elif ":runQuery" in url:
            resp.json.return_value = [
                # Already checked in Firestore -> MUST BE PROTECTED!
                {
                    "document": {
                        "name": "projects/zara-hub-lacchi/databases/(default)/documents/bolle/2026-12-12_3534_STD",
                        "fields": {
                            "data_consegna": {"stringValue": "2026-12-12"},
                            "id_store": {"stringValue": "3534"},
                            "tipo_cons": {"stringValue": "STD"},
                            "spuntato": {"integerValue": "1"},
                            "colli_abbigl": {"integerValue": "85"},
                        },
                    }
                },
                # Stale unchecked bolla (must be deleted by replace_unchecked_dates)
                {
                    "document": {
                        "name": "projects/zara-hub-lacchi/databases/(default)/documents/bolle/2026-12-12_9990_STD",
                        "fields": {
                            "data_consegna": {"stringValue": "2026-12-12"},
                            "id_store": {"stringValue": "9990"},
                            "tipo_cons": {"stringValue": "STD"},
                            "spuntato": {"integerValue": "0"},
                        },
                    }
                },
                # Stale CHECKED bolla (spuntato=1 -> NEVER deleted!)
                {
                    "document": {
                        "name": "projects/zara-hub-lacchi/databases/(default)/documents/bolle/2026-12-12_9991_STD",
                        "fields": {
                            "data_consegna": {"stringValue": "2026-12-12"},
                            "id_store": {"stringValue": "9991"},
                            "tipo_cons": {"stringValue": "STD"},
                            "spuntato": {"integerValue": "1"},
                        },
                    }
                },
            ]
        return resp

    def fake_get(url, headers=None, timeout=None):
        resp = MagicMock()
        resp.raise_for_status = lambda: None
        if url.endswith("/runs/42"):
            resp.status_code = 404
        elif url.endswith("/meta/summary"):
            resp.status_code = 200
            resp.json.return_value = {
                "name": "projects/zara-hub-lacchi/databases/(default)/documents/meta/summary",
                "fields": {
                    "bolle_dates": {"arrayValue": {"values": [{"stringValue": "2026-12-09"}]}},
                    "total_bolle": {"integerValue": "100"},
                    "total_stores": {"integerValue": "58"},
                    "latest_run": {"mapValue": {"fields": {"id": {"integerValue": "40"}}}},
                },
            }
        return resp

    def fake_patch(url, headers=None, params=None, json=None, timeout=None):
        patches.append({"url": url, "params": params, "fields": json["fields"]})
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        resp.json.return_value = {}
        return resp

    def fake_delete(url, headers=None, timeout=None):
        deletes.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        return resp

    monkeypatch.setattr(fs_sync.requests, "post", fake_post)
    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    monkeypatch.setattr(fs_sync.requests, "patch", fake_patch)
    monkeypatch.setattr(fs_sync.requests, "delete", fake_delete)

    res = fs_sync.sync_run_to_firestore(
        run_id=42,
        db_path=db_file,
        replace_unchecked_dates=["2026-12-12", "2026-12-13"],
    )

    assert res["status"] == "ok"
    assert res["run_id"] == 42
    assert res["bolle_protected_spuntato"] == 1
    assert res["bolle_upserted"] == 1
    assert res["bolle_created_new"] == 1
    assert res["bolle_deleted_unchecked"] == 1

    # Verify protected 3534 patch ONLY updates prev_* and updated_at
    patch_3534 = next(p for p in patches if p["url"].endswith("/bolle/2026-12-12_3534_STD"))
    mask_fields = {v for k, v in patch_3534["params"] if k == "updateMask.fieldPaths"}
    assert mask_fields == {"prev_abbigl", "prev_calzat", "prev_ecom", "prev_others", "prev_totale", "updated_at"}
    assert "colli_abbigl" not in patch_3534["fields"]
    assert "spuntato" not in patch_3534["fields"]
    assert "sigillo" not in patch_3534["fields"]

    # Verify unchecked 16723 gets full upsert with integer spuntato
    patch_16723 = next(p for p in patches if p["url"].endswith("/bolle/2026-12-13_16723_DOPPIA"))
    assert patch_16723["fields"]["spuntato"] == {"integerValue": "0"}
    assert patch_16723["fields"]["giro"] == {"stringValue": "ZA10"}

    # Verify only stale unchecked 9990 deleted, NOT checked 9991
    assert len(deletes) == 1
    assert deletes[0].endswith("/bolle/2026-12-12_9990_STD")

    # Verify meta/summary merged dates & updated latest_run
    patch_meta = next(p for p in patches if p["url"].endswith("/meta/summary"))
    dates_out = [x["stringValue"] for x in patch_meta["fields"]["bolle_dates"]["arrayValue"]["values"]]
    assert dates_out == ["2026-12-13", "2026-12-12", "2026-12-09"]
    assert patch_meta["fields"]["total_bolle"] == {"integerValue": "100"}  # +1 created, -1 deleted
    assert patch_meta["fields"]["latest_run"]["mapValue"]["fields"]["id"] == {"integerValue": "42"}


def test_pull_stores_from_firestore_upserts_and_syncs_b(tmp_path, monkeypatch):
    db_file = _seed_test_db(tmp_path)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")

    def fake_get(url, headers=None, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        resp.json.return_value = {
            "documents": [
                {
                    "name": "projects/zara-hub-lacchi/databases/(default)/documents/stores/3534",
                    "fields": {
                        "store_id": {"stringValue": "3534"},
                        "store_name": {"stringValue": "ROMA EST AGGIORNATO"},
                        "brand": {"stringValue": "ZARA"},
                        "giro": {"stringValue": "ZA14"},
                        "attivo": {"stringValue": "SI"},
                        "sdoppiamento_b9": {"stringValue": "SI"},
                        "scorporo_profumi": {"stringValue": "NO"},
                        "lavorazione": {"stringValue": "NO"},
                    },
                }
            ]
        }
        return resp

    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    res = fs_sync.pull_stores_from_firestore(db_path=db_file, id_token="tok-admin")
    assert res["status"] == "ok"
    assert res["stores_synced"] == 1

    with get_connection(db_path=db_file) as conn:
        rows = conn.execute("SELECT store_id, store_name, sdoppiamento_b9 FROM stores ORDER BY store_id").fetchall()
        by_id = {r[0]: r for r in rows}
        assert by_id["3534"][1] == "ROMA EST AGGIORNATO"
        assert by_id["3534"][2] == "SI"
        # sync_b_stores created 3534B automatically
        assert "3534B" in by_id


def test_pull_runs_from_firestore_restores_and_advances_sequence(tmp_path, monkeypatch):
    db_file = tmp_path / "test_pull_runs.db"
    init_db(db_path=db_file)
    init_bolle_tables(db_path=db_file)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")

    plan_items = [
        {
            "store_code": "3534",
            "brand": "ZARA",
            "store_name": "ROMA EST",
            "giro": "ZA14",
            "planned_textile": 80,
            "planned_others": 2,
            "vol_textile": 8.0,
            "weight_textile": 900.0,
            "planned_shoes": 10,
            "vol_shoes": 1.2,
            "weight_shoes": 120.0,
            "planned_ecom": 5,
            "vol_ecom": 0.5,
            "weight_ecom": 40.0,
            "total_vol": 9.7,
            "total_weight": 1060.0,
            "total_planned_crts": 97,
        }
    ]
    forecast_totals = {"3534": {"bultos": 97, "vol": 9.7}}

    def fake_get(url, headers=None, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        resp.json.return_value = {
            "documents": [
                {
                    "name": "projects/zara-hub-lacchi/databases/(default)/documents/runs/55",
                    "fields": {
                        "id": {"integerValue": "55"},
                        "run_date": {"stringValue": "2026-12-07"},
                        "cycle_type": {"stringValue": "LUN-MER"},
                        "status": {"stringValue": "COMPLETED"},
                        "total_bultos": {"doubleValue": 97.0},
                        "total_volume": {"doubleValue": 9.7},
                        "total_weight": {"doubleValue": 1060.0},
                        "total_pedane": {"doubleValue": 6.0},
                        "planning_items_json": {"stringValue": json.dumps(plan_items)},
                        "forecast_totals_json": {"stringValue": json.dumps(forecast_totals)},
                    },
                }
            ]
        }
        return resp

    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    res = fs_sync.pull_runs_from_firestore(db_path=db_file, id_token="tok-ufficio")
    assert res["status"] == "ok"
    assert res["runs_synced"] == 1
    assert res["planning_runs_restored"] == 1
    assert res["forecast_runs_restored"] == 1

    with get_connection(db_path=db_file) as conn:
        pr = conn.execute("SELECT store_code, total_planned_crts FROM planning_results WHERE run_id = 55").fetchall()
        assert pr == [("3534", 97.0)]
        fr = conn.execute("SELECT store_code, bultos, volumen FROM forecast_raw WHERE run_id = 55").fetchall()
        assert fr == [("3534", 97.0, 9.7)]
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'runs'").fetchone()
        assert seq is not None and int(seq[0]) >= 55
        # Next insert MUST NOT reuse ID 1
        cur = conn.cursor()
        cur.execute("INSERT INTO runs (run_date, cycle_type) VALUES ('2026-12-10', 'GIOV-DOM')")
        assert cur.lastrowid == 56


def test_pull_and_push_admin_settings_to_firestore(tmp_path, monkeypatch):
    db_file = tmp_path / "test_admin_settings.db"
    init_db(db_path=db_file)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")

    def fake_get(url, headers=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        if url.endswith("/admin_settings/email"):
            resp.json.return_value = {
                "name": "projects/zara-hub-lacchi/databases/(default)/documents/admin_settings/email",
                "fields": {
                    "smtp_host": {"stringValue": "smtp.gmail.com"},
                    "smtp_port": {"integerValue": "587"},
                    "smtp_user": {"stringValue": "traffico@lacchi.com"},
                    "smtp_password": {"stringValue": "app-pw-fs"},
                    "default_to": {"stringValue": "ops@lacchi.com"},
                    "imap_host": {"stringValue": "imap.gmail.com"},
                    "imap_user": {"stringValue": "traffico@lacchi.com"},
                    "imap_password": {"stringValue": "app-pw-fs"},
                },
            }
        elif url.endswith("/admin_settings/extranet"):
            resp.json.return_value = {
                "name": "projects/zara-hub-lacchi/databases/(default)/documents/admin_settings/extranet",
                "fields": {
                    "username": {"stringValue": "ext_fs_user"},
                    "password": {"stringValue": "ext_fs_pass"},
                },
            }
        return resp

    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    pull_res = fs_sync.pull_admin_settings_from_firestore(db_path=db_file, id_token="tok-ufficio")
    assert pull_res == {"status": "ok", "email_synced": True, "extranet_synced": True}

    with get_connection(db_path=db_file) as conn:
        rows = dict(conn.execute("SELECT setting_key, setting_value FROM app_settings").fetchall())
        assert rows["extranet_user"] == "ext_fs_user"
        assert rows["extranet_pass"] == "ext_fs_pass"
        em = json.loads(rows["email_config_json"])
        assert em["smtp_user"] == "traffico@lacchi.com"
        assert em["smtp_password"] == "app-pw-fs"

    patched = []

    def fake_patch(url, headers=None, params=None, json=None, timeout=None):
        patched.append((url, json["fields"]))
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        resp.json.return_value = {}
        return resp

    monkeypatch.setattr(fs_sync.requests, "patch", fake_patch)
    r_em = fs_sync.push_email_config_to_firestore(
        {"smtp_host": "smtp.gmail.com", "smtp_port": "587", "smtp_user": "a@b.it", "smtp_password": "pw", "unknown": "drop"},
        id_token="tok-admin",
        updated_by="admin@zara.lacchi.local",
    )
    assert r_em["status"] == "ok"
    assert patched[0][0].endswith("/admin_settings/email")
    assert patched[0][1]["smtp_port"] == {"integerValue": "587"}
    assert "unknown" not in patched[0][1]

    r_ex = fs_sync.push_extranet_credentials_to_firestore("u_new", "p_new", id_token="tok-admin")
    assert r_ex == {"status": "ok", "username": "u_new"}
    assert patched[1][0].endswith("/admin_settings/extranet")
    assert patched[1][1]["username"] == {"stringValue": "u_new"}


def test_pull_all_from_firestore_runs_concurrently(tmp_path, monkeypatch):
    db_file = tmp_path / "test_pull_all_fs.db"
    init_db(db_path=db_file)
    init_bolle_tables(db_path=db_file)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")
    monkeypatch.setenv("FIREBASE_V2_SYNC_EMAIL", "ufficio@zara.lacchi.local")
    monkeypatch.setenv("FIREBASE_V2_SYNC_PASSWORD", "pw")

    signin_calls = []
    monkeypatch.setattr(fs_sync, "_sign_in_firebase", lambda *a, **kw: signin_calls.append(a[1]) or "tok-once")

    def fake_get(url, headers=None, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        if url.endswith("/stores"):
            resp.json.return_value = {
                "documents": [
                    {
                        "name": "projects/p/databases/(default)/documents/stores/3534",
                        "fields": {
                            "store_id": {"stringValue": "3534"},
                            "store_name": {"stringValue": "ROMA EST"},
                            "brand": {"stringValue": "ZARA"},
                            "giro": {"stringValue": "ZA14"},
                            "attivo": {"stringValue": "SI"},
                            "sdoppiamento_b9": {"stringValue": "NO"},
                        },
                    }
                ]
            }
        elif url.endswith("/runs"):
            resp.json.return_value = {
                "documents": [
                    {
                        "name": "projects/p/databases/(default)/documents/runs/60",
                        "fields": {
                            "id": {"integerValue": "60"},
                            "run_date": {"stringValue": "2026-12-10"},
                            "cycle_type": {"stringValue": "GIOV-DOM"},
                            "total_bultos": {"doubleValue": 100.0},
                        },
                    }
                ]
            }
        elif url.endswith("/admin_settings/email"):
            resp.json.return_value = {
                "name": "projects/p/databases/(default)/documents/admin_settings/email",
                "fields": {"smtp_host": {"stringValue": "smtp.gmail.com"}, "smtp_port": {"integerValue": "587"}},
            }
        elif url.endswith("/admin_settings/extranet"):
            resp.json.return_value = {
                "name": "projects/p/databases/(default)/documents/admin_settings/extranet",
                "fields": {"username": {"stringValue": "ext_conc"}, "password": {"stringValue": "ext_pw"}},
            }
        return resp

    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    res = fs_sync.pull_all_from_firestore(db_path=db_file)
    assert res["status"] == "ok"
    assert signin_calls == ["ufficio@zara.lacchi.local"]
    assert res["stores"]["stores_synced"] == 1
    assert res["runs"]["runs_synced"] == 1
    assert res["settings"] == {"status": "ok", "email_synced": True, "extranet_synced": True}


def test_execute_auto_operativa_run_accepts_default_and_explicit_token(tmp_path, monkeypatch):
    from datetime import date
    import src.auto_operativa as auto_op
    import src.cloud_sync as cloud_sync_mod

    monkeypatch.setattr(auto_op, "DATA_DIR", tmp_path)
    monkeypatch.setattr(auto_op, "save_auto_operativa_config", lambda new_cfg: dict(new_cfg))
    monkeypatch.setattr(
        auto_op,
        "get_auto_operativa_config",
        lambda: {**auto_op.DEFAULT_AUTO_OP_CONFIG, "auto_fetch_perfumes_from_email": False},
    )
    monkeypatch.setattr(auto_op, "get_extranet_credentials", lambda: ("u_test", "p_test"))
    monkeypatch.setattr(cloud_sync_mod, "pull_all_from_cloud", lambda timeout=35: {"status": "skipped"})
    monkeypatch.setattr(
        auto_op.InditexExtranetScraper,
        "scrape_all",
        lambda self, desde_date, hasta_date, output_dir: Path(output_dir).mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(
        auto_op,
        "get_email_config",
        lambda: {"default_to": "ops@lacchi.com", "default_cc": ""},
    )
    monkeypatch.setattr(auto_op, "send_operativa_email", lambda **kwargs: (True, "OK"))

    seen_pull_tokens = []
    seen_pipe_tokens = []

    def fake_pull_all(db_path=None, id_token=None, timeout=20):
        seen_pull_tokens.append(id_token)
        return {"status": "ok"}

    def fake_run_pipeline(**kwargs):
        seen_pipe_tokens.append(kwargs.get("firestore_id_token"))
        return {
            "run_id": 77,
            "run_date": kwargs["run_date"],
            "cycle_type": kwargs["cycle_type"],
            "totals": {"total_bultos": 100, "total_volume": 10.0, "total_weight": 1000.0, "total_pedane": 5},
            "exported_files": {},
            "tms_xml_files": [],
            "gcs_upload": {"status": "ok"},
        }

    monkeypatch.setattr(fs_sync, "pull_all_from_firestore", fake_pull_all)
    monkeypatch.setattr(auto_op, "run_pipeline", fake_run_pipeline)

    out_default = auto_op.execute_auto_operativa_run(target_date=date(2026, 12, 11), force=True)
    assert out_default["status"] == "ok"
    assert out_default["run_id"] == 77

    out_tok = auto_op.execute_auto_operativa_run(
        target_date=date(2026, 12, 11),
        force=True,
        firestore_id_token="tok-123",
    )
    assert out_tok["status"] == "ok"
    assert out_tok["run_id"] == 77
    assert seen_pull_tokens == [None, "tok-123"]
    assert seen_pipe_tokens == [None, "tok-123"]


def test_run_pipeline_executes_without_sheets_or_name_errors(tmp_path, monkeypatch):
    import pandas as pd
    import src.bolle_manager as bm
    import src.cloud_sync as cloud_sync_mod
    import src.gcs_storage as gcs_mod
    import src.pipeline as pipeline_mod

    db_file = _seed_test_db(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    tot_path = tmp_path / "TOTAL.xls"
    tot_path.write_text("dummy", encoding="utf-8")

    monkeypatch.delenv("LEGACY_SHEETS_SYNC_ENABLED", raising=False)
    monkeypatch.setattr(pipeline_mod, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(
        pipeline_mod,
        "parse_grupo_envio",
        lambda src: pd.DataFrame(
            [
                {
                    "store_id": "3534",
                    "tienda": "3534-ZARA ROM-ROMA EST",
                    "p_colgada": 100.0,
                    "paqueteria": 20.0,
                    "peso": 1200.0,
                    "volumen": 10.5,
                    "bultos": 80.0,
                }
            ]
        )
        if src == tot_path
        else pd.DataFrame(),
    )
    monkeypatch.setattr(pipeline_mod, "parse_other_files", lambda src: (pd.DataFrame(), pd.DataFrame()))
    monkeypatch.setattr(pipeline_mod, "parse_esportazione", lambda src: pd.DataFrame())
    monkeypatch.setattr(
        bm,
        "generate_bolle_from_forecast",
        lambda rid, delivery_date=None, overwrite=False, **kw: (0, 0),
    )
    monkeypatch.setattr(fs_sync, "sync_run_to_firestore", lambda **kw: {"status": "ok", "run_id": kw.get("run_id")})
    monkeypatch.setattr(
        gcs_mod,
        "upload_xml_files_to_gcs",
        lambda files, clean_remote=True: {"status": "ok", "message": "mock"},
    )

    def fail_sheets(*args, **kwargs):
        raise AssertionError("Google Sheets must not be called by default")

    monkeypatch.setattr(cloud_sync_mod, "push_tables_to_cloud", fail_sheets)

    res = pipeline_mod.run_pipeline(
        total_source=tot_path,
        shoes_source=None,
        texile_source=None,
        ecom_source=None,
        other_source=None,
        esportazione_source=None,
        run_date="2026-12-11",
        cycle_type="GIOV-DOM",
        notes="Test full pipeline",
        save_to_network=False,
        db_path=db_file,
    )
    assert res["run_id"] > 0
    assert res["firestore_sync"]["status"] == "ok"
    assert res["gcs_upload"]["status"] == "ok"


def test_run_pipeline_dry_run_makes_zero_writes(tmp_path, monkeypatch):
    import pandas as pd
    import src.bolle_manager as bm
    import src.cloud_sync as cloud_sync_mod
    import src.gcs_storage as gcs_mod
    import src.pipeline as pipeline_mod

    from src.db import get_stores_df

    db_file = _seed_test_db(tmp_path)
    out_dir = tmp_path / "out_sim"
    out_dir.mkdir(parents=True, exist_ok=True)
    tot_path = tmp_path / "TOTAL.xls"
    tot_path.write_text("dummy", encoding="utf-8")

    stores_before = set(get_stores_df(db_path=db_file)["store_id"].astype(str))
    with get_connection(db_path=db_file) as conn:
        runs_before = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]

    monkeypatch.setenv("LEGACY_SHEETS_SYNC_ENABLED", "1")
    monkeypatch.setattr(pipeline_mod, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(
        pipeline_mod,
        "parse_grupo_envio",
        lambda src: pd.DataFrame(
            [
                {
                    "store_id": "3534",
                    "tienda": "3534-ZARA ROM-ROMA EST",
                    "p_colgada": 100.0,
                    "paqueteria": 20.0,
                    "peso": 1200.0,
                    "volumen": 10.5,
                    "bultos": 80.0,
                },
                {
                    "store_id": "77777",
                    "tienda": "77777-ZARA NEW-TEST",
                    "brand": "ZARA",
                    "store_name": "NEW-TEST",
                    "p_colgada": 10.0,
                    "paqueteria": 5.0,
                    "peso": 150.0,
                    "volumen": 1.5,
                    "bultos": 10.0,
                },
            ]
        )
        if src == tot_path
        else pd.DataFrame(),
    )
    monkeypatch.setattr(pipeline_mod, "parse_other_files", lambda src: (pd.DataFrame(), pd.DataFrame()))
    monkeypatch.setattr(pipeline_mod, "parse_esportazione", lambda src: pd.DataFrame())

    def _forbid(*args, **kwargs):
        raise AssertionError("Side effect must NOT run in dry_run=True simulation mode")

    monkeypatch.setattr(bm, "generate_bolle_from_forecast", _forbid)
    monkeypatch.setattr(fs_sync, "sync_run_to_firestore", _forbid)
    monkeypatch.setattr(gcs_mod, "upload_xml_files_to_gcs", _forbid)
    monkeypatch.setattr(cloud_sync_mod, "push_tables_to_cloud", _forbid)

    res = pipeline_mod.run_pipeline(
        total_source=tot_path,
        shoes_source=None,
        texile_source=None,
        ecom_source=None,
        other_source=None,
        esportazione_source=None,
        run_date="2026-12-22",
        cycle_type="LUN-MER",
        notes="Simulazione zero-write",
        save_to_network=False,
        db_path=db_file,
        dry_run=True,
    )

    assert res["dry_run"] is True
    assert res["run_id"] == 0
    assert res["sim_id"] and res["sim_id"].startswith("sim_")
    assert res["firestore_sync"]["status"] == "simulation"
    assert res["gcs_upload"]["status"] == "simulation"
    assert res["gcs_upload"]["uploaded_count"] == 0
    assert any(s["store_id"] == "77777" for s in res["new_stores_alert"])
    assert Path(res["exported_files"]["sintesi"]).exists()
    assert res["sim_id"] in str(res["exported_files"]["sintesi"])

    with get_connection(db_path=db_file) as conn:
        runs_after = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        stores_after = {r[0] for r in conn.execute("SELECT store_id FROM stores").fetchall()}
    assert runs_after == runs_before
    assert stores_after == stores_before
    assert "77777" not in stores_after


def test_run_pipeline_custom_delivery_dates_propagate(tmp_path, monkeypatch):
    import pandas as pd
    import src.bolle_manager as bm
    import src.gcs_storage as gcs_mod
    import src.pipeline as pipeline_mod

    db_file = _seed_test_db(tmp_path)
    out_dir = tmp_path / "out_holiday"
    out_dir.mkdir(parents=True, exist_ok=True)
    tot_path = tmp_path / "TOTAL.xls"
    tot_path.write_text("dummy", encoding="utf-8")

    monkeypatch.delenv("LEGACY_SHEETS_SYNC_ENABLED", raising=False)
    monkeypatch.setattr(pipeline_mod, "OUTPUT_DIR", out_dir)
    monkeypatch.setattr(
        pipeline_mod,
        "parse_grupo_envio",
        lambda src: pd.DataFrame(
            [
                {
                    "store_id": "3534",
                    "tienda": "3534-ZARA ROM-ROMA EST",
                    "p_colgada": 100.0,
                    "paqueteria": 20.0,
                    "peso": 1200.0,
                    "volumen": 10.5,
                    "bultos": 80.0,
                }
            ]
        )
        if src == tot_path
        else pd.DataFrame(),
    )
    monkeypatch.setattr(pipeline_mod, "parse_other_files", lambda src: (pd.DataFrame(), pd.DataFrame()))
    monkeypatch.setattr(pipeline_mod, "parse_esportazione", lambda src: pd.DataFrame())

    bolle_kwargs = {}
    fs_kwargs = {}

    def fake_gen_bolle(rid, delivery_date=None, overwrite=False, **kw):
        bolle_kwargs.update(kw)
        return (1, 0)

    def fake_fs_sync(**kw):
        fs_kwargs.update(kw)
        return {"status": "ok", "run_id": kw.get("run_id")}

    monkeypatch.setattr(bm, "generate_bolle_from_forecast", fake_gen_bolle)
    monkeypatch.setattr(fs_sync, "sync_run_to_firestore", fake_fs_sync)
    monkeypatch.setattr(gcs_mod, "upload_xml_files_to_gcs", lambda files, clean_remote=True: {"status": "ok"})

    res = pipeline_mod.run_pipeline(
        total_source=tot_path,
        shoes_source=None,
        texile_source=None,
        ecom_source=None,
        other_source=None,
        esportazione_source=None,
        run_date="2026-12-23",
        cycle_type="GIOV-DOM",
        notes="Festivo Natale",
        save_to_network=False,
        db_path=db_file,
        delivery_date_b0="2026-12-28",
        delivery_date_b9="2026-12-29",
    )

    assert res["date_b0"] == "2026-12-28"
    assert res["date_b9"] == "2026-12-29"
    assert bolle_kwargs["delivery_date_std"] == "2026-12-28"
    assert bolle_kwargs["delivery_date_dop"] == "2026-12-29"
    assert {"2026-12-28", "2026-12-29", "2026-12-30"}.issubset(set(fs_kwargs["target_dates"]))
    assert not res["df_sga0"].empty
    assert set(res["df_sga0"]["DATA_SCARICO"].unique()) == {"28/12/2026"}

    with get_connection(db_path=db_file) as conn:
        row = conn.execute(
            "SELECT delivery_date_b0, delivery_date_b9 FROM runs WHERE id = ?",
            (res["run_id"],),
        ).fetchone()
    assert row[0] == "2026-12-28"
    assert row[1] == "2026-12-29"


def test_admin_settings_roundtrip_planner_email_fields(tmp_path, monkeypatch):
    db_file = tmp_path / "test_planner_settings.db"
    init_db(db_path=db_file)
    monkeypatch.setenv("FIREBASE_V2_SYNC_ENABLED", "1")

    def fake_get(url, headers=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        if url.endswith("/admin_settings/email"):
            resp.json.return_value = {
                "name": "projects/zara-hub-lacchi/databases/(default)/documents/admin_settings/email",
                "fields": {
                    "smtp_host": {"stringValue": "smtp.gmail.com"},
                    "smtp_port": {"integerValue": "587"},
                    "smtp_user": {"stringValue": "traffico@lacchi.com"},
                    "planner_to": {"stringValue": "a@inditex.com,b@inditex.com"},
                    "planner_cc": {"stringValue": "cc@lacchi.com"},
                    "planner_auto_enabled": {"booleanValue": False},
                },
            }
        else:
            resp.status_code = 404
        return resp

    monkeypatch.setattr(fs_sync.requests, "get", fake_get)
    pull_res = fs_sync.pull_admin_settings_from_firestore(db_path=db_file, id_token="tok-ufficio")
    assert pull_res["email_synced"] is True

    with get_connection(db_path=db_file) as conn:
        raw = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key = 'email_config_json'"
        ).fetchone()[0]
    loaded = json.loads(raw)
    assert loaded["planner_to"] == "a@inditex.com,b@inditex.com"
    assert loaded["planner_cc"] == "cc@lacchi.com"
    assert loaded["planner_auto_enabled"] is False

    patched = []

    def fake_patch(url, headers=None, params=None, json=None, timeout=None):
        patched.append((url, json["fields"]))
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = lambda: None
        resp.json.return_value = {}
        return resp

    monkeypatch.setattr(fs_sync.requests, "patch", fake_patch)
    fs_sync.push_email_config_to_firestore(
        {
            "smtp_host": "smtp.gmail.com",
            "smtp_port": 587,
            "planner_to": "x@inditex.com",
            "planner_cc": "",
            "planner_auto_enabled": True,
        },
        id_token="tok-admin",
    )
    fields = patched[0][1]
    assert fields["planner_to"] == {"stringValue": "x@inditex.com"}
    assert fields["planner_cc"] == {"stringValue": ""}
    assert fields["planner_auto_enabled"] == {"booleanValue": True}
