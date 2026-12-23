import json
import os
from pathlib import Path
from typing import Dict, Any, Optional, Union
import pandas as pd
from datetime import datetime, timedelta

from src.config import (
    DB_PATH,
    OUTPUT_DIR,
    DEFAULT_NETWORK_OUTPUT_DIR
)
from src.parsers import (
    parse_grupo_envio,
    parse_other_files,
    parse_esportazione
)
from src.engine import (
    compute_analisi,
    compute_spunta_arrivi,
    compute_sga_flows,
    compute_planning_roma,
    compute_special_breakdowns
)
from src.exporters import (
    export_zara_spunta,
    export_sga_file,
    export_planner_roma,
    export_sintesi_operativa
)
from src.mailer import build_operativa_zip


def _serialize_special_breakdowns(sb: dict) -> str:
    if not sb:
        return "{}"
    clean = {}
    for k, v in sb.items():
        if isinstance(v, pd.DataFrame):
            clean[k] = v.to_dict(orient="records")
        elif isinstance(v, dict):
            sub = {}
            for sk, sv in v.items():
                if isinstance(sv, pd.DataFrame):
                    sub[sk] = sv.to_dict(orient="records")
                else:
                    sub[sk] = sv
            clean[k] = sub
        else:
            clean[k] = v
    return json.dumps(clean, default=str)

def run_pipeline(
    total_source: Any,
    shoes_source: Any,
    texile_source: Any,
    ecom_source: Any,
    other_source: Any,
    esportazione_source: Any,
    run_date: Optional[str] = None,
    cycle_type: str = "LUN-MER",
    notes: str = "",
    save_to_network: bool = False,
    perfume_corrections_override: Optional[Dict[str, float]] = None,
    perfume_corrections: Optional[Dict[str, float]] = None,
    db_path: Optional[str] = None,
    dry_run: bool = False,
    delivery_date_b0: Optional[str] = None,
    delivery_date_b9: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Executes the entire logistics forecast and processing pipeline.
    When `dry_run=True`, performs a zero-write simulation (no SQLite inserts,
    no store auto-registration, no bolle generation, no Firestore/Sheets/GCS writes,
    no network copy) while still exporting preview files under OUTPUT_DIR/sim_*.
    """
    if run_date is None:
        run_date = datetime.now().strftime("%Y-%m-%d")

    if perfume_corrections_override is None and perfume_corrections is not None:
        perfume_corrections_override = perfume_corrections

    # 1. Parse Input Files
    df_tot = parse_grupo_envio(total_source)
    df_sho = parse_grupo_envio(shoes_source)
    df_tex = parse_grupo_envio(texile_source)
    df_eco = parse_grupo_envio(ecom_source)
    oth_res = parse_other_files(other_source)
    if isinstance(oth_res, tuple):
        df_oth_raw, df_oth = oth_res
    else:
        df_oth = oth_res
    df_esp = parse_esportazione(esportazione_source)

    # 2. Load Master Stores Data
    from src.db import get_stores_df
    try:
        from src.cloud_sync import auto_sync_tables
    except ImportError:
        def auto_sync_tables(*args, **kwargs): pass

    df_stores = get_stores_df(db_path=db_path)

    # Detect any new stores present in df_tot/df_sho/df_oth but missing from df_stores
    known_store_ids = set()
    if not df_stores.empty:
        sid_col = "store_id" if "store_id" in df_stores.columns else "store_code"
        known_store_ids = set(df_stores[sid_col].dropna().astype(str).str.strip())

    found_store_ids = set()
    for df_src in [df_tot, df_sho, df_tex, df_eco]:
        if not df_src.empty and "store_id" in df_src.columns:
            found_store_ids.update(df_src["store_id"].dropna().astype(str).str.strip())
    if not df_oth.empty and "store_id" in df_oth.columns:
        found_store_ids.update(df_oth["store_id"].dropna().astype(str).str.strip())

    new_stores_alert = []
    from src.db import get_deleted_store_ids
    deleted_store_ids = get_deleted_store_ids(db_path=db_path)
    unregistered = [
        s for s in sorted(found_store_ids)
        if s and s not in known_store_ids and s not in deleted_store_ids and not s.endswith("B")
    ]
    if unregistered:
        sim_new_rows = []
        if not dry_run:
            from src.db import add_store_record
        for sid in unregistered:
            # Determine brand and name from sources if available
            s_name = f"STORE {sid}"
            s_brand = "ZARA"
            s_bultos = 0
            s_vol = 0.0

            # Inspect df_tot
            if not df_tot.empty and "store_id" in df_tot.columns:
                m_row = df_tot[df_tot["store_id"].astype(str).str.strip() == sid]
                if not m_row.empty:
                    s_bultos += float(m_row.iloc[0].get("total_bultos", 0.0) or 0.0)
                    s_vol += float(m_row.iloc[0].get("total_volumen", 0.0) or 0.0)
                    if "brand" in m_row.columns and pd.notna(m_row.iloc[0]["brand"]):
                        s_brand = str(m_row.iloc[0]["brand"]).strip()
                    if "store_name" in m_row.columns and pd.notna(m_row.iloc[0]["store_name"]):
                        s_name = str(m_row.iloc[0]["store_name"]).strip()

            new_rec = {
                "store_id": sid,
                "store_name": s_name,
                "punto_vendita": s_brand,
                "brand": s_brand,
                "giro": "DA ASSEGNARE",
                "attivo": "SI",
                "formula": "MC/1,9",
                "tipo_mezzo": "BILICO",
                "lavorazione": "NO",
                "scorporo_profumi": "NO",
                "sdoppiamento_b9": "NO",
                "note": "Inserito automaticamente da file inditex - nuovo punto vendita"
            }
            if dry_run:
                sim_new_rows.append(new_rec)
            else:
                add_store_record(new_rec, db_path=db_path)

            new_stores_alert.append({
                "store_id": sid,
                "store_name": s_name,
                "brand": s_brand,
                "bultos": s_bultos,
                "volumen": s_vol
            })

        # Reload updated stores table (or append in-memory rows during simulation)
        if dry_run:
            if sim_new_rows:
                df_stores = pd.concat([df_stores, pd.DataFrame(sim_new_rows)], ignore_index=True)
        else:
            df_stores = get_stores_df(db_path=db_path)

    # 3. Compute Engines
    df_analisi = compute_analisi(df_stores, df_tot, df_sho, df_tex, df_eco, df_oth)
    df_spunta = compute_spunta_arrivi(df_analisi, df_stores=df_stores)
    from src.bolle_manager import get_actuals_for_planner
    try:
        df_actuals = get_actuals_for_planner(run_date, db_path=db_path)
    except Exception:
        df_actuals = pd.DataFrame()
    # Resolve effective delivery dates (/0 STD and /9 DOPPIA), supporting manual holiday overrides
    from src.bolle_manager import compute_inditex_delivery_dates
    def_b9_obj, def_b0_obj = compute_inditex_delivery_dates(run_date, cycle_type)
    eff_b0 = str(delivery_date_b0).strip()[:10] if delivery_date_b0 and str(delivery_date_b0).strip() else def_b0_obj.strftime("%Y-%m-%d")
    eff_b9 = str(delivery_date_b9).strip()[:10] if delivery_date_b9 and str(delivery_date_b9).strip() else def_b9_obj.strftime("%Y-%m-%d")
    try:
        eff_b0_obj = datetime.strptime(eff_b0, "%Y-%m-%d").date()
    except Exception:
        eff_b0_obj = def_b0_obj
        eff_b0 = eff_b0_obj.strftime("%Y-%m-%d")
    try:
        eff_b9_obj = datetime.strptime(eff_b9, "%Y-%m-%d").date()
    except Exception:
        eff_b9_obj = def_b9_obj
        eff_b9 = eff_b9_obj.strftime("%Y-%m-%d")

    df_planner = compute_planning_roma(df_analisi, df_actuals, df_stores=df_stores)
    df_sga0, df_sga9 = compute_sga_flows(
        df_spunta,
        df_stores,
        run_date,
        cycle_type=cycle_type,
        delivery_date_b0=eff_b0,
        delivery_date_b9=eff_b9,
    )
    special_breakdowns = compute_special_breakdowns(
        df_spunta, df_tot, df_sho, df_texile=df_tex, df_ecom=df_eco,
        perfume_corrections_override=perfume_corrections_override,
        df_stores=df_stores
    )

    # Calculate Totals
    # Note: Non-active stores (standby) are excluded from actual transported pedane
    tot_bultos = float(df_tot["bultos"].sum()) if not df_tot.empty else (float(df_analisi["total_planned_crts"].sum()) if not df_analisi.empty else 0.0)
    tot_vol = float(df_tot["volumen"].sum()) if not df_tot.empty else (float(df_analisi["total_vol"].sum()) if not df_analisi.empty else 0.0)
    tot_peso = float(df_tot["peso"].sum()) if not df_tot.empty else (float(df_analisi["total_weight"].sum()) if not df_analisi.empty and "total_weight" in df_analisi.columns else 0.0)
    active_spunta = df_spunta[df_spunta["is_store"] == True] if not df_spunta.empty else pd.DataFrame()
    tot_pedane = float(active_spunta["pedane"].sum()) if not active_spunta.empty else 0.0

    # 4. Save to Database (skipped completely in dry_run simulation mode)
    sim_id: Optional[str] = None
    firestore_sync_result = None
    if dry_run:
        run_id = 0
        sim_id = f"sim_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
        firestore_sync_result = {
            "status": "simulation",
            "message": "Simulazione senza scrittura: Firestore non modificato.",
        }
    else:
        from src.db import get_connection
        conn = get_connection(db_path=db_path)
        cursor = conn.cursor()

        cursor.execute("""
        INSERT INTO runs (run_date, cycle_type, total_bultos, total_volume, total_weight, total_pedane, notes, perfume_data, special_breakdowns, delivery_date_b0, delivery_date_b9)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            run_date, cycle_type, tot_bultos, tot_vol, tot_peso, tot_pedane, notes,
            json.dumps(perfume_corrections_override or perfume_corrections or {}),
            _serialize_special_breakdowns(special_breakdowns or {}),
            eff_b0,
            eff_b9,
        ))
        run_id = cursor.lastrowid

        # Save Planning Results
        for _, r in df_planner.iterrows():
            cursor.execute("""
            INSERT INTO planning_results (run_id, store_code, brand, store_name, giro, planned_textile, received_textile, planned_others, received_others, vol_textile, weight_textile, planned_shoes, received_shoes, vol_shoes, weight_shoes, planned_ecom, received_ecom, vol_ecom, weight_ecom, total_vol, total_weight, total_planned_crts, total_received_crts, intershops)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (run_id, str(r["store_code"]), str(r["brand"]), str(r["store_name"]), str(r.get("route_id", "")), float(r["planned_textile"]), float(r["received_textile"]), float(r["planned_others"]), float(r["received_others"]), float(r["vol_textile"]), float(r["weight_textile"]), float(r["planned_shoes"]), float(r["received_shoes"]), float(r["vol_shoes"]), float(r["weight_shoes"]), float(r["planned_ecom"]), float(r["received_ecom"]), float(r["vol_ecom"]), float(r["weight_ecom"]), float(r["total_vol"]), float(r["total_weight"]), float(r["total_planned_crts"]), float(r["total_received_crts"]), str(r.get("intershops", ""))))

        # Save Spunta Arrivi
        for _, r in df_spunta.iterrows():
            cursor.execute("""
            INSERT INTO spunta_arrivi (run_id, row_idx, store_code, store_name, punto_vendita, brand, mc, textile_attesi, other_attesi, shoes_attesi, ecom_attesi, pedane, totale_pedane, vettore_autista, tipo_mezzo, targa, cod_mezzo, supporto, giro, is_barra9)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (run_id, int(r["row_idx"]), str(r["store_code"]), str(r["store_name"]), str(r["punto_vendita"]), str(r["brand"]), float(r["mc"]), float(r["textile_attesi"]), float(r["other_attesi"]), float(r["shoes_attesi"]), float(r["ecom_attesi"]), int(r["pedane"]), float(r["totale_pedane"]), str(r["vettore_autista"]), str(r["tipo_mezzo"]), str(r["targa"]), str(r["cod_mezzo"]), str(r["supporto"]), str(r["giro"]), int(r["is_barra9"])))

        # Insert SGA Flows
        for _, r in pd.concat([df_sga0, df_sga9], ignore_index=True).iterrows():
            cursor.execute("""
            INSERT INTO sga_flows (run_id, barra, flusso_tipo, giro, data_carico, cod_mittente, magazzino_carico, data_scarico, cod_destinatario, magazzino_scarico, peso, volume, colli, store_code)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run_id, int(r["barra"]), str(r["flusso_tipo"]), str(r["GIRO"]),
                str(r["DATA_CARICO"]), int(r["COD_MITTENTE"]), str(r["MAGAZZINO_CARICO"]),
                str(r["DATA_SCARICO"]), int(r["COD_DESTINATARIO"]), str(r["MAGAZZINO_SCARICO"]),
                float(r["PESO"]), float(r["VOLUME"]), float(r["COLLI"]), str(r["store_code"])
            ))

        # Save raw forecast items for reloading
        for cat_name, df_src in [("TOTAL", df_tot), ("SHOES", df_sho), ("TEXILE", df_tex), ("ECOM", df_eco)]:
            if df_src is not None and not df_src.empty:
                for _, r in df_src.iterrows():
                    cursor.execute("""
                    INSERT INTO forecast_raw (run_id, file_category, store_code, raw_tienda, p_colgada, paqueteria, peso, volumen, bultos)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        run_id, cat_name, str(r.get("store_id", "")), str(r.get("tienda", "")),
                        float(r.get("p_colgada", 0.0) or 0.0), float(r.get("paqueteria", 0.0) or 0.0),
                        float(r.get("peso", 0.0) or 0.0), float(r.get("volumen", 0.0) or 0.0),
                        float(r.get("bultos", 0.0) or 0.0)
                    ))

        # Save other shipments items
        if 'df_oth_raw' in locals() and df_oth_raw is not None and not df_oth_raw.empty:
            for _, r in df_oth_raw.iterrows():
                cursor.execute("""
                INSERT INTO other_items (run_id, file_name, raw_tienda, store_code, confirm, bultos, otros_bultos_enviado)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    run_id, str(r.get("file_name", "")), str(r.get("raw_tienda", "")),
                    str(r.get("store_code", "")), str(r.get("confirm", "")),
                    float(r.get("bultos", 0.0) or 0.0), float(r.get("otros_bultos_enviado", 0.0) or 0.0)
                ))

        conn.commit()
        conn.close()

        # Auto-generate delivery bolle (/0 and /9) pre-filled with forecast quantities
        try:
            from src.bolle_manager import generate_bolle_from_forecast
            c_b_cnt, s_b_cnt = generate_bolle_from_forecast(
                run_id,
                overwrite=False,
                db_path=db_path or DB_PATH,
                delivery_date_std=eff_b0,
                delivery_date_dop=eff_b9,
            )
            print(f"Auto-generated {c_b_cnt} bolle for run {run_id} ({s_b_cnt} existing)")
        except Exception as e:
            print(f"Warning: Auto bolle generation skipped: {e}")

        # Legacy Google Sheets sync (disabled by default; enable only with LEGACY_SHEETS_SYNC_ENABLED=1)
        if os.getenv("LEGACY_SHEETS_SYNC_ENABLED", "0") == "1":
            try:
                from src.cloud_sync import push_tables_to_cloud
                push_tables_to_cloud(["runs", "planning_results", "spunta_arrivi", "sga_flows", "forecast_raw", "bolle"], timeout=30)
            except Exception as e:
                print(f"Warning: Cloud sync skipped or failed: {e}")

        # Step 2 parallel mirror to Firebase v2 Firestore (strictly non-blocking; preserves checked bolle)
        fs_target_dates = sorted({
            eff_b0,
            eff_b9,
            (eff_b0_obj + timedelta(days=1)).strftime("%Y-%m-%d"),
            (eff_b9_obj + timedelta(days=1)).strftime("%Y-%m-%d"),
        })
        try:
            from src.firestore_sync import sync_run_to_firestore
            firestore_sync_result = sync_run_to_firestore(
                run_id=run_id,
                db_path=db_path,
                target_dates=fs_target_dates,
                replace_unchecked_dates=kwargs.get("replace_unchecked_dates"),
                timeout=20,
                id_token=kwargs.get("firestore_id_token"),
            )
            print(f"Firestore v2 sync: {firestore_sync_result}")
        except Exception as fs_err:
            print(f"Warning: Firestore v2 sync skipped or failed: {fs_err}")

    # 5. Export Files (preview directory when dry_run=True)
    out_dir = (OUTPUT_DIR / sim_id) if (dry_run and sim_id) else (OUTPUT_DIR / f"run_{run_id}_{run_date}")
    out_dir.mkdir(parents=True, exist_ok=True)
    file_tag = "SIM" if dry_run else str(run_id)

    path_sintesi = out_dir / "Sintesi_Operativa.xlsx"
    path_zara = out_dir / "ZARA.xlsx"
    path_sga0 = out_dir / "barrazero_Sga.xlsx"
    path_sga9 = out_dir / "barranove_Sga.xlsx"
    date_formatted = datetime.strptime(run_date[:10], "%Y-%m-%d").strftime("%d-%m-%Y")
    path_planner = out_dir / f"PLANNER ROMA _{date_formatted}.xlsx"

    export_sintesi_operativa(df_spunta, special_breakdowns, df_stores, path_sintesi, run_date=run_date)
    export_zara_spunta(df_spunta, path_zara, special_breakdowns=special_breakdowns)
    export_sga_file(df_sga0, path_sga0)
    export_sga_file(df_sga9, path_sga9)
    export_planner_roma(df_planner, path_planner)

    path_zip = out_dir / f"File_Operativa_{file_tag}_{date_formatted}.zip"
    build_operativa_zip({
        "Sintesi_Operativa.xlsx": path_sintesi,
        "barrazero_Sga.xlsx": path_sga0,
        "barranove_Sga.xlsx": path_sga9,
        "barrazero_Sga.csv": path_sga0.with_suffix(".csv"),
        "barranove_Sga.csv": path_sga9.with_suffix(".csv"),
    }, path_zip)

    # 5.1 Export TMS XML Files (Standard TrasportoEntrataOrdini_1_00 per BeOne / Nova Systems)
    path_tms_zip = None
    tms_xml_files = []
    gcs_upload_result = None
    try:
        from src.tms_xml_exporter import generate_tms_xml_files
        tms_records = []
        for df_sga, bar_num in [(df_sga0, 0), (df_sga9, 9)]:
            if df_sga is not None and not df_sga.empty:
                for _, r_sga in df_sga.iterrows():
                    f_tipo = str(r_sga.get("flusso_tipo", "")).upper()
                    if f_tipo in ("", "ANDATA"):
                        tms_records.append({
                            "store_id": str(r_sga.get("store_code", "")),
                            "giro": str(r_sga.get("GIRO", r_sga.get("giro", ""))),
                            "delivery_date": str(r_sga.get("DATA_SCARICO", r_sga.get("data_scarico", ""))),
                            "colli": int(round(float(r_sga.get("COLLI", r_sga.get("colli", 0))))),
                            "volume_mc": float(r_sga.get("VOLUME", r_sga.get("volume", 0.0))),
                            "peso_kg": float(r_sga.get("PESO", r_sga.get("peso", 0.0))),
                            "barra": bar_num,
                            "tipo_specifica": f"B{bar_num}",
                        })
        if tms_records:
            tms_xml_dir = out_dir / "tms_xml"
            tms_xml_files, path_tms_zip = generate_tms_xml_files(
                tms_records,
                output_dir=tms_xml_dir,
                zip_filename=f"TMS_XML_Ordini_{file_tag}_{date_formatted}.zip"
            )
            if dry_run:
                gcs_upload_result = {
                    "status": "simulation",
                    "message": "Simulazione senza scrittura: GCS non modificato.",
                    "uploaded_count": 0,
                }
            else:
                # Caricamento automatico immediato su Google Cloud Storage
                # Rimuove i file XML precedenti dal bucket per mantenere solo l'operativa attuale
                try:
                    from src.gcs_storage import upload_xml_files_to_gcs
                    gcs_upload_result = upload_xml_files_to_gcs(tms_xml_files, clean_remote=True)
                    print(f"Auto-upload GCS completato: {gcs_upload_result.get('message')}")
                except Exception as gcs_err:
                    print(f"Warning: Auto-upload to GCS failed: {gcs_err}")
    except Exception as e:
        print(f"Warning: TMS XML generation skipped: {e}")

    exported_files = {
        "sintesi": path_sintesi,
        "sga0": path_sga0,
        "sga9": path_sga9,
        "sga0_csv": path_sga0.with_suffix(".csv"),
        "sga9_csv": path_sga9.with_suffix(".csv"),
        "operativa_zip": path_zip,
        "zara": path_zara,
        "planner": path_planner
    }
    if path_tms_zip and path_tms_zip.exists():
        exported_files["tms_xml_zip"] = path_tms_zip

    if not dry_run and save_to_network and DEFAULT_NETWORK_OUTPUT_DIR.exists():
        try:
            import shutil
            shutil.copy2(path_sintesi, DEFAULT_NETWORK_OUTPUT_DIR / "Sintesi_Operativa.xlsx")
            shutil.copy2(path_zara, DEFAULT_NETWORK_OUTPUT_DIR / "ZARA.xlsx")
            shutil.copy2(path_sga0, DEFAULT_NETWORK_OUTPUT_DIR / "barrazero_Sga.xlsx")
            shutil.copy2(path_sga9, DEFAULT_NETWORK_OUTPUT_DIR / "barranove_Sga.xlsx")
            shutil.copy2(path_planner, DEFAULT_NETWORK_OUTPUT_DIR / f"PLANNER ROMA _{date_formatted}.xlsx")
        except Exception as e:
            print(f"Warning: could not copy to network directory: {e}")

    res = {
        "run_id": run_id,
        "dry_run": bool(dry_run),
        "sim_id": sim_id,
        "run_date": run_date,
        "cycle_type": cycle_type,
        "date_b0": eff_b0,
        "date_b9": eff_b9,
        "totals": {
            "total_bultos": tot_bultos,
            "total_volume": tot_vol,
            "total_weight": tot_peso,
            "total_pedane": tot_pedane
        },
        "df_analisi": df_analisi,
        "df_spunta": df_spunta,
        "df_sga0": df_sga0,
        "df_sga9": df_sga9,
        "df_planner": df_planner,
        "special_breakdowns": special_breakdowns,
        "exported_files": exported_files,
        "tms_xml_files": tms_xml_files,
        "gcs_upload": gcs_upload_result,
        "firestore_sync": firestore_sync_result,
        "new_stores_alert": new_stores_alert
    }

    if not dry_run:
        import pickle
        try:
            with open(out_dir / "run_cache.pkl", "wb") as f_c:
                pickle.dump(res, f_c)
        except Exception:
            pass

    return res
