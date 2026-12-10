"""
FastAPI backend service (`zara-import-api`) for Firebase v2 All-in-One "Import & Previsione".

Runs alongside the Streamlit v1 app using the exact same Docker image, deployed on Cloud Run
with `--command=python --args=-m,src.v2_api_server`.
Enforces Firebase Auth ID Token verification + Firestore role checks (`admin` / `ufficio`),
streams live progress via SSE, runs Extranet scraping or manual .xls classification + pipeline,
mirrors runs & bolle directly to Firestore v2 using the caller's verified token, and serves
generated Excel/ZIP files for direct download.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import pandas as pd
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from src.auto_operativa import build_auto_email_payload, execute_delta_check_run
from src.bolle_manager import compute_inditex_delivery_dates, get_actuals_for_planner, init_bolle_tables
from src.cloud_sync import (
    get_extranet_credentials,
    pull_all_from_cloud,
    set_extranet_credentials,
)
from src.config import DATA_DIR, OUTPUT_DIR, PLANNER_TEMPLATE_FILE
from src.db import (
    delete_run,
    get_connection,
    get_email_config,
    get_run_details,
    get_stores_df,
    init_db,
    save_email_config,
)
from src.engine import compute_planning_roma
from src.exporters import export_planner_roma
from src.firestore_sync import (
    delete_run_from_firestore,
    fetch_bolle_from_firestore,
    pull_all_from_firestore,
    pull_stores_from_firestore,
    push_email_config_to_firestore,
    push_extranet_credentials_to_firestore,
    verify_firebase_id_token,
)
from src.mailer import send_operativa_email, send_test_email
from src.parsers import NamedBytesIO, classify_uploaded_files
from src.pipeline import run_pipeline
from src.scraper import InditexExtranetScraper
from src.tms_xml_exporter import create_tms_xml_zip_bytes
from src.utils import format_date_it, get_cycle_date_range

ALLOWED_FILE_KEYS = {
    "sintesi",
    "zara",
    "sga0",
    "sga9",
    "planner",
    "operativa_zip",
    "tms_xml_zip",
}

_FILE_KEY_DISK_PATTERNS = {
    "sintesi": ["Sintesi_Operativa.xlsx"],
    "zara": ["ZARA.xlsx"],
    "sga0": ["barrazero_Sga.xlsx"],
    "sga9": ["barranove_Sga.xlsx"],
    "planner": ["PLANNER ROMA _*.xlsx"],
    "operativa_zip": ["File_Operativa_*.zip"],
    "tms_xml_zip": ["tms_xml/TMS_XML_Ordini_*.zip", "TMS_XML_Ordini_*.zip"],
}

_DEFAULT_ORIGINS = [
    "https://zara-hub-lacchi.web.app",
    "https://zara-hub-lacchi.firebaseapp.com",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

_EXTRA_ORIGINS = [
    x.strip()
    for x in os.getenv("V2_API_CORS_ORIGINS", "").split(",")
    if x.strip()
]

_DB_LOCK = threading.Lock()
_LAST_FS_PULL_TS = 0.0
_LAST_LEGACY_PULL_TS = 0.0
_RUN_FILES_LOCK = threading.Lock()
_RUN_FILES_CACHE: Dict[int, Dict[str, Path]] = {}

app = FastAPI(title="Zara Logistics Hub v2 Import API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(_DEFAULT_ORIGINS + _EXTRA_ORIGINS)),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)


class ExtranetImportRequest(BaseModel):
    run_date: Optional[str] = None
    cycle_type: str = Field(default="LUN-MER", pattern="^(LUN-MER|GIOV-DOM)$")
    desde_date: Optional[str] = None
    hasta_date: Optional[str] = None
    notes: str = ""
    perfume_corrections: Dict[str, float] = Field(default_factory=dict)
    fetch_perfumes_email: bool = False
    send_email: bool = True


class DeltaCheckRequest(BaseModel):
    target_date: Optional[str] = None


class ExtranetCredentialsRequest(BaseModel):
    username: str
    password: str


class EmailConfigUpdateRequest(BaseModel):
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    default_to: Optional[str] = None
    default_cc: Optional[str] = None
    sender_name: Optional[str] = None


class EmailTestRequest(BaseModel):
    recipient: str


class PlannerRequest(BaseModel):
    run_id: Optional[int] = None
    run_date: Optional[str] = None
    dates: List[str] = Field(default_factory=list)
    delivery_date: Optional[str] = None
    include_ascoli_shift: bool = True


def _parse_iso_date(val: Optional[str], fallback: Optional[date] = None) -> date:
    if val:
        s = str(val).strip()[:10]
        return datetime.strptime(s, "%Y-%m-%d").date()
    return fallback or datetime.now().date()


def _format_filename_date(val: Optional[str]) -> str:
    s = str(val or "").strip()[:10]
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}-{s[5:7]}-{s[0:4]}"
    if len(s) == 10 and "/" in s:
        return s.replace("/", "-")
    return datetime.now().strftime("%d-%m-%Y")


def require_roles(allowed_roles: Sequence[str] = ("admin", "ufficio")):
    def _dep(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Header Authorization Bearer mancante")
        token = authorization.split(" ", 1)[1].strip()
        if not token:
            raise HTTPException(status_code=401, detail="Token Firebase mancante")
        try:
            return verify_firebase_id_token(token, allowed_roles=allowed_roles)
        except PermissionError as perm_err:
            raise HTTPException(status_code=403, detail=str(perm_err))
        except ValueError as val_err:
            raise HTTPException(status_code=401, detail=str(val_err))
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Errore verifica token Firebase: {exc}")

    return _dep


def _ensure_db_ready(force_pull: bool = False, id_token: Optional[str] = None) -> None:
    global _LAST_FS_PULL_TS, _LAST_LEGACY_PULL_TS
    with _DB_LOCK:
        init_db()
        init_bolle_tables()
        now = time.time()
        if force_pull or (now - _LAST_FS_PULL_TS > 30.0):
            try:
                pull_all_from_firestore(id_token=id_token, timeout=20)
            except Exception as fs_exc:
                print(f"Warning v2_api _ensure_db_ready firestore pull: {fs_exc}")
            _LAST_FS_PULL_TS = time.time()
        if os.getenv("LEGACY_SHEETS_SYNC_ENABLED", "0") == "1" and (force_pull or (now - _LAST_LEGACY_PULL_TS > 60.0)):
            try:
                pull_all_from_cloud(timeout=35)
            except Exception as exc:
                print(f"Warning v2_api _ensure_db_ready legacy cloud pull: {exc}")
            _LAST_LEGACY_PULL_TS = time.time()


def _cache_run_files(run_id: int, exported_files: Dict[str, Any]) -> List[str]:
    clean_map: Dict[str, Path] = {}
    for key, path_val in (exported_files or {}).items():
        if key in ALLOWED_FILE_KEYS and path_val:
            p = Path(path_val)
            if p.exists():
                clean_map[key] = p
    with _RUN_FILES_LOCK:
        _RUN_FILES_CACHE[int(run_id)] = clean_map
    return sorted(clean_map.keys())


def _resolve_run_file(run_id: int, file_key: str) -> Optional[Path]:
    if file_key not in ALLOWED_FILE_KEYS:
        return None
    out_root = OUTPUT_DIR.resolve()
    with _RUN_FILES_LOCK:
        cached = (_RUN_FILES_CACHE.get(int(run_id)) or {}).get(file_key)
    if cached and cached.exists():
        resolved = cached.resolve()
        if resolved.is_relative_to(out_root):
            return resolved

    for run_dir in sorted(OUTPUT_DIR.glob(f"run_{int(run_id)}_*"), reverse=True):
        if not run_dir.is_dir():
            continue
        for pat in _FILE_KEY_DISK_PATTERNS.get(file_key, []):
            for match in run_dir.glob(pat):
                if match.is_file():
                    resolved = match.resolve()
                    if resolved.is_relative_to(out_root):
                        return resolved
    return None


def _sse_format(event: str, payload: Dict[str, Any]) -> str:
    data_str = json.dumps(payload, default=str, ensure_ascii=False)
    return f"event: {event}\ndata: {data_str}\n\n"


def _stream_job(worker_fn: Callable[[Callable[[str, Dict[str, Any]], None]], None]) -> StreamingResponse:
    q: queue.Queue[Optional[Tuple[str, Dict[str, Any]]]] = queue.Queue()

    def emit(event: str, payload: Dict[str, Any]) -> None:
        q.put((event, payload))

    def _runner() -> None:
        try:
            worker_fn(emit)
        except Exception as exc:
            q.put(("error", {"message": str(exc)}))
        finally:
            q.put(None)

    threading.Thread(target=_runner, daemon=True).start()

    def _gen():
        while True:
            try:
                item = q.get(timeout=10.0)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if item is None:
                break
            ev_name, ev_data = item
            yield _sse_format(ev_name, ev_data)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _send_optional_operativa_email(run_res: Dict[str, Any]) -> Tuple[bool, str]:
    email_cfg = get_email_config()
    to_raw = str(email_cfg.get("default_to") or email_cfg.get("to_recipients") or "")
    cc_raw = str(email_cfg.get("default_cc") or email_cfg.get("cc_recipients") or "")
    to_list = [x.strip() for x in to_raw.split(",") if x.strip()]
    cc_list = [x.strip() for x in cc_raw.split(",") if x.strip()]
    if not to_list:
        return False, "Nessun destinatario configurato in Configurazione Email."
    subj, body, att_paths = build_auto_email_payload(run_res)
    return send_operativa_email(
        recipients=to_list,
        subject=subj,
        body_text=body,
        attachment_paths=att_paths,
        cc_recipients=cc_list,
        smtp_config=email_cfg,
    )


def _build_done_payload(
    res: Dict[str, Any],
    run_date_str: str,
    cycle_type: str,
    email_ok: Optional[bool],
    email_msg: str,
) -> Dict[str, Any]:
    run_id = int(res["run_id"])
    available_files = _cache_run_files(run_id, res.get("exported_files") or {})
    date_b9, date_b0 = compute_inditex_delivery_dates(run_date_str, cycle_type)
    totals = res.get("totals") or {}
    return {
        "status": "ok",
        "run_id": run_id,
        "run_date": run_date_str,
        "cycle_type": cycle_type,
        "date_b0": date_b0.strftime("%Y-%m-%d"),
        "date_b9": date_b9.strftime("%Y-%m-%d"),
        "totals": {
            "total_bultos": float(totals.get("total_bultos") or 0),
            "total_volume": float(totals.get("total_volume") or 0),
            "total_weight": float(totals.get("total_weight") or 0),
            "total_pedane": float(totals.get("total_pedane") or 0),
        },
        "gcs_upload": res.get("gcs_upload"),
        "firestore_sync": res.get("firestore_sync"),
        "email_ok": email_ok,
        "email_message": email_msg,
        "available_files": available_files,
        "new_stores_alert": res.get("new_stores_alert") or [],
    }


@app.get("/api/v2/health")
def health():
    return {"status": "ok", "service": "zara-import-api", "version": "2.0"}


@app.get("/api/v2/status")
def status(actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio")))):
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    ex_user, _ = get_extranet_credentials()
    df_stores = get_stores_df()
    perfume_stores: List[Dict[str, str]] = []
    if not df_stores.empty:
        if "scorporo_profumi" in df_stores.columns:
            sub = df_stores[df_stores["scorporo_profumi"].fillna("NO").astype(str).str.upper() == "SI"]
        else:
            sub = df_stores[df_stores["store_id"].astype(str).isin(["3680", "9226", "3591"])]
        for _, row in sub.iterrows():
            perfume_stores.append(
                {
                    "store_id": str(row.get("store_id") or "").strip(),
                    "store_name": str(row.get("store_name") or "").strip(),
                }
            )
    return {
        "status": "ok",
        "actor": {"email": actor["email"], "role": actor["role"], "label": actor.get("label", "")},
        "extranet_user": ex_user,
        "perfume_stores": perfume_stores,
    }


@app.post("/api/v2/perfumes/fetch-email")
def fetch_perfumes_email(actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio")))):
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    from src.perfume_inbox import fetch_latest_perfumes_from_email

    return fetch_latest_perfumes_from_email()


@app.post("/api/v2/import/extranet")
def import_extranet(
    req: ExtranetImportRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    def worker(emit: Callable[[str, Dict[str, Any]], None]) -> None:
        emit("progress", {"pct": 5, "message": "Sincronizzazione DB e anagrafica Firestore..."})
        _ensure_db_ready(force_pull=True, id_token=actor["id_token"])

        ref_dt = _parse_iso_date(req.run_date)
        run_date_str = ref_dt.strftime("%Y-%m-%d")
        cycle_type = req.cycle_type
        default_desde, default_hasta = get_cycle_date_range(cycle_type, ref_dt)
        sc_desde = _parse_iso_date(req.desde_date, fallback=default_desde)
        sc_hasta = _parse_iso_date(req.hasta_date, fallback=default_hasta)

        perf_map = {str(k): float(v or 0) for k, v in (req.perfume_corrections or {}).items()}
        perf_note = ""
        if req.fetch_perfumes_email:
            emit("progress", {"pct": 10, "message": "Controllo email profumi in corso..."})
            try:
                from src.perfume_inbox import fetch_latest_perfumes_from_email

                p_res = fetch_latest_perfumes_from_email()
                if p_res.get("status") == "ok" and p_res.get("perfumes"):
                    for k, v in p_res["perfumes"].items():
                        perf_map[str(k)] = float(v or 0)
                    p_details = ", ".join(f"{k}: {int(v)}pz" for k, v in p_res["perfumes"].items())
                    perf_note = f" (Profumi email: {p_details})"
            except Exception as exc:
                emit("progress", {"pct": 12, "message": f"Avviso lettura profumi: {exc}"})

        ex_user, ex_pass = get_extranet_credentials()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        temp_extract_dir = DATA_DIR / "downloads" / f"v2_extranet_{ts}"
        temp_extract_dir.mkdir(parents=True, exist_ok=True)

        emit("progress", {"pct": 15, "message": f"Connessione a Inditex Extranet ({ex_user})..."})

        def on_scrape_progress(msg: str, pct: int) -> None:
            scaled = max(15, min(88, int(pct)))
            emit("progress", {"pct": scaled, "message": msg})

        scraper = InditexExtranetScraper(
            username=ex_user,
            password=ex_pass,
            headless=True,
            progress_callback=on_scrape_progress,
        )
        scraper.scrape_all(
            desde_date=sc_desde,
            hasta_date=sc_hasta,
            output_dir=temp_extract_dir,
        )

        emit("progress", {"pct": 90, "message": "Elaborazione Pipeline, Bolle, XML TMS & Firestore v2..."})
        notes_base = req.notes.strip() or f"Elaborazione W{ref_dt.isocalendar()[1]} ({cycle_type})"
        notes_full = f"{notes_base} [Extranet {format_date_it(sc_desde)}-{format_date_it(sc_hasta)}]{perf_note}"

        res = run_pipeline(
            total_source=temp_extract_dir / "TOTAL.xls",
            shoes_source=(temp_extract_dir / "SHOES.xls") if (temp_extract_dir / "SHOES.xls").exists() else None,
            texile_source=(temp_extract_dir / "TEXILE.xls") if (temp_extract_dir / "TEXILE.xls").exists() else None,
            ecom_source=(temp_extract_dir / "ECOM.xls") if (temp_extract_dir / "ECOM.xls").exists() else None,
            other_source=(temp_extract_dir / "OTHER"),
            esportazione_source=None,
            run_date=run_date_str,
            cycle_type=cycle_type,
            notes=notes_full,
            perfume_corrections=perf_map,
            save_to_network=False,
            firestore_id_token=actor["id_token"],
        )

        email_ok: Optional[bool] = None
        email_msg = "Invio email disattivato per questa elaborazione."
        if req.send_email:
            emit("progress", {"pct": 96, "message": "Invio Email Operativa automatica..."})
            try:
                email_ok, email_msg = _send_optional_operativa_email(res)
            except Exception as email_exc:
                email_ok, email_msg = False, f"Errore invio email: {email_exc}"

        emit("progress", {"pct": 100, "message": f"Elaborazione Run #{res['run_id']} completata!"})
        emit("done", _build_done_payload(res, run_date_str, cycle_type, email_ok, email_msg))

    return _stream_job(worker)


@app.post("/api/v2/import/upload")
async def import_upload(
    files: List[UploadFile] = File(...),
    run_date: str = Form(default=""),
    cycle_type: str = Form(default="LUN-MER"),
    notes: str = Form(default=""),
    perfume_corrections_json: str = Form(default="{}"),
    send_email: bool = Form(default=False),
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    if cycle_type not in ("LUN-MER", "GIOV-DOM"):
        raise HTTPException(status_code=400, detail="cycle_type deve essere LUN-MER o GIOV-DOM")

    # Read all uploaded bytes BEFORE entering StreamingResponse generator
    buffered_files: List[NamedBytesIO] = []
    for uf in files:
        raw_bytes = await uf.read()
        buffered_files.append(NamedBytesIO(raw_bytes, Path(uf.filename or "file.xls").name))

    try:
        parsed_perf = json.loads(perfume_corrections_json or "{}")
        perf_map = {str(k): float(v or 0) for k, v in (parsed_perf if isinstance(parsed_perf, dict) else {}).items()}
    except Exception:
        perf_map = {}

    def worker(emit: Callable[[str, Dict[str, Any]], None]) -> None:
        emit("progress", {"pct": 15, "message": "Classificazione file caricati..."})
        classified = classify_uploaded_files(buffered_files)
        if not (classified.get("total") or classified.get("texile")):
            emit(
                "error",
                {
                    "message": "Nessun file TOTAL o TEXILE riconosciuto tra i file caricati. Verifica i nomi file o l'archivio .zip.",
                    "classification_summary": classified.get("summary"),
                },
            )
            return

        emit("progress", {"pct": 35, "message": "Sincronizzazione anagrafica Firestore e storico..."})
        _ensure_db_ready(force_pull=True, id_token=actor["id_token"])

        ref_dt = _parse_iso_date(run_date or None)
        run_date_str = ref_dt.strftime("%Y-%m-%d")
        notes_full = (notes or "").strip() or f"Elaborazione Manuale v2 W{ref_dt.isocalendar()[1]} ({cycle_type})"

        emit("progress", {"pct": 65, "message": "Elaborazione Pipeline, Bolle, XML TMS & Firestore v2..."})
        res = run_pipeline(
            total_source=classified["total"],
            shoes_source=classified["shoes"],
            texile_source=classified["texile"],
            ecom_source=classified["ecom"],
            other_source=classified["other"],
            esportazione_source=None,
            run_date=run_date_str,
            cycle_type=cycle_type,
            notes=notes_full,
            perfume_corrections=perf_map,
            save_to_network=False,
            firestore_id_token=actor["id_token"],
        )

        email_ok: Optional[bool] = None
        email_msg = "Invio email disattivato."
        if send_email:
            emit("progress", {"pct": 94, "message": "Invio Email Operativa..."})
            try:
                email_ok, email_msg = _send_optional_operativa_email(res)
            except Exception as email_exc:
                email_ok, email_msg = False, f"Errore invio email: {email_exc}"

        payload = _build_done_payload(res, run_date_str, cycle_type, email_ok, email_msg)
        payload["classification_summary"] = classified.get("summary")
        emit("progress", {"pct": 100, "message": f"Elaborazione Run #{res['run_id']} completata!"})
        emit("done", payload)

    return _stream_job(worker)


@app.post("/api/v2/import/delta-check")
async def import_delta_check(
    request: Request,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    target_date_str: Optional[str] = None
    try:
        raw_body = await request.body()
        if raw_body:
            parsed = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("target_date"):
                target_date_str = str(parsed["target_date"]).strip()[:10]
    except Exception:
        target_date_str = None

    def worker(emit: Callable[[str, Dict[str, Any]], None]) -> None:
        emit("progress", {"pct": 20, "message": "Controllo variazioni volumi Inditex (Delta Ore 17:00)..."})
        t_dt = _parse_iso_date(target_date_str) if target_date_str else None
        out = execute_delta_check_run(
            target_date=t_dt,
            force=True,
            firestore_id_token=actor["id_token"],
        )
        run_res = out.get("run_result")
        if run_res and run_res.get("exported_files"):
            _cache_run_files(int(out["run_id"]), run_res["exported_files"])
        clean_out = {k: v for k, v in out.items() if k != "run_result"}
        if clean_out.get("status") == "error":
            emit("error", clean_out)
            return
        emit("progress", {"pct": 100, "message": clean_out.get("message") or "Controllo Delta completato!"})
        emit("done", clean_out)

    return _stream_job(worker)


@app.get("/api/v2/runs/{run_id}/files/{file_key}")
def download_run_file(
    run_id: int,
    file_key: str,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    if file_key not in ALLOWED_FILE_KEYS:
        raise HTTPException(status_code=400, detail=f"Chiave file non valida: {file_key}")
    path = _resolve_run_file(run_id, file_key)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail=f"File {file_key} non trovato per Run #{run_id}")
    return FileResponse(path=str(path), filename=path.name)


@app.put("/api/v2/extranet/credentials")
def update_extranet_credentials(
    req: ExtranetCredentialsRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin",))),
):
    u = str(req.username or "").strip()
    p = str(req.password or "").strip()
    if not u or not p:
        raise HTTPException(status_code=400, detail="Username e password Extranet sono obbligatori")
    set_extranet_credentials(u, p)
    fs_res = push_extranet_credentials_to_firestore(
        u,
        p,
        id_token=actor["id_token"],
        updated_by=actor.get("email") or "admin",
    )
    return {"status": "ok", "username": u, "firestore_sync": fs_res}


@app.get("/api/v2/email/config")
def get_email_settings(
    actor: Dict[str, Any] = Depends(require_roles(("admin",))),
):
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    cfg = get_email_config()
    return {
        "status": "ok",
        "smtp_host": str(cfg.get("smtp_host") or "smtp.gmail.com"),
        "smtp_port": int(cfg.get("smtp_port") or 587),
        "smtp_user": str(cfg.get("smtp_user") or ""),
        "has_password": bool(str(cfg.get("smtp_password") or "").strip()),
        "default_to": str(cfg.get("default_to") or ""),
        "default_cc": str(cfg.get("default_cc") or ""),
        "sender_name": str(cfg.get("sender_name") or ""),
    }


@app.put("/api/v2/email/config")
def update_email_settings(
    req: EmailConfigUpdateRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin",))),
):
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    cfg = get_email_config()

    if req.smtp_host is not None and req.smtp_host.strip():
        cfg["smtp_host"] = req.smtp_host.strip()
    if req.smtp_port is not None and int(req.smtp_port) > 0:
        cfg["smtp_port"] = int(req.smtp_port)
    if req.smtp_user is not None and req.smtp_user.strip():
        cfg["smtp_user"] = req.smtp_user.strip()
    if req.smtp_password is not None and req.smtp_password.strip():
        cfg["smtp_password"] = req.smtp_password.strip()
    if req.default_to is not None:
        cfg["default_to"] = req.default_to.strip()
    if req.default_cc is not None:
        cfg["default_cc"] = req.default_cc.strip()
    if req.sender_name is not None and req.sender_name.strip():
        cfg["sender_name"] = req.sender_name.strip()

    save_email_config(cfg)
    try:
        from src.perfume_inbox import _infer_imap_host, save_perfume_inbox_config

        save_perfume_inbox_config(
            {
                "imap_host": _infer_imap_host(cfg.get("smtp_host", "")),
                "imap_user": cfg.get("smtp_user", ""),
                "imap_password": cfg.get("smtp_password", ""),
            }
        )
    except Exception as imap_err:
        print(f"Warning sync perfume_inbox_config: {imap_err}")

    cloud_sync_ok = False
    try:
        fs_res = push_email_config_to_firestore(
            cfg,
            id_token=actor["id_token"],
            updated_by=actor.get("email") or "admin",
        )
        cloud_sync_ok = isinstance(fs_res, dict) and fs_res.get("status") == "ok"
    except Exception as sync_err:
        print(f"Warning push_email_config_to_firestore: {sync_err}")

    return {
        "status": "ok",
        "smtp_host": str(cfg.get("smtp_host") or ""),
        "smtp_port": int(cfg.get("smtp_port") or 587),
        "smtp_user": str(cfg.get("smtp_user") or ""),
        "has_password": bool(str(cfg.get("smtp_password") or "").strip()),
        "default_to": str(cfg.get("default_to") or ""),
        "default_cc": str(cfg.get("default_cc") or ""),
        "cloud_sync_ok": cloud_sync_ok,
    }


@app.post("/api/v2/email/test")
def test_email_settings(
    req: EmailTestRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin",))),
):
    recipient = str(req.recipient or "").strip()
    if not recipient or "@" not in recipient:
        raise HTTPException(status_code=400, detail="Indirizzo email di destinazione non valido")
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    cfg = get_email_config()
    ok, msg = send_test_email(recipient, smtp_config=cfg)
    return {
        "status": "ok" if ok else "error",
        "ok": bool(ok),
        "message": str(msg),
    }


@app.delete("/api/v2/runs/{run_id}")
def delete_run_endpoint(
    run_id: int,
    actor: Dict[str, Any] = Depends(require_roles(("admin",))),
):
    _ensure_db_ready(force_pull=False, id_token=actor["id_token"])
    fs_res = delete_run_from_firestore(int(run_id), id_token=actor["id_token"])
    try:
        delete_run(int(run_id))
    except Exception as db_err:
        print(f"Warning local delete_run #{run_id}: {db_err}")
    return {"status": "ok", "run_id": int(run_id), "firestore": fs_res}


def _build_planner_dataframe(
    req: PlannerRequest,
    id_token: str,
) -> Tuple[pd.DataFrame, pd.DataFrame, List[Dict[str, Any]], str, str, str]:
    _ensure_db_ready(force_pull=False, id_token=id_token)

    base_dates = sorted({str(d).strip()[:10] for d in (req.dates or []) if str(d).strip()})
    query_dates = list(base_dates)
    if req.include_ascoli_shift and len(base_dates) >= 2:
        shifted = set(base_dates)
        for d_str in base_dates:
            try:
                dt_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
                shifted.add((dt_obj + timedelta(days=1)).strftime("%Y-%m-%d"))
            except Exception:
                pass
        query_dates = sorted(shifted)

    fs_bolle = fetch_bolle_from_firestore(query_dates, id_token=id_token) if query_dates else []
    if fs_bolle:
        act_rows = []
        for b in fs_bolle:
            sid = str(b.get("id_store") or "").strip()
            if not sid or sid in ("NEGOZIO", "Store ID", "EXTRA", "TOTAL", "TOTALE"):
                continue
            act_rows.append(
                {
                    "ID_STORE": sid,
                    "tipo_cons": str(b.get("tipo_cons") or "STD").upper(),
                    "TOT_ABBIGL": float(b.get("colli_abbigl") or 0),
                    "TOT_CALZAT": float(b.get("colli_calzat") or 0),
                    "TOT_ECOM": float(b.get("colli_ecom") or 0),
                    "TOT_OTHERS": float(b.get("colli_others") or 0),
                    "TOT_VARIO": float(b.get("colli_vario") or 0),
                    "stringa": str(b.get("stringa") or ""),
                }
            )
        df_actuals = pd.DataFrame(act_rows)
    elif query_dates:
        df_actuals = get_actuals_for_planner(query_dates)
    else:
        df_actuals = pd.DataFrame(
            columns=["ID_STORE", "tipo_cons", "TOT_ABBIGL", "TOT_CALZAT", "TOT_ECOM", "TOT_OTHERS", "stringa"]
        )

    df_planned = pd.DataFrame()
    planned_source = "none"
    resolved_run_date = str(req.run_date or "").strip()[:10]
    if req.run_id:
        try:
            det = get_run_details(int(req.run_id))
            pr = det.get("planning_results")
            if pr is not None and not pr.empty:
                df_planned = pr
                planned_source = "sqlite_run"
            if not resolved_run_date and det.get("run") and det["run"].get("run_date"):
                resolved_run_date = str(det["run"]["run_date"]).strip()[:10]
        except Exception as err:
            print(f"Warning get_run_details({req.run_id}): {err}")
        if not resolved_run_date:
            try:
                with get_connection() as conn:
                    r_row = conn.execute("SELECT run_date FROM runs WHERE id = ?", (int(req.run_id),)).fetchone()
                    if r_row and r_row[0]:
                        resolved_run_date = str(r_row[0]).strip()[:10]
            except Exception:
                pass

    if df_planned.empty and fs_bolle:
        by_store: Dict[str, Dict[str, Any]] = {}
        for b in fs_bolle:
            sid = str(b.get("id_store") or "").strip()
            if not sid:
                continue
            row = by_store.setdefault(
                sid,
                {
                    "store_code": sid,
                    "brand": str(b.get("punto_vendita") or "ZARA"),
                    "planned_textile": 0.0,
                    "planned_shoes": 0.0,
                    "planned_others": 0.0,
                    "planned_ecom": 0.0,
                    "vol_textile": 0.0,
                    "weight_textile": 0.0,
                    "vol_shoes": 0.0,
                    "weight_shoes": 0.0,
                    "vol_ecom": 0.0,
                    "weight_ecom": 0.0,
                    "total_vol": 0.0,
                    "total_weight": 0.0,
                    "total_planned_crts": 0.0,
                },
            )
            row["planned_textile"] += float(b.get("prev_abbigl") or 0)
            row["planned_shoes"] += float(b.get("prev_calzat") or 0)
            row["planned_others"] += float(b.get("prev_others") or 0)
            row["planned_ecom"] += float(b.get("prev_ecom") or 0)
            row["total_planned_crts"] += float(b.get("prev_totale") or 0)
        if by_store:
            df_planned = pd.DataFrame(list(by_store.values()))
            planned_source = "firestore_prev"

    df_stores = get_stores_df()
    df_planner_real = compute_planning_roma(df_planned, df_actuals, df_stores=df_stores)
    df_planner_real["delta_crts"] = (
        df_planner_real["total_received_crts"] - df_planner_real["total_planned_crts"]
    ).round(1)

    delivery_date = (
        str(req.delivery_date).strip()[:10]
        if req.delivery_date
        else (base_dates[0] if base_dates else datetime.now().strftime("%Y-%m-%d"))
    )
    if not resolved_run_date:
        resolved_run_date = delivery_date
    return df_planner_real, df_stores, fs_bolle, delivery_date, planned_source, resolved_run_date


@app.post("/api/v2/planner/compare")
def planner_compare(
    req: PlannerRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    df_planner_real, _, fs_bolle, delivery_date, planned_source, resolved_run_date = _build_planner_dataframe(
        req, actor["id_token"]
    )
    tot_plan = float(df_planner_real["total_planned_crts"].sum()) if not df_planner_real.empty else 0.0
    tot_rec = float(df_planner_real["total_received_crts"].sum()) if not df_planner_real.empty else 0.0
    delta_tot = round(tot_rec - tot_plan, 1)
    pos_deltas = int((df_planner_real["delta_crts"] > 0.1).sum()) if not df_planner_real.empty else 0

    disp_cols = [
        "store_code",
        "store_name",
        "brand",
        "delivery_day",
        "total_planned_crts",
        "total_received_crts",
        "delta_crts",
        "planned_textile",
        "received_textile",
        "planned_shoes",
        "received_shoes",
        "planned_others",
        "received_others",
        "planned_ecom",
        "received_ecom",
        "intershops",
    ]
    cols_ok = [c for c in disp_cols if c in df_planner_real.columns]
    rows = df_planner_real[cols_ok].fillna("").to_dict(orient="records") if cols_ok else []
    return {
        "status": "ok",
        "delivery_date": delivery_date,
        "run_date": resolved_run_date,
        "bolle_count": len(fs_bolle),
        "planned_source": planned_source,
        "totals": {
            "tot_plan": round(tot_plan, 1),
            "tot_rec": round(tot_rec, 1),
            "delta_tot": delta_tot,
            "pos_deltas": pos_deltas,
        },
        "rows": rows,
    }


@app.post("/api/v2/planner/export-excel")
def planner_export_excel(
    req: PlannerRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    df_planner_real, df_stores, _, delivery_date, _, resolved_run_date = _build_planner_dataframe(req, actor["id_token"])
    fname_date = _format_filename_date(resolved_run_date)
    out_filename = f"Planning_ITX_RM_{fname_date}.xlsx"
    out_path = OUTPUT_DIR / out_filename
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_planner_roma(
        df_planner=df_planner_real,
        output_path=out_path,
        template_path=PLANNER_TEMPLATE_FILE,
        delivery_date=delivery_date,
        df_stores=df_stores,
    )
    if not out_path.exists():
        raise HTTPException(status_code=500, detail="Errore nella generazione di Planning_ITX_RM.xlsx")
    return FileResponse(
        path=str(out_path),
        filename=out_filename,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.post("/api/v2/planner/export-xml-zip")
def planner_export_xml_zip(
    req: PlannerRequest,
    actor: Dict[str, Any] = Depends(require_roles(("admin", "ufficio"))),
):
    _, df_stores, fs_bolle, delivery_date, _, resolved_run_date = _build_planner_dataframe(req, actor["id_token"])
    if not fs_bolle:
        raise HTTPException(status_code=404, detail="Nessuna bolla trovata su Firestore per le date selezionate")

    store_giro_map: Dict[str, str] = {}
    if not df_stores.empty and "store_id" in df_stores.columns:
        for _, srow in df_stores.iterrows():
            store_giro_map[str(srow["store_id"]).strip()] = str(srow.get("giro") or "ZA1")

    records: List[Dict[str, Any]] = []
    for b in sorted(
        fs_bolle,
        key=lambda x: (
            str(x.get("tipo_cons") or "STD"),
            str(x.get("giro") or store_giro_map.get(str(x.get("id_store") or "").strip(), "ZA1")),
            str(x.get("id_store") or ""),
        ),
    ):
        sid = str(b.get("id_store") or "").strip()
        if not sid:
            continue
        tot_c = int(
            round(
                float(b.get("colli_abbigl") or 0)
                + float(b.get("colli_calzat") or 0)
                + float(b.get("colli_ecom") or 0)
                + float(b.get("colli_others") or 0)
                + float(b.get("colli_vario") or 0)
                + float(b.get("colli_cont") or 0)
                + float(b.get("colli_mat_vario") or 0)
            )
        )
        if tot_c <= 0:
            tot_c = int(round(float(b.get("prev_totale") or 0)))

        t_cons = str(b.get("tipo_cons") or "STD").strip().upper()
        is_b9 = t_cons in ("DOPPIA", "9", "B9")
        d_date = str(b.get("data_consegna") or b.get("data") or delivery_date)[:10]
        records.append(
            {
                "store_id": sid,
                "giro": str(b.get("giro") or store_giro_map.get(sid) or "ZA1"),
                "delivery_date": d_date,
                "colli": tot_c,
                "volume_mc": tot_c * 0.105 if tot_c > 0 else 0.0,
                "peso_kg": tot_c * 15.0 if tot_c > 0 else 0.0,
                "barra": 9 if is_b9 else 0,
                "tipo_specifica": "B9" if is_b9 else "B0",
            }
        )

    zip_bytes = create_tms_xml_zip_bytes(records)
    if not zip_bytes:
        raise HTTPException(status_code=404, detail="Nessun file XML generato per le bolle selezionate")
    fname_date = _format_filename_date(resolved_run_date)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="TMS_XML_Ciclo_{fname_date}.zip"'},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
