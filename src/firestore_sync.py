"""
Step 2 Automatic Sync: Mirrors new Runs and Bolle from v1 (pipeline.py & auto_operativa.py)
to the parallel Firebase v2 Firestore database (`zara-hub-lacchi`) via Firestore REST API.

Safety guarantees:
- Strictly non-blocking & fail-safe: if disabled or credentials are missing, returns immediately.
- Uses only Python stdlib + `requests` (no extra pip dependencies).
- NEVER overwrites already-checked (`spuntato == 1`) bolle in Firestore: when a bolla is already
  spuntato in Firestore, ONLY forecast fields (`prev_*`, `updated_at`) are refreshed so live
  discrepancies remain visible while protecting the operator's count, sigillo, notes & intershops.
- NEVER writes anything to Google Sheets or modifies v1 data.
"""
from __future__ import annotations

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import requests

from src.config import DATA_DIR, DB_PATH

CLOUD_CONFIG_FILE = DATA_DIR / "cloud_config.json"

DEFAULT_FIREBASE_PROJECT_ID = "zara-hub-lacchi"
DEFAULT_FIREBASE_API_KEY = "AIzaSyDly1GexM8n_KpF-jJO5-2x_iJA4-9m7h8"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EXCLUDED_STORES = {"9999", "7672"}
_NULL_STRINGS = {"nan", "none", "null", "nat"}


def _clean_str(val: Any, max_len: Optional[int] = None) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in _NULL_STRINGS:
        return ""
    if max_len is not None and len(s) > max_len:
        return s[:max_len]
    return s


def _clean_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or (isinstance(val, str) and not val.strip()):
            return default
        n = float(val)
        if not math.isfinite(n):
            return default
        return n
    except Exception:
        return default


def _clean_int(val: Any, default: int = 0, min_val: int = 0, max_val: int = 25000) -> int:
    n = int(round(_clean_float(val, float(default))))
    return max(min_val, min(max_val, n))


def _normalize_date_str(val: Any) -> str:
    s = _clean_str(val)
    if not s:
        return ""
    if "T" in s and (s.endswith("Z") or "+" in s[10:]):
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            shifted = dt + timedelta(hours=3)
            return shifted.strftime("%Y-%m-%d")
        except Exception:
            pass
    if len(s) >= 10 and _DATE_RE.match(s[:10]):
        return s[:10]
    if re.match(r"^\d{2}/\d{2}/\d{4}$", s):
        d, m, y = s.split("/")
        return f"{y}-{m}-{d}"
    return s[:10] if len(s) >= 10 else s


def get_firestore_sync_config() -> Dict[str, Any]:
    """
    Resolves Firestore v2 sync configuration from environment variables,
    DB app_settings, or local cloud_config.json (without ever hardcoding passwords).
    """
    raw_enabled = str(os.environ.get("FIREBASE_V2_SYNC_ENABLED", "1")).strip().lower()
    enabled = raw_enabled not in ("0", "false", "no", "off")

    project_id = str(os.environ.get("FIREBASE_V2_PROJECT_ID", "")).strip()
    api_key = str(os.environ.get("FIREBASE_V2_API_KEY", "")).strip()
    email = str(os.environ.get("FIREBASE_V2_SYNC_EMAIL", "")).strip()
    password = str(os.environ.get("FIREBASE_V2_SYNC_PASSWORD", "")).strip()

    if not (project_id and api_key and email and password):
        try:
            from src.db import get_app_setting

            if not project_id:
                project_id = str(get_app_setting("firebase_v2_project_id", "") or "").strip()
            if not api_key:
                api_key = str(get_app_setting("firebase_v2_api_key", "") or "").strip()
            if not email:
                email = str(get_app_setting("firebase_v2_sync_email", "") or "").strip()
            if not password:
                password = str(get_app_setting("firebase_v2_sync_password", "") or "").strip()
        except Exception:
            pass

    if (not email or not password) and CLOUD_CONFIG_FILE.exists():
        try:
            cfg_json = json.loads(CLOUD_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(cfg_json, dict):
                if not project_id:
                    project_id = str(cfg_json.get("firebase_v2_project_id", "") or "").strip()
                if not api_key:
                    api_key = str(cfg_json.get("firebase_v2_api_key", "") or "").strip()
                if not email:
                    email = str(cfg_json.get("firebase_v2_sync_email", "") or "").strip()
                if not password:
                    password = str(cfg_json.get("firebase_v2_sync_password", "") or "").strip()
        except Exception:
            pass

    return {
        "enabled": enabled,
        "project_id": project_id or DEFAULT_FIREBASE_PROJECT_ID,
        "api_key": api_key or DEFAULT_FIREBASE_API_KEY,
        "email": email,
        "password": password,
    }


def _to_fs_value(val: Any) -> Dict[str, Any]:
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        if not math.isfinite(val):
            return {"doubleValue": 0.0}
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val}
    if isinstance(val, (list, tuple)):
        return {"arrayValue": {"values": [_to_fs_value(item) for item in val]}}
    if isinstance(val, dict):
        return {
            "mapValue": {
                "fields": {str(k): _to_fs_value(v) for k, v in val.items() if k is not None}
            }
        }
    return {"stringValue": str(val)}


def _from_fs_value(val: Any) -> Any:
    if not isinstance(val, dict):
        return None
    if "nullValue" in val:
        return None
    if "booleanValue" in val:
        return bool(val["booleanValue"])
    if "integerValue" in val:
        try:
            return int(val["integerValue"])
        except Exception:
            return 0
    if "doubleValue" in val:
        try:
            return float(val["doubleValue"])
        except Exception:
            return 0.0
    if "stringValue" in val:
        return str(val["stringValue"])
    if "timestampValue" in val:
        return str(val["timestampValue"])
    if "arrayValue" in val:
        return [_from_fs_value(x) for x in val.get("arrayValue", {}).get("values", [])]
    if "mapValue" in val:
        return {
            k: _from_fs_value(v)
            for k, v in val.get("mapValue", {}).get("fields", {}).items()
        }
    return None


def _from_fs_doc(doc_json: Dict[str, Any]) -> Dict[str, Any]:
    fields = doc_json.get("fields") or {}
    out = {k: _from_fs_value(v) for k, v in fields.items()}
    name = str(doc_json.get("name", ""))
    if name:
        out["_doc_id"] = name.rsplit("/", 1)[-1]
    return out


def _sign_in_firebase(api_key: str, email: str, password: str, timeout: int = 12) -> str:
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={api_key}"
    resp = requests.post(
        url,
        json={"email": email, "password": password, "returnSecureToken": True},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    token = data.get("idToken", "")
    if not token:
        raise RuntimeError("Firebase Auth REST did not return idToken")
    return str(token)


def verify_firebase_id_token(
    id_token: str,
    allowed_roles: Sequence[str] = ("admin", "ufficio"),
    timeout: int = 12,
) -> Dict[str, Any]:
    """
    Verifies a client Firebase ID Token via Identity Toolkit `accounts:lookup`
    and reads `users/{uid}` in Firestore to enforce RBAC (`allowed_roles`).
    Raises ValueError for invalid/missing token and PermissionError for disallowed role.
    """
    token = _clean_str(id_token)
    if not token:
        raise ValueError("Missing Firebase ID token")

    cfg = get_firestore_sync_config()
    lookup_url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={cfg['api_key']}"
    resp = requests.post(lookup_url, json={"idToken": token}, timeout=timeout)
    if resp.status_code != 200:
        raise ValueError(f"Invalid Firebase ID token (HTTP {resp.status_code})")

    users_list = resp.json().get("users") or []
    if not users_list:
        raise ValueError("Firebase token lookup returned no user")

    uid = _clean_str(users_list[0].get("localId"))
    email = _clean_str(users_list[0].get("email"))
    if not uid:
        raise ValueError("Firebase user localId missing")

    base_url = _fs_base_url(cfg["project_id"])
    prof = _fs_get_doc(base_url, token, f"users/{uid}", timeout=timeout)
    if not prof:
        raise PermissionError("User profile not found in Firestore")

    role = _clean_str(prof.get("role"))
    if allowed_roles and role not in allowed_roles:
        raise PermissionError(f"Role '{role}' not authorized (required: {', '.join(allowed_roles)})")

    return {
        "uid": uid,
        "email": _clean_str(prof.get("email")) or email,
        "role": role,
        "label": _clean_str(prof.get("label")),
        "id_token": token,
    }


def build_run_payload(run_row: Dict[str, Any]) -> Dict[str, Any]:
    rid = _clean_int(run_row.get("id"), default=0, min_val=1, max_val=100000000)
    run_date = _normalize_date_str(run_row.get("run_date")) or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cycle_type = _clean_str(run_row.get("cycle_type"), 50) or "LUN-MER"
    created_at = _clean_str(run_row.get("created_at"), 64)
    status = _clean_str(run_row.get("status"), 50) or "COMPLETED"
    notes = _clean_str(run_row.get("notes"), 2000)
    deliv_b0 = _normalize_date_str(run_row.get("delivery_date_b0"))
    deliv_b9 = _normalize_date_str(run_row.get("delivery_date_b9"))
    return {
        "id": rid,
        "run_date": run_date[:32],
        "cycle_type": cycle_type,
        "created_at": created_at,
        "status": status,
        "notes": notes,
        "delivery_date_b0": deliv_b0[:32] if deliv_b0 else "",
        "delivery_date_b9": deliv_b9[:32] if deliv_b9 else "",
        "total_bultos": max(0.0, _clean_float(run_row.get("total_bultos"), 0.0)),
        "total_volume": max(0.0, _clean_float(run_row.get("total_volume"), 0.0)),
        "total_weight": max(0.0, _clean_float(run_row.get("total_weight"), 0.0)),
        "total_pedane": max(0.0, _clean_float(run_row.get("total_pedane"), 0.0)),
    }


def _normalize_intershops(raw_val: Any) -> List[Any]:
    if isinstance(raw_val, list):
        return raw_val[:100]
    s = _clean_str(raw_val)
    if not s or not s.startswith("["):
        return []
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return parsed[:100]
    except Exception:
        pass
    return []


def build_bolla_payload(
    bolla_row: Dict[str, Any],
    store_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Tuple[str, Dict[str, Any], int]]:
    """
    Validates & normalizes a SQLite bolla row into `(doc_id, firestore_payload, raw_sqlite_id)`.
    Returns None if the row should be excluded (invalid date, excluded store, etc.).
    """
    sid = _clean_str(bolla_row.get("id_store")).removesuffix(".0")
    if not sid or sid in _EXCLUDED_STORES or len(sid) > 32:
        return None

    dc = _normalize_date_str(bolla_row.get("data_consegna") or bolla_row.get("data"))
    if not dc or not _DATE_RE.match(dc):
        return None
    if any(bad in dc for bad in ("2098", "2099", "2100")):
        return None

    tc_raw = _clean_str(bolla_row.get("tipo_cons")).upper()
    tc = "DOPPIA" if ("DOP" in tc_raw or "9" in tc_raw) else "STD"
    doc_id = f"{dc}_{sid}_{tc}"

    s_meta = (store_map or {}).get(sid) or {}
    c_abb = _clean_int(bolla_row.get("colli_abbigl"), 0, 0, 5000)
    c_calz = _clean_int(bolla_row.get("colli_calzat"), 0, 0, 5000)
    c_eco = _clean_int(bolla_row.get("colli_ecom"), 0, 0, 5000)
    c_oth = _clean_int(bolla_row.get("colli_others"), 0, 0, 5000)
    c_var = _clean_int(bolla_row.get("colli_vario"), 0, 0, 5000)
    tot_colli = min(25000, c_abb + c_calz + c_eco + c_oth + c_var)

    p_abb = _clean_int(bolla_row.get("prev_abbigl"), c_abb, 0, 25000)
    p_calz = _clean_int(bolla_row.get("prev_calzat"), c_calz, 0, 25000)
    p_eco = _clean_int(bolla_row.get("prev_ecom"), c_eco, 0, 25000)
    p_oth = _clean_int(bolla_row.get("prev_others"), c_oth, 0, 25000)
    p_tot = _clean_int(bolla_row.get("prev_totale"), p_abb + p_calz + p_eco + p_oth, 0, 25000)

    raw_id = _clean_int(bolla_row.get("id"), 0, 0, 100000000)
    raw_access_id = bolla_row.get("access_id")
    access_id = _clean_int(raw_access_id, 0, 0, 100000000) if raw_access_id not in (None, "") else (raw_id or None)

    spuntato = 1 if _clean_int(bolla_row.get("spuntato"), 0, 0, 1) == 1 else 0
    giro = _clean_str(bolla_row.get("giro") or s_meta.get("giro") or "", 50)
    indirizzo = _clean_str(bolla_row.get("indirizzo_destino") or s_meta.get("indirizzo") or "", 300)
    pv = _clean_str(bolla_row.get("punto_vendita") or s_meta.get("brand") or "ZARA", 100) or "ZARA"
    sname = _clean_str(bolla_row.get("store_name") or s_meta.get("store_name") or "", 200)
    vettore = _clean_str(bolla_row.get("vettore") or s_meta.get("vettore") or "LACCHI SPA", 100) or "LACCHI SPA"
    tipo_mezzo = _clean_str(bolla_row.get("tipo_mezzo") or s_meta.get("tipo_mezzo") or "", 100)
    autista = _clean_str(bolla_row.get("autista") or s_meta.get("autista") or "", 100)
    cell = _clean_str(bolla_row.get("cell_autista") or s_meta.get("cell_autista") or "", 50)
    data_str = (_normalize_date_str(bolla_row.get("data")) or dc)[:32]

    payload = {
        "access_id": access_id,
        "data": data_str,
        "data_consegna": dc,
        "id_store": sid,
        "punto_vendita": pv,
        "store_name": sname,
        "giro": giro,
        "tipo_cons": tc,
        "vettore": vettore,
        "autista": autista,
        "cell_autista": cell,
        "tipo_mezzo": tipo_mezzo,
        "indirizzo_destino": indirizzo,
        "colli_abbigl": c_abb,
        "colli_calzat": c_calz,
        "colli_ecom": c_eco,
        "colli_others": c_oth,
        "colli_vario": c_var,
        "tot_colli": tot_colli,
        "prev_abbigl": p_abb,
        "prev_calzat": p_calz,
        "prev_ecom": p_eco,
        "prev_others": p_oth,
        "prev_totale": p_tot,
        "sigillo": _clean_str(bolla_row.get("sigillo"), 100),
        "note": _clean_str(bolla_row.get("note"), 1000),
        "stringa": _clean_str(bolla_row.get("stringa"), 2000),
        "intershops": _normalize_intershops(bolla_row.get("intershops_json") or bolla_row.get("intershops")),
        "spuntato": spuntato,
    }
    return doc_id, payload, raw_id


def _fs_base_url(project_id: str) -> str:
    return f"https://firestore.googleapis.com/v1/projects/{project_id}/databases/(default)/documents"


def _auth_headers(id_token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {id_token}"}


def _fs_get_doc(
    base_url: str,
    id_token: str,
    doc_path: str,
    timeout: int = 12,
) -> Optional[Dict[str, Any]]:
    resp = requests.get(
        f"{base_url}/{doc_path}",
        headers=_auth_headers(id_token),
        timeout=timeout,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return _from_fs_doc(resp.json())


def _fs_patch_doc(
    base_url: str,
    id_token: str,
    doc_path: str,
    payload: Dict[str, Any],
    update_mask_fields: Optional[Sequence[str]] = None,
    timeout: int = 12,
) -> Dict[str, Any]:
    fields_to_mask = list(update_mask_fields) if update_mask_fields is not None else list(payload.keys())
    params = [("updateMask.fieldPaths", f) for f in fields_to_mask]
    body = {"fields": {k: _to_fs_value(v) for k, v in payload.items()}}
    resp = requests.patch(
        f"{base_url}/{doc_path}",
        headers=_auth_headers(id_token),
        params=params,
        json=body,
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def _fs_delete_doc(
    base_url: str,
    id_token: str,
    doc_path: str,
    timeout: int = 12,
) -> bool:
    resp = requests.delete(
        f"{base_url}/{doc_path}",
        headers=_auth_headers(id_token),
        timeout=timeout,
    )
    if resp.status_code == 404:
        return False
    resp.raise_for_status()
    return True


def _fs_query_bolle_by_dates(
    base_url: str,
    id_token: str,
    dates: Sequence[str],
    timeout: int = 15,
) -> Dict[str, Dict[str, Any]]:
    """
    Returns `{doc_id: parsed_doc}` for all Firestore `bolle` matching `data_consegna IN dates`.
    """
    clean_dates = sorted({d for d in dates if d and _DATE_RE.match(d)})
    found: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(clean_dates), 10):
        chunk = clean_dates[i : i + 10]
        query_body = {
            "structuredQuery": {
                "from": [{"collectionId": "bolle"}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": "data_consegna"},
                        "op": "IN",
                        "value": {"arrayValue": {"values": [{"stringValue": d} for d in chunk]}},
                    }
                },
            }
        }
        resp = requests.post(
            f"{base_url}:runQuery",
            headers=_auth_headers(id_token),
            json=query_body,
            timeout=timeout,
        )
        resp.raise_for_status()
        for row in resp.json():
            doc_obj = row.get("document")
            if doc_obj:
                parsed = _from_fs_doc(doc_obj)
                did = parsed.get("_doc_id")
                if did:
                    found[did] = parsed
    return found


def _compute_run_delivery_dates(run_date: str, cycle_type: str) -> List[str]:
    dates_set = set()
    try:
        from src.bolle_manager import compute_inditex_delivery_dates

        d_b9, d_b0 = compute_inditex_delivery_dates(run_date, cycle_type)
        dates_set.add(d_b0.strftime("%Y-%m-%d"))
        dates_set.add(d_b9.strftime("%Y-%m-%d"))
        # Ascoli Piceno exception (+1 day on STD and DOPPIA)
        dates_set.add((d_b0 + timedelta(days=1)).strftime("%Y-%m-%d"))
        dates_set.add((d_b9 + timedelta(days=1)).strftime("%Y-%m-%d"))
    except Exception:
        base = datetime.strptime(run_date[:10], "%Y-%m-%d").date()
        for offset in range(0, 5):
            dates_set.add((base + timedelta(days=offset)).strftime("%Y-%m-%d"))
    return sorted(dates_set)


def _load_local_run_snapshot(
    run_id: Optional[int],
    db_path: Optional[Path] = None,
    target_dates: Optional[Sequence[str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], List[str]]:
    from src.db import get_connection

    conn = get_connection(db_path=db_path or DB_PATH)
    conn.row_factory = None
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM runs WHERE id = ?" if run_id else "SELECT * FROM runs ORDER BY id DESC LIMIT 1", (run_id,) if run_id else ())
        r_row_raw = cur.fetchone()
        if not r_row_raw:
            raise ValueError(f"Run {run_id or 'latest'} not found in local SQLite DB")
        r_cols = [d[0] for d in cur.description]
        run_row = dict(zip(r_cols, r_row_raw))

        # Load stores map
        cur.execute("SELECT * FROM stores")
        s_cols = [d[0] for d in cur.description]
        store_map: Dict[str, Dict[str, Any]] = {}
        for sr in cur.fetchall():
            sd = dict(zip(s_cols, sr))
            sid = _clean_str(sd.get("store_id")).removesuffix(".0")
            if sid:
                store_map[sid] = sd

        if target_dates:
            cand_dates = sorted({_normalize_date_str(d) for d in target_dates if _normalize_date_str(d)})
        else:
            custom_b0 = _normalize_date_str(run_row.get("delivery_date_b0"))
            custom_b9 = _normalize_date_str(run_row.get("delivery_date_b9"))
            if custom_b0 or custom_b9:
                c_set = set()
                for c_iso in (custom_b0, custom_b9):
                    if c_iso:
                        c_set.add(c_iso)
                        try:
                            c_dt = datetime.strptime(c_iso, "%Y-%m-%d").date()
                            c_set.add((c_dt + timedelta(days=1)).strftime("%Y-%m-%d"))
                        except Exception:
                            pass
                cand_dates = sorted(c_set)
            else:
                cand_dates = _compute_run_delivery_dates(
                    _normalize_date_str(run_row.get("run_date")) or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    _clean_str(run_row.get("cycle_type")) or "LUN-MER",
                )

        bolle_by_doc_id: Dict[str, Dict[str, Any]] = {}
        raw_id_by_doc_id: Dict[str, int] = {}
        if cand_dates:
            placeholders = ",".join("?" for _ in cand_dates)
            cur.execute(f"SELECT * FROM bolle WHERE data_consegna IN ({placeholders})", tuple(cand_dates))
            b_cols = [d[0] for d in cur.description]
            for br in cur.fetchall():
                bd = dict(zip(b_cols, br))
                built = build_bolla_payload(bd, store_map=store_map)
                if not built:
                    continue
                doc_id, payload, raw_id = built
                prev_payload = bolle_by_doc_id.get(doc_id)
                if prev_payload is not None:
                    prev_sp = prev_payload.get("spuntato", 0)
                    new_sp = payload.get("spuntato", 0)
                    if new_sp < prev_sp or (new_sp == prev_sp and raw_id <= raw_id_by_doc_id.get(doc_id, 0)):
                        continue
                bolle_by_doc_id[doc_id] = payload
                raw_id_by_doc_id[doc_id] = raw_id

        actual_dates = sorted({b["data_consegna"] for b in bolle_by_doc_id.values()} | set(cand_dates))

        eff_rid = _clean_int(run_row.get("id"), default=0, min_val=0, max_val=100000000)
        if eff_rid > 0:
            try:
                cur.execute(
                    """
                    SELECT store_code, brand, store_name, giro,
                           planned_textile, planned_others, vol_textile, weight_textile,
                           planned_shoes, vol_shoes, weight_shoes,
                           planned_ecom, vol_ecom, weight_ecom,
                           total_vol, total_weight, total_planned_crts
                    FROM planning_results
                    WHERE run_id = ?
                    """,
                    (eff_rid,),
                )
                pr_cols = [d[0] for d in cur.description]
                plan_items = []
                for pr_row in cur.fetchall():
                    pd_row = dict(zip(pr_cols, pr_row))
                    sc = _clean_str(pd_row.get("store_code"), 32).removesuffix(".0")
                    if not sc:
                        continue
                    plan_items.append(
                        {
                            "store_code": sc,
                            "brand": _clean_str(pd_row.get("brand"), 50) or "ZARA",
                            "store_name": _clean_str(pd_row.get("store_name"), 120),
                            "giro": _clean_str(pd_row.get("giro"), 32),
                            "planned_textile": round(_clean_float(pd_row.get("planned_textile"), 0.0), 3),
                            "planned_others": round(_clean_float(pd_row.get("planned_others"), 0.0), 3),
                            "vol_textile": round(_clean_float(pd_row.get("vol_textile"), 0.0), 4),
                            "weight_textile": round(_clean_float(pd_row.get("weight_textile"), 0.0), 3),
                            "planned_shoes": round(_clean_float(pd_row.get("planned_shoes"), 0.0), 3),
                            "vol_shoes": round(_clean_float(pd_row.get("vol_shoes"), 0.0), 4),
                            "weight_shoes": round(_clean_float(pd_row.get("weight_shoes"), 0.0), 3),
                            "planned_ecom": round(_clean_float(pd_row.get("planned_ecom"), 0.0), 3),
                            "vol_ecom": round(_clean_float(pd_row.get("vol_ecom"), 0.0), 4),
                            "weight_ecom": round(_clean_float(pd_row.get("weight_ecom"), 0.0), 3),
                            "total_vol": round(_clean_float(pd_row.get("total_vol"), 0.0), 4),
                            "total_weight": round(_clean_float(pd_row.get("total_weight"), 0.0), 3),
                            "total_planned_crts": round(_clean_float(pd_row.get("total_planned_crts"), 0.0), 3),
                        }
                    )
                if plan_items:
                    p_json = json.dumps(plan_items, separators=(",", ":"), ensure_ascii=False)
                    if len(p_json) <= 250000:
                        run_row["planning_items_json"] = p_json
            except Exception as plan_err:
                print(f"Warning serializing planning_items_json for run #{eff_rid}: {plan_err}")

            try:
                cur.execute(
                    """
                    SELECT store_code, SUM(COALESCE(bultos, 0)), SUM(COALESCE(volumen, 0))
                    FROM forecast_raw
                    WHERE run_id = ? AND UPPER(COALESCE(file_category, 'TOTAL')) = 'TOTAL'
                    GROUP BY store_code
                    """,
                    (eff_rid,),
                )
                fc_rows = cur.fetchall()
                if not fc_rows:
                    cur.execute(
                        """
                        SELECT store_code,
                               SUM(COALESCE(textile_attesi,0) + COALESCE(other_attesi,0) + COALESCE(shoes_attesi,0) + COALESCE(ecom_attesi,0)),
                               SUM(COALESCE(mc, 0))
                        FROM spunta_arrivi
                        WHERE run_id = ? AND COALESCE(is_barra9, 0) = 0
                        GROUP BY store_code
                        """,
                        (eff_rid,),
                    )
                    fc_rows = cur.fetchall()
                fc_map: Dict[str, Dict[str, float]] = {}
                for sc_raw, sb_raw, sv_raw in fc_rows:
                    sc = _clean_str(sc_raw, 32).removesuffix(".0")
                    if not sc or sc.upper() in ("NEGOZIO", "STORE ID", "EXTRA", "NONE"):
                        continue
                    fc_map[sc] = {
                        "bultos": round(_clean_float(sb_raw, 0.0), 3),
                        "vol": round(_clean_float(sv_raw, 0.0), 4),
                    }
                if fc_map:
                    fc_json = json.dumps(fc_map, separators=(",", ":"), ensure_ascii=False)
                    if len(fc_json) <= 100000:
                        run_row["forecast_totals_json"] = fc_json
            except Exception as fc_err:
                print(f"Warning serializing forecast_totals_json for run #{eff_rid}: {fc_err}")

        return run_row, store_map, bolle_by_doc_id, actual_dates
    finally:
        conn.close()


def delete_run_from_firestore(
    run_id: int,
    timeout: int = 12,
    id_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Deletes `runs/{run_id}` in Firestore (used when 17:00 delta replaces 14:00 run)."""
    cfg = get_firestore_sync_config()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}

    resolved_token = _clean_str(id_token)
    if not resolved_token:
        if not cfg["email"] or not cfg["password"]:
            return {"status": "skipped", "reason": "disabled_or_missing_credentials"}
        resolved_token = _sign_in_firebase(cfg["api_key"], cfg["email"], cfg["password"], timeout=timeout)

    base_url = _fs_base_url(cfg["project_id"])
    deleted = _fs_delete_doc(base_url, resolved_token, f"runs/{int(run_id)}", timeout=timeout)
    return {"status": "ok", "run_id": int(run_id), "deleted": deleted}


def sync_run_to_firestore(
    run_id: Optional[int] = None,
    db_path: Optional[Path] = None,
    target_dates: Optional[Sequence[str]] = None,
    replace_unchecked_dates: Optional[Sequence[str]] = None,
    dry_run: bool = False,
    timeout: int = 20,
    id_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Mirrors a local SQLite run and its corresponding delivery bolle to Firestore v2.
    Protects any already-checked (`spuntato == 1`) bolla in Firestore by updating ONLY
    its `prev_*` forecast fields and `updated_at`.
    """
    cfg = get_firestore_sync_config()
    resolved_token = _clean_str(id_token)
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}
    if not resolved_token and (not cfg["email"] or not cfg["password"]):
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}

    run_row, store_map, bolle_map, query_dates = _load_local_run_snapshot(
        run_id=run_id,
        db_path=db_path,
        target_dates=target_dates,
    )
    run_payload = build_run_payload(run_row)
    effective_run_id = run_payload["id"]

    if dry_run:
        return {
            "status": "dry_run",
            "run_id": effective_run_id,
            "run_date": run_payload["run_date"],
            "query_dates": query_dates,
            "bolle_ready": len(bolle_map),
            "stores_loaded": len(store_map),
        }

    if not resolved_token:
        resolved_token = _sign_in_firebase(cfg["api_key"], cfg["email"], cfg["password"], timeout=timeout)
    id_token = resolved_token
    base_url = _fs_base_url(cfg["project_id"])
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. Upsert runs/{run_id} while preserving immutable created_at if doc already exists
    run_doc_path = f"runs/{effective_run_id}"
    existing_run = _fs_get_doc(base_url, id_token, run_doc_path, timeout=timeout)
    run_write_payload = dict(run_payload)
    run_write_payload["run_id"] = effective_run_id
    run_write_payload["updated_at"] = now_iso
    run_write_payload["updated_by"] = "auto-sync-v1"
    for opt_field, opt_max in (
        ("perfume_data", 50000),
        ("special_breakdowns", 50000),
        ("planning_items_json", 250000),
        ("forecast_totals_json", 100000),
    ):
        raw_val = run_row.get(opt_field)
        if raw_val is not None:
            s_val = raw_val if isinstance(raw_val, str) else json.dumps(raw_val, separators=(",", ":"), ensure_ascii=False)
            if s_val and len(s_val) <= opt_max:
                run_write_payload[opt_field] = s_val
    if existing_run is not None:
        run_write_payload.pop("created_at", None)
    _fs_patch_doc(
        base_url,
        id_token,
        run_doc_path,
        run_write_payload,
        update_mask_fields=list(run_write_payload.keys()),
        timeout=timeout,
    )

    # 2. Fetch existing Firestore bolle across all relevant delivery dates
    all_dates_to_check = sorted(
        set(query_dates) | {_normalize_date_str(d) for d in (replace_unchecked_dates or []) if _normalize_date_str(d)}
    )
    existing_bolle = _fs_query_bolle_by_dates(base_url, id_token, all_dates_to_check, timeout=timeout)

    upserted_count = 0
    created_new_count = 0
    protected_spuntato_count = 0
    deleted_unchecked_count = 0

    for doc_id, b_payload in bolle_map.items():
        ex_doc = existing_bolle.get(doc_id)
        ex_sp = int(ex_doc.get("spuntato") or 0) if ex_doc else 0

        if ex_doc is not None and ex_sp == 1:
            # Protect operator's spunta count, sigillo, notes & intershops!
            # Only refresh forecast prev_* + updated_at so discrepancies appear live.
            protected_patch = {
                "prev_abbigl": b_payload["prev_abbigl"],
                "prev_calzat": b_payload["prev_calzat"],
                "prev_ecom": b_payload["prev_ecom"],
                "prev_others": b_payload["prev_others"],
                "prev_totale": b_payload["prev_totale"],
                "updated_at": now_iso,
            }
            _fs_patch_doc(
                base_url,
                id_token,
                f"bolle/{doc_id}",
                protected_patch,
                update_mask_fields=list(protected_patch.keys()),
                timeout=timeout,
            )
            protected_spuntato_count += 1
        else:
            full_patch = dict(b_payload)
            full_patch["updated_at"] = now_iso
            full_patch["run_id"] = effective_run_id
            _fs_patch_doc(
                base_url,
                id_token,
                f"bolle/{doc_id}",
                full_patch,
                update_mask_fields=list(full_patch.keys()),
                timeout=timeout,
            )
            upserted_count += 1
            if ex_doc is None:
                created_new_count += 1

    # 3. Clean up stale unchecked bolle if 17:00 delta replaced earlier 14:00 forecast
    if replace_unchecked_dates:
        replace_set = {_normalize_date_str(d) for d in replace_unchecked_dates if _normalize_date_str(d)}
        for ex_id, ex_doc in existing_bolle.items():
            if ex_id in bolle_map:
                continue
            if ex_doc.get("data_consegna") not in replace_set:
                continue
            if int(ex_doc.get("spuntato") or 0) == 1:
                continue  # NEVER delete checked bolle
            if _fs_delete_doc(base_url, id_token, f"bolle/{ex_id}", timeout=timeout):
                deleted_unchecked_count += 1

    # 4. Update meta/summary
    meta_existing = _fs_get_doc(base_url, id_token, "meta/summary", timeout=timeout) or {}
    merged_dates = sorted(
        {
            d
            for d in (list(meta_existing.get("bolle_dates") or []) + [b["data_consegna"] for b in bolle_map.values()])
            if isinstance(d, str) and _DATE_RE.match(d)
        },
        reverse=True,
    )[:90]

    existing_latest = meta_existing.get("latest_run")
    if isinstance(existing_latest, dict) and _clean_int(existing_latest.get("id"), 0, 0, 100000000) > effective_run_id:
        next_latest_run = existing_latest
    else:
        next_latest_run = run_payload

    prev_total_bolle = _clean_int(meta_existing.get("total_bolle"), 0, 0, 1000000)
    next_total_bolle = max(0, prev_total_bolle + created_new_count - deleted_unchecked_count)
    prev_total_stores = _clean_int(meta_existing.get("total_stores"), len(store_map), 0, 10000)

    meta_payload = {
        "bolle_dates": merged_dates,
        "latest_run": next_latest_run,
        "total_bolle": next_total_bolle,
        "total_stores": max(prev_total_stores, len(store_map)),
        "updated_at": now_iso,
        "updated_by": "auto-sync-v1",
    }
    _fs_patch_doc(
        base_url,
        id_token,
        "meta/summary",
        meta_payload,
        update_mask_fields=list(meta_payload.keys()),
        timeout=timeout,
    )

    return {
        "status": "ok",
        "run_id": effective_run_id,
        "bolle_upserted": upserted_count,
        "bolle_created_new": created_new_count,
        "bolle_protected_spuntato": protected_spuntato_count,
        "bolle_deleted_unchecked": deleted_unchecked_count,
    }


def _resolve_auth_token(
    cfg: Dict[str, Any],
    id_token: Optional[str] = None,
    timeout: int = 12,
) -> Optional[str]:
    if not cfg.get("enabled", True):
        return None
    tok = _clean_str(id_token)
    if tok:
        return tok
    if cfg.get("email") and cfg.get("password"):
        return _sign_in_firebase(cfg["api_key"], cfg["email"], cfg["password"], timeout=timeout)
    return None


def _fs_list_collection(
    base_url: str,
    id_token: str,
    collection_id: str,
    page_size: int = 200,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    headers = _auth_headers(id_token)
    raw_docs: List[Dict[str, Any]] = []
    page_token = ""
    while True:
        params: List[Tuple[str, str]] = [("pageSize", str(page_size))]
        if page_token:
            params.append(("pageToken", page_token))
        resp = requests.get(f"{base_url}/{collection_id}", headers=headers, params=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        for doc_obj in payload.get("documents") or []:
            raw_docs.append(_from_fs_doc(doc_obj))
        page_token = str(payload.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return raw_docs


def pull_stores_from_firestore(
    db_path: Optional[Path] = None,
    id_token: Optional[str] = None,
    timeout: int = 20,
    _preloaded_docs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Syncs authoritative store master data (`stores` collection) from Firestore v2
    into local SQLite `stores` (and keeps `B` second-delivery stores aligned).
    """
    if _preloaded_docs is None:
        cfg = get_firestore_sync_config()
        resolved_token = _resolve_auth_token(cfg, id_token=id_token, timeout=timeout)
        if not resolved_token:
            return {"status": "skipped", "reason": "disabled_or_missing_credentials"}
        base_url = _fs_base_url(cfg["project_id"])
        raw_docs = _fs_list_collection(base_url, resolved_token, "stores", page_size=300, timeout=timeout)
    else:
        raw_docs = _preloaded_docs

    if not raw_docs:
        return {"status": "ok", "stores_synced": 0}

    from src.db import get_connection, init_db, sync_b_stores

    target_db = db_path or DB_PATH
    init_db(db_path=target_db)

    synced = 0
    with get_connection(db_path=target_db) as conn:
        cur = conn.cursor()
        for sd in raw_docs:
            sid = _clean_str(sd.get("store_id") or sd.get("_doc_id")).removesuffix(".0")
            if not sid or sid in _EXCLUDED_STORES:
                continue
            brand = _clean_str(sd.get("brand") or sd.get("punto_vendita") or "ZARA", 50) or "ZARA"
            pv = _clean_str(sd.get("punto_vendita") or brand, 100) or brand
            attivo = "NO" if _clean_str(sd.get("attivo")).upper() == "NO" else "SI"
            sdopp = "SI" if _clean_str(sd.get("sdoppiamento_b9")).upper() == "SI" else "NO"
            cur.execute(
                """
                INSERT INTO stores (
                    store_id, store_name, punto_vendita, brand, giro, cod_sga, cc,
                    attivo, barra, stender, formula, ff, lavorazione, sdoppiamento_b9,
                    autista, cell_autista, tipo_mezzo, vettore, indirizzo, provincia,
                    autista_doppia, tipo_mezzo_doppia, scorporo_profumi, pezzi_profumi
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(store_id) DO UPDATE SET
                    store_name = excluded.store_name,
                    punto_vendita = excluded.punto_vendita,
                    brand = excluded.brand,
                    giro = excluded.giro,
                    cod_sga = excluded.cod_sga,
                    cc = excluded.cc,
                    attivo = excluded.attivo,
                    barra = COALESCE(NULLIF(excluded.barra, ''), stores.barra),
                    stender = COALESCE(NULLIF(excluded.stender, ''), stores.stender),
                    formula = COALESCE(NULLIF(excluded.formula, ''), stores.formula),
                    ff = COALESCE(NULLIF(excluded.ff, ''), stores.ff),
                    lavorazione = COALESCE(NULLIF(excluded.lavorazione, ''), stores.lavorazione),
                    sdoppiamento_b9 = excluded.sdoppiamento_b9,
                    autista = excluded.autista,
                    cell_autista = excluded.cell_autista,
                    tipo_mezzo = excluded.tipo_mezzo,
                    vettore = excluded.vettore,
                    indirizzo = excluded.indirizzo,
                    provincia = excluded.provincia,
                    autista_doppia = excluded.autista_doppia,
                    tipo_mezzo_doppia = excluded.tipo_mezzo_doppia,
                    scorporo_profumi = COALESCE(NULLIF(excluded.scorporo_profumi, ''), stores.scorporo_profumi),
                    pezzi_profumi = COALESCE(excluded.pezzi_profumi, stores.pezzi_profumi)
                """,
                (
                    sid,
                    _clean_str(sd.get("store_name"), 200) or f"STORE {sid}",
                    pv,
                    brand,
                    _clean_str(sd.get("giro"), 50),
                    _clean_int(sd.get("cod_sga"), 0, 0, 100000000),
                    _clean_str(sd.get("cc"), 100),
                    attivo,
                    _clean_str(sd.get("barra"), 50),
                    _clean_str(sd.get("stender"), 20),
                    _clean_str(sd.get("formula"), 50),
                    _clean_str(sd.get("ff"), 50),
                    _clean_str(sd.get("lavorazione"), 50),
                    sdopp,
                    _clean_str(sd.get("autista"), 100),
                    _clean_str(sd.get("cell_autista"), 50),
                    _clean_str(sd.get("tipo_mezzo"), 100),
                    _clean_str(sd.get("vettore"), 100) or "LACCHI SPA",
                    _clean_str(sd.get("indirizzo"), 300),
                    _clean_str(sd.get("provincia"), 50),
                    _clean_str(sd.get("autista_doppia"), 100),
                    _clean_str(sd.get("tipo_mezzo_doppia"), 100),
                    _clean_str(sd.get("scorporo_profumi"), 20),
                    _clean_int(sd.get("pezzi_profumi"), 0, 0, 100000),
                ),
            )
            synced += 1
        sync_b_stores(conn)
        conn.commit()

    return {"status": "ok", "stores_synced": synced}


def fetch_bolle_from_firestore(
    dates: Sequence[str],
    id_token: Optional[str] = None,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """
    Fetches live Firestore `bolle` documents for the requested `data_consegna` dates.
    """
    cfg = get_firestore_sync_config()
    resolved_token = _resolve_auth_token(cfg, id_token=id_token, timeout=timeout)
    if not resolved_token:
        return []
    base_url = _fs_base_url(cfg["project_id"])
    clean_dates = [_normalize_date_str(d) for d in dates if _normalize_date_str(d)]
    if not clean_dates:
        return []
    docs_map = _fs_query_bolle_by_dates(base_url, resolved_token, clean_dates, timeout=timeout)
    return list(docs_map.values())


def pull_runs_from_firestore(
    db_path: Optional[Path] = None,
    id_token: Optional[str] = None,
    timeout: int = 20,
    _preloaded_docs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Syncs `runs` (plus embedded `planning_items_json` -> `planning_results` and
    `forecast_totals_json` -> `forecast_raw`) from Firestore v2 into local SQLite,
    and advances `sqlite_sequence` so new runs never collide with historical IDs.
    """
    if _preloaded_docs is None:
        cfg = get_firestore_sync_config()
        resolved_token = _resolve_auth_token(cfg, id_token=id_token, timeout=timeout)
        if not resolved_token:
            return {"status": "skipped", "reason": "disabled_or_missing_credentials"}
        base_url = _fs_base_url(cfg["project_id"])
        raw_docs = _fs_list_collection(base_url, resolved_token, "runs", page_size=200, timeout=timeout)
    else:
        raw_docs = _preloaded_docs

    from src.db import get_connection, init_db

    target_db = db_path or DB_PATH
    init_db(db_path=target_db)

    if not raw_docs:
        return {"status": "ok", "runs_synced": 0, "planning_runs_restored": 0, "forecast_runs_restored": 0}

    runs_synced = 0
    planning_runs_restored = 0
    forecast_runs_restored = 0

    with get_connection(db_path=target_db) as conn:
        cur = conn.cursor()
        deleted_ids = set()
        try:
            cur.execute("SELECT run_id FROM deleted_runs")
            deleted_ids = {int(r[0]) for r in cur.fetchall() if r[0] is not None}
        except Exception:
            deleted_ids = set()

        for rd in raw_docs:
            rid = _clean_int(rd.get("id") or rd.get("run_id") or rd.get("_doc_id"), 0, 0, 100000000)
            if rid <= 0 or rid in deleted_ids:
                continue

            run_date = _normalize_date_str(rd.get("run_date")) or "2026-01-01"
            cycle_type = _clean_str(rd.get("cycle_type"), 50) or "LUN-MER"
            status = _clean_str(rd.get("status"), 50) or "COMPLETED"
            notes = _clean_str(rd.get("notes"), 2000)
            created_at = _clean_str(rd.get("created_at"), 64) or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            p_raw = rd.get("perfume_data")
            p_str = (
                p_raw
                if isinstance(p_raw, str)
                else (json.dumps(p_raw, ensure_ascii=False) if p_raw is not None else "")
            )
            sb_raw = rd.get("special_breakdowns")
            sb_str = (
                sb_raw
                if isinstance(sb_raw, str)
                else (json.dumps(sb_raw, ensure_ascii=False) if sb_raw is not None else "")
            )

            deliv_b0 = _normalize_date_str(rd.get("delivery_date_b0"))
            deliv_b9 = _normalize_date_str(rd.get("delivery_date_b9"))
            cur.execute(
                """
                INSERT INTO runs (
                    id, run_date, cycle_type, status, notes,
                    total_bultos, total_volume, total_weight, total_pedane,
                    perfume_data, special_breakdowns, created_at,
                    delivery_date_b0, delivery_date_b9
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    run_date = excluded.run_date,
                    cycle_type = excluded.cycle_type,
                    status = excluded.status,
                    notes = excluded.notes,
                    total_bultos = excluded.total_bultos,
                    total_volume = excluded.total_volume,
                    total_weight = excluded.total_weight,
                    total_pedane = excluded.total_pedane,
                    perfume_data = COALESCE(NULLIF(excluded.perfume_data, ''), runs.perfume_data),
                    special_breakdowns = COALESCE(NULLIF(excluded.special_breakdowns, ''), runs.special_breakdowns),
                    delivery_date_b0 = COALESCE(NULLIF(excluded.delivery_date_b0, ''), runs.delivery_date_b0),
                    delivery_date_b9 = COALESCE(NULLIF(excluded.delivery_date_b9, ''), runs.delivery_date_b9)
                """,
                (
                    rid,
                    run_date,
                    cycle_type,
                    status,
                    notes,
                    max(0.0, _clean_float(rd.get("total_bultos"), 0.0)),
                    max(0.0, _clean_float(rd.get("total_volume"), 0.0)),
                    max(0.0, _clean_float(rd.get("total_weight"), 0.0)),
                    max(0.0, _clean_float(rd.get("total_pedane"), 0.0)),
                    p_str,
                    sb_str,
                    created_at,
                    deliv_b0,
                    deliv_b9,
                ),
            )
            runs_synced += 1

            plan_raw = rd.get("planning_items_json")
            if isinstance(plan_raw, str) and plan_raw.strip():
                try:
                    plan_items = json.loads(plan_raw)
                    if isinstance(plan_items, list) and plan_items:
                        cur.execute("DELETE FROM planning_results WHERE run_id = ?", (rid,))
                        cur.executemany(
                            """
                            INSERT INTO planning_results (
                                run_id, store_code, brand, store_name, giro,
                                planned_textile, received_textile, planned_others, received_others,
                                vol_textile, weight_textile,
                                planned_shoes, received_shoes, vol_shoes, weight_shoes,
                                planned_ecom, received_ecom, vol_ecom, weight_ecom,
                                total_vol, total_weight, total_planned_crts, total_received_crts, intershops
                            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0, ?, ?, ?, 0, ?, ?, ?, 0, ?, ?, ?, ?, ?, 0, '')
                            """,
                            [
                                (
                                    rid,
                                    _clean_str(it.get("store_code"), 32),
                                    _clean_str(it.get("brand"), 50) or "ZARA",
                                    _clean_str(it.get("store_name"), 120),
                                    _clean_str(it.get("giro"), 32),
                                    _clean_float(it.get("planned_textile"), 0.0),
                                    _clean_float(it.get("planned_others"), 0.0),
                                    _clean_float(it.get("vol_textile"), 0.0),
                                    _clean_float(it.get("weight_textile"), 0.0),
                                    _clean_float(it.get("planned_shoes"), 0.0),
                                    _clean_float(it.get("vol_shoes"), 0.0),
                                    _clean_float(it.get("weight_shoes"), 0.0),
                                    _clean_float(it.get("planned_ecom"), 0.0),
                                    _clean_float(it.get("vol_ecom"), 0.0),
                                    _clean_float(it.get("weight_ecom"), 0.0),
                                    _clean_float(it.get("total_vol"), 0.0),
                                    _clean_float(it.get("total_weight"), 0.0),
                                    _clean_float(it.get("total_planned_crts"), 0.0),
                                )
                                for it in plan_items
                                if isinstance(it, dict) and _clean_str(it.get("store_code"), 32)
                            ],
                        )
                        planning_runs_restored += 1
                except Exception as p_err:
                    print(f"Warning restoring planning_items_json for run #{rid}: {p_err}")

            fc_raw = rd.get("forecast_totals_json")
            if isinstance(fc_raw, str) and fc_raw.strip():
                try:
                    fc_map = json.loads(fc_raw)
                    if isinstance(fc_map, dict) and fc_map:
                        cur.execute(
                            "DELETE FROM forecast_raw WHERE run_id = ? AND UPPER(COALESCE(file_category, 'TOTAL')) = 'TOTAL'",
                            (rid,),
                        )
                        cur.executemany(
                            """
                            INSERT INTO forecast_raw (
                                run_id, file_category, store_code, raw_tienda,
                                p_colgada, paqueteria, peso, volumen, bultos
                            ) VALUES (?, 'TOTAL', ?, '', 0, 0, 0, ?, ?)
                            """,
                            [
                                (
                                    rid,
                                    _clean_str(sc, 32),
                                    _clean_float((vals or {}).get("vol"), 0.0),
                                    _clean_float((vals or {}).get("bultos"), 0.0),
                                )
                                for sc, vals in fc_map.items()
                                if _clean_str(sc, 32)
                            ],
                        )
                        forecast_runs_restored += 1
                except Exception as f_err:
                    print(f"Warning restoring forecast_totals_json for run #{rid}: {f_err}")

        # Prevent ephemeral SQLite AUTOINCREMENT from resetting run IDs back to 1
        cur.execute("SELECT MAX(id) FROM runs")
        max_row = cur.fetchone()
        max_id = int(max_row[0] or 0) if max_row else 0
        if max_id > 0:
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'")
            if cur.fetchone():
                cur.execute("SELECT seq FROM sqlite_sequence WHERE name = 'runs'")
                seq_row = cur.fetchone()
                if seq_row is None:
                    cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('runs', ?)", (max_id,))
                elif int(seq_row[0] or 0) < max_id:
                    cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'runs'", (max_id,))
        conn.commit()

    return {
        "status": "ok",
        "runs_synced": runs_synced,
        "planning_runs_restored": planning_runs_restored,
        "forecast_runs_restored": forecast_runs_restored,
    }


_EMAIL_SETTING_KEYS = (
    "smtp_host",
    "smtp_port",
    "smtp_user",
    "smtp_password",
    "smtp_security",
    "sender_name",
    "default_to",
    "default_cc",
    "planner_to",
    "planner_cc",
    "planner_auto_enabled",
    "subject_template",
    "body_template",
    "imap_host",
    "imap_user",
    "imap_password",
)


def pull_admin_settings_from_firestore(
    db_path: Optional[Path] = None,
    id_token: Optional[str] = None,
    timeout: int = 15,
    _preloaded_email: Optional[Dict[str, Any]] = None,
    _preloaded_extranet: Optional[Dict[str, Any]] = None,
    _use_preloaded: bool = False,
) -> Dict[str, Any]:
    """
    Syncs `admin_settings/email` and `admin_settings/extranet` from Firestore v2
    into local SQLite `app_settings` (and local config files when using default DB_PATH),
    never triggering a legacy Google Sheets push.
    """
    if not _use_preloaded:
        cfg = get_firestore_sync_config()
        resolved_token = _resolve_auth_token(cfg, id_token=id_token, timeout=timeout)
        if not resolved_token:
            return {"status": "skipped", "reason": "disabled_or_missing_credentials"}
        base_url = _fs_base_url(cfg["project_id"])
        try:
            email_doc = _fs_get_doc(base_url, resolved_token, "admin_settings/email", timeout=timeout)
        except Exception as err:
            print(f"Warning reading admin_settings/email: {err}")
            email_doc = None
        try:
            extranet_doc = _fs_get_doc(base_url, resolved_token, "admin_settings/extranet", timeout=timeout)
        except Exception as err:
            print(f"Warning reading admin_settings/extranet: {err}")
            extranet_doc = None
    else:
        email_doc = _preloaded_email
        extranet_doc = _preloaded_extranet

    from src.db import init_db, set_app_setting

    target_db = db_path or DB_PATH
    init_db(db_path=target_db)
    is_default_db = db_path is None or Path(db_path) == DB_PATH
    email_synced = False
    extranet_synced = False

    if isinstance(email_doc, dict):
        email_cfg: Dict[str, Any] = {}
        for k in _EMAIL_SETTING_KEYS:
            if k == "smtp_port":
                if email_doc.get("smtp_port") is not None:
                    email_cfg["smtp_port"] = _clean_int(email_doc.get("smtp_port"), 587, 1, 65535)
            elif k == "planner_auto_enabled":
                if "planner_auto_enabled" in email_doc and email_doc.get("planner_auto_enabled") is not None:
                    email_cfg["planner_auto_enabled"] = bool(email_doc.get("planner_auto_enabled"))
            elif email_doc.get(k) is not None:
                v_str = _clean_str(email_doc.get(k))
                if v_str or k in ("default_to", "default_cc", "planner_to", "planner_cc"):
                    email_cfg[k] = v_str
        if email_cfg:
            raw_json = json.dumps(email_cfg, ensure_ascii=False, indent=2)
            set_app_setting("email_config_json", raw_json, db_path=target_db)
            if is_default_db:
                try:
                    em_file = DATA_DIR / "email_config.json"
                    em_file.parent.mkdir(parents=True, exist_ok=True)
                    em_file.write_text(raw_json, encoding="utf-8")
                except Exception:
                    pass
                imap_cfg = {}
                if email_cfg.get("imap_host"):
                    imap_cfg["imap_host"] = email_cfg["imap_host"]
                if email_cfg.get("imap_user"):
                    imap_cfg["imap_user"] = email_cfg["imap_user"]
                if email_cfg.get("imap_password"):
                    imap_cfg["imap_password"] = email_cfg["imap_password"]
                if imap_cfg:
                    try:
                        from src.perfume_inbox import save_perfume_inbox_config

                        save_perfume_inbox_config(imap_cfg)
                    except Exception:
                        pass
            email_synced = True

    if isinstance(extranet_doc, dict):
        ex_u = _clean_str(extranet_doc.get("username"), 200)
        ex_p = _clean_str(extranet_doc.get("password"), 200)
        if ex_u and ex_p:
            set_app_setting("extranet_user", ex_u, db_path=target_db)
            set_app_setting("extranet_pass", ex_p, db_path=target_db)
            if is_default_db:
                try:
                    c_data: Dict[str, Any] = {}
                    if CLOUD_CONFIG_FILE.exists():
                        try:
                            c_data = json.loads(CLOUD_CONFIG_FILE.read_text(encoding="utf-8"))
                            if not isinstance(c_data, dict):
                                c_data = {}
                        except Exception:
                            c_data = {}
                    c_data["extranet_user"] = ex_u
                    c_data["extranet_pass"] = ex_p
                    CLOUD_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
                    CLOUD_CONFIG_FILE.write_text(json.dumps(c_data, indent=2), encoding="utf-8")
                except Exception:
                    pass
            extranet_synced = True

    return {
        "status": "ok",
        "email_synced": email_synced,
        "extranet_synced": extranet_synced,
    }


def push_email_config_to_firestore(
    cfg: Dict[str, Any],
    id_token: Optional[str] = None,
    updated_by: str = "admin",
    timeout: int = 15,
) -> Dict[str, Any]:
    """Persists sanitized SMTP/IMAP configuration into Firestore `admin_settings/email`."""
    fs_cfg = get_firestore_sync_config()
    resolved_token = _resolve_auth_token(fs_cfg, id_token=id_token, timeout=timeout)
    if not resolved_token:
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}

    base_url = _fs_base_url(fs_cfg["project_id"])
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    max_lens = {
        "smtp_host": 254,
        "smtp_user": 254,
        "smtp_password": 500,
        "smtp_security": 50,
        "sender_name": 200,
        "default_to": 2000,
        "default_cc": 2000,
        "planner_to": 2000,
        "planner_cc": 2000,
        "subject_template": 500,
        "body_template": 10000,
        "imap_host": 254,
        "imap_user": 254,
        "imap_password": 500,
    }
    payload: Dict[str, Any] = {
        "updated_at": now_iso,
        "updated_by": _clean_str(updated_by, 128) or "admin",
    }
    for k in _EMAIL_SETTING_KEYS:
        if k == "smtp_port":
            payload["smtp_port"] = _clean_int(cfg.get("smtp_port"), 587, 1, 65535)
        elif k == "planner_auto_enabled":
            payload["planner_auto_enabled"] = bool(cfg.get("planner_auto_enabled", True))
        elif k in cfg and cfg.get(k) is not None:
            payload[k] = _clean_str(cfg.get(k), max_lens.get(k, 500))

    if "imap_host" not in payload and payload.get("smtp_host"):
        try:
            from src.perfume_inbox import _infer_imap_host

            payload["imap_host"] = _clean_str(_infer_imap_host(payload["smtp_host"]), 254)
        except Exception:
            pass
    if "imap_user" not in payload and payload.get("smtp_user"):
        payload["imap_user"] = payload["smtp_user"]
    if "imap_password" not in payload and payload.get("smtp_password"):
        payload["imap_password"] = payload["smtp_password"]

    _fs_patch_doc(
        base_url,
        resolved_token,
        "admin_settings/email",
        payload,
        update_mask_fields=list(payload.keys()),
        timeout=timeout,
    )
    return {"status": "ok"}


def push_extranet_credentials_to_firestore(
    username: str,
    password: str,
    id_token: Optional[str] = None,
    updated_by: str = "admin",
    timeout: int = 15,
) -> Dict[str, Any]:
    """Persists Inditex Extranet credentials into Firestore `admin_settings/extranet`."""
    u = _clean_str(username, 200)
    p = _clean_str(password, 200)
    if not u or not p:
        raise ValueError("Username e password Extranet sono obbligatori")

    fs_cfg = get_firestore_sync_config()
    resolved_token = _resolve_auth_token(fs_cfg, id_token=id_token, timeout=timeout)
    if not resolved_token:
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}

    base_url = _fs_base_url(fs_cfg["project_id"])
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "username": u,
        "password": p,
        "updated_at": now_iso,
        "updated_by": _clean_str(updated_by, 128) or "admin",
    }
    _fs_patch_doc(
        base_url,
        resolved_token,
        "admin_settings/extranet",
        payload,
        update_mask_fields=list(payload.keys()),
        timeout=timeout,
    )
    return {"status": "ok", "username": u}


def pull_all_from_firestore(
    db_path: Optional[Path] = None,
    id_token: Optional[str] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    """
    Replaces legacy Google Sheets `pull_all_from_cloud`: resolves Firebase token once,
    fetches `stores`, `runs`, and `admin_settings` concurrently over HTTP, then applies
    SQLite updates sequentially on the calling thread.
    """
    cfg = get_firestore_sync_config()
    resolved_token = _resolve_auth_token(cfg, id_token=id_token, timeout=timeout)
    if not resolved_token:
        return {"status": "skipped", "reason": "disabled_or_missing_credentials"}

    base_url = _fs_base_url(cfg["project_id"])

    def _safe_get(path: str) -> Optional[Dict[str, Any]]:
        try:
            return _fs_get_doc(base_url, resolved_token, path, timeout=timeout)
        except Exception as err:
            print(f"Warning Firestore pull {path}: {err}")
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_stores = pool.submit(_fs_list_collection, base_url, resolved_token, "stores", 300, timeout)
        f_runs = pool.submit(_fs_list_collection, base_url, resolved_token, "runs", 200, timeout)
        f_email = pool.submit(_safe_get, "admin_settings/email")
        f_ext = pool.submit(_safe_get, "admin_settings/extranet")

        store_docs = f_stores.result()
        run_docs = f_runs.result()
        email_doc = f_email.result()
        ext_doc = f_ext.result()

    res_stores = pull_stores_from_firestore(db_path=db_path, _preloaded_docs=store_docs)
    res_runs = pull_runs_from_firestore(db_path=db_path, _preloaded_docs=run_docs)
    res_settings = pull_admin_settings_from_firestore(
        db_path=db_path,
        _preloaded_email=email_doc,
        _preloaded_extranet=ext_doc,
        _use_preloaded=True,
    )

    return {
        "status": "ok",
        "stores": res_stores,
        "runs": res_runs,
        "settings": res_settings,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Mirror Zara Logistics Hub runs & bolle to Firestore v2")
    parser.add_argument("--run-id", type=int, default=None, help="Specific run ID to sync")
    parser.add_argument("--latest", action="store_true", help="Sync latest run from local DB")
    parser.add_argument("--dry-run", action="store_true", help="Inspect local data without writing to Firestore")
    args = parser.parse_args()

    res = sync_run_to_firestore(
        run_id=None if args.latest else args.run_id,
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
