"""
Automazione e helper condivisi per l'invio del Planning Inditex compilato
(`Planning_ITX_RM_<GG-MM-AAAA>.xlsx`) via Email.

Calendario automatico (Cloud Scheduler Martedì & Venerdì ore 10:00 Europe/Rome):
- Martedì 10:00 -> invia il ciclo GIOV-DOM appena concluso (Domenica /0 + Lunedì /9)
- Venerdì 10:00 -> invia il ciclo LUN-MER appena concluso (Mercoledì /0 + Giovedì /9)
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from src.bolle_manager import compute_inditex_delivery_dates, get_actuals_for_planner, init_bolle_tables
from src.config import DB_PATH, OUTPUT_DIR, PLANNER_TEMPLATE_FILE
from src.db import get_connection, get_email_config, get_run_details, get_stores_df, init_db
from src.engine import compute_planning_roma
from src.exporters import export_planner_roma
from src.firestore_sync import fetch_bolle_from_firestore, pull_all_from_firestore
from src.mailer import send_operativa_email
from src.utils import format_date_it, format_number_it


def now_rome() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Rome"))
    except Exception:
        return datetime.now()


def _format_filename_date(val: Optional[str]) -> str:
    s = str(val or "").strip()[:10]
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s[8:10]}-{s[5:7]}-{s[0:4]}"
    if len(s) == 10 and "/" in s:
        return s.replace("/", "-")
    return now_rome().strftime("%d-%m-%Y")


def parse_recipient_list(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    return [x.strip() for x in str(raw).replace(";", ",").split(",") if x.strip() and "@" in x]


def apply_lavorazione_compliance(
    df_planner_real: pd.DataFrame,
    df_stores: Optional[pd.DataFrame],
    df_actuals: Optional[pd.DataFrame],
) -> pd.DataFrame:
    """
    Marks lavorazione stores (`lavorazione` != NO) as `is_lavorazione = True`.
    When actuals are present, sets `received_* = planned_*` so lavorazione stores
    are always reported 100% compliant (never flagged as missing cartons).
    """
    lav_store_ids = set()
    if df_stores is not None and not df_stores.empty and "lavorazione" in df_stores.columns:
        sid_col = (
            "store_id"
            if "store_id" in df_stores.columns
            else ("store_code" if "store_code" in df_stores.columns else None)
        )
        if sid_col:
            for _, srow in df_stores.iterrows():
                lav_val = str(srow.get("lavorazione") or "").strip().upper()
                if lav_val not in ("", "NO", "NONE"):
                    base_id = str(srow.get(sid_col) or "").strip()
                    if base_id.endswith("B"):
                        base_id = base_id[:-1]
                    if base_id:
                        lav_store_ids.add(base_id)

    if df_planner_real is None or df_planner_real.empty:
        if df_planner_real is not None:
            df_planner_real["is_lavorazione"] = False
            df_planner_real["delta_crts"] = pd.Series(dtype=float)
        return df_planner_real

    df_planner_real["is_lavorazione"] = df_planner_real["store_code"].astype(str).str.strip().apply(
        lambda sc: (sc[:-1] if sc.endswith("B") else sc) in lav_store_ids
    )
    if df_actuals is not None and not df_actuals.empty:
        lav_mask = df_planner_real["is_lavorazione"] == True
        if lav_mask.any():
            for rec_col, plan_col in [
                ("received_textile", "planned_textile"),
                ("received_shoes", "planned_shoes"),
                ("received_others", "planned_others"),
                ("received_ecom", "planned_ecom"),
                ("total_received_crts", "total_planned_crts"),
            ]:
                if rec_col in df_planner_real.columns and plan_col in df_planner_real.columns:
                    df_planner_real.loc[lav_mask, rec_col] = df_planner_real.loc[lav_mask, plan_col]

    df_planner_real["delta_crts"] = (
        df_planner_real["total_received_crts"] - df_planner_real["total_planned_crts"]
    ).round(1)
    return df_planner_real


def build_planner_email_payload(
    df_planner: pd.DataFrame,
    run_date_str: str,
    delivery_date_b0: str,
    delivery_date_b9: Optional[str] = None,
    cycle_type: str = "",
    body_note: str = "",
) -> Tuple[str, str]:
    tot_plan = float(df_planner["total_planned_crts"].sum()) if df_planner is not None and not df_planner.empty else 0.0
    tot_rec = float(df_planner["total_received_crts"].sum()) if df_planner is not None and not df_planner.empty else 0.0
    delta_tot = round(tot_rec - tot_plan, 1)
    sign = "+" if delta_tot > 0 else ""

    cyc_lbl = f"Ciclo {cycle_type}" if cycle_type else f"Rif. {format_date_it(run_date_str)}"
    consegne_lbl = (
        f"{format_date_it(delivery_date_b0)} / {format_date_it(delivery_date_b9)}"
        if delivery_date_b9 and delivery_date_b9 != delivery_date_b0
        else format_date_it(delivery_date_b0)
    )
    subject = f"Planning Inditex Compilato — {cyc_lbl} (Consegne {consegne_lbl})"

    lav_count = 0
    if df_planner is not None and not df_planner.empty and "is_lavorazione" in df_planner.columns:
        lav_count = int((df_planner["is_lavorazione"] == True).sum())

    note_block = f"\nNote:\n{body_note.strip()}\n" if body_note and body_note.strip() else ""
    lav_line = (
        f"\nNota: i {lav_count} record relativi a negozi con lavorazione sono valorizzati come 100% conformi sul consuntivo.\n"
        if lav_count > 0
        else ""
    )

    body = (
        f"Gentili Colleghi,\n\n"
        f"in allegato trasmettiamo il Planning Inditex compilato (Planning_ITX_RM_{_format_filename_date(run_date_str)}.xlsx) "
        f"relativo al {cyc_lbl} (data riferimento {format_date_it(run_date_str)}, consegne {consegne_lbl}).\n\n"
        f"Riepilogo Quadratura:\n"
        f"- Totale Colli Pianificati : {format_number_it(tot_plan, 0)}\n"
        f"- Totale Colli Consuntivo  : {format_number_it(tot_rec, 0)}\n"
        f"- Delta (Reale - Previsto) : {sign}{format_number_it(delta_tot, 0)}\n"
        f"{lav_line}"
        f"{note_block}\n"
        f"Cordiali saluti,\n"
        f"Ufficio Logistica & Traffico Zara Hub"
    )
    return subject, body


def resolve_closed_cycle_for_planner(target_date: Optional[date] = None) -> Dict[str, Any]:
    """
    Determina il ciclo chiuso da inviare via email:
    - Martedì (wd == 1): ciclo GIOV-DOM appena concluso (rif. venerdì precedente = dt - 4gg)
    - Venerdì (wd == 4): ciclo LUN-MER appena concluso (rif. martedì stessa settimana = dt - 3gg)
    - Altri giorni (esecuzione manuale --force): ciclo chiuso più recente prima di dt
    """
    dt = target_date or now_rome().date()
    wd = dt.weekday()  # 0=Lun, 1=Mar, 2=Mer, 3=Gio, 4=Ven, 5=Sab, 6=Dom
    if wd == 1:
        cycle_type = "GIOV-DOM"
        ref_dt = dt - timedelta(days=4)  # Venerdì precedente
    elif wd == 4:
        cycle_type = "LUN-MER"
        ref_dt = dt - timedelta(days=3)  # Martedì stessa settimana
    elif wd in (2, 3):
        cycle_type = "GIOV-DOM"
        ref_dt = dt - timedelta(days=(wd + 3))  # Venerdì settimana precedente
    elif wd in (5, 6):
        cycle_type = "LUN-MER"
        ref_dt = dt - timedelta(days=(wd - 1))  # Martedì stessa settimana
    else:  # Lunedì (0)
        cycle_type = "LUN-MER"
        ref_dt = dt - timedelta(days=6)  # Martedì settimana precedente

    b9_dt, b0_dt = compute_inditex_delivery_dates(ref_dt, cycle_type)
    return {
        "cycle_type": cycle_type,
        "ref_arrival_date": ref_dt.strftime("%Y-%m-%d"),
        "date_b0": b0_dt.strftime("%Y-%m-%d"),
        "date_b9": b9_dt.strftime("%Y-%m-%d"),
    }


def find_matching_run_for_cycle(
    cycle_type: str,
    expected_b0: str,
    expected_b9: str,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    target_db = db_path or DB_PATH
    try:
        with get_connection(db_path=target_db) as conn:
            conn.row_factory = None
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(runs)")
            cols_avail = [r[1] for r in cur.fetchall()]
            sel_b0 = "COALESCE(delivery_date_b0, '')" if "delivery_date_b0" in cols_avail else "''"
            sel_b9 = "COALESCE(delivery_date_b9, '')" if "delivery_date_b9" in cols_avail else "''"
            cur.execute(
                f"SELECT id, run_date, cycle_type, {sel_b0}, {sel_b9} FROM runs ORDER BY id DESC LIMIT 40"
            )
            rows = cur.fetchall()
    except Exception:
        return None

    exp_pair = {expected_b0, expected_b9}
    fallback_row: Optional[Dict[str, Any]] = None
    try:
        exp_b0_dt = datetime.strptime(expected_b0, "%Y-%m-%d").date()
    except Exception:
        exp_b0_dt = now_rome().date()

    for rid, r_date, cyc, db0, db9 in rows:
        r_date_str = str(r_date or "")[:10]
        cyc_str = str(cyc or "").strip().upper()
        c_b0 = str(db0 or "").strip()[:10]
        c_b9 = str(db9 or "").strip()[:10]
        if not c_b0 or not c_b9:
            try:
                def_b9, def_b0 = compute_inditex_delivery_dates(r_date_str, cyc_str or cycle_type)
                c_b0 = c_b0 or def_b0.strftime("%Y-%m-%d")
                c_b9 = c_b9 or def_b9.strftime("%Y-%m-%d")
            except Exception:
                pass

        rec = {
            "id": int(rid),
            "run_date": r_date_str,
            "cycle_type": cyc_str or cycle_type,
            "delivery_date_b0": c_b0,
            "delivery_date_b9": c_b9,
        }
        if {c_b0, c_b9} & exp_pair:
            return rec
        if fallback_row is None and cyc_str == cycle_type.upper():
            try:
                r_dt = datetime.strptime(r_date_str, "%Y-%m-%d").date()
                if abs((exp_b0_dt - r_dt).days) <= 6:
                    fallback_row = rec
            except Exception:
                pass

    return fallback_row


def execute_auto_planner_email(
    target_date: Optional[date] = None,
    force: bool = False,
    to_override: Optional[str] = None,
    cc_override: Optional[str] = None,
    dry_run: bool = False,
    firestore_id_token: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Invia automaticamente il Planning Inditex compilato per il ciclo appena concluso.
    Pensato per Cloud Run Job `zara-planner-email-job` schedulato Mar/Ven ore 10:00 Europe/Rome.
    """
    try:
        init_db()
        init_bolle_tables()
    except Exception as init_err:
        print(f"Warning auto_planner_email init_db: {init_err}")

    try:
        pull_all_from_firestore(id_token=firestore_id_token, timeout=25)
    except Exception as fs_err:
        print(f"Warning auto_planner_email pull_all_from_firestore: {fs_err}")

    dt = target_date or now_rome().date()
    if not force:
        if dt.weekday() not in (1, 4):
            return {
                "status": "skipped",
                "reason": "wrong_weekday",
                "message": f"Giorno {dt.strftime('%A')} ({format_date_it(dt)}) non previsto per invio Planning (solo Martedì e Venerdì).",
            }
        cur_rome = now_rome()
        if target_date is None and not (7 <= cur_rome.hour < 14):
            return {
                "status": "skipped",
                "reason": "outside_time_window",
                "message": f"Ora attuale {cur_rome.strftime('%H:%M')} fuori dalla finestra invio Planning (07:00-14:00 Europe/Rome).",
            }

    email_cfg = get_email_config()
    if not force and email_cfg.get("planner_auto_enabled") is False:
        return {
            "status": "skipped",
            "reason": "disabled_in_settings",
            "message": "Invio automatico Planning Inditex disattivato nelle impostazioni Email.",
        }

    to_list = parse_recipient_list(to_override if to_override is not None else email_cfg.get("planner_to"))
    cc_list = parse_recipient_list(cc_override if cc_override is not None else email_cfg.get("planner_cc"))
    if not to_list:
        return {
            "status": "skipped",
            "reason": "no_planner_recipients",
            "message": "Nessun destinatario configurato per il Planning Inditex (planner_to vuoto).",
        }

    cyc_info = resolve_closed_cycle_for_planner(dt)
    matched_run = find_matching_run_for_cycle(
        cyc_info["cycle_type"],
        cyc_info["date_b0"],
        cyc_info["date_b9"],
    )

    eff_b0 = (matched_run or {}).get("delivery_date_b0") or cyc_info["date_b0"]
    eff_b9 = (matched_run or {}).get("delivery_date_b9") or cyc_info["date_b9"]
    run_id = (matched_run or {}).get("id")
    run_date_str = (matched_run or {}).get("run_date") or cyc_info["ref_arrival_date"]
    eff_cycle = (matched_run or {}).get("cycle_type") or cyc_info["cycle_type"]

    # Include Ascoli Piceno shifted dates (+1 day)
    query_dates_set = {eff_b0, eff_b9}
    for d_s in (eff_b0, eff_b9):
        try:
            d_obj = datetime.strptime(d_s, "%Y-%m-%d").date()
            query_dates_set.add((d_obj + timedelta(days=1)).strftime("%Y-%m-%d"))
        except Exception:
            pass
    query_dates = sorted(query_dates_set)

    try:
        fs_bolle = fetch_bolle_from_firestore(query_dates, id_token=firestore_id_token)
    except Exception as fetch_err:
        return {"status": "error", "message": f"Errore lettura bolle Firestore: {fetch_err}"}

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
    else:
        df_actuals = get_actuals_for_planner(query_dates)

    df_planned = pd.DataFrame()
    if run_id:
        try:
            det = get_run_details(int(run_id))
            pr = det.get("planning_results")
            if pr is not None and not pr.empty:
                df_planned = pr
        except Exception as det_err:
            print(f"Warning get_run_details({run_id}): {det_err}")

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

    if df_planned.empty and df_actuals.empty:
        return {
            "status": "skipped",
            "reason": "no_data_for_cycle",
            "message": f"Nessun dato/bolla trovato per {eff_cycle} ({eff_b0} / {eff_b9}).",
        }

    df_stores = get_stores_df()
    df_planner_real = compute_planning_roma(df_planned, df_actuals, df_stores=df_stores)
    df_planner_real = apply_lavorazione_compliance(df_planner_real, df_stores, df_actuals)

    fname_date = _format_filename_date(run_date_str)
    out_filename = f"Planning_ITX_RM_{fname_date}.xlsx"
    out_path = OUTPUT_DIR / out_filename
    out_path.parent.mkdir(parents=True, exist_ok=True)
    export_planner_roma(
        df_planner=df_planner_real,
        output_path=out_path,
        template_path=PLANNER_TEMPLATE_FILE,
        delivery_date=eff_b0,
        df_stores=df_stores,
    )

    subject, body = build_planner_email_payload(
        df_planner=df_planner_real,
        run_date_str=run_date_str,
        delivery_date_b0=eff_b0,
        delivery_date_b9=eff_b9,
        cycle_type=eff_cycle,
    )

    tot_plan = round(float(df_planner_real["total_planned_crts"].sum()), 1) if not df_planner_real.empty else 0.0
    tot_rec = round(float(df_planner_real["total_received_crts"].sum()), 1) if not df_planner_real.empty else 0.0

    if dry_run:
        return {
            "status": "dry_run",
            "run_id": run_id,
            "run_date": run_date_str,
            "cycle_type": eff_cycle,
            "date_b0": eff_b0,
            "date_b9": eff_b9,
            "filename": out_filename,
            "recipients": to_list,
            "cc_recipients": cc_list,
            "subject": subject,
            "totals": {"tot_plan": tot_plan, "tot_rec": tot_rec, "delta_tot": round(tot_rec - tot_plan, 1)},
        }

    ok, msg = send_operativa_email(
        recipients=to_list,
        subject=subject,
        body_text=body,
        attachment_paths=[out_path],
        cc_recipients=cc_list,
        smtp_config=email_cfg,
    )
    return {
        "status": "ok" if ok else "error",
        "email_ok": bool(ok),
        "email_message": str(msg),
        "run_id": run_id,
        "run_date": run_date_str,
        "cycle_type": eff_cycle,
        "date_b0": eff_b0,
        "date_b9": eff_b9,
        "filename": out_filename,
        "recipients": to_list,
        "cc_recipients": cc_list,
        "totals": {"tot_plan": tot_plan, "tot_rec": tot_rec, "delta_tot": round(tot_rec - tot_plan, 1)},
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Zara Logistics Hub — Invio Automatico Planning Inditex")
    parser.add_argument("--scheduled", action="store_true", help="Applica filtri giorno (Mar/Ven) e finestra oraria")
    parser.add_argument("--force", action="store_true", help="Forza esecuzione ignorando giorno/orario/toggle")
    parser.add_argument("--dry-run", action="store_true", help="Genera file senza inviare email")
    parser.add_argument("--date", type=str, default="", help="Data target specifica (YYYY-MM-DD)")
    parser.add_argument("--to", type=str, default=None, help="Override destinatari A:")
    parser.add_argument("--cc", type=str, default=None, help="Override destinatari CC:")
    args = parser.parse_args()

    t_date = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None
    is_forced = bool(args.force) or not bool(args.scheduled)
    result = execute_auto_planner_email(
        target_date=t_date,
        force=is_forced,
        to_override=args.to,
        cc_override=args.cc,
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result.get("status") == "error":
        sys.exit(1)
