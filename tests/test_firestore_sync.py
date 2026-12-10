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
