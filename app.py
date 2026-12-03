from typing import Dict, Any, List, Optional, Tuple, Union
import sys
import importlib
import streamlit as st
import pandas as pd
import numpy as np
from datetime import datetime, date, timedelta
from pathlib import Path
import io
import sqlite3
import json
import threading
import html
import hmac
import hashlib

# Optional dynamic module reload for development mode only (disabled in production for fast load)
import os
if os.getenv("DEV_RELOAD_MODULES") == "1":
    for _mod in [
        "src.config", "src.utils", "src.cloud_sync", "src.db", "src.parsers",
        "src.engine", "src.pipeline", "src.bolle_manager", "src.exporters",
        "src.mailer", "src.components"
    ]:
        if _mod in sys.modules:
            try:
                importlib.reload(sys.modules[_mod])
            except Exception:
                pass

from src.cloud_sync import (
    get_cloud_url,
    set_cloud_url,
    push_tables_to_cloud,
    pull_all_from_cloud,
    get_extranet_credentials,
    set_extranet_credentials,
)

from src.config import (
    OUTPUT_DIR,
    DATA_DIR,
    DB_PATH,
    PLANNER_TEMPLATE_FILE,
    EXTRANET_LOGIN_URL,
    EXTRANET_DEFAULT_USER,
    EXTRANET_DEFAULT_PASS,
)
from src.db import (
    init_db,
    seed_anagrafica_if_empty,
    get_stores_df,
    get_all_runs,
    get_run_details,
    load_run_data,
    update_store_record,
    add_store_record,
    delete_store_record,
    delete_run,
    delete_runs,
    clear_all_runs,
    bulk_update_stores,
    update_giro_driver,
    get_giro_summary,
    get_store_latest_planned_data,
    get_vehicles_df,
    add_vehicle_record,
    update_vehicle_record,
    delete_vehicle_record,
    bulk_update_vehicles,
    get_email_config,
    save_email_config,
    get_direct_printer_ip,
    set_direct_printer_ip,
)
from src.parsers import classify_uploaded_files
from src.engine import evaluate_pedane, compute_planning_roma
from src.pipeline import run_pipeline
from src.operator_views import (
    render_ufficio_simplified_view,
    render_magazzino_simplified_view,
    render_mobile_two_buttons_view,
    render_split_consegna_panel,
    _inject_omnibox_autoselect_js,
    _build_unified_stores_lookup,
    _format_store_display,
    _natural_giro_key,
)
import src.bolle_manager as bm

# Safe resolution of bolle manager functions with auto-reload protection
if not hasattr(bm, "export_bolle_excel"):
    try:
        importlib.reload(bm)
    except Exception:
        pass

init_bolle_tables = bm.init_bolle_tables
get_bolle_dates = bm.get_bolle_dates
get_all_drivers = bm.get_all_drivers
get_all_carriers = bm.get_all_carriers
get_store_delivery_profile = bm.get_store_delivery_profile
get_bolle = bm.get_bolle
get_bolla_by_id = bm.get_bolla_by_id
save_or_update_bolla = bm.save_or_update_bolla
delete_bolla = bm.delete_bolla
delete_bolle_by_date = bm.delete_bolle_by_date
generate_bolle_from_forecast = bm.generate_bolle_from_forecast
get_actuals_for_planner = bm.get_actuals_for_planner
render_bolla_printable_html = bm.render_bolla_printable_html
format_intershops_string = bm.format_intershops_string
compute_inditex_delivery_dates = getattr(bm, "compute_inditex_delivery_dates", None)
SUNDAY_MONDAY_SWITCH_DATE = getattr(bm, "SUNDAY_MONDAY_SWITCH_DATE", date(2026, 12, 13))
export_bolle_excel = getattr(bm, "export_bolle_excel", None)
if export_bolle_excel is None:
    from src.exporters import export_bolle_excel
from src.bolle_manager import add_colli_to_bolla_spuntata
from src.exporters import export_planner_roma, export_sintesi_operativa, export_sga_file, export_zara_spunta
from src.mailer import send_operativa_email, send_test_email, build_operativa_zip
from src.scraper import InditexExtranetScraper
from src.utils import get_cycle_date_range, format_number_it, format_date_it, parse_date_obj
from src.auto_operativa import (
    start_auto_operativa_daemon,
    get_auto_operativa_config,
    save_auto_operativa_config,
    execute_auto_operativa_run,
)
# Nota: lo scheduler automatico è gestito in modo affidabile e centralizzato da GitHub Actions
# (o tramite trigger esterno/webhook), evitando doppie esecuzioni al riavvio dei container Cloud Run.
if os.environ.get("ENABLE_INAPP_SCHEDULER") == "1":
    start_auto_operativa_daemon()
from src.components import (
    render_lavorazioni_piattaforma,
    render_spunta_arrivi_modern,
    render_riepilogo_giri_modern,
    render_anagrafica_negozi_modern,
    render_parco_mezzi_modern,
    _giro_sort_key,
    _inject_modern_css,
)

# ==============================================================================
# CONFIGURAZIONE PAGINA & STILE
# ==============================================================================
st.set_page_config(
    page_title="Zara Logistics Hub",
    page_icon="🚚",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# PWA & Mobile Installation Manifest, Meta-Tags & Icons
st.markdown("""
<head>
    <meta name="application-name" content="Zara Logistics Hub">
    <meta name="apple-mobile-web-app-title" content="Zara Logistics">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="default">
    <meta name="theme-color" content="#1E3A8A">
    <link rel="manifest" href="/app/static/manifest.json">
    <link rel="apple-touch-icon" href="/app/static/icon-192.png">
    <link rel="icon" type="image/png" sizes="192x192" href="/app/static/icon-192.png">
    <link rel="icon" type="image/png" sizes="512x512" href="/app/static/icon-512.png">
</head>
<script>
    try {
        const topDoc = (window.parent && window.parent.document) ? window.parent.document : document;
        topDoc.title = "Zara Logistics Hub";
        
        let linkManifest = topDoc.querySelector('link[rel="manifest"]');
        if (!linkManifest) {
            linkManifest = topDoc.createElement('link');
            linkManifest.rel = 'manifest';
            linkManifest.href = '/app/static/manifest.json';
            topDoc.head.appendChild(linkManifest);
        }
        
        let appleTitle = topDoc.querySelector('meta[name="apple-mobile-web-app-title"]');
        if (!appleTitle) {
            appleTitle = topDoc.createElement('meta');
            appleTitle.name = 'apple-mobile-web-app-title';
            appleTitle.content = 'Zara Logistics';
            topDoc.head.appendChild(appleTitle);
        }

        let appName = topDoc.querySelector('meta[name="application-name"]');
        if (!appName) {
            appName = topDoc.createElement('meta');
            appName.name = 'application-name';
            appName.content = 'Zara Logistics';
            topDoc.head.appendChild(appName);
        }

        let appleIcon = topDoc.querySelector('link[rel="apple-touch-icon"]');
        if (!appleIcon) {
            appleIcon = topDoc.createElement('link');
            appleIcon.rel = 'apple-touch-icon';
            appleIcon.href = '/app/static/icon-192.png';
            topDoc.head.appendChild(appleIcon);
        }

        // Register Service Worker for genuine PWA Installability on Mobile & Desktop Chrome
        const registerSW = (swPath) => {
            if ('serviceWorker' in navigator) {
                navigator.serviceWorker.register(swPath).catch(() => {
                    navigator.serviceWorker.register('/app/static/sw.js').catch(() => {});
                });
            }
            if (window.parent && 'serviceWorker' in window.parent.navigator) {
                window.parent.navigator.serviceWorker.register(swPath).catch(() => {
                    window.parent.navigator.serviceWorker.register('/app/static/sw.js').catch(() => {});
                });
            }
        };
        registerSW('/sw.js');
    } catch(e) {}
</script>
""", unsafe_allow_html=True)

st.markdown("""
<style>
    
    /* Hide Streamlit Default UI elements for full custom branding */
    #MainMenu {visibility: hidden !important; display: none !important;}
    footer {visibility: hidden !important; display: none !important;}
    header, header[data-testid="stHeader"] {visibility: hidden !important; display: none !important; height: 0 !important;}
    [data-testid="stToolbar"] {visibility: hidden !important; display: none !important; height: 0 !important;}
    [data-testid="stDecoration"] {visibility: hidden !important; display: none !important; height: 0 !important;}
    [data-testid="stStatusWidget"] {visibility: hidden !important;}

    /* =========================================================================
       PREVIENE LA TRASLUCIDITA' E MOSTRA UN CHIARO INDICATORE DI ELABORAZIONE
       ========================================================================= */
    /* Evita che l'app sbiadisca in modo trasparente e dia l'impressione di blocco */
    div[data-test-script-state="running"] [data-testid="stAppViewContainer"] > .main {
        opacity: 0.72 !important;
        filter: grayscale(10%) blur(0.2px) !important;
        pointer-events: none !important;
        transition: opacity 0.15s ease-in-out !important;
    }

        /* Disabilita e nasconde completamente la sidebar nativa di Streamlit */
    [data-testid="stSidebar"], [data-testid="collapsedControl"] {
        display: none !important;
    }

    /* Container a tutta larghezza confortevole ed elegante (Desktop & Mobile — rimuove il padding-top di default 6rem) */
    [data-testid="stAppViewContainer"] > .main,
    div[data-testid="stMainBlockContainer"],
    div[data-testid="stAppViewBlockContainer"],
    .main .block-container {
        max-width: 100% !important;
        padding-top: 0.6rem !important;
        padding-left: 1.25rem !important;
        padding-right: 1.25rem !important;
    }

    /* Barra di Navigazione Mobile Touch (Pulsanti Chiari in Basso su Smartphone) */
    .mobile-bottom-nav {
        display: none;
    }
    .mobile-top-bar {
        display: none;
    }
    /* Previene glitch di layout e sfarfallii su componenti invisibili a zero altezza */
    iframe[height="0"], [data-testid="stCustomComponentV1"]:has(iframe[height="0"]) {
        display: none !important;
        height: 0 !important;
        min-height: 0 !important;
        margin: 0 !important;
        padding: 0 !important;
        border: none !important;
    }

    @media (max-width: 900px) {
        /* Nasconde le statistiche in testata su smartphone */
        .platform-stats-strip {
            display: none !important;
        }

        /* Mobile layout: padding and touch scaling */
        [data-testid="stAppViewContainer"] > .main {
            padding-left: 0.6rem !important;
            padding-right: 0.6rem !important;
            padding-bottom: 110px !important;
        }

        /* Tipografia proporzionata e perfettamente centrata nei box per smartphone */
        p, span, div {
            font-size: 14px;
        }
        .main-header {
            font-size: 20px !important;
            font-weight: 800 !important;
        }
        .sub-header {
            font-size: 13px !important;
        }

        /* Etichette e Label di input: chiare e compatte */
        label, [data-testid="stWidgetLabel"] p, [data-testid="stWidgetLabel"] span, [data-testid="stWidgetLabel"] label {
            font-size: 14px !important;
            font-weight: 700 !important;
            color: #0F172A !important;
            line-height: 1.3 !important;
            margin-bottom: 4px !important;
        }

        /* Selectbox / Omnibox: testo nitido, centrato verticalmente e senza doppio riquadro interno */
        [data-baseweb="select"] {
            min-height: 44px !important;
            font-size: 15px !important;
        }
        [data-baseweb="select"] > div {
            min-height: 44px !important;
            padding: 2px 10px !important;
            border-radius: 10px !important;
            display: flex !important;
            align-items: center !important;
        }
        [data-baseweb="select"] span,
        [data-baseweb="select"] div,
        [data-baseweb="select"] input {
            font-size: 15px !important;
            font-weight: 700 !important;
            line-height: 1.25 !important;
            min-height: unset !important;
            height: auto !important;
            border: none !important;
            background: transparent !important;
            text-align: left !important;
            box-shadow: none !important;
        }

        /* Number Inputs: cifre leggibili e contenute nel box */
        [data-testid="stNumberInput"] input[type="number"] {
            min-height: 44px !important;
            height: 44px !important;
            font-size: 18px !important;
            font-weight: 800 !important;
            border-radius: 8px !important;
            text-align: center !important;
            color: #0F172A !important;
            background-color: #FFFFFF !important;
            padding: 4px 8px !important;
        }

        /* Text Inputs: testo proporzionato e allineato a sinistra */
        [data-testid="stTextInput"] input[type="text"] {
            min-height: 44px !important;
            height: 44px !important;
            font-size: 15px !important;
            font-weight: 600 !important;
            border-radius: 8px !important;
            text-align: left !important;
            color: #0F172A !important;
            background-color: #FFFFFF !important;
            padding: 6px 12px !important;
        }

        /* Pulsanti +/- compatti e ben allineati */
        [data-testid="stNumberInput"] button {
            min-width: 44px !important;
            min-height: 44px !important;
            height: 44px !important;
            font-size: 20px !important;
            font-weight: 800 !important;
            background-color: #F1F5F9 !important;
            color: #0F172A !important;
            border-radius: 8px !important;
        }

        /* Pulsanti touch ergonomici */
        .stButton > button {
            min-height: 46px !important;
            font-size: 15px !important;
            font-weight: 800 !important;
            border-radius: 10px !important;
            padding: 8px 14px !important;
        }

        /* Testo degli avvisi (Alert) */
        [data-testid="stAlert"] div, [data-testid="stAlert"] p {
            font-size: 14px !important;
            font-weight: 600 !important;
            line-height: 1.35 !important;
        }

        [data-testid="stPopover"] button {
            min-height: 44px !important;
            font-size: 14px !important;
            font-weight: 700 !important;
        }

        .mobile-bottom-nav {
            display: block !important;
            position: fixed !important;
            bottom: 0 !important;
            left: 0 !important;
            right: 0 !important;
            background: #FFFFFF !important;
            border-top: 2px solid #CBD5E1 !important;
            box-shadow: 0 -4px 20px rgba(15, 23, 42, 0.16) !important;
            padding: 8px 6px 12px 6px !important;
            z-index: 999999 !important;
        }
        .mobile-bottom-nav button {
            min-height: 44px !important;
            font-size: 13px !important;
            font-weight: 800 !important;
            padding: 6px 4px !important;
            border-radius: 8px !important;
        }
    }
    }

    /* Floating Processing Banner centrale ad alto impatto visivo */
    div[data-test-script-state="running"]::after {
        content: "⏳ Elaborazione in corso... Attendere prego";
        position: fixed;
        top: 22px;
        left: 50%;
        transform: translateX(-50%);
        background: #0F172A;
        color: #FFFFFF;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 14px;
        font-weight: 700;
        padding: 10px 26px;
        border-radius: 9999px;
        box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.4), 0 0 0 2px #38BDF8;
        z-index: 9999999 !important;
        letter-spacing: 0.3px;
        display: block !important;
        animation: pulse-loader 1.5s infinite ease-in-out;
        pointer-events: none;
    }

    @keyframes pulse-loader {
        0%, 100% {
            transform: translateX(-50%) scale(1);
            box-shadow: 0 10px 25px -5px rgba(15, 23, 42, 0.6), 0 0 0 2px #38BDF8;
        }
        50% {
            transform: translateX(-50%) scale(1.03);
            box-shadow: 0 14px 30px -5px rgba(15, 23, 42, 0.8), 0 0 0 3px #0284C7;
        }
    }

    .main-header {
        font-size: 25px;
        font-weight: 700;
        color: #1F497D;
        margin-bottom: 2px;
    }
    .sub-header {
        font-size: 14px;
        color: #595959;
        margin-bottom: 16px;
    }
    .quick-bar {
        background-color: #F4F7FB;
        border: 1px solid #D6E0F0;
        border-radius: 8px;
        padding: 12px 16px;
        margin-bottom: 16px;
    }

    
    /* =========================================================================
       FORCE GLOBAL LIGHT MODE & BRANDED CORPORATE PALETTE
       ========================================================================= */
    :root {
        color-scheme: light !important;
    }
    html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] {
        background-color: #FFFFFF !important;
        color: #0F172A !important;
        color-scheme: light !important;
    }
    [data-testid="stAppViewContainer"] > .main {
        background-color: #FFFFFF !important;
        color: #0F172A !important;
    }

    /* Force all form inputs to readable light mode */
    input, select, textarea, [data-baseweb="input"], [data-baseweb="select"] {
        color: #0F172A !important;
        background-color: #FFFFFF !important;
        -webkit-text-fill-color: #0F172A !important;
    }

    /* Radio navigation labels in sidebar - crystal clear high contrast */
    [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {
        color: #64748B !important;
        font-weight: 700 !important;
        font-size: 11px !important;
        text-transform: uppercase !important;
        letter-spacing: 0.5px !important;
        margin-bottom: 6px !important;
    }
    [data-testid="stSidebar"] div[role="radiogroup"] label {
        background-color: #FFFFFF !important;
        border: 1px solid #E2E8F0 !important;
        border-radius: 8px !important;
        padding: 6px 10px !important;
        margin-bottom: 6px !important;
        box-shadow: 0 1px 2px rgba(0,0,0,0.02) !important;
        display: flex !important;
        align-items: center !important;
        transition: all 0.15s ease !important;
        width: 100% !important;
    }
    [data-testid="stSidebar"] div[role="radiogroup"] label:hover {
        background-color: #F1F5F9 !important;
        border-color: #CBD5E1 !important;
    }
    [data-testid="stSidebar"] div[role="radiogroup"] label p {
        color: #0F172A !important;
        font-size: 13.5px !important;
        font-weight: 700 !important;
        line-height: 1.3 !important;
        margin: 0 !important;
    }
    [data-testid="stSidebar"] div[role="radiogroup"] label div[data-testid="stMarkdownContainer"] {
        width: 100% !important;
    }

    /* Executive Sidebar Styling */
    [data-testid="stSidebar"] {
        background-color: #F8FAFC !important;
        border-right: 1px solid #E2E8F0 !important;
    }
    [data-testid="stSidebar"] > div:first-child {
        padding-top: 1.2rem !important;
    }
    .sidebar-brand-card {
        background: linear-gradient(135deg, #1E3A8A 0%, #0F172A 100%);
        padding: 14px 16px;
        border-radius: 12px;
        margin-bottom: 12px;
        color: white;
        box-shadow: 0 4px 12px rgba(15, 23, 42, 0.15);
        display: flex;
        align-items: center;
        gap: 12px;
    }
    .sidebar-brand-icon {
        font-size: 26px;
        line-height: 1;
    }
    .sidebar-brand-title {
        font-size: 14.5px;
        font-weight: 800;
        letter-spacing: 0.5px;
        color: #FFFFFF;
        line-height: 1.2;
    }
    .sidebar-brand-subtitle {
        font-size: 11px;
        opacity: 0.85;
        font-weight: 500;
        color: #93C5FD;
    }
    .sidebar-user-card {
        background: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 10px;
        padding: 10px 12px;
        margin-bottom: 10px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }
    .role-badge {
        padding: 2.5px 8px;
        border-radius: 9999px;
        font-size: 10px;
        font-weight: 800;
        letter-spacing: 0.4px;
        display: inline-block;
    }
    .sidebar-metrics-card {
        background: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 10px;
        padding: 10px 12px;
        margin-top: 14px;
        margin-bottom: 10px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }
    .sidebar-metric-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 6px;
        margin-top: 6px;
    }
    .sidebar-metric-box {
        background: #F8FAFC;
        border: 1px solid #EDF2F7;
        border-radius: 8px;
        padding: 6px 8px;
        text-align: center;
    }
    .sidebar-metric-box .metric-val {
        font-size: 13.5px;
        font-weight: 800;
        color: #0F172A;
    }
    .sidebar-metric-box .metric-lbl {
        font-size: 9.5px;
        font-weight: 600;
        color: #64748B;
        text-transform: uppercase;
    }
    .sidebar-cloud-card {
        background: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 10px;
        padding: 10px 12px;
        margin-bottom: 10px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.04);
    }
</style>
""", unsafe_allow_html=True)

@st.cache_resource(show_spinner=False)
def _initialize_system_once():
    """Esegue l'inizializzazione del database una sola volta all'avvio del processo (veloce e non bloccante)."""
    try:
        init_db()
        init_bolle_tables()
        seed_anagrafica_if_empty()
    except Exception:
        pass
    return True

_initialize_system_once()

# ==============================================================================
# SISTEMA DI LOGIN CON PERSISTENZA SESSIONE (PC & SMARTPHONE REFRESH)
# ==============================================================================
AUTH_SECRET = "zara_monterotondo_hub_secret_2026"

def create_auth_token(username: str, role: str) -> str:
    """Generates an HMAC-signed session token to persist authentication across browser reloads."""
    msg = f"{username}:{role}".encode("utf-8")
    sig = hmac.new(AUTH_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    return f"{username}_{role}_{sig}"

def verify_auth_token(token: str):
    """Verifies HMAC signature of session token."""
    if not token or not isinstance(token, str):
        return None
    parts = token.split("_")
    if len(parts) != 3:
        return None
    u, r, sig = parts
    expected = create_auth_token(u, r)
    if hmac.compare_digest(token, expected):
        return u, r
    return None

# ==============================================================================
# CONFIGURAZIONE DEI 3 LIVELLI DI ACCESSO (RUOLI & PERMESSI)
# ==============================================================================
ROLE_CONFIG = {
    "admin": {
        "label": "Amministratore (Admin)",
        "badge_color": "#B45309",
        "badge_bg": "#FEF3C7",
        "badge_border": "#F59E0B",
        "icon": "👑",
        "menu_options": [
            "📥 1. Previsione & Arrivi",
            "🚚 2. Bolle di Consegna",
            "📱 3. Spunta Banchina",
            "📊 4. Consuntivo & Planner Inditex",
            "🏢 5. Anagrafica Negozi & Giri",
            "⚙️ 6. Impostazioni, Email & Backup",
        ],
        "can_edit_settings": True,
        "can_delete_runs": True,
        "can_delete_bolle": True,
        "can_edit_master_data": True,
        "can_send_emails": True,
        "can_execute_runs": True,
        "can_edit_bolle": True,
    },
    "ufficio": {
        "label": "Ufficio Traffico & Logistica",
        "badge_color": "#0369A1",
        "badge_bg": "#E0F2FE",
        "badge_border": "#38BDF8",
        "icon": "💼",
        "menu_options": [
            "📥 1. Previsione & Arrivi",
            "🚚 2. Bolle di Consegna",
            "📊 3. Consuntivo & Planner Inditex",
        ],
        "can_edit_settings": False,
        "can_delete_runs": True,
        "can_delete_bolle": True,
        "can_edit_master_data": False,
        "can_send_emails": True,
        "can_execute_runs": True,
        "can_edit_bolle": True,
    },
    "magazzino": {
        "label": "Magazzino & Spedizioni",
        "badge_color": "#047857",
        "badge_bg": "#D1FAE5",
        "badge_border": "#34D399",
        "icon": "📦",
        "menu_options": [
            "📥 1. Previsione & Arrivi",
            "🚚 2. Bolle di Consegna",
            "📱 3. Spunta Banchina",
        ],
        "can_edit_settings": False,
        "can_delete_runs": False,
        "can_delete_bolle": False,
        "can_edit_master_data": False,
        "can_send_emails": False,
        "can_execute_runs": False,
        "can_edit_bolle": True,
    },
    "banchina": {
        "label": "Terminale Spunta Mobile",
        "badge_color": "#047857",
        "badge_bg": "#D1FAE5",
        "badge_border": "#34D399",
        "icon": "📱",
        "menu_options": [
            "📱 1. Spunta Banchina (Mobile)",
        ],
        "can_edit_settings": False,
        "can_delete_runs": False,
        "can_delete_bolle": False,
        "can_edit_master_data": False,
        "can_send_emails": False,
        "can_execute_runs": False,
        "can_edit_bolle": False,
    },
}

def get_role_info():
    r = st.session_state.get("auth_role", "magazzino")
    cfg = dict(ROLE_CONFIG.get(r, ROLE_CONFIG["magazzino"]))
    if st.session_state.get("mobile_mode", False) or is_banchina():
        cfg["menu_options"] = ["📱 1. Spunta Banchina (Mobile)"]
    return cfg

def has_perm(perm_key: str) -> bool:
    return get_role_info().get(perm_key, False)

def is_admin() -> bool:
    return st.session_state.get("auth_role") == "admin"

def is_ufficio() -> bool:
    return st.session_state.get("auth_role") in ("admin", "ufficio")

def is_magazzino() -> bool:
    return st.session_state.get("auth_role") == "magazzino"

def is_banchina() -> bool:
    return st.session_state.get("auth_role") in ("banchina", "mobile") or st.session_state.get("force_banchina_terminal", False)

def _get_auth_users() -> dict:
    """
    Restituisce la mappa degli utenti abilitati sui 4 profili:
    - 'admin': Amministratore (accesso completo, anagrafica negozi/giri e configurazioni)
    - 'ufficio': Ufficio Traffico & Gestione Spedizioni (previsioni, bolle, consuntivo Inditex)
    - 'magazzino': Magazzino & Spedizioni (consultazione arrivi per data, bolle di consegna, spunta banchina)
    - 'mobile' / 'banchina': Terminale Smartphone (solo modulo spunta a tutto schermo)
    """
    import os
    admin_pwd = os.getenv("ZARA_ADMIN_PASS", "zara2026").strip()
    ufficio_pwd = os.getenv("ZARA_UFFICIO_PASS", "traffico2026").strip()
    magazzino_pwd = os.getenv("ZARA_MAGAZZINO_PASS", "magazzino2026").strip()
    mobile_pwd = os.getenv("ZARA_BANCHINA_PASS", os.getenv("ZARA_MOBILE_PASS", "banchina2026")).strip()

    try:
        if hasattr(st, "secrets"):
            if "ZARA_ADMIN_PASS" in st.secrets:
                admin_pwd = str(st.secrets["ZARA_ADMIN_PASS"]).strip()
            if "ZARA_UFFICIO_PASS" in st.secrets:
                ufficio_pwd = str(st.secrets["ZARA_UFFICIO_PASS"]).strip()
            if "ZARA_MAGAZZINO_PASS" in st.secrets:
                magazzino_pwd = str(st.secrets["ZARA_MAGAZZINO_PASS"]).strip()
            if "ZARA_BANCHINA_PASS" in st.secrets:
                mobile_pwd = str(st.secrets["ZARA_BANCHINA_PASS"]).strip()
            elif "ZARA_MOBILE_PASS" in st.secrets:
                mobile_pwd = str(st.secrets["ZARA_MOBILE_PASS"]).strip()
    except Exception:
        pass

    return {
        "admin": {"password": admin_pwd, "role": "admin", "label": "Amministratore (Admin)"},
        "luciano": {"password": admin_pwd, "role": "admin", "label": "Luciano (Admin)"},
        "ufficio": {"password": ufficio_pwd, "role": "ufficio", "label": "Ufficio Traffico & Logistica"},
        "traffico": {"password": ufficio_pwd, "role": "ufficio", "label": "Ufficio Traffico & Logistica"},
        "magazzino": {"password": magazzino_pwd, "role": "magazzino", "label": "Magazzino & Spedizioni", "fallbacks": [magazzino_pwd, "magazzino2026", "banchina2026"]},
        "mobile": {"password": mobile_pwd, "role": "banchina", "label": "Terminale Spunta Mobile", "fallbacks": [mobile_pwd, "banchina2026", "mobile2026"]},
        "banchina": {"password": mobile_pwd, "role": "banchina", "label": "Terminale Spunta Mobile", "fallbacks": [mobile_pwd, "banchina2026", "mobile2026"]},
        "ospite": {"password": magazzino_pwd, "role": "magazzino", "label": "Ospite (Consultazione)", "fallbacks": [magazzino_pwd, "magazzino2026", "banchina2026"]},
        "viewer": {"password": magazzino_pwd, "role": "magazzino", "label": "Consultazione Banchina", "fallbacks": [magazzino_pwd, "magazzino2026", "banchina2026"]},
    }

users_map = _get_auth_users()

# Recupera automaticamente la sessione autenticata dai query params dell'URL
if not st.session_state.get("authenticated", False):
    tok = st.query_params.get("session")
    if tok:
        verified = verify_auth_token(tok)
        if verified:
            u, r = verified
            if u in users_map and users_map[u]["role"] == r:
                st.session_state["authenticated"] = True
                st.session_state["auth_user"] = u
                st.session_state["auth_role"] = r
                st.session_state["auth_label"] = users_map[u]["label"]
                if r == "banchina" or u in ("mobile", "banchina") or st.query_params.get("mode") == "mobile":
                    st.session_state["mobile_mode"] = True

if not st.session_state.get("authenticated", False):
    c_l1, c_l2, c_l3 = st.columns([1.1, 1.8, 1.1])
    with c_l2:
        st.markdown("<br>", unsafe_allow_html=True)
        st.markdown("""
        <div style="background: white; border: 1px solid #E2E8F0; border-radius: 14px; padding: 24px; box-shadow: 0 4px 16px rgba(15,23,42,0.08); margin-bottom: 20px;">
            <div style="text-align: center; margin-bottom: 16px;">
                <span style="font-size: 38px;">🚚</span>
                <h2 style="color: #1E3A8A; margin: 6px 0 2px 0; font-size: 22px; font-weight: 800;">ZARA LOGISTICS HUB</h2>
                <div style="color: #64748B; font-size: 13px;">Hub Monterotondo (RM) — Accesso Operativo Riservato</div>
            </div>
            <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px 14px; margin-bottom: 16px; font-size: 12px; color: #334155;">
                <div style="font-weight: 700; margin-bottom: 4px;">Profili Operativi Configurati:</div>
                <div style="display: flex; gap: 8px; flex-wrap: wrap;">
                    <span style="background:#FEF3C7; color:#B45309; border:1px solid #F59E0B; padding:2px 8px; border-radius:12px; font-size:11px; font-weight:700;">👑 Admin</span>
                    <span style="background:#E0F2FE; color:#0369A1; border:1px solid #38BDF8; padding:2px 8px; border-radius:12px; font-size:11px; font-weight:700;">💼 Ufficio Traffico</span>
                    <span style="background:#D1FAE5; color:#047857; border:1px solid #34D399; padding:2px 8px; border-radius:12px; font-size:11px; font-weight:700;">📦 Magazzino</span>
                    <span style="background:#F1F5F9; color:#475569; border:1px solid #94A3B8; padding:2px 8px; border-radius:12px; font-size:11px; font-weight:700;">📱 Mobile / Banchina</span>
                </div>
            </div>
        """, unsafe_allow_html=True)
        with st.form("login_form", clear_on_submit=False):
            inp_user = st.text_input("👤 Nome Utente", placeholder="es. admin, ufficio, magazzino, oppure mobile").strip().lower()
            inp_pass = st.text_input("🔑 Password", type="password", placeholder="Inserisci la password").strip()
            btn_login = st.form_submit_button("ACCEDI ALLA PIATTAFORMA", type="primary", use_container_width=True)
            if btn_login:
                u_entry = users_map.get(inp_user)
                valid_pwd = False
                if u_entry:
                    if inp_pass == u_entry["password"]:
                        valid_pwd = True
                    elif "fallbacks" in u_entry and inp_pass in u_entry["fallbacks"]:
                        valid_pwd = True

                if u_entry and valid_pwd:
                    role = u_entry["role"]
                    st.session_state["authenticated"] = True
                    st.session_state["auth_user"] = inp_user
                    st.session_state["auth_role"] = role
                    st.session_state["auth_label"] = u_entry["label"]
                    st.session_state["mobile_mode"] = (role == "banchina" or inp_user in ("mobile", "banchina"))
                    st.query_params["session"] = create_auth_token(inp_user, role)
                    st.rerun()
                else:
                    st.error("❌ Credenziali non valide. Verifica utente e password.")
        st.markdown("</div>", unsafe_allow_html=True)
    st.stop()

USER_ROLE = st.session_state.get("auth_role", "magazzino")
IS_ADMIN = USER_ROLE == "admin"

# ==============================================================================
# NAVIGAZIONE & STATO OPERATIVO (BARRA PRINCIPALE SENZA SIDEBAR)
# ==============================================================================
role_info = get_role_info()
r_color = role_info["badge_color"]
r_bg = role_info["badge_bg"]
r_border = role_info["badge_border"]
r_icon = role_info["icon"]
r_label = st.session_state.get("auth_label", role_info["label"])

MENU_OPTIONS = role_info["menu_options"]

# Gestione sincronizzata e robusta della navigazione
if "active_nav" not in st.session_state or st.session_state["active_nav"] not in MENU_OPTIONS:
    st.session_state["active_nav"] = MENU_OPTIONS[0]

menu = st.session_state["active_nav"]
st.session_state["nav_menu"] = menu

df_stores_side = get_stores_df()
runs_side = get_all_runs()

# Auto-restore trasparente da Google Sheets all'avvio se il database locale del container è vuoto
if "cloud_auto_checked" not in st.session_state:
    st.session_state["cloud_auto_checked"] = True
    try:
        if hasattr(bm, "heal_shifted_bolle_dates"):
            bm.heal_shifted_bolle_dates(DB_PATH)
    except Exception:
        pass
    if get_cloud_url():
        try:
            r_pull = pull_all_from_cloud(timeout=35)
            if r_pull.get("status") == "ok":
                df_stores_side = get_stores_df()
                runs_side = get_all_runs()
        except Exception:
            pass

base_stores_side = df_stores_side[~df_stores_side["store_id"].astype(str).str.endswith("B")] if not df_stores_side.empty else pd.DataFrame()
active_stores_cnt = int((base_stores_side["attivo"].fillna("SI").str.upper() == "SI").sum()) if not base_stores_side.empty else 0
sdopp_stores_cnt = int((base_stores_side["sdoppiamento_b9"].fillna("NO").str.upper() == "SI").sum()) if not base_stores_side.empty else 0

total_bolle_db = 0
try:
    with sqlite3.connect(DB_PATH) as c_b:
        total_bolle_db = c_b.cursor().execute("SELECT COUNT(*) FROM bolle").fetchone()[0]
except Exception:
    pass

last_run_disp = f"#{int(runs_side.iloc[0]['id'])}" if not runs_side.empty else "—"

# ==============================================================================
# TESTATA PRINCIPALE VISIBILE & CONTROLLI ACCOUNT (DESKTOP & SMARTPHONE)
# ==============================================================================
if USER_ROLE == "banchina":
    st.markdown("""
    <style>
        header[data-testid="stHeader"],
        div[data-testid="stToolbar"],
        div[data-testid="stDecoration"] {
            display: none !important;
            height: 0 !important;
        }
        .main .block-container,
        div[data-testid="stAppViewBlockContainer"],
        div[data-testid="stMainBlockContainer"],
        section[data-testid="stMain"] > div.block-container {
            padding-top: 0.2rem !important;
            padding-bottom: 1.5rem !important;
            padding-left: 0.65rem !important;
            padding-right: 0.65rem !important;
        }
    </style>
    """, unsafe_allow_html=True)
    _cloud_lbl = "🟢 Cloud Attivo" if get_cloud_url() else "⚪ Locale"
    st.markdown(f"""
    <div style="background: linear-gradient(135deg, #1E3A8A 0%, #0F172A 100%); padding: 12px 16px; border-radius: 12px; color: white; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.14); margin-bottom: 8px;">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px;">
            <div style="display: flex; align-items: center; gap: 10px;">
                <div style="font-size: 28px; line-height: 1;">🚚</div>
                <div>
                    <div style="font-size: 19px; font-weight: 800; letter-spacing: 0.4px; color: #FFFFFF; line-height: 1.15;">ZARA LOGISTICS HUB</div>
                    <div style="font-size: 12px; font-weight: 500; color: #93C5FD; margin-top: 2px;">Hub Monterotondo (RM) • {_cloud_lbl}</div>
                </div>
            </div>
        </div>
    </div>
    """, unsafe_allow_html=True)
else:
    c_head_info, c_head_user = st.columns([3.2, 1.3])
    with c_head_info:
        st.markdown(f"""
        <div style="background: linear-gradient(135deg, #1E3A8A 0%, #0F172A 100%); padding: 14px 20px; border-radius: 12px; color: white; box-shadow: 0 4px 14px rgba(15, 23, 42, 0.12); margin-bottom: 12px;">
            <div style="display: flex; align-items: center; gap: 12px;">
                <div style="font-size: 32px; line-height: 1;">🚚</div>
                <div>
                    <div style="font-size: 20px; font-weight: 800; letter-spacing: 0.5px; color: #FFFFFF;">ZARA LOGISTICS HUB</div>
                    <div style="font-size: 12px; font-weight: 500; color: #93C5FD; margin-top: 2px;">Hub Monterotondo (RM) • Spedizioni, Previsioni & Bolle Inditex</div>
                </div>
            </div>
        </div>
        """, unsafe_allow_html=True)

    with c_head_user:
        col_u_badge, col_u_out = st.columns([1.5, 1.1])
        with col_u_badge:
            st.markdown(f"""
            <div style="padding-top: 4px;">
                <span class="role-badge" style="background: {r_bg}; color: {r_color}; border: 1.5px solid {r_border}; font-size: 11px; padding: 3px 8px;">
                    {r_icon} {r_label}
                </span>
                <div style="font-size: 11px; font-weight: 700; color: #059669; margin-top: 4px;">
                    {"🟢 Cloud Attivo" if get_cloud_url() else "⚪ Database Locale"}
                </div>
            </div>
            """, unsafe_allow_html=True)
        with col_u_out:
            if not is_admin():
                is_classic_active = st.session_state.get("use_classic_full_view", False)
                btn_classic_lbl = "⚡ Vista Semplice" if is_classic_active else "🔧 Vista Completa"
                if st.button(
                    btn_classic_lbl,
                    key="toggle_classic_backup_view",
                    use_container_width=True,
                    help="Alterna tra la nuova interfaccia rapida operatore e la vista classica completa di backup",
                ):
                    st.session_state["use_classic_full_view"] = not is_classic_active
                    st.rerun()
            elif is_admin():
                is_m_active = st.session_state.get("mobile_mode", False)
                btn_mob_label = "🖥️ Desktop" if is_m_active else "📱 Mobile"
                if st.button(btn_mob_label, key="toggle_mob_mode", use_container_width=True, help="Alterna tra vista Desktop e vista Mobile Touch"):
                    st.session_state["mobile_mode"] = not is_m_active
                    if st.session_state["mobile_mode"]:
                        st.session_state["active_nav"] = "📱 1. Spunta Banchina (Mobile)"
                    st.rerun()
            if st.button("🚪 Esci", key="btn_logout_top", use_container_width=True, help="Termina la sessione di lavoro"):
                for k in ["authenticated", "auth_user", "auth_role", "auth_label", "active_nav", "nav_menu", "mobile_mode", "use_classic_full_view", "mob_use_classic_spunta"]:
                    st.session_state.pop(k, None)
                st.query_params.clear()
                st.rerun()


def render_smooth_scroll_top():
    """Effettua uno scroll fluido, pulito e senza glitch verso l'inizio della pagina."""
    st.components.v1.html("""
    <script>
        (function() {
            try {
                var p = window.parent || window;
                var doc = p.document;
                var c = doc.querySelector('[data-testid="stAppViewContainer"]') || doc.querySelector('.main') || p;
                if (c && c.scrollTo) {
                    c.scrollTo({ top: 0, behavior: 'smooth' });
                }
                if (p.scrollTo) {
                    p.scrollTo({ top: 0, behavior: 'smooth' });
                }
            } catch(e) {}
        })();
    </script>
    """, height=0, width=0)

if st.session_state.pop("_scroll_to_top", False):
    render_smooth_scroll_top()


def _inject_android_back_exit_guard() -> None:
    """
    Intercetta il tasto Indietro (Android / PWA) quando l'utente è nella schermata Home
    mostrando un popup di conferma uscita ('Rimani' / 'Esci') anziché chiudere subito l'app.
    """
    st.components.v1.html("""
    <script>
    (function() {
        try {
            const win = (window.parent && window.parent.document) ? window.parent : window;
            const doc = win.document;
            if (win.__zaraBackExitGuardBound) return;
            win.__zaraBackExitGuardBound = true;
            win.__zaraAllowExit = false;

            const armGuardState = () => {
                try {
                    if (!win.history.state || !win.history.state.__zaraHomeGuard) {
                        win.history.pushState({ __zaraHomeGuard: true }, '', win.location.href);
                    }
                } catch (e) {}
            };

            const ensureModal = () => {
                let modal = doc.getElementById('zara-exit-confirm-modal');
                if (modal) return modal;
                modal = doc.createElement('div');
                modal.id = 'zara-exit-confirm-modal';
                modal.style.cssText = (
                    'display:none; position:fixed; inset:0; z-index:999999; ' +
                    'background:rgba(15,23,42,0.62); backdrop-filter:blur(3px); ' +
                    'align-items:center; justify-content:center; padding:20px;'
                );
                modal.innerHTML = `
                    <div style="background:#FFFFFF; border-radius:16px; max-width:360px; width:100%;
                                padding:22px 20px; box-shadow:0 20px 45px rgba(15,23,42,0.28);
                                font-family:system-ui,-apple-system,sans-serif; text-align:center;">
                        <div style="font-size:32px; margin-bottom:8px;">🚪</div>
                        <div style="font-size:18px; font-weight:800; color:#0F172A; margin-bottom:6px;">
                            Vuoi uscire da Zara Logistics Hub?
                        </div>
                        <div style="font-size:14px; color:#475569; margin-bottom:18px; line-height:1.4;">
                            Premi <strong>Esci</strong> per chiudere l'app oppure <strong>Rimani</strong> per continuare a lavorare.
                        </div>
                        <div style="display:flex; gap:10px;">
                            <button id="zara-exit-stay-btn" type="button"
                                style="flex:1; padding:12px 14px; border-radius:10px; border:none;
                                       background:#1D4ED8; color:#FFFFFF; font-size:15px; font-weight:800; cursor:pointer;">
                                Rimani
                            </button>
                            <button id="zara-exit-leave-btn" type="button"
                                style="flex:1; padding:12px 14px; border-radius:10px; border:1.5px solid #EF4444;
                                       background:#FEF2F2; color:#B91C1C; font-size:15px; font-weight:800; cursor:pointer;">
                                Esci
                            </button>
                        </div>
                    </div>
                `;
                doc.body.appendChild(modal);

                const stayBtn = doc.getElementById('zara-exit-stay-btn');
                const leaveBtn = doc.getElementById('zara-exit-leave-btn');
                if (stayBtn) {
                    stayBtn.addEventListener('click', () => {
                        modal.style.display = 'none';
                        armGuardState();
                    });
                }
                if (leaveBtn) {
                    leaveBtn.addEventListener('click', () => {
                        win.__zaraAllowExit = true;
                        modal.style.display = 'none';
                        try { win.history.go(-2); } catch (e) {}
                        setTimeout(() => {
                            try { win.close(); } catch (e) {}
                        }, 150);
                    });
                }
                modal.addEventListener('click', (ev) => {
                    if (ev.target === modal) {
                        modal.style.display = 'none';
                        armGuardState();
                    }
                });
                return modal;
            };

            armGuardState();
            ensureModal();

            win.addEventListener('popstate', () => {
                if (win.__zaraAllowExit) return;
                armGuardState();
                const m = ensureModal();
                m.style.display = 'flex';
            });
        } catch (err) {}
    })();
    </script>
    """, height=0, width=0)


_inject_android_back_exit_guard()


# Modalità Operatore Semplificata attiva di default per tutti i ruoli non-Admin (con switch di backup)
USE_OPERATOR_SIMPLE_VIEW = (not is_admin()) and (not st.session_state.get("use_classic_full_view", False))

# ==============================================================================
# STRISCIA STATISTICHE PIATTAFORMA (SOLO ADMIN O VISTA CLASSICA COMPLETA)
# ==============================================================================
is_mobile_session = (is_banchina() or st.session_state.get("mobile_mode", False))
if (not is_mobile_session) and (not USE_OPERATOR_SIMPLE_VIEW):
    st.markdown(f"""
    <div class="platform-stats-strip" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; margin-bottom: 14px;">
        <div style="background: #FFFFFF; border: 1.5px solid #E2E8F0; border-radius: 10px; padding: 10px 14px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.03);">
            <div style="font-size: 20px; font-weight: 800; color: #1E3A8A;">{active_stores_cnt}</div>
            <div style="font-size: 10px; font-weight: 700; color: #64748B; text-transform: uppercase; margin-top: 2px;">Negozi Attivi</div>
        </div>
        <div style="background: #FFFFFF; border: 1.5px solid #E2E8F0; border-radius: 10px; padding: 10px 14px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.03);">
            <div style="font-size: 20px; font-weight: 800; color: #B45309;">{sdopp_stores_cnt}</div>
            <div style="font-size: 10px; font-weight: 700; color: #64748B; text-transform: uppercase; margin-top: 2px;">Sdoppiamento /9</div>
        </div>
        <div style="background: #FFFFFF; border: 1.5px solid #E2E8F0; border-radius: 10px; padding: 10px 14px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.03);">
            <div style="font-size: 20px; font-weight: 800; color: #0369A1;">{last_run_disp}</div>
            <div style="font-size: 10px; font-weight: 700; color: #64748B; text-transform: uppercase; margin-top: 2px;">Ultima Run</div>
        </div>
        <div style="background: #FFFFFF; border: 1.5px solid #E2E8F0; border-radius: 10px; padding: 10px 14px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.03);">
            <div style="font-size: 20px; font-weight: 800; color: #059669;">{format_number_it(total_bolle_db, 0)}</div>
            <div style="font-size: 10px; font-weight: 700; color: #64748B; text-transform: uppercase; margin-top: 2px;">Bolle a Database</div>
        </div>
    </div>
    """, unsafe_allow_html=True)

# ==============================================================================
# BARRA DI NAVIGAZIONE SUPERIORE (MOSTRATA SOLO SE VI SONO PIU' MODULI)
# ==============================================================================
if len(MENU_OPTIONS) > 1 and not USE_OPERATOR_SIMPLE_VIEW:
    st.markdown('<div class="hub-nav-bar">', unsafe_allow_html=True)
    nav_cols = st.columns(len(MENU_OPTIONS))
    for m_idx, m_opt in enumerate(MENU_OPTIONS):
        m_short = m_opt.split(". ")[-1] if ". " in m_opt else m_opt
        m_icon = m_opt.split(" ")[0] if " " in m_opt else "📌"
        m_is_act = (menu == m_opt)
        with nav_cols[m_idx]:
            if st.button(f"{m_icon} {m_short}", key=f"nav_top_btn_{m_idx}", type="primary" if m_is_act else "secondary", use_container_width=True):
                st.session_state["active_nav"] = m_opt
                st.session_state["nav_menu"] = m_opt
                st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)


def render_operativa_files_and_email_section(
    run_data: Dict[str, Any],
    df_stores: pd.DataFrame,
    key_prefix: str = "op"
):
    """
    Renders the unified Operative Files download toolbar (Sintesi Operativa, SGA 0, SGA 9, ZARA, ZIP)
    and an expandable Email sending form without duplicating buttons or cluttering the dashboard.
    """
    if not run_data or not isinstance(run_data, dict):
        return

    rid = run_data.get("run_id") or run_data.get("id") or "curr"
    r_date = run_data.get("run_date", "")
    out_dir = OUTPUT_DIR / f"run_{rid}_{r_date}"
    out_dir.mkdir(parents=True, exist_ok=True)
    p_sintesi = out_dir / "Sintesi_Operativa.xlsx"
    p_sga0 = out_dir / "barrazero_Sga.xlsx"
    p_sga9 = out_dir / "barranove_Sga.xlsx"
    p_sga0_csv = out_dir / "barrazero_Sga.csv"
    p_sga9_csv = out_dir / "barranove_Sga.csv"
    p_zip = out_dir / f"File_Operativa_{rid}_{r_date}.zip"
    p_zara = out_dir / "ZARA.xlsx"
    if not p_zara.exists():
        exp_f = run_data.get("exported_files", {})
        if "zara" in exp_f and Path(exp_f["zara"]).exists():
            p_zara = Path(exp_f["zara"])

    df_sp_curr = run_data.get("df_spunta")
    if df_sp_curr is None or (hasattr(df_sp_curr, "empty") and df_sp_curr.empty):
        det_s_tmp = get_run_details(rid)
        df_sp_curr = det_s_tmp.get("spunta", None)
        if df_sp_curr is not None and not df_sp_curr.empty:
            run_data["df_spunta"] = df_sp_curr

    # Export Sintesi Operativa
    export_sintesi_operativa(
        df_sp_curr if df_sp_curr is not None else pd.DataFrame(),
        run_data.get("special_breakdowns", {}),
        df_stores,
        p_sintesi,
        run_date=r_date
    )

    # Export Spunta ZARA (rigenerata con intestazioni e riepiloghi piattaforma)
    if df_sp_curr is not None and not df_sp_curr.empty:
        try:
            export_zara_spunta(
                df_sp_curr,
                p_zara,
                special_breakdowns=run_data.get("special_breakdowns", {})
            )
        except Exception:
            pass

    s0_df = run_data.get("df_sga0")
    if s0_df is None or s0_df.empty:
        det_s = get_run_details(rid)
        s0_df = det_s.get("sga0", pd.DataFrame())
    if s0_df is None or s0_df.empty:
        from src.engine import compute_sga_flows
        s0_df, s9_calc = compute_sga_flows(run_data.get("df_spunta", pd.DataFrame()), df_stores, r_date)
        run_data["df_sga0"] = s0_df
        if run_data.get("df_sga9") is None or run_data["df_sga9"].empty:
            run_data["df_sga9"] = s9_calc

    if s0_df is not None and not s0_df.empty:
        export_sga_file(s0_df, p_sga0)

    s9_df = run_data.get("df_sga9")
    if s9_df is None or s9_df.empty:
        det_s = get_run_details(rid)
        s9_df = det_s.get("sga9", pd.DataFrame())
    if s9_df is None or s9_df.empty:
        from src.engine import compute_sga_flows
        _, s9_df = compute_sga_flows(run_data.get("df_spunta", pd.DataFrame()), df_stores, r_date)
        run_data["df_sga9"] = s9_df

    if s9_df is not None and not s9_df.empty:
        export_sga_file(s9_df, p_sga9)

    zip_items = {
        "Sintesi_Operativa.xlsx": p_sintesi,
        "ZARA.xlsx": p_zara,
        "barrazero_Sga.xlsx": p_sga0,
        "barranove_Sga.xlsx": p_sga9,
        "barrazero_Sga.csv": p_sga0_csv,
        "barranove_Sga.csv": p_sga9_csv,
    }

    build_operativa_zip(zip_items, p_zip)

    st.markdown('<div class="modern-card" style="border-left: 5px solid #0284C7; margin-bottom: 20px; padding: 18px 20px;">', unsafe_allow_html=True)
    st.markdown('<div class="modern-section-title">📦 Download Documenti Ufficiali & Spedizione Email</div>', unsafe_allow_html=True)
    st.caption("Scarica i documenti operativi ufficiali generati per questa spedizione (Sintesi Operativa, Spunta ZARA, SGA Barra 0, SGA Barra 9, XML TMS) oppure espandi la sezione email per la trasmissione:")

    # Generazione / Verifica file XML TMS (TrasportoEntrataOrdini_1_00 per BeOne)
    p_tms_zip_name = f"TMS_XML_Ordini_{rid}_{r_date}.zip"
    p_tms_zip = out_dir / p_tms_zip_name
    tms_xml_dir = out_dir / "tms_xml"
    p_tms_zip_in_dir = tms_xml_dir / p_tms_zip_name

    active_tms_zip = p_tms_zip if p_tms_zip.exists() else (p_tms_zip_in_dir if p_tms_zip_in_dir.exists() else None)

    if active_tms_zip is None or not tms_xml_dir.exists():
        tms_records = []
        for df_sga, bar_num in [(s0_df, 0), (s9_df, 9)]:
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
            try:
                from src.tms_xml_exporter import generate_tms_xml_files
                _, gen_zip = generate_tms_xml_files(tms_records, output_dir=tms_xml_dir, zip_filename=p_tms_zip_name)
                active_tms_zip = gen_zip if gen_zip.exists() else (p_tms_zip if p_tms_zip.exists() else None)
            except Exception as e:
                pass

    dl_cols = st.columns(6)
    with dl_cols[0]:
        if p_sintesi.exists():
            with open(p_sintesi, "rb") as f_s:
                st.download_button(
                    "📊 Sintesi Operativa (.xlsx)",
                    data=f_s.read(),
                    file_name=p_sintesi.name,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key=f"dl_box_sintesi_{key_prefix}_{rid}"
                )
    with dl_cols[1]:
        if p_zara.exists():
            with open(p_zara, "rb") as f_zara:
                st.download_button(
                    "📄 Spunta ZARA (.xlsx)",
                    data=f_zara.read(),
                    file_name=p_zara.name,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    help="Foglio originale Spunta Arrivi ZARA completo di colonne e lavorazioni piattaforma",
                    key=f"dl_box_zara_{key_prefix}_{rid}"
                )
        else:
            st.button("📄 Spunta ZARA (N.D.)", disabled=True, use_container_width=True, key=f"dl_box_zara_nd_{key_prefix}_{rid}")
    with dl_cols[2]:
        if p_sga0.exists():
            with open(p_sga0, "rb") as f_0:
                st.download_button(
                    "🚛 SGA Barra 0 (.xlsx)",
                    data=f_0.read(),
                    file_name=p_sga0.name,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key=f"dl_box_sga0_{key_prefix}_{rid}"
                )
        else:
            st.button("🚛 SGA Barra 0 (N.D.)", disabled=True, use_container_width=True, key=f"dl_box_sga0_nd_{key_prefix}_{rid}")
    with dl_cols[3]:
        if p_sga9.exists():
            with open(p_sga9, "rb") as f_9:
                st.download_button(
                    "🚚 SGA Barra 9 (.xlsx)",
                    data=f_9.read(),
                    file_name=p_sga9.name,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key=f"dl_box_sga9_{key_prefix}_{rid}"
                )
        else:
            st.button("🚚 SGA Barra 9 (N.D.)", disabled=True, use_container_width=True, key=f"dl_box_sga9_nd_{key_prefix}_{rid}")
    with dl_cols[4]:
        tms_zip_bytes = None
        if active_tms_zip and active_tms_zip.exists():
            try:
                tms_zip_bytes = active_tms_zip.read_bytes()
            except Exception:
                tms_zip_bytes = None
        if tms_zip_bytes is None:
            try:
                from src.tms_xml_exporter import create_tms_xml_zip_bytes_from_run
                tms_zip_bytes = create_tms_xml_zip_bytes_from_run(rid)
            except Exception:
                tms_zip_bytes = None

        if tms_zip_bytes:
            st.download_button(
                "📦 Download Massivo XML TMS (.zip)",
                data=tms_zip_bytes,
                file_name=p_tms_zip_name,
                mime="application/zip",
                use_container_width=True,
                help="File XML standard TrasportoEntrataOrdini_1_00 per TMS BeOne / Nova Systems (Consegna con merci reali + Ritiro a 0 con suffisso 'R')",
                key=f"dl_box_tms_zip_{key_prefix}_{rid}"
            )
        else:
            st.button("📦 XML TMS (N.D.)", disabled=True, use_container_width=True, key=f"dl_box_tms_nd_{key_prefix}_{rid}")
    with dl_cols[5]:
        if p_zip.exists():
            with open(p_zip, "rb") as f_z:
                st.download_button(
                    "🗂️ Tutto in ZIP (.zip)",
                    data=f_z.read(),
                    file_name=p_zip.name,
                    mime="application/zip",
                    use_container_width=True,
                    key=f"dl_box_zip_{key_prefix}_{rid}"
                )

    # Dettaglio & Esplorazione File XML per TMS
    with st.expander("📦 Standard XML per TMS (BeOne / Nova Systems) — Specifiche B0/B9 & Download Massivo", expanded=False):
        st.markdown("""
        **Specifiche Standard XML TrasportoEntrataOrdini_1_00 (4 Tipologie Distinte)**:
        - **1. Consegna Barra 0 (B0)**: `<TipoSpecifica>B0</TipoSpecifica>`, Carico Lacchi (Cod. 1), Scarico Negozio, Merci reali.
        - **2. Ritiro Barra 0 (B0)**: `<TipoSpecifica>B0</TipoSpecifica>`, Carico Negozio, Scarico Lacchi, Merci a 0, ID e Rif con suffisso **`R`**.
        - **3. Consegna Barra 9 (B9)**: `<TipoSpecifica>B9</TipoSpecifica>`, Carico Lacchi (Cod. 1), Scarico Negozio, Merci reali.
        - **4. Ritiro Barra 9 (B9)**: `<TipoSpecifica>B9</TipoSpecifica>`, Carico Negozio, Scarico Lacchi, Merci a 0, ID e Rif con suffisso **`R`**.
        """)
        if tms_xml_dir.exists():
            xml_list = sorted(list(tms_xml_dir.glob("*.xml")))
            if xml_list:
                nb_b0_c = sum(1 for f in xml_list if "_B0_CONSEGNA" in f.name)
                nb_b0_r = sum(1 for f in xml_list if "_B0_RITIRO" in f.name)
                nb_b9_c = sum(1 for f in xml_list if "_B9_CONSEGNA" in f.name)
                nb_b9_r = sum(1 for f in xml_list if "_B9_RITIRO" in f.name)
                st.info(f"📁 **Totale {len(xml_list)} file XML generati**: {nb_b0_c} Consegne B0, {nb_b0_r} Ritiri B0, {nb_b9_c} Consegne B9, {nb_b9_r} Ritiri B9.")
                
                if tms_zip_bytes is None and active_tms_zip and active_tms_zip.exists():
                    try:
                        tms_zip_bytes = active_tms_zip.read_bytes()
                    except Exception:
                        tms_zip_bytes = None

                c_act_x1, c_act_x2, c_act_x3, c_act_x4 = st.columns([1.1, 1.3, 1.3, 0.7])
                with c_act_x1:
                    if tms_zip_bytes:
                        st.download_button(
                            f"📥 Scarica Tutti ({len(xml_list)} XML)",
                            data=tms_zip_bytes,
                            file_name=p_tms_zip_name,
                            mime="application/zip",
                            use_container_width=True,
                            key=f"dl_box_tms_zip_massivo_{key_prefix}_{rid}"
                        )
                with c_act_x2:
                    if st.button(f"🚀 Upload FTP TMS", type="secondary", use_container_width=True, key=f"btn_ftp_run_{key_prefix}_{rid}", help=f"Carica tutti i {len(xml_list)} file XML sul server FTP servizi.lacchi.com:2121"):
                        with st.spinner("🚀 Connessione FTP in corso e caricamento file XML singoli..."):
                            from src.ftp_uploader import upload_xml_files_to_ftp
                            res = upload_xml_files_to_ftp(xml_list)
                            if res["status"] == "ok":
                                st.success(f"🎉 **{res['uploaded_count']} / {res['total_count']}** file XML caricati con successo su FTP!\n\n**Server**: `{res['host']}:{res['port']}` | **Cartella**: `{res['remote_dir']}`")
                            elif res["status"] == "partial":
                                st.warning(f"⚠️ Caricati {res['uploaded_count']} su {res['total_count']} file XML.")
                            else:
                                st.error(f"❌ Errore durante il caricamento FTP: {res['message']}")
                with c_act_x3:
                    if st.button(f"☁️ Salva su Cloud Storage", type="primary", use_container_width=True, key=f"btn_gcs_run_{key_prefix}_{rid}", help="Deposita i file nel bucket Google Cloud Storage gratuito per il prelievo PULL automatico dall'ufficio (zero porte firewall)"):
                        with st.spinner("☁️ Deposito file su Google Cloud Storage..."):
                            from src.gcs_storage import upload_xml_files_to_gcs
                            res_gcs = upload_xml_files_to_gcs(xml_list)
                            if res_gcs["status"] == "ok":
                                st.success(f"🎉 **{res_gcs['uploaded_count']} / {res_gcs['total_count']}** file XML depositati su Google Cloud Storage!\n\n**Bucket**: `gs://{res_gcs['bucket']}/{res_gcs['prefix']}`")
                            elif res_gcs["status"] == "partial":
                                st.warning(f"⚠️ Caricati {res_gcs['uploaded_count']} su {res_gcs['total_count']} file XML.")
                            else:
                                st.error(f"❌ Errore Cloud Storage: {res_gcs['message']}")
                with c_act_x4:
                    with st.popover("⚙️ Opzioni"):
                        from src.ftp_uploader import get_tms_ftp_config, test_tms_ftp_connection
                        cfg_ftp = get_tms_ftp_config()
                        st.markdown("**Parametri Connessione FTP TMS**")
                        st.caption("Configurazione standard aziendale Lacchi per BeOne:")
                        st.text_input("Server Host", value=cfg_ftp['host'], disabled=True, key=f"ftp_h_{key_prefix}_{rid}")
                        st.text_input("Porta", value=str(cfg_ftp['port']), disabled=True, key=f"ftp_p_{key_prefix}_{rid}")
                        st.text_input("Utente", value=cfg_ftp['user'], disabled=True, key=f"ftp_u_{key_prefix}_{rid}")
                        st.text_input("Cartella Remota", value=cfg_ftp['remote_dir'], disabled=True, key=f"ftp_d_{key_prefix}_{rid}")
                        if st.button("🔌 Verifica Connessione", key=f"btn_test_ftp_{key_prefix}_{rid}", use_container_width=True):
                            with st.spinner("Test connessione in corso..."):
                                from src.ftp_uploader import diagnose_tms_ftp_connection
                                diag = diagnose_tms_ftp_connection()
                                for s in diag["steps"]:
                                    if s["status"] == "ok":
                                        st.caption(f"✅ {s['step']}: {s['detail']}")
                                    else:
                                        st.caption(f"❌ {s['step']}: {s['detail']}")
                                if diag["status"] == "ok":
                                    st.success(f"✅ {diag['message']}")
                                else:
                                    st.error(f"❌ {diag['message']}")
                
                f_filter = st.radio("Filtra elenco file per tipologia:", ["TUTTI", "SOLO B0 (Barra 0)", "SOLO B9 (Barra 9)"], horizontal=True, key=f"rad_tms_filt_{key_prefix}_{rid}")
                if f_filter == "SOLO B0 (Barra 0)":
                    filtered_xml = [f for f in xml_list if "_B0_" in f.name]
                elif f_filter == "SOLO B9 (Barra 9)":
                    filtered_xml = [f for f in xml_list if "_B9_" in f.name]
                else:
                    filtered_xml = xml_list

                sel_xml = st.selectbox("Seleziona un singolo file XML da ispezionare o scaricare:", [f.name for f in filtered_xml], key=f"sel_xml_single_{key_prefix}_{rid}")
                if sel_xml:
                    xml_target_path = tms_xml_dir / sel_xml
                    if xml_target_path.exists():
                        col_x1, col_x2 = st.columns([1.5, 3.5])
                        with col_x1:
                            with open(xml_target_path, "rb") as fx:
                                st.download_button(
                                    f"📥 Scarica {sel_xml}",
                                    data=fx.read(),
                                    file_name=sel_xml,
                                    mime="application/xml",
                                    use_container_width=True,
                                    key=f"dl_btn_single_xml_{sel_xml}"
                                )
                        with col_x2:
                            with st.popover("👁️ Anteprima Codice XML", use_container_width=True):
                                st.code(xml_target_path.read_text(encoding="utf-8")[:3000], language="xml")
            else:
                st.info("Nessun file XML presente nella cartella tms_xml.")

    email_cfg = get_email_config()
    def_to = email_cfg.get("default_to", "operativa@trasporti.it, traffico@trasporti.it")
    def_cc = email_cfg.get("default_cc", "")
    has_smtp = bool(email_cfg.get("smtp_host") and email_cfg.get("smtp_user"))

    st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
    with st.expander("✉️ Spedisci File Operativa via Email (Sintesi & Flussi SGA)", expanded=False):
        col_em_head1, col_em_head2 = st.columns([3, 1.2])
        with col_em_head1:
            if has_smtp:
                st.markdown(f"<div style='font-size:12.5px; color:#10B981; font-weight:600;'>🟢 Connessione SMTP Attiva: <code>{email_cfg.get('smtp_host')}:{email_cfg.get('smtp_port')}</code> (Mittente: {email_cfg.get('smtp_user')})</div>", unsafe_allow_html=True)
            else:
                st.markdown("<div style='font-size:12.5px; color:#F59E0B; font-weight:600;'>🟡 Modalità Simulazione / SMTP non configurato. Configura i parametri nella scheda ⚙️ Impostazioni.</div>", unsafe_allow_html=True)
        with col_em_head2:
            with st.popover("⚙️ Destinatari Standard", use_container_width=True):
                st.markdown("##### ✉️ Indirizzi Standard")
                p_to = st.text_input("Destinatari Standard (TO)", value=def_to, key=f"pop_to_{key_prefix}_{rid}")
                p_cc = st.text_input("Destinatari in Copia (CC)", value=def_cc, key=f"pop_cc_{key_prefix}_{rid}")
                if st.button("💾 Salva come Predefiniti", key=f"btn_save_pop_email_{key_prefix}_{rid}", use_container_width=True):
                    email_cfg["default_to"] = p_to
                    email_cfg["default_cc"] = p_cc
                    save_email_config(email_cfg)
                    st.success("Indirizzi standard aggiornati!")
                    st.rerun()

        em_col1, em_col2 = st.columns([1.5, 1.5])
        with em_col1:
            em_to = st.text_input("Destinatari (separati da virgola)", value=def_to, key=f"em_to_in_{key_prefix}_{rid}")
        with em_col2:
            em_cc = st.text_input("In Copia (CC - opzionale)", value=def_cc, key=f"em_cc_in_{key_prefix}_{rid}")

        tmpl_subj = email_cfg.get("subject_template") or "[ZARA LOGISTICS] File Operativa & Flussi SGA - Spedizione del {date}"
        default_subj = tmpl_subj.replace("{date}", str(r_date))
        em_subj = st.text_input(
            "Oggetto Email",
            value=default_subj,
            key=f"em_subj_in_{key_prefix}_{rid}"
        )

        totals = run_data.get("totals", {})
        spec_bd = run_data.get("special_breakdowns", {})
        lav_lines = []
        if spec_bd:
            spec_stores = spec_bd.get("special_stores", {})
            zh_stores = spec_bd.get("zara_home", {})
            tot_pezzi_lav = spec_bd.get("totale_pezzi_lavorati", 0)

            lav_lines.append("Sintesi Lavorazioni di Piattaforma del Giorno:")
            if spec_stores:
                lav_lines.append("- Lavorazione Speciale Tessile:")
                for sid, sdata in spec_stores.items():
                    sname = sdata.get("store_name", sid)
                    app = int(sdata.get("appesi", 0))
                    stnd = int(sdata.get("stender", sdata.get("stander", 0)))
                    ste = int(sdata.get("stesi", 0))
                    plt = int(sdata.get("bancali", sdata.get("bancali_stesi", 0)))
                    prf = int(sdata.get("correzione_profumi", 0))
                    tot_s = int(sdata.get("totale_pezzi", app + ste))
                    lav_lines.append(f"  • {sid} {sname}: {format_number_it(tot_s, 0)} capi tot | {format_number_it(app, 0)} appesi ({format_number_it(stnd, 0)} stender) | {format_number_it(ste, 0)} stesi ({format_number_it(plt, 0)} bancali) | profumi: {format_number_it(prf, 0)}")

            if zh_stores:
                lav_lines.append("- Lavorazione Zara Home (50% /0 e 50% /8):")
                for sid, zdata in zh_stores.items():
                    zsname = zdata.get("store_name", sid)
                    paq = int(zdata.get("totale_paqueteria", zdata.get("totale", 0)))
                    q0 = int(zdata.get("quota_barra0", zdata.get("barra0", 0)))
                    q8 = int(zdata.get("quota_barra8", zdata.get("barra8", 0)))
                    lav_lines.append(f"  • {sid} {zsname}: {format_number_it(paq, 0)} pz totali (50% /0: {format_number_it(q0, 0)} pz — 50% /8: {format_number_it(q8, 0)} pz)")

            if tot_pezzi_lav:
                lav_lines.append(f"- Totale Pezzi Lavorati in Piattaforma: {format_number_it(tot_pezzi_lav, 0)} pz")

        lav_section = ("\n" + "\n".join(lav_lines) + "\n") if lav_lines else ""

        st.markdown("**📎 Seleziona i Documenti da Allegare all'Email:**")
        col_att1, col_att2, col_att3, col_att4 = st.columns(4)
        with col_att1:
            att_sel_sintesi = st.checkbox("📊 Sintesi Operativa (Sintesi_Operativa.xlsx)", value=p_sintesi.exists(), key=f"att_sintesi_{key_prefix}_{rid}")
        with col_att2:
            att_sel_zara = st.checkbox("📄 Spunta ZARA (ZARA.xlsx)", value=p_zara.exists(), key=f"att_zara_{key_prefix}_{rid}")
        with col_att3:
            att_sel_sga0 = st.checkbox("🚛 Flusso Viaggi Barra 0", value=False, key=f"att_sga0_{key_prefix}_{rid}")
        with col_att4:
            att_sel_sga9 = st.checkbox("🚚 Flusso Viaggi Barra 9", value=False, key=f"att_sga9_{key_prefix}_{rid}")

        att_desc_lines = []
        if att_sel_sintesi:
            att_desc_lines.append("- Sintesi Operativa Giri & Lavorazioni (Sintesi_Operativa.xlsx)")
        if att_sel_zara:
            att_desc_lines.append("- Foglio Spunta Arrivi ZARA Banchina (ZARA.xlsx)")
        if att_sel_sga0:
            att_desc_lines.append("- Flusso Viaggi TMS Barra 0 (barrazero_Sga.xlsx)")
        if att_sel_sga9:
            att_desc_lines.append("- Flusso Viaggi TMS Barra 9 Sdoppiati (barranove_Sga.xlsx)")
        att_desc_str = "\n".join(att_desc_lines) if att_desc_lines else "- Nessun file allegato"

        default_body = (
            f"Gentili Colleghi,\n\n"
            f"in allegato trasmettiamo i file operativi relativi alla spedizione del {format_date_it(r_date)}:\n\n"
            f"{att_desc_str}\n\n"
            f"Riepilogo Totali Spedizione:\n"
            f"- Totale Colli: {format_number_it(totals.get('total_bultos', 0), 0)}\n"
            f"- Volume Complessivo: {format_number_it(totals.get('total_volume', 0.0), 2)} m³\n"
            f"- Peso Complessivo: {format_number_it(totals.get('total_weight', 0.0), 0)} kg\n"
            f"- Pedane Stimate: {format_number_it(totals.get('total_pedane', 0), 0)} PLT\n"
            f"{lav_section}\n"
            f"Restiamo a disposizione per qualsiasi chiarimento operativo.\n\n"
            f"Cordiali saluti,\n"
            f"Ufficio Logistica & Traffico Zara Hub"
        )

        em_body = st.text_area("Testo del Messaggio", value=default_body, height=180, key=f"em_body_in_{key_prefix}_{rid}")

        if st.button("🚀 INVIA EMAIL ORA", type="primary", use_container_width=True, key=f"btn_send_now_{key_prefix}_{rid}"):
            to_list = [x.strip() for x in em_to.split(",") if x.strip()]
            cc_list = [x.strip() for x in em_cc.split(",") if x.strip()]
            att_files = []
            if att_sel_sintesi and p_sintesi.exists():
                att_files.append(p_sintesi)
            if att_sel_zara and p_zara.exists():
                att_files.append(p_zara)
            if att_sel_sga0 and p_sga0.exists():
                att_files.append(p_sga0)
            if att_sel_sga9 and p_sga9.exists():
                att_files.append(p_sga9)
            with st.spinner("📧 Invio email operativa con documenti allegati in corso..."):
                success, msg = send_operativa_email(
                    recipients=to_list,
                    subject=em_subj,
                    body_text=em_body,
                    attachment_paths=att_files,
                    cc_recipients=cc_list,
                    smtp_config=email_cfg
                )
                if success:
                    st.session_state["flash_email_success"] = msg
                    st.session_state["active_view_run_id"] = rid
                    st.session_state["last_run"] = run_data
                    st.session_state["p1_subview"] = "view"
                    st.rerun()
                else:
                    st.error(f"❌ {msg}")

    st.markdown('</div>', unsafe_allow_html=True)


# ==============================================================================
# ROUTING MODALITÀ SEMPLIFICATA OPERATORE (UFFICIO, MAGAZZINO, MOBILE BANCHINA)
# ==============================================================================
if USE_OPERATOR_SIMPLE_VIEW:
    if USER_ROLE == "ufficio":
        render_ufficio_simplified_view(
            runs_side=runs_side,
            df_stores_side=df_stores_side,
            render_operativa_files_and_email_fn=render_operativa_files_and_email_section,
            classify_uploaded_files_fn=classify_uploaded_files,
        )
    elif USER_ROLE == "magazzino":
        render_magazzino_simplified_view(
            runs_side=runs_side,
            df_stores_side=df_stores_side,
        )
    else:
        render_mobile_two_buttons_view(
            runs_side=runs_side,
            df_stores_side=df_stores_side,
            allow_classic_toggle=False,
        )
    st.stop()

# ==============================================================================
# PAGE 1: PREVISIONE & ARRIVI (IMPORT + SPUNTA + SGA + LAVORAZIONI)
# ==============================================================================
if "Previsione & Arrivi" in menu:
    if is_magazzino() or not has_perm("can_execute_runs"):
        # ==============================================================================
        # VISTA ESCLUSIVA MAGAZZINO: SOLO CONSULTAZIONE ARRIVI DOPO SELEZIONE DATA
        # (Nessun caricamento file, nessun invio email, nessun file SGA, nessuna eliminazione)
        # ==============================================================================
        st.markdown('<div class="main-header">📥 Previsione Arrivi Merci</div>', unsafe_allow_html=True)
        st.markdown('<div class="sub-header">Seleziona la data per consultare i quantitativi e le pedane previste in arrivo allo scarico.</div>', unsafe_allow_html=True)

        if runs_side.empty:
            st.info("ℹ️ Nessuna previsione di arrivo disponibile in archivio.")
        else:
            run_date_map = {}
            for _, r in runs_side.iterrows():
                r_id = int(r["id"])
                r_dt = str(r["run_date"])[:10]
                r_cyc = str(r.get("cycle_type", ""))
                r_bultos = format_number_it(r.get("total_bultos", 0), 0)
                r_plt = format_number_it(r.get("total_pedane", 0), 0)
                run_date_map[r_id] = f"{format_date_it(r_dt)} ({r_dt}) — {r_bultos} colli ({r_plt} PLT) [{r_cyc}]"

            valid_ids = list(run_date_map.keys())
            latest_run_id = valid_ids[0]
            if "active_view_run_id" not in st.session_state or st.session_state["active_view_run_id"] not in valid_ids:
                st.session_state["active_view_run_id"] = latest_run_id

            curr_sel_id = st.session_state.get("active_view_run_id") or latest_run_id
            sel_idx = valid_ids.index(curr_sel_id) if curr_sel_id in valid_ids else 0

            c_mag_dt, _ = st.columns([2.5, 1])
            with c_mag_dt:
                chosen_id = st.selectbox(
                    "📅 Seleziona Data di Arrivo:",
                    valid_ids,
                    index=sel_idx,
                    format_func=lambda rid: ("⭐ [ULTIMI ARRIVI] " if rid == latest_run_id else "") + run_date_map[rid],
                    key="p1_magazzino_run_date_sel",
                )
            if chosen_id != st.session_state.get("active_view_run_id"):
                st.session_state["active_view_run_id"] = chosen_id
                st.rerun()

            if "last_run" in st.session_state and st.session_state["last_run"] and st.session_state["last_run"].get("run_id") == chosen_id:
                active_run_data = st.session_state["last_run"]
            else:
                active_run_data = load_run_data(chosen_id)
            if active_run_data:
                totals = active_run_data["totals"]
                st.markdown("---")
                st.markdown("### 📊 Riepilogo Arrivi")

                kpi1, kpi2, kpi3, kpi4 = st.columns(4)
                kpi1.metric("Totale Colli", format_number_it(totals["total_bultos"], 0))
                kpi2.metric("Volume Complessivo", format_number_it(totals["total_volume"], 2) + " m³")
                kpi3.metric("Peso Complessivo", format_number_it(totals["total_weight"], 0) + " kg")
                kpi4.metric("Pedane Stimate", format_number_it(totals["total_pedane"], 0))

                tab_spunta, tab_giri = st.tabs([
                    "📋 Spunta Arrivi (Per Negozio)",
                    "🚛 Vista per Giro & Vettori",
                ])

                df_sp_view = active_run_data.get("df_spunta", pd.DataFrame())

                with tab_spunta:
                    render_spunta_arrivi_modern(df_sp_view, df_stores=df_stores_side)

                with tab_giri:
                    render_riepilogo_giri_modern(
                        df_sp_view,
                        df_stores=df_stores_side,
                        special_breakdowns=active_run_data.get("special_breakdowns", {}),
                    )
    else:
        # ==============================================================================
        # VISTA COMPLETA (ADMIN / UFFICIO TRAFFICO): ELABORAZIONE, FILE & EMAIL
        # ==============================================================================
        st.markdown('<div class="main-header">📥 Previsione Arrivi, Spunta & Flussi SGA</div>', unsafe_allow_html=True)
        st.markdown('<div class="sub-header">Carica i file previsionali da qualsiasi dispositivo (o scaricali da Extranet), calcola pedane e lavorazioni, ed emetti le bolle in 1 clic.</div>', unsafe_allow_html=True)

        if "p1_subview" not in st.session_state:
            st.session_state["p1_subview"] = "view"

        sub_c1, sub_c2 = st.columns(2)
        with sub_c1:
            is_view_active = (st.session_state["p1_subview"] == "view")
            if st.button(
                "📊 1. Elaborazione Aperta (Visualizzazione & File Operativa)",
                key="btn_sub_view_active",
                type="primary" if is_view_active else "secondary",
                use_container_width=True
            ):
                st.session_state["p1_subview"] = "view"
                st.rerun()
        with sub_c2:
            is_new_active = (st.session_state["p1_subview"] == "new")
            if st.button(
                "⚡ 2. Nuova Elaborazione (Extranet Inditex / Caricamento File)",
                key="btn_sub_new_exec",
                type="primary" if is_new_active else "secondary",
                use_container_width=True
            ):
                st.session_state["p1_subview"] = "new"
                st.rerun()

        if st.session_state.get("p1_subview") == "view":
            if "flash_email_success" in st.session_state:
                st.success(f"🎉 **{st.session_state.pop('flash_email_success')}**")
            if "flash_run_msg" in st.session_state:
                st.success(f"🎉 **{st.session_state.pop('flash_run_msg')}**")
            active_run_data = None
            latest_run_id = int(runs_side.iloc[0]["id"]) if not runs_side.empty else None

            if not runs_side.empty:
                valid_ids = list(runs_side["id"])
                if "active_view_run_id" not in st.session_state or st.session_state["active_view_run_id"] not in valid_ids:
                    st.session_state["active_view_run_id"] = latest_run_id

                if has_perm("can_delete_runs"):
                    col_r_sel, col_r_btn, col_r_del = st.columns([2.6, 1.1, 1.1])
                else:
                    col_r_sel, col_r_btn = st.columns([3.5, 1.3])
                    col_r_del = None
                with col_r_sel:
                    run_opts_map = {
                        int(r["id"]): f"Run #{int(r['id'])} ({format_date_it(r['run_date'])}, {r['cycle_type']}) — {format_number_it(r['total_bultos'], 0)} colli ({format_number_it(r['total_pedane'], 0)} PLT)"
                        for _, r in runs_side.head(50).iterrows()
                    }
                    curr_selected_id = st.session_state.get("active_view_run_id") or latest_run_id
                    sel_idx = list(run_opts_map.keys()).index(curr_selected_id) if curr_selected_id in run_opts_map else 0
                    chosen_id = st.selectbox(
                        "📂 Elaborazione Visualizzata (Seleziona Run dallo Storico)",
                        list(run_opts_map.keys()),
                        index=sel_idx,
                        format_func=lambda rid: ("⭐ [ULTIMA RUN] " if rid == latest_run_id else "") + run_opts_map[rid],
                        key="p1_run_selector_sb",
                    )
                    if chosen_id != st.session_state.get("active_view_run_id"):
                        st.session_state["active_view_run_id"] = chosen_id
                        st.rerun()

                with col_r_btn:
                    st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                    if st.button("🔄 Riapri Ultima Run", use_container_width=True, key="btn_reopen_latest"):
                        st.session_state["active_view_run_id"] = latest_run_id
                        st.rerun()

                if col_r_del is not None:
                    with col_r_del:
                        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                        with st.popover("🗑️ Elimina Run", use_container_width=True):
                            st.warning(f"Vuoi eliminare la **Run #{chosen_id}** e tutti i suoi dati associati?")
                            if st.button("Conferma Eliminazione", type="primary", use_container_width=True, key=f"btn_confirm_del_run_{chosen_id}"):
                                with st.spinner(f"🗑️ Eliminazione Run #{chosen_id} in corso..."):
                                    delete_run(chosen_id)
                                    st.session_state.pop("active_view_run_id", None)
                                    st.session_state.pop("last_run", None)
                                    st.success(f"Run #{chosen_id} eliminata con successo.")
                                    st.rerun()

                # Caricamento effettivo della run
                if "last_run" in st.session_state and st.session_state["last_run"] and st.session_state["last_run"].get("run_id") == st.session_state["active_view_run_id"]:
                    active_run_data = st.session_state["last_run"]
                else:
                    active_run_data = load_run_data(st.session_state["active_view_run_id"])
            else:
                col_nr1, col_nr2 = st.columns([2.5, 1.2])
                with col_nr1:
                    st.info("ℹ️ Nessuna elaborazione presente nello storico locale.")
                with col_nr2:
                    if st.button("📥 Recupera Storico da Cloud", use_container_width=True, key="btn_pull_history_empty"):
                        with st.spinner("Sincronizzazione da Google Sheets in corso..."):
                            r_p = pull_all_from_cloud(timeout=35)
                            if r_p.get("status") == "ok":
                                st.success("Dati storici recuperati!")
                                st.rerun()
                            else:
                                st.error(f"Errore sincronizzazione: {r_p.get('message')}")

            if active_run_data:
                curr_rid = active_run_data["run_id"]
                totals = active_run_data["totals"]

                # Alert nuovi punti vendita inseriti automaticamente
                new_stores = active_run_data.get("new_stores_alert", [])
                if new_stores:
                    st.warning(f"⚠️ **Rilevati {len(new_stores)} nuovi punti vendita non presenti in anagrafica (inseriti automaticamente):**")
                    for ns in new_stores:
                        st.markdown(
                            f"- Negozio **{ns['store_id']}** (`{ns['store_name']}`) | Brand: **{ns['brand']}** | "
                            f"Colli: **{format_number_it(ns['bultos'], 0)}** | Volume: **{format_number_it(ns['volumen'], 2)} m³** "
                            f"→ Censito con stato `ATTIVO` e giro `DA ASSEGNARE`."
                        )

                st.markdown("---")
                st.markdown("### 📊 Riepilogo Previsione Attiva")

                kpi1, kpi2, kpi3, kpi4 = st.columns(4)
                kpi1.metric("Totale Colli", format_number_it(totals["total_bultos"], 0))
                kpi2.metric("Volume Complessivo", format_number_it(totals["total_volume"], 2) + " m³")
                kpi3.metric("Peso Complessivo", format_number_it(totals["total_weight"], 0) + " kg")
                kpi4.metric("Pedane Stimate", format_number_it(totals["total_pedane"], 0))

                render_operativa_files_and_email_section(active_run_data, df_stores_side, key_prefix=f"vis_{curr_rid}")

                tab_spunta, tab_giri, tab_lav = st.tabs([
                    "📋 Spunta Arrivi (Per Negozio)",
                    "🚛 Vista per Giro & Vettori",
                    "🏭 Lavorazioni Piattaforma (Tessile 3680/9226/3591 & Home)",
                ])

                df_sp_view = active_run_data.get("df_spunta", pd.DataFrame())

                with tab_spunta:
                    render_spunta_arrivi_modern(df_sp_view, df_stores=df_stores_side)

                with tab_giri:
                    render_riepilogo_giri_modern(
                        df_sp_view,
                        df_stores=df_stores_side,
                        special_breakdowns=active_run_data.get("special_breakdowns", {}),
                    )

                with tab_lav:
                    render_lavorazioni_piattaforma(active_run_data.get("special_breakdowns", {}), key_prefix=f"p1_{curr_rid}")

        elif st.session_state.get("p1_subview") == "new":
            if True:
                # 1. Parametri Ciclo
                col_meta1, col_meta2, col_meta3 = st.columns([1.2, 2, 1.8])
                with col_meta1:
                    run_date = st.date_input("📅 Data Riferimento", value=date.today(), format="DD/MM/YYYY")
                with col_meta2:
                    default_idx = 0 if run_date.weekday() <= 2 else 1
                    is_post_dec13 = (run_date >= SUNDAY_MONDAY_SWITCH_DATE)
                    sat_label = (
                        "GIOV-DOM (Consegna Domenica/Lunedì — Spedizioni da Giovedì a Domenica) [Regola 13/12]"
                        if is_post_dec13
                        else "GIOV-DOM (Consegna Sabato — Spedizioni da Giovedì a Domenica)"
                    )
                    cycle_choice = st.selectbox(
                        "🔄 Ciclo Settimanale Operativo",
                        [
                            "LUN-MER (Consegna Mercoledì — Spedizioni da Lunedì a Mercoledì)",
                            sat_label,
                        ],
                        index=default_idx,
                    )
                    cycle_type = "LUN-MER" if "LUN-MER" in cycle_choice else "GIOV-DOM"
                with col_meta3:
                    notes = st.text_input("📝 Note / Riferimento", value=f"Elaborazione W{run_date.isocalendar()[1]} ({cycle_type})")

                cycle_desde, cycle_hasta = get_cycle_date_range(cycle_type, run_date)

                if compute_inditex_delivery_dates:
                    calc_dop, calc_std = compute_inditex_delivery_dates(run_date, cycle_type)
                    if is_post_dec13 and cycle_type == "GIOV-DOM":
                        st.info(
                            f"📅 **Regola Operativa Attiva (dal 13/12/2026):** Consegna 1ª Uscita `/0 STD`: **Domenica {format_date_it(calc_std)}** | "
                            f"2ª Uscita `/9 DOPPIA`: **Lunedì {format_date_it(calc_dop)}** (Spedizioni: {format_date_it(cycle_desde)} → {format_date_it(cycle_hasta)})"
                        )
                    else:
                        st.caption(
                            f"🚚 **Uscite di consegna calcolate:** 1ª Uscita `/0 STD`: **{format_date_it(calc_std)}** | "
                            f"2ª Uscita `/9 DOPPIA`: **{format_date_it(calc_dop)}** (Spedizioni: {format_date_it(cycle_desde)} → {format_date_it(cycle_hasta)})"
                        )

                # 2. Scorporo Profumi SEMPRE VISIBILE (letto dinamicamente dai negozi con Scorporo Profumi = 'SI' in Anagrafica)
                df_all_stores = get_stores_df()
                if "scorporo_profumi" in df_all_stores.columns:
                    df_prof_stores = df_all_stores[df_all_stores["scorporo_profumi"].fillna("NO").astype(str).str.upper() == "SI"].copy()
                else:
                    df_prof_stores = df_all_stores[df_all_stores["store_id"].isin(["3680", "9226", "3591"])].copy()

                st.markdown('<div class="quick-bar">', unsafe_allow_html=True)
                st.markdown("##### 🧴 Scorporo Profumi (Dato Dinamico per questa Operativa)")
                st.caption("I pezzi profumi sono un dato dinamico da inserire manualmente ad ogni specifica run per i negozi abilitati. Se non pervenuti o assenti per questo ciclo, lasciare a 0:")

                perfume_corrections = {}
                if not df_prof_stores.empty:
                    prof_cols = st.columns(min(len(df_prof_stores), 4))
                    for idx_p, (_, prow) in enumerate(df_prof_stores.iterrows()):
                        p_sid = str(prow["store_id"]).strip()
                        p_sname = str(prow.get("store_name", "")).strip()
                        with prof_cols[idx_p % len(prof_cols)]:
                            val_pz = st.number_input(
                                f"Negozio {p_sid} ({p_sname}) — Pezzi Profumi",
                                value=0,
                                min_value=0,
                                step=1,
                                key=f"perfume_{p_sid}",
                                help="Dato dinamico per questa specifica run. Se mancante o assente, lasciare a 0."
                            )
                            perfume_corrections[p_sid] = float(val_pz)
                else:
                    st.info("Nessun negozio ha l'opzione 'Scorporo Profumi = SI' attiva in Anagrafica Negozi.")
                st.markdown('</div>', unsafe_allow_html=True)

                with st.expander("🤖 Automazione Martedì & Venerdì (Estrazione Extranet + XML + Email + Profumi Automatici)", expanded=False):
                    adm_auto_cfg = get_auto_operativa_config()
                    st.markdown(
                        "Configura l'esecuzione automatica programmata nei giorni di arrivo mezzi (**Martedì** per l'operativa *Mercoledì/Giovedì* e **Venerdì** per l'operativa *Sabato/Domenica*, "
                        "che dal **13 Dicembre 2026** diventa automaticamente **Domenica `/0` + Lunedì `/9`**).\n"
                        "All'orario stabilito il sistema:\n"
                        "1. **Scarica i profumi dall'ultima email ricevuta** nella casella di posta per aggiornare automaticamente le quantità;\n"
                        "2. **Scarica automaticamente i file da Inditex Extranet** con le credenziali salvate;\n"
                        "3. **Elabora i Giri, le Bolle e genera i file XML TMS** caricandoli in cloud (o pronti per il download);\n"
                        "4. **Invia in automatico l'Email Operativa** con tutti gli allegati (Sintesi, ZARA, SGA) agli indirizzi configurati."
                    )
                    c_au1, c_au2, c_au3, c_au4 = st.columns([1.1, 1.1, 1.1, 1.2])
                    with c_au1:
                        adm_au_en = st.checkbox("🟢 Attiva Scheduler", value=bool(adm_auto_cfg.get("enabled", True)), key="adm_au_en")
                    with c_au2:
                        adm_au_tue = st.checkbox("📅 Ogni Martedì (LUN-MER)", value=bool(adm_auto_cfg.get("run_on_tuesday", True)), key="adm_au_tue")
                    with c_au3:
                        adm_au_fri = st.checkbox("📅 Ogni Venerdì (GIOV-DOM)", value=bool(adm_auto_cfg.get("run_on_friday", True)), key="adm_au_fri")
                    with c_au4:
                        adm_au_time = st.text_input(
                            "⏰ Orario Avvio (HH:MM)",
                            value=str(adm_auto_cfg.get("schedule_time", "08:00")),
                            help="Orario italiano (Europe/Rome) per l'avvio automatico Martedì e Venerdì.",
                            key="adm_au_time",
                        )

                    c_adm_po1, c_adm_po2 = st.columns([2.5, 1.5])
                    with c_adm_po1:
                        adm_fetch_mail = st.checkbox(
                            "📧 Scorporo Profumi Automatico da Email (cerca messaggi con oggetto 'profumi/scorporo')",
                            value=bool(adm_auto_cfg.get("auto_fetch_perfumes_from_email", True)),
                            key="adm_au_fetch_mail",
                        )
                    with c_adm_po2:
                        if st.button("🔍 Leggi Email Profumi Ora", type="secondary", use_container_width=True, key="adm_btn_test_perf_mail"):
                            from src.perfume_inbox import fetch_latest_perfumes_from_email
                            with st.spinner("Ricerca email profumi in corso..."):
                                p_res = fetch_latest_perfumes_from_email()
                                if p_res.get("status") == "ok":
                                    p_items = p_res.get("perfumes", {})
                                    p_str = ", ".join([f"**Negozio {k}**: `{int(v)}` pz" for k, v in p_items.items()])
                                    st.success(f"📬 Trovata email: *{p_res.get('subject')}* ({p_res.get('date')})!\n\n🧴 Pezzi rilevati: {p_str}")
                                else:
                                    st.warning(f"ℹ️ {p_res.get('message')}")

                    st.markdown("**📎 Allegati da allegare nell'invio Email automatico:**")
                    ca1, ca2, ca3, ca4 = st.columns(4)
                    with ca1:
                        adm_att_sin = st.checkbox("Sintesi_Operativa.xlsx", value=bool(adm_auto_cfg.get("attach_sintesi", True)), key="adm_au_sin")
                    with ca2:
                        adm_att_zar = st.checkbox("ZARA.xlsx", value=bool(adm_auto_cfg.get("attach_zara", True)), key="adm_au_zar")
                    with ca3:
                        adm_att_s0 = st.checkbox("barrazero_Sga.xlsx", value=bool(adm_auto_cfg.get("attach_sga0", False)), key="adm_au_s0")
                    with ca4:
                        adm_att_s9 = st.checkbox("barranove_Sga.xlsx", value=bool(adm_auto_cfg.get("attach_sga9", False)), key="adm_au_s9")

                    if adm_auto_cfg.get("last_auto_run_timestamp"):
                        st.caption(
                            f"📌 **Ultima esecuzione automatica:** {adm_auto_cfg.get('last_auto_run_timestamp')} — "
                            f"{adm_auto_cfg.get('last_auto_run_summary', '')}"
                        )

                    c_ab1, c_ab2 = st.columns(2)
                    with c_ab1:
                        if st.button("💾 Salva Impostazioni Automazione Martedì/Venerdì", type="primary", use_container_width=True, key="adm_au_save_btn"):
                            save_auto_operativa_config({
                                "enabled": bool(adm_au_en),
                                "run_on_tuesday": bool(adm_au_tue),
                                "run_on_friday": bool(adm_au_fri),
                                "schedule_time": adm_au_time.strip() or "08:00",
                                "auto_fetch_perfumes_from_email": bool(adm_fetch_mail),
                                "attach_sintesi": bool(adm_att_sin),
                                "attach_zara": bool(adm_att_zar),
                                "attach_sga0": bool(adm_att_s0),
                                "attach_sga9": bool(adm_att_s9),
                                "preset_perfumes": perfume_corrections,
                            })
                            st.success("✅ Programmazione automatica Martedì & Venerdì salvata!")
                            st.rerun()
                    with c_ab2:
                        if st.button("⚡ Esegui Ora Ciclo Automatico Completo (Estrazione + XML + Email)", type="secondary", use_container_width=True, key="adm_au_run_now_btn"):
                            with st.spinner("Esecuzione completa in corso: Scarico Extranet -> Generazione XML Cloud -> Invio Email..."):
                                res_auto = execute_auto_operativa_run(
                                    target_date=run_date,
                                    force=True,
                                    perfume_override=perfume_corrections,
                                )
                                if res_auto.get("status") == "ok":
                                    st.session_state["last_run"] = res_auto["run_result"]
                                    st.session_state["active_view_run_id"] = res_auto["run_id"]
                                    st.session_state["p1_subview"] = "view"
                                    st.success(f"🎉 Ciclo completato con successo! Run #{res_auto['run_id']} creata.")
                                    st.rerun()
                                else:
                                    st.error(f"❌ Errore durante l'automazione: {res_auto.get('message')}")

                # 3. Sorgente Dati: Default = Prelievo Automatico da Extranet | Secondario = Caricamento Manuale (Emergenza)
                tab_src_extranet, tab_src_upload = st.tabs([
                    "🌐 Prelievo Automatico da Extranet Inditex (Default)",
                    "📤 Caricamento Manuale File (Emergenza)",
                ])

                with tab_src_extranet:
                    st.caption(
                        f"In base alla **Data Riferimento ({format_date_it(run_date)})** e al ciclo **{cycle_type}**, "
                        f"il sistema ricerca automaticamente su Extranet le spedizioni della settimana dal **{format_date_it(cycle_desde)}** al **{format_date_it(cycle_hasta)}** (modificabili qui sotto se necessario):"
                    )
                    col_ex1, col_ex2 = st.columns(2)
                    with col_ex1:
                        sc_desde = st.date_input("📅 Spedizioni Dal (Inizio)", value=cycle_desde, format="DD/MM/YYYY", key=f"sc_d_{cycle_type}_{run_date}")
                    with col_ex2:
                        sc_hasta = st.date_input("📅 Spedizioni Al (Fine)", value=cycle_hasta, format="DD/MM/YYYY", key=f"sc_h_{cycle_type}_{run_date}")

                    ex_user, ex_pass = get_extranet_credentials()

                    col_cred1, col_cred2 = st.columns([2.5, 1.5])
                    with col_cred1:
                        st.markdown(f"<div style='font-size:13px; color:#475569; margin: 4px 0 10px 0;'>🔑 Accesso configurato: <strong><code>{ex_user}</code></strong></div>", unsafe_allow_html=True)
                    with col_cred2:
                        with st.popover("⚙️ Modifica Credenziali Inditex", use_container_width=True):
                            st.markdown("##### 🔐 Credenziali Extranet Inditex")
                            new_u = st.text_input("Utente", value=ex_user, key="pop_ext_u")
                            new_p = st.text_input("Password", value=ex_pass, type="password", key="pop_ext_p")
                            if st.button("💾 Salva Nuove Credenziali", use_container_width=True, key="btn_save_pop_ext_creds"):
                                set_extranet_credentials(new_u, new_p)
                                st.success("Credenziali Extranet aggiornate!")
                                st.rerun()

                    prof_summary_str = " | ".join([f"**{k}** = `{int(v)}` pz" for k, v in perfume_corrections.items()]) or "Nessuno (0 pz)"
                    st.caption(f"🧴 Scorporo profumi attivo per questa elaborazione: {prof_summary_str}")
                    btn_scrape_go = st.button("🌐 SCARICA DA EXTRANET ED AVVIA ESTRAZIONE", type="primary", use_container_width=True, key="btn_ask_scrape")

                    if btn_scrape_go:
                        status_banner = st.empty()
                        prog_bar = st.progress(5)
                        status_banner.markdown("""
                        <div style="background: linear-gradient(135deg, #1E293B 0%, #0F172A 100%);
                                    border: 2px solid #38BDF8; border-radius: 12px;
                                    padding: 18px 24px; margin: 12px 0 16px 0; box-shadow: 0 4px 15px rgba(14, 165, 233, 0.25);">
                            <div style="display: flex; align-items: center; justify-content: space-between;">
                                <div style="display: flex; align-items: center; gap: 14px;">
                                    <div style="font-size: 28px;">⚙️</div>
                                    <div>
                                        <div style="font-size: 16px; font-weight: 800; color: #38BDF8; letter-spacing: 0.5px;">
                                            🚀 ESTRAZIONE ED ELABORAZIONE AVVIATA — ATTENDERE PREGO
                                        </div>
                                        <div style="font-size: 13.5px; color: #F8FAFC; margin-top: 3px;">
                                            Connessione a Inditex Extranet in corso e download automatico file...
                                        </div>
                                    </div>
                                </div>
                                <div style="font-size: 18px; font-weight: 800; color: #F59E0B;">5%</div>
                            </div>
                        </div>
                        """, unsafe_allow_html=True)

                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        temp_extract_dir = DATA_DIR / "downloads" / f"extranet_{ts}"
                        temp_extract_dir.mkdir(parents=True, exist_ok=True)

                        def update_progress(msg: str, pct: int):
                            prog_bar.progress(pct)
                            status_banner.markdown(f"""
                            <div style="background: linear-gradient(135deg, #1E293B 0%, #0F172A 100%);
                                        border: 2px solid #38BDF8; border-radius: 12px;
                                        padding: 18px 24px; margin: 12px 0 16px 0; box-shadow: 0 4px 15px rgba(14, 165, 233, 0.25);">
                                <div style="display: flex; align-items: center; justify-content: space-between;">
                                    <div style="display: flex; align-items: center; gap: 14px;">
                                        <div style="font-size: 28px;">🔄</div>
                                        <div>
                                            <div style="font-size: 16px; font-weight: 800; color: #38BDF8; letter-spacing: 0.5px;">
                                                ESTRAZIONE ED ELABORAZIONE IN CORSO...
                                            </div>
                                            <div style="font-size: 13.5px; color: #F8FAFC; margin-top: 3px;">
                                                {html.escape(msg)}
                                            </div>
                                        </div>
                                    </div>
                                    <div style="font-size: 18px; font-weight: 800; color: #F59E0B;">{pct}%</div>
                                </div>
                            </div>
                            """, unsafe_allow_html=True)

                        try:
                            scraper = InditexExtranetScraper(
                                username=ex_user,
                                password=ex_pass,
                                headless=True,
                                progress_callback=update_progress,
                            )
                            scrape_res = scraper.scrape_all(
                                desde_date=sc_desde,
                                hasta_date=sc_hasta,
                                output_dir=temp_extract_dir,
                            )
                            update_progress("Elaborazione Spunta Arrivi e Flussi SGA...", 95)
                            res = run_pipeline(
                                total_source=temp_extract_dir / "TOTAL.xls",
                                shoes_source=(temp_extract_dir / "SHOES.xls") if (temp_extract_dir / "SHOES.xls").exists() else None,
                                texile_source=(temp_extract_dir / "TEXILE.xls") if (temp_extract_dir / "TEXILE.xls").exists() else None,
                                ecom_source=(temp_extract_dir / "ECOM.xls") if (temp_extract_dir / "ECOM.xls").exists() else None,
                                other_source=(temp_extract_dir / "OTHER"),
                                esportazione_source=None,
                                run_date=str(run_date),
                                cycle_type=cycle_type,
                                notes=f"{notes} [Extranet {format_date_it(sc_desde)}-{format_date_it(sc_hasta)}]",
                                perfume_corrections=perfume_corrections,
                                save_to_network=False,
                            )
                            prog_bar.progress(100)
                            status_banner.markdown("""
                            <div style="background: linear-gradient(135deg, #064E3B 0%, #022C22 100%);
                                        border: 2px solid #10B981; border-radius: 12px;
                                        padding: 18px 24px; margin: 12px 0 16px 0;">
                                <div style="display: flex; align-items: center; gap: 14px;">
                                    <div style="font-size: 28px;">✅</div>
                                    <div>
                                        <div style="font-size: 16px; font-weight: 800; color: #34D399;">
                                            ELABORAZIONE COMPLETATA CON SUCCESSO!
                                        </div>
                                        <div style="font-size: 13.5px; color: #F8FAFC; margin-top: 3px;">
                                            File TOTAL, SHOES, TEXILE, ECOM e OTHER estratti e calcolati con successo. Dati archiviati nel DB.
                                        </div>
                                    </div>
                                </div>
                            </div>
                            """, unsafe_allow_html=True)
                            st.session_state["last_run"] = res
                            st.session_state["active_view_run_id"] = res["run_id"]
                            st.session_state["p1_subview"] = "view"
                            st.session_state[f"show_op_panel_{res['run_id']}"] = True
                            gcs_info = res.get("gcs_upload")
                            extra_gcs_msg = ""
                            if gcs_info and gcs_info.get("status") in ("ok", "partial"):
                                extra_gcs_msg = f" ☁️ {gcs_info.get('uploaded_count')} file XML caricati su Google Cloud Storage!"
                            st.session_state["flash_run_msg"] = f"Elaborazione Extranet Run #{res['run_id']} completata con successo!{extra_gcs_msg} Visualizzazione aperta."
                            st.rerun()

                        except Exception as e:
                            status_banner.empty()
                            st.error(f"Errore durante l'estrazione da Extranet: {e}")

                with tab_src_upload:
                    st.caption("Modalità di emergenza: seleziona o trascina qui **tutti insieme** i file scaricati manualmente (`TOTAL`, `SHOES`, `TEXILE`, `ECOM` ed eventuali file di dettaglio `OTHER`, oppure un file `.zip`). Il sistema li riconosce e smista in automatico:")
                    uploaded_batch = st.file_uploader(
                        "Trascina qui tutti i file (.xls, .xlsx, .csv, .zip)",
                        type=["xls", "xlsx", "csv", "zip"],
                        accept_multiple_files=True,
                        key="smart_batch_uploader",
                    )

                    classified = classify_uploaded_files(uploaded_batch) if uploaded_batch else None
                    if classified:
                        s_info = classified["summary"]
                        c_s1, c_s2, c_s3, c_s4, c_s5 = st.columns(5)
                        c_s1.success(f"TOTALE: {s_info['total']}") if s_info["total"] else c_s1.warning("TOTALE: Non caricato")
                        c_s2.success(f"CALZATURE: {s_info['shoes']}") if s_info["shoes"] else c_s2.info("CALZATURE: Assente (0)")
                        c_s3.success(f"TESSILE: {s_info['texile']}") if s_info["texile"] else c_s3.info("TESSILE: Assente (0)")
                        c_s4.success(f"E-COMMERCE: {s_info['ecom']}") if s_info["ecom"] else c_s4.info("E-COMMERCE: Assente (0)")
                        c_s5.success(f"ALTRI (OTHER): {s_info['other_count']} file") if s_info["other_count"] > 0 else c_s5.info("ALTRI (OTHER): 0 file")

                    prof_summary_str = " | ".join([f"**{k}** = `{int(v)}` pz" for k, v in perfume_corrections.items()]) or "Nessuno (0 pz)"
                    st.caption(f"🧴 Scorporo profumi attivo per questa elaborazione: {prof_summary_str}")
                    btn_upload_go = st.button("🚀 ELABORA FILE CARICATI ORA", type="primary", use_container_width=True, disabled=not bool(classified and (classified["total"] or classified["texile"])), key="btn_ask_upload")

                    if btn_upload_go:
                        status_banner_up = st.empty()
                        prog_bar_up = st.progress(25)
                        status_banner_up.markdown("""
                        <div style="background: linear-gradient(135deg, #1E293B 0%, #0F172A 100%);
                                    border: 2px solid #38BDF8; border-radius: 12px;
                                    padding: 18px 24px; margin: 12px 0 16px 0; box-shadow: 0 4px 15px rgba(14, 165, 233, 0.25);">
                            <div style="display: flex; align-items: center; justify-content: space-between;">
                                <div style="display: flex; align-items: center; gap: 14px;">
                                    <div style="font-size: 28px;">⚙️</div>
                                    <div>
                                        <div style="font-size: 16px; font-weight: 800; color: #38BDF8; letter-spacing: 0.5px;">
                                            🚀 ELABORAZIONE FILE AVVIATA — ATTENDERE PREGO
                                        </div>
                                        <div style="font-size: 13.5px; color: #F8FAFC; margin-top: 3px;">
                                            Calcolo Spunta Arrivi, suddivisione Sdoppiamenti /0-/9 e salvataggio storico...
                                        </div>
                                    </div>
                                </div>
                                <div style="font-size: 18px; font-weight: 800; color: #F59E0B;">25%</div>
                            </div>
                        </div>
                        """, unsafe_allow_html=True)

                        try:
                            res = run_pipeline(
                                total_source=classified["total"],
                                shoes_source=classified["shoes"],
                                texile_source=classified["texile"],
                                ecom_source=classified["ecom"],
                                other_source=classified["other"],
                                esportazione_source=None,
                                run_date=str(run_date),
                                cycle_type=cycle_type,
                                notes=notes,
                                perfume_corrections=perfume_corrections,
                                save_to_network=False,
                            )
                            prog_bar_up.progress(100)
                            status_banner_up.markdown("""
                            <div style="background: linear-gradient(135deg, #064E3B 0%, #022C22 100%);
                                        border: 2px solid #10B981; border-radius: 12px;
                                        padding: 18px 24px; margin: 12px 0 16px 0;">
                                <div style="display: flex; align-items: center; gap: 14px;">
                                    <div style="font-size: 28px;">✅</div>
                                    <div>
                                        <div style="font-size: 16px; font-weight: 800; color: #34D399;">
                                            ELABORAZIONE COMPLETATA CON SUCCESSO!
                                        </div>
                                        <div style="font-size: 13.5px; color: #F8FAFC; margin-top: 3px;">
                                            Spunta Arrivi, Flussi SGA e Riepilogo Giri calcolati con successo.
                                        </div>
                                    </div>
                                </div>
                            </div>
                            """, unsafe_allow_html=True)
                            st.session_state["last_run"] = res
                            st.session_state["active_view_run_id"] = res["run_id"]
                            st.session_state["p1_subview"] = "view"
                            st.session_state[f"show_op_panel_{res['run_id']}"] = True
                            gcs_info = res.get("gcs_upload")
                            extra_gcs_msg = ""
                            if gcs_info and gcs_info.get("status") in ("ok", "partial"):
                                extra_gcs_msg = f" ☁️ {gcs_info.get('uploaded_count')} file XML caricati su Google Cloud Storage!"
                            st.session_state["flash_run_msg"] = f"Elaborazione Run #{res['run_id']} completata con successo!{extra_gcs_msg} Visualizzazione aperta."
                            st.rerun()

                        except Exception as e:
                            status_banner_up.empty()
                            st.error(f"Errore durante l'elaborazione: {e}")


elif "Bolle di Consegna" in menu:
    _inject_omnibox_autoselect_js()
    st.markdown('<div class="main-header">🚚 Gestione Bolle di Consegna</div>', unsafe_allow_html=True)
    st.markdown('<div class="sub-header">Generazione automatica da previsione, stampa distinte per Giro/Autista e compilazione rapida con controllo Sdoppiamento (/0 STD e /9 DOPPIA).</div>', unsafe_allow_html=True)

    if "flash_bolle_msg" in st.session_state:
        st.success(st.session_state.pop("flash_bolle_msg"))

    # Cleanup any ghost/test bolle with dummy future dates
    try:
        with sqlite3.connect(DB_PATH) as _c_purge:
            _c_purge.execute("DELETE FROM bolle WHERE data LIKE '%2098%' OR data LIKE '%2099%' OR data LIKE '%2100%' OR data_consegna LIKE '%2098%' OR data_consegna LIKE '%2099%' OR data_consegna LIKE '%2100%' OR id_store = '9999'")
            _c_purge.execute("DELETE FROM bolle WHERE data_consegna = '2026-10-23'")
            _c_purge.execute("DELETE FROM bolle WHERE data_consegna = '2026-10-24' AND tipo_cons = 'DOPPIA'")
            _c_purge.commit()
    except Exception:
        pass

    # Barra Superiore Rapida: Selezione Data + Generazione 1-Clic da Previsione
    all_dates = get_bolle_dates(120)
    today_str = datetime.now().strftime("%Y-%m-%d")
    tomorrow_str = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    if not all_dates:
        all_dates = [tomorrow_str]

    # Handle pending date override BEFORE selectbox instantiation
    if "_target_date_override" in st.session_state:
        override_dt = st.session_state.pop("_target_date_override")
        if override_dt not in all_dates:
            all_dates.insert(0, override_dt)
        st.session_state["bolle_tab1_date_val"] = override_dt

    if "bolle_tab1_date_val" not in st.session_state or st.session_state["bolle_tab1_date_val"] not in all_dates:
        st.session_state["bolle_tab1_date_val"] = all_dates[0]

    col_top1, col_top2, col_top3, col_top4 = st.columns([1.8, 1.8, 1.8, 1.1])
    with col_top1:
        target_date = st.selectbox(
            "📅 Data di Consegna Attiva",
            all_dates,
            format_func=lambda d: f"{format_date_it(d)} ({d})",
            key="bolle_tab1_date_val",
        )

    with col_top2:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        qb1, qb2, qb3 = st.columns(3)
        with qb1:
            if st.button("📅 Oggi", use_container_width=True, key="b_q_tod"):
                st.session_state["_target_date_override"] = today_str
                st.rerun()
        with qb2:
            if st.button("📅 Domani", use_container_width=True, key="b_q_tom"):
                st.session_state["_target_date_override"] = tomorrow_str
                st.rerun()
        with qb3:
            if st.button("📅 Ultima", use_container_width=True, key="b_q_lat"):
                st.session_state["_target_date_override"] = all_dates[0]
                st.rerun()

    with col_top3:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        if has_perm("can_execute_runs"):
            with st.popover("⚡ Genera Bolle da Previsione", use_container_width=True):
                if runs_side.empty:
                    st.warning("Nessuna previsione salvata nello storico.")
                else:
                    run_opts = {
                        int(r["id"]): f"Run #{int(r['id'])} ({format_date_it(r['run_date'])}, {r['cycle_type']}) - {format_number_it(r['total_bultos'], 0)} colli"
                        for _, r in runs_side.head(20).iterrows()
                    }
                    sel_gen_run = st.selectbox("Previsione (Run)", list(run_opts.keys()), format_func=lambda x: run_opts[x], key="pop_gen_run")
                    
                    # Calcolo automatico della data di consegna operativa Inditex:
                    # - LUN-MER: Consegna /0 Mercoledì, /9 Giovedì
                    # - GIOV-DOM fino al 12/12/2026: Consegna /0 Sabato, /9 Domenica
                    # - GIOV-DOM dal 13/12/2026: Consegna /0 Domenica, /9 Lunedì
                    r_sel_row = runs_side[runs_side["id"] == sel_gen_run]
                    is_post_13dec = False
                    if not r_sel_row.empty:
                        r_cyc = str(r_sel_row.iloc[0].get("cycle_type", "LUN-MER")).upper()
                        r_dt_raw = str(r_sel_row.iloc[0].get("run_date", ""))[:10]
                        try:
                            r_dt_obj = datetime.strptime(r_dt_raw, "%Y-%m-%d").date()
                        except:
                            r_dt_obj = date.today()
                        is_post_13dec = (r_dt_obj >= SUNDAY_MONDAY_SWITCH_DATE)
                        if compute_inditex_delivery_dates:
                            date_dop_calc, date_std_calc = compute_inditex_delivery_dates(r_dt_obj, r_cyc)
                        else:
                            mon_d = r_dt_obj - timedelta(days=r_dt_obj.weekday())
                            is_mid = ("LUN" in r_cyc or r_dt_obj.weekday() <= 2)
                            if is_mid:
                                date_std_calc = mon_d + timedelta(days=2) # Mercoledi (/0 STD)
                                date_dop_calc = mon_d + timedelta(days=3) # Giovedi (/9 DOPPIA)
                            else:
                                if is_post_13dec:
                                    date_std_calc = mon_d + timedelta(days=6) # Domenica (/0 STD)
                                    date_dop_calc = mon_d + timedelta(days=7) # Lunedi (/9 DOPPIA)
                                else:
                                    date_std_calc = mon_d + timedelta(days=5) # Sabato (/0 STD)
                                    date_dop_calc = mon_d + timedelta(days=6) # Domenica (/9 DOPPIA)
                    else:
                        date_dop_calc = date.today()
                        date_std_calc = date.today() + timedelta(days=1)

                    c_pop_d1, c_pop_d2 = st.columns(2)
                    with c_pop_d1:
                        sel_gen_dop = st.date_input("Data Consegna /9 (DOPPIA)", value=date_dop_calc, format="DD/MM/YYYY", key=f"pop_gen_dop_{sel_gen_run}")
                    with c_pop_d2:
                        sel_gen_std = st.date_input("Data Consegna /0 (STD)", value=date_std_calc, format="DD/MM/YYYY", key=f"pop_gen_std_{sel_gen_run}")

                    if is_post_13dec and "GIOV" in r_cyc:
                        st.info(f"📅 **Regola dal 13/12/2026 attiva per {r_cyc}:** **/0 STD** il {format_date_it(sel_gen_std)} (Domenica) | **/9 DOPPIA** il {format_date_it(sel_gen_dop)} (Lunedì)")
                    else:
                        st.caption(f"🗓️ Date operative: **/0 STD il {format_date_it(sel_gen_std)}** | **/9 DOPPIA il {format_date_it(sel_gen_dop)}**")
                    ovw_gen = st.checkbox("Sovrascrivi bolle esistenti delle date selezionate", value=True, key="pop_gen_ovw")
                    if st.button("🚀 Genera Tutte le Bolle Ora", type="primary", use_container_width=True, key="btn_exec_gen_bolle"):
                        c_cnt, s_cnt = generate_bolle_from_forecast(
                            sel_gen_run,
                            delivery_date_std=str(sel_gen_std),
                            delivery_date_dop=str(sel_gen_dop),
                            overwrite=ovw_gen
                        )
                        st.session_state["flash_bolle_msg"] = f"🎉 Generate **{c_cnt}** bolle: /9 ({format_date_it(sel_gen_dop)}) e /0 ({format_date_it(sel_gen_std)})!"
                        st.session_state["_target_date_override"] = str(sel_gen_std)
                        st.rerun()

    with col_top4:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        if st.button("🔄 Aggiorna", use_container_width=True, key="btn_refresh_bolle", help="Ricarica i dati delle bolle e lo stato di spunta da banchina/mobile"):
            st.rerun()

    if has_perm("can_edit_bolle"):
        tab_b_form, tab_b_list = st.tabs([
            "📝 Compilazione Singola Bolla",
            "📋 Elenco Bolle & Stampa Documenti",
        ])
    else:
        tab_b_form = None
        tab_b_list = st.container()

    # --------------------------------------------------------------------------
    # SOTTO-SCHEDA 1: COMPILAZIONE SINGOLA BOLLA (MODALITÀ STANDARD)
    # --------------------------------------------------------------------------
    if tab_b_form is not None:
        with tab_b_form:
            target_dt_obj = parse_date_obj(target_date)
            # Regola Consegne Inditex:
            # - Consegne /0 (STD / Standard): SEMPRE Mercoledi (weekday 2) e Sabato (weekday 5)
            # - Consegne /9 (DOPPIA / 2a Uscita): SEMPRE Giovedi (weekday 3) e Domenica (weekday 6)
            is_dop_date = (target_dt_obj.weekday() in (3, 6))

            # Query delle bolle precompilate per questa specifica data di consegna
            df_bolle_date = get_bolle(data_consegna=str(target_date))

            store_giro_map = df_stores_side.set_index("store_id")["giro"].fillna("").to_dict() if not df_stores_side.empty else {}
            store_sdoppia_map = {str(r["store_id"]).strip(): (str(r.get("sdoppiamento_b9", "NO")).strip().upper() == "SI") for _, r in df_stores_side.iterrows()} if not df_stores_side.empty else {}

            has_precompiled = not df_bolle_date.empty

            # Modalità selezione: di default visualizza SOLO le bolle precompilate in questa data
            c_head_s1, c_head_s2 = st.columns([3, 1.2])
            with c_head_s2:
                st.markdown("<div style='height: 25px;'></div>", unsafe_allow_html=True)
                show_all_stores = st.checkbox(
                    "Mostra tutti i negozi",
                    value=not has_precompiled,
                    key=f"chk_all_{target_date}",
                    help="Se attivo, mostra tutti i punti vendita dell'anagrafica anziché solo quelli con bolla già precompilata per questa data."
                )

            store_choices = []
            store_meta_map = {}
            _, full_form_names_lookup = _build_unified_stores_lookup(df_stores_side, df_bolle_date)

            if has_precompiled and not show_all_stores:
                for _, b_row in df_bolle_date.iterrows():
                    sid = str(b_row["id_store"]).strip()
                    t_cons = str(b_row.get("tipo_cons", "STD")).strip().upper()
                    spunt = "✅" if int(b_row.get("spuntato", 0) or 0) == 1 else "⏳"
                    tot_c = int(round(float(b_row.get("TOT_COLLI", 0) or 0)))
                    s_disp = _format_store_display(sid, b_row, full_form_names_lookup)
                    s_giro = store_giro_map.get(sid, "")
                    t_tag = "🔁 /9 DOPPIA" if t_cons == "DOPPIA" else "🚚 /0 STD"
                    lbl = f"{spunt} {sid} — {s_disp} ({t_tag} • Giro {s_giro}) — {tot_c} colli"
                    store_choices.append(lbl)
                    store_meta_map[lbl] = {
                        "id_store": sid,
                        "tipo_cons": t_cons,
                        "raw_sid": sid,
                        "store_name": str(b_row.get("store_name", "")).strip() or s_disp,
                    }
            else:
                for _, r in df_stores_side.iterrows():
                    sid = str(r["store_id"]).strip()
                    s_disp = _format_store_display(sid, r, full_form_names_lookup)
                    s_giro = str(r.get("giro", "")).strip()
                    is_sd = store_sdoppia_map.get(sid, False)
                    t_cons = "DOPPIA" if is_dop_date and is_sd else "STD"
                    t_tag = "🔁 /9 DOPPIA" if t_cons == "DOPPIA" else "🚚 /0 STD"
                    lbl = f"{sid} — {s_disp} ({t_tag} • Giro {s_giro})"
                    store_choices.append(lbl)
                    store_meta_map[lbl] = {
                        "id_store": sid,
                        "tipo_cons": t_cons,
                        "raw_sid": sid,
                        "store_name": str(r.get("store_name", "")).strip() or s_disp,
                    }

            if not store_choices:
                st.warning(f"Nessun negozio disponibile per la data {format_date_it(target_date)}.")
                st.stop()

            if "_next_store_override" in st.session_state:
                cand_next = st.session_state.pop("_next_store_override")
                if cand_next in store_choices:
                    st.session_state["form_store_sel"] = cand_next

            if "form_store_sel" not in st.session_state or st.session_state["form_store_sel"] not in store_choices:
                st.session_state["form_store_sel"] = store_choices[0]

            st.markdown('<div id="bolla-store-header"></div>', unsafe_allow_html=True)
            with c_head_s1:
                sel_store_str = st.selectbox(
                    f"🔍 Omnibox Punto Vendita — {format_date_it(target_date)} ({len(store_choices)} disponibili, digita codice es. 3534, insegna o centro)",
                    store_choices,
                    filter_mode="contains",
                    key="form_store_sel",
                    help="Cerca liberamente per codice negozio, insegna (es. Zara, Stradivarius) o nome centro commerciale."
                )

            curr_meta = store_meta_map.get(sel_store_str, {})
            current_sid = curr_meta.get("id_store", "3680")
            raw_sid = curr_meta.get("raw_sid", current_sid)
            is_b_store = raw_sid.endswith("B")
            base_sid = raw_sid[:-1] if is_b_store else raw_sid

            is_sdoppia = store_sdoppia_map.get(base_sid, False)

            # Tipologia automatica: determinata dalla bolla precompilata o dalla data/sdoppiamento
            if "tipo_cons" in curr_meta:
                form_tipo_cons = curr_meta["tipo_cons"]
            elif is_b_store:
                form_tipo_cons = "DOPPIA"
            elif is_dop_date:
                form_tipo_cons = "DOPPIA" if is_sdoppia else "STD"
            else:
                form_tipo_cons = "STD"

            form_data_cons = target_date

            # Striscia informativa su Data Consegna e Tipologia (senza filtri ridondanti)
            tipo_badge_color = "#FEF3C7" if form_tipo_cons == "DOPPIA" else "#E0F2FE"
            tipo_text_color = "#92400E" if form_tipo_cons == "DOPPIA" else "#0369A1"
            tipo_label = "🔁 Barra 9 (/9 DOPPIA)" if form_tipo_cons == "DOPPIA" else "🚚 Barra 0 (/0 STD)"
            sdoppia_label = "SI (/9 Attivo)" if is_sdoppia else "NO (Solo STD)"
            sdoppia_color = "#15803D" if is_sdoppia else "#64748B"

            st.markdown(f"""
            <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 8px 14px; margin-top: -4px; margin-bottom: 12px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">
                <div style="display: flex; align-items: center; gap: 10px;">
                    <span style="font-size: 13px; color: #475569;">📅 Data Consegna: <strong style="color: #0F172A;">{format_date_it(target_date)}</strong></span>
                    <span style="font-size: 12px; background: {tipo_badge_color}; color: {tipo_text_color}; padding: 3px 10px; border-radius: 6px; font-weight: 800;">{tipo_label}</span>
                </div>
                <div style="font-size: 12px; color: #475569;">
                    Sdoppiamento Negozio: <strong style="color: {sdoppia_color};">{sdoppia_label}</strong>
                </div>
            </div>
            """, unsafe_allow_html=True)

            # Rilevamento automatico se la bolla esiste già
            df_existing = get_bolle(
                data_consegna=str(form_data_cons),
                id_store=base_sid,
                tipo_cons=form_tipo_cons
            )
            if df_existing.empty and is_b_store:
                df_existing = get_bolle(
                    data_consegna=str(form_data_cons),
                    id_store=raw_sid,
                    tipo_cons=form_tipo_cons
                )
            existing_bolla = df_existing.iloc[0].to_dict() if not df_existing.empty else None

            if existing_bolla:
                st.markdown(
                    f"""
                    <div style="background: rgba(30, 142, 62, 0.10); border-left: 4px solid #1e8e3e; padding: 9px 14px; border-radius: 6px; margin: 6px 0 12px 0;">
                        <div style="font-weight: 600; color: #137333;">🟢 Bolla #{existing_bolla['id']} Registrata</div>
                        <div style="font-size: 0.88rem; color: #202124;">
                            Bolla precompilata per <b>{current_sid}</b> con consegna <b>{format_date_it(str(form_data_cons))}</b> ({form_tipo_cons}). 
                            I quantitativi e le informazioni registrate sono caricati nei campi sottostanti per la verifica o modifica.
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True
                )
            else:
                st.markdown(
                    f"""
                    <div style="background: rgba(26, 115, 232, 0.08); border-left: 4px solid #1a73e8; padding: 9px 14px; border-radius: 6px; margin: 6px 0 12px 0;">
                        <div style="font-weight: 600; color: #1a73e8;">✨ Nuova Bolla in Compilazione</div>
                        <div style="font-size: 0.88rem; color: #202124;">
                            Nessuna bolla presente per <b>{current_sid}</b> con consegna <b>{format_date_it(str(form_data_cons))}</b> ({form_tipo_cons}). 
                            I parametri del vettore e mezzo sono precompilati dall'Anagrafica. Inserisci i colli o precompila dalla previsione.
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True
                )

            # Calcolo dati previsionali con rigorosa regola /9 (zero se negozio non sdoppiato)
            p_tot = int(round(float(existing_bolla.get("prev_totale", 0) or 0))) if existing_bolla else 0
            p_abb = int(round(float(existing_bolla.get("prev_abbigl", 0) or 0))) if existing_bolla else 0
            p_calz = int(round(float(existing_bolla.get("prev_calzat", 0) or 0))) if existing_bolla else 0
            p_eco = int(round(float(existing_bolla.get("prev_ecom", 0) or 0))) if existing_bolla else 0
            p_oth = int(round(float(existing_bolla.get("prev_others", 0) or 0))) if existing_bolla else 0

            is_b9_mode = (form_tipo_cons == "DOPPIA" or is_dop_date)
            has_no_b9 = (not is_sdoppia and not is_b_store)

            if is_b9_mode and has_no_b9:
                p_tot = p_abb = p_calz = p_eco = p_oth = 0
            elif p_tot == 0:
                pl_data = get_store_latest_planned_data(current_sid)
                if pl_data.get("has_data"):
                    if form_tipo_cons == "DOPPIA":
                        if is_sdoppia or is_b_store:
                            sdop_f = 0.3
                            p_abb = int(round(float(pl_data.get("textile", 0) or 0) * sdop_f))
                            p_calz = int(round(float(pl_data.get("shoes", 0) or 0) * sdop_f))
                            p_eco = int(round(float(pl_data.get("ecom", 0) or 0) * sdop_f))
                            p_oth = int(round(float(pl_data.get("others", 0) or 0) * sdop_f))
                            p_tot = p_abb + p_calz + p_eco + p_oth
                        else:
                            p_tot = p_abb = p_calz = p_eco = p_oth = 0
                    else:
                        sdop_f = 0.7 if is_sdoppia else 1.0
                        p_abb = int(round(float(pl_data.get("textile", 0) or 0) * sdop_f))
                        p_calz = int(round(float(pl_data.get("shoes", 0) or 0) * sdop_f))
                        p_eco = int(round(float(pl_data.get("ecom", 0) or 0) * sdop_f))
                        p_oth = int(round(float(pl_data.get("others", 0) or 0) * sdop_f))
                        p_tot = p_abb + p_calz + p_eco + p_oth

            # Cache key per sincronizzazione campi form
            active_cache_key = f"{form_data_cons}_{current_sid}_{form_tipo_cons}_{existing_bolla['id'] if existing_bolla else 'new'}"
            if st.session_state.get("_last_active_bolla_key") != active_cache_key:
                st.session_state["_last_active_bolla_key"] = active_cache_key
                prof = get_store_delivery_profile(current_sid, form_tipo_cons)

                if existing_bolla:
                    st.session_state["form_pv"] = str(existing_bolla.get("punto_vendita") or prof.get("punto_vendita") or "ZARA")
                    st.session_state["form_vettore"] = str(existing_bolla.get("vettore") or prof.get("vettore") or "LACCHI SPA")
                    st.session_state["form_autista"] = str(existing_bolla.get("autista") or "")
                    st.session_state["form_mezzo"] = str(existing_bolla.get("tipo_mezzo") or prof.get("tipo_mezzo") or "")
                    st.session_state["form_indirizzo"] = str(existing_bolla.get("indirizzo_destino") or prof.get("indirizzo") or "")
                    st.session_state["form_sigillo"] = ""
                    st.session_state["form_c_abb"] = int(round(float(existing_bolla.get("colli_abbigl", 0) or 0)))
                    st.session_state["form_c_calz"] = int(round(float(existing_bolla.get("colli_calzat", 0) or 0)))
                    st.session_state["form_c_eco"] = int(round(float(existing_bolla.get("colli_ecom", 0) or 0)))
                    st.session_state["form_c_oth"] = int(round(float(existing_bolla.get("colli_others", 0) or 0)))
                    st.session_state["form_c_var"] = int(round(float(existing_bolla.get("colli_vario", 0) or 0)))
                    st.session_state["form_c_cont"] = int(round(float(existing_bolla.get("colli_cont", 0) or 0)))
                    st.session_state["form_c_mat"] = int(round(float(existing_bolla.get("colli_mat_vario", 0) or 0)))
                    st.session_state["form_c_dann"] = int(round(float(existing_bolla.get("colli_dann", 0) or 0)))
                    st.session_state["form_c_nonconf"] = int(round(float(existing_bolla.get("colli_non_conf", 0) or 0)))
                    st.session_state["form_stringa_custom"] = str(existing_bolla.get("stringa", "") or "")
                    st.session_state["form_anomalie"] = str(existing_bolla.get("anomalie_scarico", "") or "")
                else:
                    st.session_state["form_pv"] = str(prof.get("punto_vendita") or "ZARA")
                    st.session_state["form_vettore"] = str(prof.get("vettore") or "LACCHI SPA")
                    st.session_state["form_autista"] = str(prof.get("autista", "") or "")
                    st.session_state["form_mezzo"] = str(prof.get("tipo_mezzo") or ("FURGONE 8" if form_tipo_cons == "DOPPIA" else "MOTRICE 18 PLT"))
                    st.session_state["form_indirizzo"] = str(prof.get("indirizzo") or "")
                    st.session_state["form_sigillo"] = ""
                    st.session_state["form_c_abb"] = 0
                    st.session_state["form_c_calz"] = 0
                    st.session_state["form_c_eco"] = 0
                    st.session_state["form_c_oth"] = 0
                    st.session_state["form_c_var"] = 0
                    st.session_state["form_c_cont"] = 0
                    st.session_state["form_c_mat"] = 0
                    st.session_state["form_c_dann"] = 0
                    st.session_state["form_c_nonconf"] = 0
                    st.session_state["form_stringa_custom"] = ""
                    st.session_state["form_anomalie"] = ""

            # Testata Bolla (Senza autista/cell come da richiesta)
            col_v1, col_v2, col_v3, col_v4 = st.columns([1.2, 1.3, 1.5, 1.5])
            with col_v1:
                form_data_carico = st.date_input("Data Spedizione", value=date.today(), format="DD/MM/YYYY", key="form_dt_carico")
            with col_v2:
                form_pv = st.text_input("Insegna / Brand", key="form_pv")
            with col_v3:
                form_vettore = st.text_input("Vettore Assegnato", key="form_vettore")
            with col_v4:
                form_mezzo = st.text_input("Tipo Mezzo", key="form_mezzo")

            col_ind1, col_ind2 = st.columns([2.5, 1.2])
            with col_ind1:
                form_indirizzo = st.text_input("Indirizzo di Destino", key="form_indirizzo")
            with col_ind2:
                form_sigillo = st.text_input("Sigillo Mezzo (Opzionale)", key="form_sigillo", placeholder="es. SIG-123456")

            # ------------------------------------------------------------------
            # CARD DATI PREVISIONALI
            # ------------------------------------------------------------------
            if is_b9_mode and has_no_b9:
                st.markdown(f"""
                <div class="modern-card" style="padding: 12px 18px; margin-top: 10px; margin-bottom: 14px; border-left: 5px solid #DC2626; background-color: #FEF2F2;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
                        <span style="font-size: 11px; font-weight: 700; color: #991B1B; text-transform: uppercase; letter-spacing: 0.5px;">ℹ️ CONSEGNA /9 NON PREVISTA PER QUESTO NEGOZIO</span>
                        <span style="font-size: 13.5px; font-weight: 800; color: #DC2626;">PREVISIONE: 0 COLLI</span>
                    </div>
                    <div style="font-size: 12px; color: #7F1D1D;">
                        Il punto vendita <b>{current_sid}</b> non ha lo sdoppiamento (/9 DOPPIA) abilitato in Anagrafica Negozi. Per le date /9 non è atteso alcun collo.
                    </div>
                </div>
                """, unsafe_allow_html=True)
            else:
                st.markdown(f"""
                <div class="modern-card" style="padding: 12px 18px; margin-top: 10px; margin-bottom: 14px; border-left: 5px solid #1E3A8A; background-color: #F8FAFC;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                        <span style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase; letter-spacing: 0.5px;">📊 DATI PREVISIONALI ATTESI (DALLA PREVISIONE ARRIVI)</span>
                        <span style="font-size: 13.5px; font-weight: 800; color: #1E3A8A;">TOTALE PREVISTO: {format_number_it(p_tot, 0)} COLLI</span>
                    </div>
                    <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 4px;">
                        <div style="background: white; border: 1px solid #E2E8F0; border-radius: 6px; padding: 6px 10px; text-align: center;">
                            <div style="font-size: 10px; font-weight: 600; color: #64748B;">👗 TESSILE</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0F172A;">{format_number_it(p_abb, 0)}</div>
                        </div>
                        <div style="background: white; border: 1px solid #E2E8F0; border-radius: 6px; padding: 6px 10px; text-align: center;">
                            <div style="font-size: 10px; font-weight: 600; color: #64748B;">👟 SCARPE</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0F172A;">{format_number_it(p_calz, 0)}</div>
                        </div>
                        <div style="background: white; border: 1px solid #E2E8F0; border-radius: 6px; padding: 6px 10px; text-align: center;">
                            <div style="font-size: 10px; font-weight: 600; color: #64748B;">📦 E-COMMERCE</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0F172A;">{format_number_it(p_eco, 0)}</div>
                        </div>
                        <div style="background: white; border: 1px solid #E2E8F0; border-radius: 6px; padding: 6px 10px; text-align: center;">
                            <div style="font-size: 10px; font-weight: 600; color: #64748B;">📦 ALTRI</div>
                            <div style="font-size: 14px; font-weight: 800; color: #0F172A;">{format_number_it(p_oth, 0)}</div>
                        </div>
                    </div>
                </div>
                """, unsafe_allow_html=True)

            # Controllo Sdoppiamento /0 & /9 (il totale deve matchare tra le 2 bolle)
            if is_sdoppia or is_b_store:
                df_paired = get_bolle(id_store=base_sid)
                if not df_paired.empty:
                    b0_m = df_paired[df_paired["tipo_cons"] == "STD"]
                    b9_m = df_paired[df_paired["tipo_cons"] == "DOPPIA"]
                    c0_val = int(round(float(b0_m.iloc[0]["TOT_COLLI"]))) if (not b0_m.empty and "TOT_COLLI" in b0_m.columns) else 0
                    c9_val = int(round(float(b9_m.iloc[0]["TOT_COLLI"]))) if (not b9_m.empty and "TOT_COLLI" in b9_m.columns) else 0
                    p0_val = int(round(float(b0_m.iloc[0]["prev_totale"]))) if (not b0_m.empty and "prev_totale" in b0_m.columns) else 0
                    p9_val = int(round(float(b9_m.iloc[0]["prev_totale"]))) if (not b9_m.empty and "prev_totale" in b9_m.columns) else 0
                    tot_comb_s = c0_val + c9_val
                    prev_comb_s = p0_val + p9_val
                    sdop_diff = tot_comb_s - prev_comb_s
                    sdop_match = (sdop_diff == 0)
                    st.markdown(f"""<div style="background: {'#F0FDF4' if sdop_match else '#FFFBEB'}; border: 1.5px solid {'#86EFAC' if sdop_match else '#FCD34D'}; border-radius: 8px; padding: 10px 14px; margin-bottom: 12px;"><div style="display: flex; justify-content: space-between; align-items: center;"><span style="font-size: 11px; font-weight: 800; color: #0F172A; text-transform: uppercase;">🔁 Controllo Quadratura Sdoppiamento /0 & /9 (Store {base_sid})</span><span style="font-size: 11px; font-weight: 700; color: {'#15803D' if sdop_match else '#B45309'};">{'🟢 QUADRATURA COMBINATA OK' if sdop_match else f'⚠️ DISCORDANZA TOTALE: {sdop_diff} colli'}</span></div><div style="font-size: 12px; color: #334155; margin-top: 4px;">Bolla Barra 0 (/0 STD): <strong>{c0_val}</strong> colli (prev. {p0_val}) &nbsp;|&nbsp; Bolla Barra 9 (/9 DOPPIA): <strong>{c9_val}</strong> colli (prev. {p9_val}) &nbsp;|&nbsp; <strong>Totale Complessivo Negozio: {tot_comb_s} colli</strong> (Previsto Totale: {prev_comb_s})</div></div>""", unsafe_allow_html=True)

            # Quantità Colli Effettivi (Modificabili a mano)
            st.markdown("##### 📦 Conteggio Colli Effettivi Bolla")
            col_q1, col_q2, col_q3, col_q4, col_q5 = st.columns(5)
            with col_q1:
                c_abb = st.number_input("Abbigliamento", min_value=0, step=1, key="form_c_abb")
            with col_q2:
                c_calz = st.number_input("Calzature", min_value=0, step=1, key="form_c_calz")
            with col_q3:
                c_eco = st.number_input("E-Commerce", min_value=0, step=1, key="form_c_eco")
            with col_q4:
                c_oth = st.number_input("Altri Bultos", min_value=0, step=1, key="form_c_oth")
            with col_q5:
                c_var = st.number_input("Mat. Vario Piattaforma", min_value=0, step=1, key="form_c_var")

            tot_operativa_calc = int(c_abb + c_calz + c_eco + c_oth + c_var)
            delta_eff_prev = tot_operativa_calc - p_tot
            is_bolla_confirmed = bool(existing_bolla and int(existing_bolla.get("spuntato", 0) or 0) == 1)

            if not is_bolla_confirmed:
                st.info(f"⏳ **BOLLA IN ATTESA DI CONFERMA / SPUNTA**: Il dato visualizzato è quello previsionale ({format_number_it(tot_operativa_calc, 0)} colli). Conferma o correggi le quantità contate allo scarico e salva per registrare la spunta.")
            else:
                if delta_eff_prev == 0:
                    st.success(f"🟢 **SPUNTA CONFERMATA — CONFORME AL PREVISTO ({format_number_it(tot_operativa_calc, 0)} colli contati)**")
                elif delta_eff_prev > 0:
                    st.warning(f"🟡 **SPUNTA CONFERMATA — ECCEDENZA: +{delta_eff_prev} colli rispetto al previsto di {p_tot} ({tot_operativa_calc} colli)**")
                else:
                    st.error(f"🔴 **SPUNTA CONFERMATA — MANCANZA: {delta_eff_prev} colli rispetto al previsto di {p_tot} ({tot_operativa_calc} colli)**")

            # ------------------------------------------------------------------
            # TRASFERIMENTI TRA NEGOZI (INTERSHOPS) — SEMPRE VISIBILI (SENZA EXPANDER)
            # ------------------------------------------------------------------
            st.markdown("""
            <div style="background: #F1F5F9; border-left: 4px solid #0284C7; padding: 10px 14px; border-radius: 6px; margin: 18px 0 12px 0;">
                <div style="font-size: 13px; font-weight: 800; color: #0369A1; text-transform: uppercase;">🔄 TRASFERIMENTI TRA NEGOZI (INTERSHOPS / STAND / CESTE)</div>
                <div style="font-size: 11.5px; color: #475569;">Inserisci i colli e la tipologia di merce o stand/ceste trasferiti da altri negozi (sempre visibili).</div>
            </div>
            """, unsafe_allow_html=True)

            inter_rows_data = []
            existing_inter = []
            try:
                if existing_bolla and existing_bolla.get("intershops_json"):
                    existing_inter = json.loads(existing_bolla["intershops_json"])
            except Exception:
                existing_inter = []

            for row_i in range(3):
                cur_item = existing_inter[row_i] if row_i < len(existing_inter) else {}
                ci1, ci2, ci3 = st.columns([1.2, 1, 1.8])
                with ci1:
                    m_val = st.text_input(f"Negozio Mittente #{row_i+1}", value=str(cur_item.get("mittente", "")), key=f"inter_m_{row_i}")
                with ci2:
                    c_val = st.number_input(f"Colli #{row_i+1}", min_value=0, value=int(round(float(cur_item.get("colli", 0) or 0))), step=1, key=f"inter_c_{row_i}")
                with ci3:
                    t_val = st.text_input(f"Tipologia #{row_i+1}", value=str(cur_item.get("tipo", "")), placeholder="es. MERCE, CESTE, STAND", key=f"inter_t_{row_i}")
                if c_val > 0:
                    inter_rows_data.append({"mittente": m_val, "colli": int(c_val), "tipo": t_val})

            curr_note_val = str(existing_bolla.get("note") or existing_bolla.get("stringa") or "") if existing_bolla else ""
            form_note = st.text_area("📝 Note Generiche di Consegna / Banchina", value=curr_note_val, key="form_note_input", placeholder="Inserisci eventuali note operative, anomalie o indicazioni per la consegna...")

            # Pulsanti di Azione
            col_sv1, col_sv2, col_sv3, col_sv4 = st.columns([1.5, 1.8, 1.8, 1.0])
            with col_sv1:
                btn_save_text = "💾 AGGIORNA BOLLA" if existing_bolla else "💾 SALVA BOLLA"
                save_clicked = st.button(btn_save_text, type="primary", use_container_width=True, key="btn_save_bolla")
            with col_sv2:
                btn_next_text = "💾 Aggiorna e Prossimo ➡️" if existing_bolla else "💾 Salva e Prossimo ➡️"
                save_next_clicked = st.button(btn_next_text, use_container_width=True, key="btn_save_next_bolla")
            with col_sv3:
                c_p_sub1, c_p_sub2 = st.columns([1.2, 1])
                with c_p_sub1:
                    btn_p_direct = st.button("🖨️ Stampa Subito", use_container_width=True, key="btn_print_curr_bolla_dir", type="primary", help="Invia subito al dialogo di stampa del browser senza anteprima")
                with c_p_sub2:
                    btn_p_preview = st.button("👁️ Anteprima", use_container_width=True, key="btn_print_curr_bolla_prev", help="Mostra l'anteprima a video prima di stampare")
            with col_sv4:
                if existing_bolla:
                    with st.popover("🗑️ Elimina", use_container_width=True):
                        st.warning(f"Eliminare la bolla #{existing_bolla['id']} per {current_sid}?")
                        if st.button("Conferma", type="primary", use_container_width=True, key="btn_del_curr_bolla"):
                            delete_bolla(existing_bolla["id"])
                            st.session_state["flash_bolle_msg"] = f"🗑️ Bolla #{existing_bolla['id']} eliminata con successo."
                            st.rerun()

            if btn_p_direct or btn_p_preview:
                is_direct = bool(btn_p_direct)
                computed_stringa_p = format_intershops_string(inter_rows_data) if inter_rows_data else ""
                single_b_payload = {
                    "id": existing_bolla.get("id", 1) if existing_bolla else "PROVVISORIA",
                    "data": str(form_data_carico),
                    "data_consegna": str(form_data_cons),
                    "id_store": current_sid,
                    "punto_vendita": form_pv,
                    "store_name": sel_store_str.split(" - ")[1].split(" (")[0] if " - " in sel_store_str else current_sid,
                    "tipo_cons": form_tipo_cons,
                    "vettore": form_vettore,
                    "cell_autista": "",
                    "autista": "",
                    "tipo_mezzo": form_mezzo,
                    "indirizzo_destino": form_indirizzo,
                    "sigillo": form_sigillo,
                    "colli_abbigl": int(c_abb),
                    "colli_calzat": int(c_calz),
                    "colli_ecom": int(c_eco),
                    "colli_others": int(c_oth),
                    "colli_vario": int(c_var),
                    "colli_cont": 0,
                    "colli_mat_vario": 0,
                    "colli_dann": 0,
                    "colli_non_conf": 0,
                    "anomalie_scarico": "",
                    "note": form_note,
                    "prev_abbigl": p_abb,
                    "prev_calzat": p_calz,
                    "prev_ecom": p_eco,
                    "prev_others": p_oth,
                    "prev_totale": p_tot,
                    "stringa": computed_stringa_p,
                    "intershops_list": inter_rows_data,
                    "spuntato": existing_bolla.get("spuntato", 0) if existing_bolla else 1,
                }
                st.session_state["print_html"] = render_bolla_printable_html([single_b_payload], title=f"Bolla Store {current_sid} ({form_tipo_cons}) - {format_date_it(str(form_data_cons))}", auto_print=is_direct)
                st.session_state["print_title"] = f"Bolla_{current_sid}_{form_data_cons}_{form_tipo_cons}"
                st.session_state["print_active_tab"] = "form"
                st.session_state["print_is_direct"] = is_direct
                st.rerun()

            if "print_html" in st.session_state and st.session_state.get("print_active_tab") == "form":
                is_dir_f = st.session_state.get("print_is_direct", False)
                if is_dir_f:
                    st.components.v1.html(st.session_state["print_html"], height=0, width=0)
                    st.success(f"🖨️ **Stampa Diretta Avviata per Store {current_sid}!** Il dialogo di stampa del browser è attivo.")
                    cpd1, cpd2 = st.columns([3, 1])
                    with cpd1:
                        st.download_button(
                            "💾 Scarica File Stampa (.html)",
                            data=st.session_state["print_html"].encode("utf-8"),
                            file_name=f"{st.session_state.get('print_title', 'Bolla')}.html",
                            mime="text/html",
                            use_container_width=True,
                            key="dl_btn_single_bolla_dir_form"
                        )
                    with cpd2:
                        if st.button("Chiudi", key="btn_close_p_dir_f", use_container_width=True):
                            del st.session_state["print_html"]
                            st.session_state.pop("print_active_tab", None)
                            st.session_state.pop("print_is_direct", None)
                            st.rerun()
                else:
                    with st.expander(f"👁️ Anteprima Stampa Bolla Store {current_sid} ({form_tipo_cons})", expanded=True):
                        cpf1, cpf2 = st.columns([2, 1])
                        with cpf1:
                            st.download_button(
                                "💾 Scarica File Stampa (.html)",
                                data=st.session_state["print_html"].encode("utf-8"),
                                file_name=f"{st.session_state.get('print_title', 'Bolla')}.html",
                                mime="text/html",
                                type="primary",
                                use_container_width=True,
                                key="dl_btn_single_bolla_form"
                            )
                        with cpf2:
                            if st.button("❌ Chiudi Anteprima", key="btn_close_p_form", use_container_width=True):
                                del st.session_state["print_html"]
                                st.session_state.pop("print_active_tab", None)
                                st.session_state.pop("print_is_direct", None)
                                st.rerun()
                        st.components.v1.html(st.session_state["print_html"], height=520, scrolling=True)


            if save_clicked or save_next_clicked:
                computed_stringa = format_intershops_string(inter_rows_data) if inter_rows_data else ""
                bolla_save_payload = {
                    "id": existing_bolla.get("id") if existing_bolla else None,
                    "data": str(form_data_carico),
                    "data_consegna": str(form_data_cons),
                    "id_store": current_sid,
                    "punto_vendita": form_pv,
                    "store_name": curr_meta.get("store_name") or (existing_bolla.get("store_name") if existing_bolla else "") or "",
                    "tipo_cons": form_tipo_cons,
                    "vettore": form_vettore,
                    "cell_autista": "",
                    "autista": "",
                    "tipo_mezzo": form_mezzo,
                    "indirizzo_destino": form_indirizzo,
                    "sigillo": form_sigillo,
                    "colli_abbigl": int(c_abb),
                    "colli_calzat": int(c_calz),
                    "colli_ecom": int(c_eco),
                    "colli_others": int(c_oth),
                    "colli_vario": int(c_var),
                    "colli_cont": 0,
                    "colli_mat_vario": 0,
                    "colli_dann": 0,
                    "colli_non_conf": 0,
                    "anomalie_scarico": "",
                    "note": form_note,
                    "prev_abbigl": p_abb,
                    "prev_calzat": p_calz,
                    "prev_ecom": p_eco,
                    "prev_others": p_oth,
                    "prev_totale": p_tot,
                    "intershops_list": inter_rows_data,
                    "stringa": computed_stringa,
                    "spuntato": 1,
                }
                new_id = save_or_update_bolla(bolla_save_payload)
                if save_next_clicked and store_choices:
                    try:
                        curr_idx = store_choices.index(sel_store_str)
                        if curr_idx + 1 < len(store_choices):
                            st.session_state["_next_store_override"] = store_choices[curr_idx + 1]
                    except Exception:
                        pass
                    st.session_state["_scroll_to_top"] = True
                elif save_clicked:
                    st.session_state["_scroll_to_top"] = True
                act_word = "aggiornata" if existing_bolla else "salvata"
                st.session_state["flash_bolle_msg"] = f"🎉 Bolla #{new_id} per Store **{current_sid}** {act_word} con successo!"
                st.rerun()

        # --------------------------------------------------------------------------
    # SOTTO-SCHEDA 2: ELENCO, FILTRI & STAMPA
    # --------------------------------------------------------------------------
    with tab_b_list:
        store_giro_map = {}
        all_giri_list = []
        if not df_stores_side.empty:
            store_giro_map = df_stores_side.set_index("store_id")["giro"].fillna("").to_dict()
            all_giri_list = sorted([g for g in df_stores_side["giro"].dropna().unique() if str(g).strip()], key=_natural_giro_key)

        f_c1, f_c2, f_c3 = st.columns([1.2, 1.4, 1.2])
        with f_c1:
            f_giro = st.selectbox("Filtra Giro", ["TUTTI"] + all_giri_list, key="bolle_f_giro")
        with f_c2:
            f_carrier = st.selectbox("Filtra Vettore", ["TUTTI"] + get_all_carriers(), key="bolle_f_carrier")
        with f_c3:
            f_tipo = st.selectbox("Tipo Consegna", ["TUTTI", "STD", "DOPPIA"], key="bolle_f_tipo")

        df_bolle = get_bolle(
            data_consegna=target_date,
            vettore=f_carrier if f_carrier != "TUTTI" else None,
            tipo_cons=f_tipo if f_tipo != "TUTTI" else None,
        )

        if not df_bolle.empty:
            df_bolle["giro"] = df_bolle["id_store"].astype(str).map(lambda s: store_giro_map.get(s, ""))
            if f_giro != "TUTTI":
                df_bolle = df_bolle[df_bolle["giro"] == f_giro].copy()

        # Omnibox Negozi (identico alla Vista Semplice: ricerca fuzzy per codice, insegna o centro)
        _, full_list_names_lookup = _build_unified_stores_lookup(df_stores_side, df_bolle)
        full_store_options: Dict[int, str] = {}
        if not df_bolle.empty:
            for _, brow in df_bolle.iterrows():
                bid_f = int(brow["id"])
                sid_f = str(brow["id_store"]).strip()
                sname_f = _format_store_display(sid_f, brow, full_list_names_lookup)
                t_c_f = "/9 DOPPIA" if str(brow.get("tipo_cons", "")).upper() == "DOPPIA" else "/0 STD"
                g_lbl_f = str(brow.get("giro", "")) or "—"
                tot_c_f = int(round(float(brow.get("TOT_COLLI", 0) or 0)))
                full_store_options[bid_f] = f"{sid_f} — {sname_f} [{g_lbl_f} • {t_c_f}] ({tot_c_f} colli)"

        full_omni_key = f"bolle_full_omnibox_multi_{target_date}_{f_giro}_{f_carrier}_{f_tipo}"
        if full_omni_key in st.session_state and isinstance(st.session_state[full_omni_key], list):
            st.session_state[full_omni_key] = [int(x) for x in st.session_state[full_omni_key] if int(x) in full_store_options]

        selected_full_bids = st.multiselect(
            "🔍 Omnibox Negozi (Digita codice es. 3534, insegna o centro • Lascia vuoto per TUTTI i negozi del filtro)",
            options=list(full_store_options.keys()),
            default=[],
            format_func=lambda bid: full_store_options.get(bid, str(bid)),
            filter_mode="contains",
            placeholder=f"Tutti i {len(full_store_options)} negozi selezionati automaticamente...",
            key=full_omni_key,
        )
        if selected_full_bids and not df_bolle.empty:
            df_bolle = df_bolle[df_bolle["id"].isin(selected_full_bids)].copy()

        # Metriche rapide sulla selezione
        tot_colli_b = int((
            df_bolle["colli_abbigl"] + df_bolle["colli_calzat"] +
            df_bolle["colli_ecom"] + df_bolle["colli_others"] + df_bolle["colli_vario"]
        ).sum()) if not df_bolle.empty else 0

        mk1, mk2, mk3, mk4, mk5 = st.columns(5)
        mk1.metric("Bolle Visualizzate", len(df_bolle))
        mk2.metric("Colli Totali", format_number_it(tot_colli_b, 0))
        mk3.metric("Abbigliamento", format_number_it(int(df_bolle["colli_abbigl"].sum()) if not df_bolle.empty else 0, 0))
        mk4.metric("Calzature", format_number_it(int(df_bolle["colli_calzat"].sum()) if not df_bolle.empty else 0, 0))
        mk5.metric("Altri + E-Com", format_number_it(int(df_bolle["colli_others"].sum() + df_bolle["colli_ecom"].sum()) if not df_bolle.empty else 0, 0))

        # Opzione Stampa Diretta vs Anteprima
        curr_full_printer_ip = get_direct_printer_ip()
        p_mode_c1, p_mode_c2 = st.columns([3.5, 1.5])
        with p_mode_c1:
            print_direct_mode = st.toggle(f"⚡ Stampa Diretta (invia subito alla stampante/dialogo browser saltando l'anteprima — IP: {curr_full_printer_ip})", value=True, key="tog_b_print_dir")
        with p_mode_c2:
            with st.popover(f"🖨️ IP Stampante ({curr_full_printer_ip})", use_container_width=True):
                st.caption(f"Stampante di rete in diretta configurata: **`{curr_full_printer_ip}`** (`http://{curr_full_printer_ip}`)")
                new_full_prn_ip = st.text_input(
                    "Indirizzo IP Stampante di Rete",
                    value=curr_full_printer_ip,
                    placeholder="es. 10.0.1.220",
                    key="full_bolle_printer_ip_in",
                )
                if st.button("💾 Salva IP Stampante", type="primary", use_container_width=True, key="full_bolle_save_printer_ip_btn"):
                    try:
                        saved_full_ip = set_direct_printer_ip(new_full_prn_ip)
                        st.toast(f"✅ IP Stampante salvato e sincronizzato: {saved_full_ip}", icon="🖨️")
                        st.rerun()
                    except ValueError as ve:
                        st.error(str(ve))

        # Dividi Consegna in 2 / 3 / 4 Furgoni (condiviso con Vista Semplice Magazzino)
        full_split_records_by_bid = render_split_consegna_panel(
            df_to_print=df_bolle,
            store_options=full_store_options,
            selected_bolla_ids=selected_full_bids,
            names_lookup=full_list_names_lookup,
            target_date=str(target_date),
            scope_key=f"full_{f_giro}",
            sigillo_default="",
            print_html_session_key="print_html",
            print_title_session_key="print_title",
            extra_print_session_state={
                "print_active_tab": "list",
                "print_is_direct": print_direct_mode,
            },
            auto_print=print_direct_mode,
            trigger_rerun_on_print=True,
        )

        def _expand_full_bolle_with_splits(df_sub: pd.DataFrame) -> list:
            expanded = []
            for _, r_sub in df_sub.iterrows():
                r_bid = int(r_sub["id"])
                if r_bid in full_split_records_by_bid:
                    expanded.extend(full_split_records_by_bid[r_bid])
                else:
                    expanded.append(r_sub.to_dict())
            return expanded

        # Barra Pulsanti Stampa & Export (Organizzata su 2 righe spaziose)
        # Riga 1: Azioni di Stampa
        b_act1, b_act2, b_act3, b_act4 = st.columns([1.2, 1.2, 1.4, 1.4])
        with b_act1:
            if st.button("🖨️ Stampa STD (/0)", type="primary", use_container_width=True):
                df_std = df_bolle[df_bolle["tipo_cons"] == "STD"] if not df_bolle.empty else pd.DataFrame()
                if not df_std.empty:
                    st.session_state["print_html"] = render_bolla_printable_html(_expand_full_bolle_with_splits(df_std), title=f"Bolle STD - {format_date_it(target_date)}", auto_print=print_direct_mode)
                    st.session_state["print_title"] = f"Bolle_STD_{target_date}"
                    st.session_state["print_active_tab"] = "list"
                    st.session_state["print_is_direct"] = print_direct_mode
                    st.rerun()
                else:
                    st.warning("Nessuna bolla STD nella selezione.")
        with b_act2:
            if st.button("🖨️ Stampa DOPPIA (/9)", use_container_width=True):
                df_dop = df_bolle[df_bolle["tipo_cons"] == "DOPPIA"] if not df_bolle.empty else pd.DataFrame()
                if not df_dop.empty:
                    st.session_state["print_html"] = render_bolla_printable_html(_expand_full_bolle_with_splits(df_dop), title=f"Bolle DOPPIA (/9) - {format_date_it(target_date)}", auto_print=print_direct_mode)
                    st.session_state["print_title"] = f"Bolle_DOPPIA_{target_date}"
                    st.session_state["print_active_tab"] = "list"
                    st.session_state["print_is_direct"] = print_direct_mode
                    st.rerun()
                else:
                    st.warning("Nessuna bolla DOPPIA nella selezione.")
        with b_act3:
            is_filt = (f_giro != "TUTTI" or f_tipo != "TUTTI" or f_carrier != "TUTTI" or bool(selected_full_bids))
            lbl_print = f"🖨️ Stampa Selezione ({len(df_bolle)})" if is_filt else f"🖨️ Stampa Tutte ({len(df_bolle)})"
            if st.button(lbl_print, use_container_width=True):
                if not df_bolle.empty:
                    st.session_state["print_html"] = render_bolla_printable_html(_expand_full_bolle_with_splits(df_bolle), title=f"Bolle Consegna - {format_date_it(target_date)}", auto_print=print_direct_mode)
                    st.session_state["print_title"] = f"Bolle_{target_date}"
                    st.session_state["print_active_tab"] = "list"
                    st.session_state["print_is_direct"] = print_direct_mode
                    st.rerun()
                else:
                    st.warning("Nessuna bolla da stampare.")
        with b_act4:
            with st.popover("🖨️ Stampa Singola Bolla...", use_container_width=True):
                if not df_bolle.empty:
                    store_opts = []
                    store_opt_map = {}
                    for _, r_b in df_bolle.iterrows():
                        sid_o = str(r_b["id_store"]).strip()
                        sname_o = str(r_b.get("store_name", "")).strip() or sid_o
                        t_o = str(r_b.get("tipo_cons", "STD")).strip()
                        tot_o = int(round(float(r_b.get("TOT_COLLI", 0) or 0)))
                        lbl_opt = f"Store {sid_o} - {sname_o} ({t_o}) — {tot_o} colli [#{r_b['id']}]"
                        store_opts.append(lbl_opt)
                        store_opt_map[lbl_opt] = r_b.to_dict()
                    sel_b_single = st.selectbox("Seleziona Bolla da Stampare:", store_opts, key="sel_print_single_b")
                    if st.button("🖨️ Genera Stampa Singola", type="primary", use_container_width=True, key="btn_exec_print_single"):
                        chosen_dict = store_opt_map.get(sel_b_single)
                        if chosen_dict:
                            sid_chosen = str(chosen_dict["id_store"]).strip()
                            st.session_state["print_html"] = render_bolla_printable_html([chosen_dict], title=f"Bolla Store {sid_chosen} - {format_date_it(target_date)}", auto_print=print_direct_mode)
                            st.session_state["print_title"] = f"Bolla_{sid_chosen}_{target_date}_{chosen_dict.get('tipo_cons', 'STD')}"
                            st.session_state["print_active_tab"] = "list"
                            st.session_state["print_is_direct"] = print_direct_mode
                            st.rerun()
                else:
                    st.info("Nessuna bolla disponibile nella selezione.")

        # Riga 2: Esportazioni Dati & Gestione Bolle
        st.markdown("<div style='height: 4px;'></div>", unsafe_allow_html=True)
        b_exp1, b_exp2, b_exp3 = st.columns([1.3, 2.2, 1.1])
        with b_exp1:
            if not df_bolle.empty:
                excel_bytes = export_bolle_excel(df_bolle, target_date)
                st.download_button(
                    "📊 Esporta Riepilogo Excel (.xlsx)",
                    data=excel_bytes,
                    file_name=f"Riepilogo_Bolle_{target_date}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )
            else:
                st.button("📊 Esporta Excel (N.D.)", disabled=True, use_container_width=True)
        with b_exp2:
            if not df_bolle.empty:
                c_b_dl, c_b_ftp = st.columns([1, 1.2])
                with c_b_dl:
                    from src.tms_xml_exporter import create_tms_xml_zip_bytes_from_bolle
                    zip_tms_bytes = create_tms_xml_zip_bytes_from_bolle(target_date)
                    st.download_button(
                        "📦 Download XML (.ZIP)",
                        data=zip_tms_bytes,
                        file_name=f"TMS_XML_Bolle_Massivo_{target_date}.zip",
                        mime="application/zip",
                        use_container_width=True,
                        help="Scarica archivio ZIP con tutti i file XML standard TrasportoEntrataOrdini_1_00 differenziati per Barra 0 (B0) e Barra 9 (B9)",
                        key="dl_btn_bolle_tms_xml"
                    )
                with c_b_ftp:
                    if st.button("🚀 Upload FTP TMS (1-Click)", type="primary", use_container_width=True, key=f"btn_ftp_bolle_{target_date}", help="Invia tutti i file XML non compressi al server FTP aziendale servizi.lacchi.com:2121 in /IMPORT_SGA/RICEZIONE_ORDINI/ZARA"):
                        with st.spinner("🚀 Generazione e caricamento XML su FTP in corso..."):
                            from src.ftp_uploader import upload_tms_xml_from_bolle
                            res_b = upload_tms_xml_from_bolle(target_date)
                            if res_b["status"] == "ok":
                                st.success(f"🎉 **{res_b['uploaded_count']} / {res_b['total_count']}** file XML caricati con successo su FTP!\n\n**Server**: `{res_b['host']}:{res_b['port']}` | **Cartella**: `{res_b['remote_dir']}`")
                            elif res_b["status"] == "partial":
                                st.warning(f"⚠️ Caricati {res_b['uploaded_count']} su {res_b['total_count']} file XML.")
                            else:
                                st.error(f"❌ Errore FTP: {res_b['message']}")
            else:
                st.button("📦 XML TMS (N.D.)", disabled=True, use_container_width=True)
        with b_exp3:
            if has_perm("can_delete_bolle"):
                with st.popover("🗑️ Svota Bolle", use_container_width=True):
                    st.warning(f"Eliminare tutte le bolle del **{format_date_it(target_date)}**?")
                    if st.button("Conferma Eliminazione", type="primary", use_container_width=True, key="btn_del_bolle_dt"):
                        with st.spinner(f"🗑️ Eliminazione bolle del {format_date_it(target_date)} in corso..."):
                            n_d = delete_bolle_by_date(target_date)
                            st.success(f"Eliminate {n_d} bolle.")
                            st.rerun()

        # Pannello di Stampa se attivo
        if "print_html" in st.session_state and st.session_state.get("print_active_tab", "list") == "list":
            if st.session_state.get("print_is_direct", False):
                st.components.v1.html(st.session_state["print_html"], height=0, width=0)
                st.success("🖨️ **Stampa Diretta Avviata!** Il dialogo di stampa del browser è attivo.")
                cp_d1, cp_d2 = st.columns([3, 1])
                with cp_d1:
                    st.download_button(
                        "💾 Scarica File Stampa (.html)",
                        data=st.session_state["print_html"].encode("utf-8"),
                        file_name=f"{st.session_state.get('print_title', 'Bolle')}.html",
                        mime="text/html",
                        use_container_width=True,
                        key="dl_btn_bolle_dir_list"
                    )
                with cp_d2:
                    if st.button("Chiudi", key="btn_close_dir_l", use_container_width=True):
                        del st.session_state["print_html"]
                        st.session_state.pop("print_active_tab", None)
                        st.session_state.pop("print_is_direct", None)
                        st.rerun()
            else:
                with st.expander("👁️ Anteprima Documento Pronto per la Stampa", expanded=True):
                    cp1, cp2 = st.columns([2, 1])
                    with cp1:
                        st.download_button(
                            "💾 Scarica File Stampa (.html)",
                            data=st.session_state["print_html"].encode("utf-8"),
                            file_name=f"{st.session_state.get('print_title', 'Bolle')}.html",
                            mime="text/html",
                            type="primary",
                            use_container_width=True,
                        )
                    with cp2:
                        if st.button("❌ Chiudi Anteprima Stampa", key="btn_close_p_list", use_container_width=True):
                            del st.session_state["print_html"]
                            st.session_state.pop("print_active_tab", None)
                            st.session_state.pop("print_is_direct", None)
                            st.rerun()
                    st.components.v1.html(st.session_state["print_html"], height=520, scrolling=True)

        # Tabella Bolle
        if df_bolle.empty:
            st.info(f"Nessuna bolla presente per il **{format_date_it(target_date)}**. Clicca su **⚡ Genera Bolle da Previsione** in alto a destra per crearle in automatico!")
        else:
            df_b_disp = df_bolle.copy()
            df_b_disp["TOT_COLLI"] = (
                df_b_disp["colli_abbigl"] + df_b_disp["colli_calzat"] +
                df_b_disp["colli_ecom"] + df_b_disp["colli_others"] + df_b_disp["colli_vario"]
            )
            # Format quantities as clean integers
            for col_n in ["TOT_COLLI", "colli_abbigl", "colli_calzat", "colli_others", "colli_ecom", "colli_vario", "colli_cont", "colli_mat_vario", "colli_dann", "colli_non_conf"]:
                if col_n in df_b_disp.columns:
                    df_b_disp[col_n] = df_b_disp[col_n].fillna(0).round().astype(int)

            def _calc_stato_spunta_lbl(row):
                is_sp = int(row.get("spuntato", 0) or 0) == 1
                if not is_sp:
                    return "⏳ Da Confermare"
                eff = int(round(float(row.get("TOT_COLLI", 0) or 0)))
                prev = int(round(float(row.get("prev_totale", 0) or 0)))
                diff = eff - prev
                if diff == 0:
                    return "🟢 Conforme"
                elif diff > 0:
                    return f"🟡 Eccedenza (+{diff})"
                else:
                    return f"🔴 Mancanza ({diff})"

            df_b_disp["stato_spunta"] = df_b_disp.apply(_calc_stato_spunta_lbl, axis=1)

            cols_map = {
                "giro": "Giro",
                "id_store": "Store ID",
                "punto_vendita": "Insegna",
                "store_name": "Punto Vendita",
                "tipo_cons": "Tipo",
                "stato_spunta": "Stato Spunta",
                "TOT_COLLI": "Tot. Colli",
                "colli_abbigl": "Abbigliamento",
                "colli_calzat": "Calzature",
                "colli_others": "Altri",
                "colli_ecom": "E-Com",
                "vettore": "Vettore",
                "tipo_mezzo": "Mezzo",
                "sigillo": "Sigillo",
                "stringa": "Intershops / Note"
            }
            cols_avail = [c for c in cols_map.keys() if c in df_b_disp.columns]
            df_show = df_b_disp[cols_avail].rename(columns=cols_map)
            st.dataframe(
                df_show,
                use_container_width=True,
                height=420,
                column_config={
                    "Tot. Colli": st.column_config.NumberColumn(format="%d"),
                    "Abbigliamento": st.column_config.NumberColumn(format="%d"),
                    "Calzature": st.column_config.NumberColumn(format="%d"),
                    "Altri": st.column_config.NumberColumn(format="%d"),
                    "E-Com": st.column_config.NumberColumn(format="%d"),
                }
            )

            # Tool di eliminazione rapida singola bolla
            if has_perm("can_delete_bolle"):
                with st.expander("🗑️ Elimina Singola Bolla da questa Data"):
                    ed_c1, ed_c2 = st.columns([3, 1])
                    with ed_c1:
                        bolla_choices = {
                            int(r["id"]): f"ID #{int(r['id'])} — Negozio {r.get('id_store', '')} ({r.get('punto_vendita', '')} - {r.get('tipo_cons', 'STD')}) — Tot: {int(round(r.get('TOT_COLLI', 0)))} colli"
                            for _, r in df_b_disp.iterrows() if "id" in r and pd.notna(r["id"])
                        }
                        selected_bolla_to_del = st.selectbox(
                            "Seleziona Bolla da Eliminare:",
                            options=list(bolla_choices.keys()),
                            format_func=lambda bid: bolla_choices.get(bid, str(bid)),
                            key="sb_del_single_bolla"
                        )
                    with ed_c2:
                        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                        if st.button("🗑️ Elimina Questa Bolla", type="primary", use_container_width=True, key="btn_del_single_bolla"):
                            if selected_bolla_to_del:
                                delete_bolla(selected_bolla_to_del)
                                st.success(f"Bolla #{selected_bolla_to_del} eliminata con successo.")
                                st.rerun()


    # ==============================================================================
    # PAGE 3: CONSUNTIVO & PLANNER INDITEX (CONFRONTO PREVISIONE VS BOLLE REALI)
    # ==============================================================================

# ==============================================================================
# PAGE: SPUNTA BANCHINA & CONTEGGIO MERCI (MOBILE TOUCHSCREEN)
# ==============================================================================
elif "Spunta Banchina" in menu:
    if not st.session_state.get("mob_use_classic_spunta", False):
        render_mobile_two_buttons_view(
            runs_side=runs_side,
            df_stores_side=df_stores_side,
            allow_classic_toggle=True,
        )
        st.stop()

    c_sp_hdr, c_sp_back = st.columns([3, 1.2])
    with c_sp_hdr:
        st.markdown('<div class="main-header">📱 Spunta Banchina & Conteggio Merci (Vista Completa)</div>', unsafe_allow_html=True)
    with c_sp_back:
        if st.button("📱 Vista Rapida 2 Tasti", type="primary", use_container_width=True, key="btn_back_to_2btn_mob"):
            st.session_state["mob_use_classic_spunta"] = False
            st.rerun()
    st.markdown('<div class="sub-header">Interfaccia touch per smartphone & banchina: seleziona il punto vendita, confronta il dato previsionale e inserisci le quantità contate allo scarico.</div>', unsafe_allow_html=True)

    all_b_dates = get_bolle_dates()
    if not all_b_dates:
        st.info("ℹ️ Nessuna bolla di consegna registrata in archivio. Genera prima le bolle dalla Previsione Arrivi.")
    else:
        # 1. Filtri Rapidi di Testata Mobile
        c_mob1, c_mob2, c_mob3 = st.columns([1.5, 1.5, 1.2])
        with c_mob1:
            sel_spunta_dt = st.selectbox(
                "📅 Data di Consegna",
                all_b_dates,
                format_func=lambda d: f"{format_date_it(d)} ({d})",
                key="mob_spunta_date"
            )
        
        df_b_date = get_bolle(data_consegna=sel_spunta_dt)
        all_giri_mob = ["TUTTI"]
        s_map = {}
        cc_map = {}
        prov_map = {}
        if not df_stores_side.empty:
            s_map = df_stores_side.set_index("store_id")["giro"].dropna().to_dict()
            if "cc" in df_stores_side.columns:
                cc_map = df_stores_side.set_index("store_id")["cc"].fillna("").to_dict()
            if "provincia" in df_stores_side.columns:
                prov_map = df_stores_side.set_index("store_id")["provincia"].fillna("").to_dict()

        def _resolve_giro(sid):
            sid_s = str(sid).strip()
            base_s = sid_s[:-1] if sid_s.endswith("B") else sid_s
            return str(s_map.get(sid_s) or s_map.get(base_s) or "DA ASSEGNARE").strip()

        def _resolve_centro_loc(sid, sname=""):
            sid_s = str(sid).strip()
            base_s = sid_s[:-1] if sid_s.endswith("B") else sid_s
            raw_cc = str(cc_map.get(sid_s) or cc_map.get(base_s) or "").strip()
            prov_val = str(prov_map.get(sid_s) or prov_map.get(base_s) or "").strip()
            if raw_cc and raw_cc.upper() not in ("-", "—", "NONE", "NAN", ""):
                return f"{raw_cc} ({prov_val})" if prov_val and prov_val not in raw_cc else raw_cc
            return f"{sname} ({prov_val})" if prov_val else str(sname)

        if not df_b_date.empty:
            df_b_date["giro"] = df_b_date["id_store"].map(_resolve_giro)
            df_b_date["centro_loc"] = df_b_date.apply(lambda r: _resolve_centro_loc(r["id_store"], r.get("store_name", "")), axis=1)
            g_uniq = sorted([g for g in df_b_date["giro"].unique() if str(g).strip() and str(g).strip() != "DA ASSEGNARE"])
            if any(g == "DA ASSEGNARE" for g in df_b_date["giro"]):
                g_uniq.append("DA ASSEGNARE")
            all_giri_mob += g_uniq

        with c_mob2:
            sel_giro_mob = st.selectbox("🚛 Filtro Giro", all_giri_mob, key="mob_spunta_giro")

        if sel_giro_mob != "TUTTI":
            df_b_date = df_b_date[df_b_date["giro"] == sel_giro_mob]

        with c_mob3:
            st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            spuntati_cnt = int((df_b_date.get("spuntato", pd.Series(0, index=df_b_date.index)).fillna(0) == 1).sum()) if not df_b_date.empty else 0
            tot_b_cnt = len(df_b_date)
            st.caption(f"Avanzamento: **{spuntati_cnt} / {tot_b_cnt}** spuntati")

        # Quadratura Telemetrica Live Barra 0 vs Barra 9 (Previsione vs Spunta)
        df_b_quad = get_bolle(data_consegna=sel_spunta_dt)
        if not df_b_quad.empty:
            if "TOT_COLLI" not in df_b_quad.columns:
                colli_cols = [c for c in ["colli_abbigl", "colli_calzat", "colli_ecom", "colli_others", "colli_vario", "colli_cont", "colli_mat_vario"] if c in df_b_quad.columns]
                df_b_quad["TOT_COLLI"] = df_b_quad[colli_cols].fillna(0).sum(axis=1) if colli_cols else 0.0
            if "prev_totale" not in df_b_quad.columns:
                df_b_quad["prev_totale"] = 0.0
            if "spuntato" not in df_b_quad.columns:
                df_b_quad["spuntato"] = 0

            b0_sub = df_b_quad[df_b_quad["tipo_cons"] == "STD"]
            b9_sub = df_b_quad[df_b_quad["tipo_cons"] == "DOPPIA"]

            b0_eff = int(round(float(b0_sub["TOT_COLLI"].sum()))) if (not b0_sub.empty and "TOT_COLLI" in b0_sub.columns) else 0
            b0_prev = int(round(float(b0_sub["prev_totale"].sum()))) if (not b0_sub.empty and "prev_totale" in b0_sub.columns) else 0
            b0_delta = b0_eff - b0_prev
            b0_sp_ok = int((b0_sub["spuntato"].fillna(0) == 1).sum()) if (not b0_sub.empty and "spuntato" in b0_sub.columns) else 0
            b0_n_tot = len(b0_sub)

            b9_eff = int(round(float(b9_sub["TOT_COLLI"].sum()))) if (not b9_sub.empty and "TOT_COLLI" in b9_sub.columns) else 0
            b9_prev = int(round(float(b9_sub["prev_totale"].sum()))) if (not b9_sub.empty and "prev_totale" in b9_sub.columns) else 0
            b9_delta = b9_eff - b9_prev
            b9_sp_ok = int((b9_sub["spuntato"].fillna(0) == 1).sum()) if (not b9_sub.empty and "spuntato" in b9_sub.columns) else 0
            b9_n_tot = len(b9_sub)

            t_eff = b0_eff + b9_eff
            t_prev = b0_prev + b9_prev
            t_delta = t_eff - t_prev
            t_sp_ok = b0_sp_ok + b9_sp_ok
            t_n_tot = b0_n_tot + b9_n_tot

            b0_sign = "+" if b0_delta > 0 else ""
            b9_sign = "+" if b9_delta > 0 else ""
            t_sign = "+" if t_delta > 0 else ""
            b0_col = "#15803D" if b0_delta >= 0 else "#DC2626"
            b9_col = "#15803D" if b9_delta >= 0 else "#DC2626"
            t_col = "#15803D" if t_delta >= 0 else "#DC2626"

            html_b0 = ""
            if b0_n_tot > 0 or b9_n_tot == 0:
                html_b0 = f"""<div style="background: #F0FDF4; border: 1px solid #86EFAC; border-radius: 8px; padding: 8px 12px;"><div style="display: flex; justify-content: space-between; align-items: center;"><span style="font-size: 11px; font-weight: 800; color: #166534;">🚚 BARRA 0 (Standard)</span><span style="font-size: 10px; font-weight: 700; background: #DCFCE7; color: #15803D; padding: 1px 6px; border-radius: 8px;">{b0_sp_ok}/{b0_n_tot} ok</span></div><div style="font-size: 19px; font-weight: 800; color: #14532D; margin-top: 3px;">{format_number_it(b0_eff, 0)} <span style="font-size: 11.5px; font-weight: 600;">colli</span></div><div style="font-size: 10.5px; color: #166534; margin-top: 2px; display: flex; justify-content: space-between;"><span>Prev: <strong>{format_number_it(b0_prev, 0)}</strong></span><span style="font-weight: 700; color: {b0_col};">Delta: {b0_sign}{b0_delta}</span></div></div>"""

            html_b9 = ""
            if b9_n_tot > 0:
                html_b9 = f"""<div style="background: #FEF3C7; border: 1px solid #FCD34D; border-radius: 8px; padding: 8px 12px;"><div style="display: flex; justify-content: space-between; align-items: center;"><span style="font-size: 11px; font-weight: 800; color: #92400E;">🔁 BARRA 9 (2ª Uscita)</span><span style="font-size: 10px; font-weight: 700; background: #FDE68A; color: #B45309; padding: 1px 6px; border-radius: 8px;">{b9_sp_ok}/{b9_n_tot} ok</span></div><div style="font-size: 19px; font-weight: 800; color: #78350F; margin-top: 3px;">{format_number_it(b9_eff, 0)} <span style="font-size: 11.5px; font-weight: 600;">colli</span></div><div style="font-size: 10.5px; color: #92400E; margin-top: 2px; display: flex; justify-content: space-between;"><span>Prev: <strong>{format_number_it(b9_prev, 0)}</strong></span><span style="font-weight: 700; color: {b9_col};">Delta: {b9_sign}{b9_delta}</span></div></div>"""

            html_tot = f"""<div style="background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 8px; padding: 8px 12px;"><div style="display: flex; justify-content: space-between; align-items: center;"><span style="font-size: 11px; font-weight: 800; color: #1E293B;">📦 TOTALE CONSEGNA OGGI</span><span style="font-size: 10px; font-weight: 700; background: #E2E8F0; color: #475569; padding: 1px 6px; border-radius: 8px;">{t_sp_ok}/{t_n_tot} confermati</span></div><div style="font-size: 19px; font-weight: 800; color: #0F172A; margin-top: 3px;">{format_number_it(t_eff, 0)} <span style="font-size: 11.5px; font-weight: 600;">colli</span></div><div style="font-size: 10.5px; color: #475569; margin-top: 2px; display: flex; justify-content: space-between;"><span>Prev: <strong>{format_number_it(t_prev, 0)}</strong></span><span style="font-weight: 800; color: {t_col};">Delta: {t_sign}{t_delta}</span></div></div>"""

            st.markdown(f"""<div class="modern-card" style="padding: 12px 16px; margin-bottom: 14px; background: #FFFFFF; border: 1.5px solid #CBD5E1; border-radius: 10px; box-shadow: 0 2px 6px rgba(0,0,0,0.03);"><div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; flex-wrap: wrap; gap: 6px;"><span style="font-size: 12px; font-weight: 800; color: #0F172A; text-transform: uppercase;">📊 QUADRATURA LIVE SPUNTA — {format_date_it(sel_spunta_dt)}</span><span style="font-size: 11px; font-weight: 700; color: #475569;">Stato Conteggio: <strong style="color: #0284C7;">{t_sp_ok} / {t_n_tot} Negozi Confermati</strong></span></div><div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px;">{html_b0}{html_b9}{html_tot}</div></div>""", unsafe_allow_html=True)

        if df_b_date.empty:
            st.warning(f"Nessuna bolla trovata per la data {format_date_it(sel_spunta_dt)} nel giro selezionato.")
        else:
            # Opzioni di selezione negozio
            b_options = {}
            for _, r in df_b_date.iterrows():
                bid = int(r["id"])
                sid = str(r["id_store"])
                sname = str(r.get("store_name", sid))
                centro_l = str(r.get("centro_loc") or _resolve_centro_loc(sid, sname))
                tipo = str(r.get("tipo_cons", "STD"))
                tot_c = int(round(float(r.get("TOT_COLLI", 0) or 0)))
                prev_c = int(round(float(r.get("prev_totale", 0) or 0)))
                is_sp = int(r.get("spuntato", 0) or 0) == 1
                giro_st = str(r.get("giro", ""))
                
                if is_sp:
                    tag = "🟢 [SPUNTATO]"
                else:
                    tag = "⏳ [DA CONTARE]"
                b_options[bid] = f"{tag} {sid} - {sname} [{giro_st}] • {centro_l} ({tipo}) — Contati: {tot_c} | Prev: {prev_c}"

            b_id_list = list(b_options.keys())
            if "_next_spunta_bid" in st.session_state and st.session_state["_next_spunta_bid"] in b_id_list:
                st.session_state["mob_selected_bid"] = st.session_state.pop("_next_spunta_bid")

            if "mob_selected_bid" not in st.session_state or st.session_state["mob_selected_bid"] not in b_id_list:
                st.session_state["mob_selected_bid"] = b_id_list[0]

            sel_bid = st.session_state["mob_selected_bid"]
            curr_idx = b_id_list.index(sel_bid) if sel_bid in b_id_list else 0

            # ------------------------------------------------------------------
            # FUNZIONE SPECIFICA MOBILE: AGGIUNGI COLLI A NEGOZI GIÀ SPUNTATI
            # ------------------------------------------------------------------
            spuntati_all = df_b_date[df_b_date["spuntato"] == 1]
            if not spuntati_all.empty:
                with st.expander("➕ AGGIUNGI COLLI A NEGOZIO GIÀ SPUNTATO", expanded=False):
                    st.markdown("##### 📦 Integrazione Colli Rapida (Banchina)")
                    st.caption("Aggiungi colli extra arrivati in banchina per un negozio già spuntato senza dover ripetere il conteggio:")
                    c_ex1, c_ex2 = st.columns([1.8, 1.2])
                    with c_ex1:
                        sp_map_opts = {
                            int(r["id"]): f"🟢 {r['id_store']} - {r.get('store_name', '')} [{r.get('giro', '')}] • Attuali: {int(round(float(r.get('TOT_COLLI', 0) or 0)))} colli"
                            for _, r in spuntati_all.iterrows()
                        }
                        def_sp_idx = list(sp_map_opts.keys()).index(sel_bid) if sel_bid in sp_map_opts else 0
                        target_sp_bid = st.selectbox(
                            "Seleziona Negozio Spuntato",
                            list(sp_map_opts.keys()),
                            index=def_sp_idx,
                            format_func=lambda bid: sp_map_opts[bid],
                            key="quick_add_spuntato_bid"
                        )
                    with c_ex2:
                        target_sp_cat = st.selectbox(
                            "Categoria",
                            ["Abbigliamento", "Calzature", "E-Commerce", "Altri Bultos", "Materiale Vario"],
                            key="quick_add_spuntato_cat"
                        )

                    c_q1, c_q2, c_q3 = st.columns([1, 1.4, 1.6])
                    with c_q1:
                        add_q_num = st.number_input("+ Colli", min_value=1, max_value=999, value=1, step=1, key="quick_add_spuntato_qty")
                    with c_q2:
                        add_q_note = st.text_input("Nota (opzionale)", placeholder="es. Trovato collo extra", key="quick_add_spuntato_note")
                    with c_q3:
                        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                        if st.button("➕ AGGIUNGI COLLI", type="primary", use_container_width=True, key="btn_apply_quick_add_spuntato"):
                            cat_map_keys = {
                                "Abbigliamento": "colli_abbigl",
                                "Calzature": "colli_calzat",
                                "E-Commerce": "colli_ecom",
                                "Altri Bultos": "colli_others",
                                "Materiale Vario": "colli_vario"
                            }
                            res_add = add_colli_to_bolla_spuntata(
                                target_sp_bid,
                                add_q_num,
                                category=cat_map_keys.get(target_sp_cat, "colli_abbigl"),
                                note_reason=add_q_note
                            )
                            if res_add["status"] == "ok":
                                st.session_state["mob_selected_bid"] = target_sp_bid
                                st.session_state["flash_bolle_msg"] = f"🎉 Aggiunti +{add_q_num} colli a Store {res_add['id_store']} ({res_add['store_name']})! Nuovo totale: {res_add['new_total_colli']} colli."
                                st.session_state["_scroll_to_top"] = True
                                st.rerun()
                            else:
                                st.error(res_add["message"])

            # ------------------------------------------------------------------
            # SELETTORE TOUCH ZERO-KEYBOARD (NESSUNA TASTIERA SOFTWARE SU SMARTPHONE)
            # ------------------------------------------------------------------
            st.markdown('<div id="spunta-store-header"></div>', unsafe_allow_html=True)

            col_p, col_c, col_n = st.columns([1.1, 2.6, 1.1])
            with col_p:
                prev_dis = (curr_idx <= 0)
                if st.button("◀️ PREV", disabled=prev_dis, use_container_width=True, key="btn_touch_prev"):
                    st.session_state["mob_selected_bid"] = b_id_list[curr_idx - 1]
                    st.session_state["_scroll_to_top"] = True
                    st.rerun()

            with col_c:
                with st.popover(f"🏪 Negozio {curr_idx + 1} di {len(b_id_list)} ▾", use_container_width=True):
                    st.markdown("##### 📋 Seleziona Negozio da Spuntare (1-Tocco)")
                    st.caption("Tocca un negozio per aprirlo immediatamente senza aprire la tastiera:")
                    for cand_bid in b_id_list:
                        b_r = df_b_date[df_b_date["id"] == cand_bid].iloc[0]
                        cand_sid = str(b_r["id_store"])
                        cand_sname = str(b_r.get("store_name", cand_sid))
                        cand_centro = str(b_r.get("centro_loc") or _resolve_centro_loc(cand_sid, cand_sname))
                        cand_tot = int(round(float(b_r.get("TOT_COLLI", 0) or 0)))
                        cand_prev = int(round(float(b_r.get("prev_totale", 0) or 0)))
                        cand_done = int(b_r.get("spuntato", 0) or 0) == 1
                        cand_tipo = str(b_r.get("tipo_cons", "STD"))
                        cand_giro = str(b_r.get("giro", ""))
                        tag_icon = "🟢 [OK]" if cand_done else "⏳ [DA CONTARE]"
                        card_lbl = f"{tag_icon} {cand_sid} - {cand_sname} [{cand_giro}] • {cand_centro} ({cand_tipo}) — {cand_tot}/{cand_prev} c"
                        if st.button(card_lbl, key=f"pop_sel_{cand_bid}", use_container_width=True, type="primary" if cand_bid == sel_bid else "secondary"):
                            st.session_state["mob_selected_bid"] = cand_bid
                            st.session_state["_scroll_to_top"] = True
                            st.rerun()

            with col_n:
                next_dis = (curr_idx >= len(b_id_list) - 1)
                if st.button("NEXT ▶️", disabled=next_dis, use_container_width=True, key="btn_touch_next"):
                    st.session_state["mob_selected_bid"] = b_id_list[curr_idx + 1]
                    st.session_state["_scroll_to_top"] = True
                    st.rerun()

            b_curr = df_b_date[df_b_date["id"] == sel_bid].iloc[0].to_dict()
            curr_sid = str(b_curr.get("id_store", ""))
            curr_sname = str(b_curr.get("store_name", ""))
            curr_pv = str(b_curr.get("punto_vendita", ""))
            curr_tipo = str(b_curr.get("tipo_cons", "STD"))
            curr_mezzo = str(b_curr.get("tipo_mezzo", "—"))
            curr_vett = str(b_curr.get("vettore", "LACCHI SPA"))
            curr_ind = str(b_curr.get("indirizzo_destino", "—"))
            curr_giro = str(b_curr.get("giro", "—"))

            prev_tot_m = int(round(float(b_curr.get("prev_totale", 0) or 0)))
            prev_abb_m = int(round(float(b_curr.get("prev_abbigl", 0) or 0)))
            prev_calz_m = int(round(float(b_curr.get("prev_calzat", 0) or 0)))
            prev_eco_m = int(round(float(b_curr.get("prev_ecom", 0) or 0)))
            prev_oth_m = int(round(float(b_curr.get("prev_others", 0) or 0)))



            # Scheda Negozio Touch con Proporzioni Mobile Ottimizzate (Zero Overflow)
            curr_centro = str(b_curr.get("centro_loc") or _resolve_centro_loc(curr_sid, curr_sname))
            tipo_badge_bg = "#FEF3C7" if curr_tipo == "DOPPIA" else "#E0F2FE"
            tipo_badge_color = "#92400E" if curr_tipo == "DOPPIA" else "#0369A1"
            st.markdown(f"""
            <div style="background: #FFFFFF; border: 2.5px solid #0284C7; border-radius: 12px; padding: 14px 16px; margin-top: 6px; margin-bottom: 12px; box-shadow: 0 3px 12px rgba(2, 132, 199, 0.12); word-break: break-word; overflow-wrap: anywhere;">
                <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px;">
                    <span style="font-size: 12.5px; font-weight: 900; color: #0284C7; text-transform: uppercase; letter-spacing: 0.5px;">📍 NEGOZIO IN SPUNTA</span>
                    <div style="display: flex; flex-wrap: wrap; gap: 5px;">
                        <span style="background: #E0F2FE; color: #0369A1; font-size: 12.5px; font-weight: 800; padding: 2.5px 9px; border-radius: 9999px;">Giro {curr_giro}</span>
                        <span style="background: {tipo_badge_bg}; color: {tipo_badge_color}; font-size: 12.5px; font-weight: 800; padding: 2.5px 9px; border-radius: 9999px;">{curr_tipo}</span>
                        <span style="background: #F1F5F9; color: #334155; font-size: 12.5px; font-weight: 800; padding: 2.5px 9px; border-radius: 9999px;">{curr_pv}</span>
                    </div>
                </div>
                <div style="display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-top: 6px;">
                    <div style="font-size: 24px; font-weight: 900; color: #0F172A; letter-spacing: -0.3px; line-height: 1.15;">
                        STORE {curr_sid}
                    </div>
                    <div style="background: #F0FDF4; border: 1px solid #BBF7D0; color: #166534; font-size: 12.5px; font-weight: 800; padding: 2px 8px; border-radius: 6px;">
                        🏢 {curr_centro}
                    </div>
                </div>
                <div style="font-size: 17px; font-weight: 800; color: #1E293B; margin-top: 3px; line-height: 1.25;">
                    {curr_sname}
                </div>
                <div style="font-size: 13.5px; font-weight: 600; color: #475569; margin-top: 6px;">
                    Mezzo: <strong style="color: #0F172A;">{curr_mezzo}</strong> &nbsp;|&nbsp; Vettore: <strong style="color: #0F172A;">{curr_vett}</strong>
                </div>
            </div>
            """, unsafe_allow_html=True)

            # Pulsante Rapido 1-Tap Conforme al Previsto
            if st.button(f"⚡ APPLICA CONTEGGIO PREVISTO: {prev_tot_m} COLLI (1-TAP)", type="secondary", use_container_width=True, key=f"btn_conforme_fast_{sel_bid}"):
                st.session_state[f"m_in_abb_{sel_bid}"] = prev_abb_m
                st.session_state[f"m_in_calz_{sel_bid}"] = prev_calz_m
                st.session_state[f"m_in_eco_{sel_bid}"] = prev_eco_m
                st.session_state[f"m_in_oth_{sel_bid}"] = prev_oth_m
                st.session_state[f"m_in_var_{sel_bid}"] = 0
                st.rerun()

            # Controllo Sdoppiamento /0 & /9 se presente seconda uscita
            df_sdop_check = get_bolle(id_store=curr_sid)
            if not df_sdop_check.empty:
                r0 = df_sdop_check[df_sdop_check["tipo_cons"] == "STD"]
                r9 = df_sdop_check[df_sdop_check["tipo_cons"] == "DOPPIA"]
                if not r0.empty and not r9.empty:
                    c0 = int(round(float(r0.iloc[0]["TOT_COLLI"]))) if (not r0.empty and "TOT_COLLI" in r0.columns) else 0
                    c9 = int(round(float(r9.iloc[0]["TOT_COLLI"]))) if (not r9.empty and "TOT_COLLI" in r9.columns) else 0
                    p0 = int(round(float(r0.iloc[0]["prev_totale"]))) if (not r0.empty and "prev_totale" in r0.columns) else 0
                    p9 = int(round(float(r9.iloc[0]["prev_totale"]))) if (not r9.empty and "prev_totale" in r9.columns) else 0
                    tot_comb = c0 + c9
                    prev_comb = p0 + p9
                    m_diff = tot_comb - prev_comb
                    m_ok = (m_diff == 0)
                    st.markdown(f"""<div style="background: {'#F0FDF4' if m_ok else '#FFFBEB'}; border: 2px solid {'#86EFAC' if m_ok else '#FCD34D'}; border-radius: 10px; padding: 12px 16px; margin-bottom: 14px;"><div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px;"><span style="font-size: 14.5px; font-weight: 900; color: #0F172A; text-transform: uppercase;">🔁 Controllo Sdoppiamento /0 & /9 (Totale Store {curr_sid})</span><span style="font-size: 14.5px; font-weight: 800; color: {'#15803D' if m_ok else '#B45309'};">{'🟢 MATCH /0 + /9 OK' if m_ok else f'⚠️ DELTA: {m_diff} colli'}</span></div><div style="font-size: 15px; font-weight: 600; color: #334155; margin-top: 6px; line-height: 1.45;">Barra 0 (/0 STD): <strong style="color: #0F172A;">{c0}</strong> colli (prev: {p0}) &nbsp;|&nbsp; Barra 9 (/9 DOPPIA): <strong style="color: #0F172A;">{c9}</strong> colli (prev: {p9})<br><span style="font-size: 16px; font-weight: 800; color: #0F172A;">Totale Negozio: {tot_comb} colli</span> (Previsto: {prev_comb})</div></div>""", unsafe_allow_html=True)

            # Card Valori Previsionali Attesi
            st.markdown(f"""
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 16px; background-color: #F8FAFC; border: 1.5px solid #CBD5E1; border-radius: 12px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; flex-wrap: wrap; gap: 6px;">
                    <span style="font-size: 14px; font-weight: 800; color: #475569; text-transform: uppercase; letter-spacing: 0.5px;">📊 DATI PREVISIONALI ATTESI</span>
                    <span style="font-size: 18px; font-weight: 900; color: #1E3A8A;">TOTALE PREVISTO: {format_number_it(prev_tot_m, 0)} COLLI</span>
                </div>
                <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 6px;">
                    <div style="background: white; border: 1.5px solid #E2E8F0; border-radius: 8px; padding: 6px 4px; text-align: center;">
                        <div style="font-size: 12px; font-weight: 800; color: #475569;">👗 TESSILE</div>
                        <div style="font-size: 18px; font-weight: 900; color: #0F172A; margin-top: 2px;">{format_number_it(prev_abb_m, 0)}</div>
                    </div>
                    <div style="background: white; border: 1.5px solid #E2E8F0; border-radius: 8px; padding: 6px 4px; text-align: center;">
                        <div style="font-size: 12px; font-weight: 800; color: #475569;">👟 SCARPE</div>
                        <div style="font-size: 18px; font-weight: 900; color: #0F172A; margin-top: 2px;">{format_number_it(prev_calz_m, 0)}</div>
                    </div>
                    <div style="background: white; border: 1.5px solid #E2E8F0; border-radius: 8px; padding: 6px 4px; text-align: center;">
                        <div style="font-size: 12px; font-weight: 800; color: #475569;">📦 E-COM</div>
                        <div style="font-size: 18px; font-weight: 900; color: #0F172A; margin-top: 2px;">{format_number_it(prev_eco_m, 0)}</div>
                    </div>
                    <div style="background: white; border: 1.5px solid #E2E8F0; border-radius: 8px; padding: 6px 4px; text-align: center;">
                        <div style="font-size: 12px; font-weight: 800; color: #475569;">📦 ALTRI</div>
                        <div style="font-size: 18px; font-weight: 900; color: #0F172A; margin-top: 2px;">{format_number_it(prev_oth_m, 0)}</div>
                    </div>
                </div>
            </div>
            """, unsafe_allow_html=True)

            # Conteggio Effettivo Touch
            st.markdown('<div style="font-size: 17px; font-weight: 900; color: #0F172A; margin: 14px 0 10px 0;">✍️ Conteggio Merce Banchina (Quantità Effettive)</div>', unsafe_allow_html=True)
            c_m1, c_m2, c_m3 = st.columns(3)
            with c_m1:
                init_abb = int(round(float(b_curr.get("colli_abbigl") or 0)))
                m_abb = st.number_input("👗 Abbigliamento", min_value=0, value=init_abb, step=1, key=f"m_in_abb_{sel_bid}")
                init_var = int(round(float(b_curr.get("colli_vario") or 0)))
                m_var = st.number_input("📦 Mat. Vario", min_value=0, value=init_var, step=1, key=f"m_in_var_{sel_bid}")
            with c_m2:
                init_calz = int(round(float(b_curr.get("colli_calzat") or 0)))
                m_calz = st.number_input("👟 Calzature", min_value=0, value=init_calz, step=1, key=f"m_in_calz_{sel_bid}")
                init_eco = int(round(float(b_curr.get("colli_ecom") or 0)))
                m_eco = st.number_input("📦 E-Commerce", min_value=0, value=init_eco, step=1, key=f"m_in_eco_{sel_bid}")
            with c_m3:
                init_oth = int(round(float(b_curr.get("colli_others") or 0)))
                m_oth = st.number_input("📦 Altri Bultos", min_value=0, value=init_oth, step=1, key=f"m_in_oth_{sel_bid}")

            m_tot_calc = int(m_abb + m_calz + m_eco + m_oth + m_var)
            m_delta = m_tot_calc - prev_tot_m

            # Live Delta Banner
            is_cur_spuntato = bool(int(b_curr.get("spuntato", 0) or 0) == 1)
            if not is_cur_spuntato:
                st.info(f"⏳ **IN ATTESA DI CONTEGGIO BANCHINA**: Dato atteso: **{prev_tot_m}** colli. Inserisci le quantità contate allo scarico e premi *Registra Spunta* per confermare la bolla.")
            else:
                if m_delta == 0:
                    st.success(f"🟢 **SPUNTA CONFERMATA — CONFORME AL PREVISTO: {format_number_it(m_tot_calc, 0)} Colli Contati**")
                elif m_delta > 0:
                    st.warning(f"🟡 **SPUNTA CONFERMATA — ECCEDENZA: {format_number_it(m_tot_calc, 0)} Colli Contati (+{m_delta} rispetto al previsto di {prev_tot_m})**")
                else:
                    st.error(f"🔴 **SPUNTA CONFERMATA — MANCANZA: {format_number_it(m_tot_calc, 0)} Colli Contati ({m_delta} rispetto al previsto di {prev_tot_m})**")

                # Funzione specifica inline: Aggiungi colli direttamente a questo negozio già spuntato
                with st.container():
                    st.markdown(f'''
                    <div style="background: #F0FDF4; border: 1.5px dashed #16A34A; border-radius: 10px; padding: 12px 14px; margin-top: 10px; margin-bottom: 14px;">
                        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 4px;">
                            <span style="font-size: 13.5px; font-weight: 800; color: #166534;">➕ AGGIUNTA RAPIDA COLLI EXTRA A STORE {curr_sid}</span>
                            <span style="font-size: 11.5px; font-weight: 700; color: #15803D; background: #DCFCE7; padding: 2px 7px; border-radius: 8px;">Negozio Già Spuntato ({m_tot_calc} colli)</span>
                        </div>
                        <div style="font-size: 11.5px; color: #15803D; margin-top: 4px; margin-bottom: 8px;">
                            Arrivati altri colli per questo negozio? Aggiungili al totale con 1 tocco:
                        </div>
                    ''', unsafe_allow_html=True)
                    c_inline_q, c_inline_cat, c_inline_btn = st.columns([1, 1.2, 1.4])
                    with c_inline_q:
                        inline_add_q = st.number_input("+ Colli", min_value=1, max_value=999, value=1, step=1, key=f"inline_add_q_{sel_bid}")
                    with c_inline_cat:
                        inline_add_cat = st.selectbox("In Categoria", ["Abbigliamento", "Calzature", "E-Commerce", "Altri Bultos", "Materiale Vario"], key=f"inline_add_cat_{sel_bid}")
                    with c_inline_btn:
                        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                        if st.button("➕ AGGIUNGI ORA", type="primary", use_container_width=True, key=f"btn_inline_apply_{sel_bid}"):
                            cat_map_keys = {
                                "Abbigliamento": "colli_abbigl",
                                "Calzature": "colli_calzat",
                                "E-Commerce": "colli_ecom",
                                "Altri Bultos": "colli_others",
                                "Materiale Vario": "colli_vario"
                            }
                            res_in = add_colli_to_bolla_spuntata(
                                sel_bid,
                                inline_add_q,
                                category=cat_map_keys.get(inline_add_cat, "colli_abbigl"),
                                note_reason="Aggiunta rapida mobile"
                            )
                            if res_in["status"] == "ok":
                                st.session_state["flash_bolle_msg"] = f"🎉 Aggiunti +{inline_add_q} colli a Store {curr_sid}! Nuovo totale contati: {res_in['new_total_colli']} colli."
                                st.session_state["_scroll_to_top"] = True
                                st.rerun()
                    st.markdown('</div>', unsafe_allow_html=True)

            # Campo Note Banchina
            m_note = st.text_input("📝 Note / Osservazioni Banchina", value=str(b_curr.get("note") or ""), placeholder="es. merce integra, 1 collo bagnato, etc.", key=f"m_note_{sel_bid}")

            # Pulsanti Touchscreen Grandi
            col_mb1, col_mb2 = st.columns([1.6, 1.4])
            with col_mb1:
                btn_m_save = st.button("💾 REGISTRA SPUNTA SU BOLLA", type="primary", use_container_width=True, key=f"btn_m_save_{sel_bid}")
            with col_mb2:
                btn_m_next = st.button("💾 Salva e Passa al Prossimo ➡️", use_container_width=True, key=f"btn_m_next_{sel_bid}")

            if btn_m_save or btn_m_next:
                b_curr["colli_abbigl"] = int(m_abb)
                b_curr["colli_calzat"] = int(m_calz)
                b_curr["colli_ecom"] = int(m_eco)
                b_curr["colli_others"] = int(m_oth)
                b_curr["colli_vario"] = int(m_var)
                b_curr["note"] = m_note
                b_curr["spuntato"] = 1
                b_curr["prev_abbigl"] = prev_abb_m
                b_curr["prev_calzat"] = prev_calz_m
                b_curr["prev_ecom"] = prev_eco_m
                b_curr["prev_others"] = prev_oth_m
                b_curr["prev_totale"] = prev_tot_m
                save_or_update_bolla(b_curr)

                if btn_m_next and b_options:
                    all_bids = list(b_options.keys())
                    try:
                        curr_i = all_bids.index(sel_bid)
                        if curr_i + 1 < len(all_bids):
                            st.session_state["_next_spunta_bid"] = all_bids[curr_i + 1]
                    except Exception:
                        pass
                    st.session_state["_scroll_to_top"] = True
                elif btn_m_save:
                    st.session_state["_scroll_to_top"] = True

                st.session_state["flash_bolle_msg"] = f"🎉 Spunta registrata per Negozio **{curr_sid}** ({curr_sname})! Totale: **{m_tot_calc}** colli."
                st.rerun()


elif "Consuntivo & Planner" in menu:
    st.markdown('<div class="main-header">📊 Consuntivo & Confronto Planner Roma (Form Inditex)</div>', unsafe_allow_html=True)
    st.markdown('<div class="sub-header">Quadratura tra colli previsti ed effettivamente consegnati nelle bolle (con seconde consegne contraddistinte dalla lettera "B") ed esportazione diretta del file ufficiale Inditex.</div>', unsafe_allow_html=True)

    bolle_dates_plan = get_bolle_dates(60)
    if runs_side.empty:
        st.warning("Nessuna previsione presente nello storico. Esegui prima un'elaborazione nella pagina '📥 1. Previsione & Arrivi'.")
    elif not bolle_dates_plan:
        st.info("ℹ️ Nessuna bolla registrata in archivio. Genera prima le bolle dalla pagina '🚚 2. Bolle di Consegna'.")
    else:
        col_p1, col_p2, col_p3 = st.columns([2, 2, 1.5])
        with col_p1:
            run_opts_p = {
                int(r["id"]): f"Run #{int(r['id'])} ({format_date_it(r['run_date'])}, {r['cycle_type']}) - {format_number_it(r['total_bultos'], 0)} colli"
                for _, r in runs_side.head(30).iterrows()
            }
            sel_plan_run = st.selectbox(
                "1. Previsione di Riferimento (Run)",
                list(run_opts_p.keys()),
                format_func=lambda rid: run_opts_p[rid],
                key="plan_comp_run",
            )
        # Calcolo date del ciclo operativo della Run selezionata
        r_sel_rows = runs_side[runs_side["id"] == sel_plan_run]
        r_run_dt_str = str(r_sel_rows.iloc[0].get("run_date", ""))[:10] if not r_sel_rows.empty else ""
        r_cycle_type = str(r_sel_rows.iloc[0].get("cycle_type", "LUN-MER")).strip().upper() if not r_sel_rows.empty else "LUN-MER"
        try:
            r_run_dt_obj = datetime.strptime(r_run_dt_str, "%Y-%m-%d").date()
            p_dop, p_std = compute_inditex_delivery_dates(r_run_dt_obj, r_cycle_type)
            p_std_str = str(p_std)[:10]
            p_dop_str = str(p_dop)[:10]
        except Exception:
            p_std_str = ""
            p_dop_str = ""

        # Costruisce le opzioni di confronto: Intero Ciclo (default consigliato) oppure singole uscite
        plan_date_options = {}
        if p_std_str and p_dop_str:
            opt_cycle_key = f"{p_std_str}___{p_dop_str}"
            plan_date_options[opt_cycle_key] = f"⭐ Intero Ciclo (/0 {format_date_it(p_std_str)} + /9 {format_date_it(p_dop_str)})"
            plan_date_options[p_std_str] = f"🚚 Solo 1ª Uscita /0 STD — {format_date_it(p_std_str)} ({p_std_str})"
            plan_date_options[p_dop_str] = f"🚚 Solo 2ª Uscita /9 DOPPIA — {format_date_it(p_dop_str)} ({p_dop_str})"

        for b_d in bolle_dates_plan:
            if b_d not in plan_date_options:
                plan_date_options[b_d] = f"📅 Data Consegna {format_date_it(b_d)} ({b_d})"

        with col_p2:
            sel_plan_choice = st.selectbox(
                "2. Uscite Reali Bolle di Consegna",
                list(plan_date_options.keys()),
                format_func=lambda k: plan_date_options[k],
                key="plan_comp_choice",
            )
        with col_p3:
            only_diff = st.checkbox("Mostra solo differenze (Delta ≠ 0)", value=False, key="chk_only_diff")
            only_b9 = st.checkbox("Mostra solo seconde consegne ('B')", value=False, key="chk_only_b9")

        det_plan = get_run_details(sel_plan_run)
        df_a_target = det_plan.get("planning_results")

        if "___" in str(sel_plan_choice):
            target_query_dates = sel_plan_choice.split("___")
            display_plan_date = target_query_dates[0]
            display_label_date = f"Intero Ciclo ({format_date_it(target_query_dates[0])} + {format_date_it(target_query_dates[1])})"
        else:
            target_query_dates = sel_plan_choice
            display_plan_date = sel_plan_choice
            display_label_date = format_date_it(sel_plan_choice)

        df_actuals_bolle = get_actuals_for_planner(target_query_dates)

        if df_a_target is None or df_a_target.empty:
            st.warning("Dati previsionali non trovati per la Run selezionata.")
        elif df_actuals_bolle.empty:
            st.info(f"ℹ️ Nessuna bolla trovata per **{display_label_date}**.")
        else:
            df_planner_real = compute_planning_roma(df_a_target, df_actuals_bolle, df_stores=df_stores_side)
            df_planner_real["delta_crts"] = (df_planner_real["total_received_crts"] - df_planner_real["total_planned_crts"]).round(1)

            tot_plan = df_planner_real["total_planned_crts"].sum()
            tot_rec = df_planner_real["total_received_crts"].sum()
            delta_tot = round(tot_rec - tot_plan, 1)
            pos_deltas = int((df_planner_real["delta_crts"] > 0.1).sum())

            c_m1, c_m2, c_m3, c_m4 = st.columns(4)
            c_m1.metric("Totale Colli Pianificati", format_number_it(tot_plan, 0))
            c_m2.metric("Totale Colli Usciti (Bolle)", format_number_it(tot_rec, 0))
            c_m3.metric("Delta (Reale - Previsto)", f"{delta_tot:+,.1f}".replace(",", "."))
            c_m4.metric("Anomalie Delta Positivo", f"{pos_deltas}", delta="OK (0 anomalie)" if pos_deltas == 0 else "Verificare", delta_color="normal" if pos_deltas == 0 else "inverse")

            # Esportazione immediata del file ufficiale Planning ITX_RM.xlsx
            sel_plan_date = display_plan_date
            out_planner_path = OUTPUT_DIR / f"Planning_ITX_RM_{display_plan_date}.xlsx"
            export_planner_roma(
                df_planner=df_planner_real,
                output_path=out_planner_path,
                template_path=PLANNER_TEMPLATE_FILE,
                delivery_date=sel_plan_date,
                df_stores=df_stores_side
            )
            if out_planner_path.exists():
                c_dl_p1, c_dl_p2, c_dl_p3 = st.columns([1.4, 1.1, 1.2])
                with c_dl_p1:
                    with open(out_planner_path, "rb") as f_pl:
                        st.download_button(
                            "📥 MODULO UFFICIALE INDITEX (Planning_ITX_RM.xlsx)",
                            data=f_pl.read(),
                            file_name=f"Planning_ITX_RM_{sel_plan_date}.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            type="secondary",
                            use_container_width=True,
                        )
                with c_dl_p2:
                    from src.tms_xml_exporter import create_tms_xml_zip_bytes_from_bolle
                    plan_tms_zip = create_tms_xml_zip_bytes_from_bolle(target_query_dates)
                    if plan_tms_zip:
                        st.download_button(
                            "📦 Download XML (.ZIP)",
                            data=plan_tms_zip,
                            file_name=f"TMS_XML_Ciclo_{display_plan_date}.zip",
                            mime="application/zip",
                            use_container_width=True,
                            key="btn_dl_tms_plan_zip"
                        )
                with c_dl_p3:
                    if st.button("🚀 Upload FTP TMS (1-Click)", type="primary", use_container_width=True, key=f"btn_ftp_plan_{display_plan_date}", help="Carica tutti i file XML B0 e B9 non compressi direttamente sul server FTP Lacchi"):
                        with st.spinner("🚀 Generazione e caricamento XML su FTP in corso..."):
                            from src.ftp_uploader import upload_tms_xml_from_bolle
                            res_p = upload_tms_xml_from_bolle(target_query_dates)
                            if res_p["status"] == "ok":
                                st.success(f"🎉 **{res_p['uploaded_count']} / {res_p['total_count']}** file XML caricati con successo su FTP!\n\n**Server**: `{res_p['host']}:{res_p['port']}` | **Cartella**: `{res_p['remote_dir']}`")
                            elif res_p["status"] == "partial":
                                st.warning(f"⚠️ Caricati {res_p['uploaded_count']} su {res_p['total_count']} file XML.")
                            else:
                                st.error(f"❌ Errore FTP: {res_p['message']}")

            disp_cols = [
                "store_code", "store_name", "brand", "delivery_day",
                "total_planned_crts", "total_received_crts", "delta_crts",
                "planned_textile", "received_textile",
                "planned_shoes", "received_shoes",
                "planned_others", "received_others",
                "planned_ecom", "received_ecom",
                "intershops",
            ]
            df_disp = df_planner_real[[c for c in disp_cols if c in df_planner_real.columns]].copy()
            if only_diff:
                df_disp = df_disp[df_disp["delta_crts"].abs() > 0.05]
            if only_b9:
                df_disp = df_disp[df_disp["store_code"].astype(str).str.endswith("B")]

            st.dataframe(df_disp, use_container_width=True, height=480)


# ==============================================================================
# PAGE 4: ANAGRAFICA NEGOZI & GIRI
# ==============================================================================
elif "Anagrafica Negozi" in menu:
    if not is_admin():
        st.error("⛔ Accesso riservato esclusivamente all'account Amministratore (Admin).")
        st.stop()
    _inject_modern_css()
    st.markdown('<div class="main-header">🏢 Anagrafica Punti Vendita, Giri & Parco Mezzi</div>', unsafe_allow_html=True)
    st.markdown('<div class="sub-header">Gestione integrata dei punti vendita, percorsi/giri, autisti e flotta veicoli con relative capienze operative.</div>', unsafe_allow_html=True)

    df_stores = get_stores_df()
    df_vehicles = get_vehicles_df()

    # Dynamic active vehicles list for selectboxes
    if not df_vehicles.empty and "cod_mezzo" in df_vehicles.columns:
        mezzi_list_full = df_vehicles[df_vehicles["attivo"].fillna("SI").str.upper() == "SI"]["cod_mezzo"].tolist()
        if not mezzi_list_full:
            mezzi_list_full = df_vehicles["cod_mezzo"].tolist()
    else:
        mezzi_list_full = ["BILICO 33", "BILICO x 3", "MOTRICE 18 PLT", "MOTRICE 14", "MOTRICE 14x3", "EUROCARGO 75", "FURGONE 8"]

    tab_negozi, tab_mezzi = st.tabs([
        "🏢 Punti Vendita & Giri di Consegna",
        "🚛 Anagrafica Parco Mezzi & Capienze"
    ])

    with tab_negozi:
        # --- 1. KPI TOP METRICS CARDS (NEGOZI) ---
        tot_st = len(df_stores)
        att_st = int((df_stores["attivo"].fillna("SI").str.upper() == "SI").sum()) if not df_stores.empty else 0
        inatt_st = tot_st - att_st
        giri_cnt = int(df_stores["giro"].dropna().nunique()) if not df_stores.empty else 0
        vett_cnt = int(df_stores["vettore"].dropna().nunique()) if not df_stores.empty else 0
        lav_cnt = int((df_stores["lavorazione"].fillna("NO").astype(str).str.upper() != "NO").sum()) if not df_stores.empty else 0
        scorp_cnt = int((df_stores["scorporo_profumi"].fillna("NO").astype(str).str.upper() == "SI").sum()) if not df_stores.empty else 0

        kpi_anag_html = f"""
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 14px; margin-bottom: 20px;">
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🏢 Negozi Censiti</div>
                <div style="font-size: 22px; font-weight: 800; color: #0284C7; margin-top: 4px;">{tot_st}</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">{att_st} Operativi • <span style="color:#DC2626; font-weight:700;">{inatt_st} Standby</span></div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🚚 Giri Operativi</div>
                <div style="font-size: 22px; font-weight: 800; color: #0F172A; margin-top: 4px;">{giri_cnt} Giri</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Mappati per flotta standard e B9</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🚛 Vettori Mappati</div>
                <div style="font-size: 22px; font-weight: 800; color: #10B981; margin-top: 4px;">{vett_cnt} Vettori</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Assegnati ai singoli giri</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🏭 Lavorazioni Banchina</div>
                <div style="font-size: 22px; font-weight: 800; color: #6366F1; margin-top: 4px;">{lav_cnt} Negozi</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Stender 'a madonna' & Zara Home</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🧴 Scorporo Profumi</div>
                <div style="font-size: 22px; font-weight: 800; color: #E11D48; margin-top: 4px;">{scorp_cnt} Negozi</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Deduzione capi piegati attiva</div>
            </div>
        </div>
        """
        st.markdown(kpi_anag_html, unsafe_allow_html=True)

        # --- 2. TOOL AGGIORNAMENTO MASSIVO PER GIRO ---
        with st.expander("⚡ Aggiornamento Massivo per Giro (Vettore & Tipo Mezzo)", expanded=False):
            st.caption("Assegna o modifica contemporaneamente Vettore e Tipo Mezzo per tutti i punti vendita del giro selezionato:")

            df_giro_sum = get_giro_summary()
            giri_avail = sorted([g for g in df_stores["giro"].dropna().unique().tolist() if str(g).strip() != ""], key=_giro_sort_key) if not df_stores.empty else []

            col_bm1, col_bm2, col_bm3, col_bm4, col_bm5 = st.columns([1.1, 1.8, 1.8, 1.8, 1.6])
            with col_bm1:
                sel_g = st.selectbox("Seleziona Giro", giri_avail, key="mass_sel_giro") if giri_avail else "ZA1"
                g_row = df_giro_sum[df_giro_sum["giro"] == sel_g].iloc[0] if not df_giro_sum.empty and not df_giro_sum[df_giro_sum["giro"] == sel_g].empty else {}
            with col_bm2:
                curr_g_vet = "" if str(g_row.get("vettore", "")) in ["Non Assegnato", "—", "None", "nan", None] else str(g_row.get("vettore", "LACCHI SPA"))
                g_vet = st.text_input("Vettore Assegnato", value=curr_g_vet or "LACCHI SPA", placeholder="Es. LACCHI SPA", key=f"mass_vet_{sel_g}")
            with col_bm3:
                curr_m = str(g_row.get("tipo_mezzo", "MOTRICE 18 PLT") or "MOTRICE 18 PLT").strip()
                idx_m = mezzi_list_full.index(curr_m) if curr_m in mezzi_list_full else 0
                g_mez = st.selectbox("Mezzo Standard (/0)", options=mezzi_list_full, index=idx_m, key=f"mass_mez_{sel_g}")
            with col_bm4:
                curr_md = str(g_row.get("tipo_mezzo_doppia", "FURGONE 8") or "FURGONE 8").strip()
                idx_md = mezzi_list_full.index(curr_md) if curr_md in mezzi_list_full else 0
                g_mez_d = st.selectbox("Mezzo Giri Doppi (/9)", options=mezzi_list_full, index=idx_md, key=f"mass_mez_d_{sel_g}")
            with col_bm5:
                st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                if st.button(f"💾 APPLICA AL GIRO {sel_g}", type="primary", use_container_width=True, key=f"btn_apply_giro_{sel_g}"):
                    n_up = update_giro_driver(sel_g, autista="", cell_autista="", tipo_mezzo=g_mez, tipo_mezzo_doppia=g_mez_d, vettore=g_vet)
                    st.success(f"✅ Aggiornati tutti i **{n_up}** negozi del giro **{sel_g}** (Standard: {g_mez}, Doppia: {g_mez_d})!")
                    st.rerun()

            if not df_giro_sum.empty:
                st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
                df_g_disp = df_giro_sum[["giro", "n_stores", "vettore", "tipo_mezzo", "tipo_mezzo_doppia", "elenco_negozi"]].copy()
                df_g_disp.columns = ["Giro", "N. Negozi", "Vettore Assegnato", "Mezzo Standard (/0)", "Mezzo Giri Doppi (/9)", "Negozi Mappati"]
                st.dataframe(df_g_disp, use_container_width=True, hide_index=True)

        FORMULA_OPTIONS = [
            "MC/1,9",
            "MC*1,5/1,8",
            "MC/1,5",
            "(MC*1,5/1,8)*0,7",
            "(MC/1,9)*0,7",
            "(MC/1,5 )* 0,7",
        ]

        # --- 3. ELENCO & CONFIGURAZIONE PUNTI VENDITA (UNIFICATO) ---
        st.markdown('<div class="modern-card">', unsafe_allow_html=True)
        st.markdown('<div class="modern-section-title">🏢 Elenco & Configurazione Punti Vendita</div>', unsafe_allow_html=True)
        st.caption("Visualizza l'elenco completo dei punti vendita e modifica direttamente i dati nelle celle della tabella. Clicca su **Salva Modifiche** per aggiornare:")

        cf1, cf2, cf3, cf4, cf5, cf6 = st.columns([1.5, 1.1, 1.1, 1.1, 1.1, 1.1])
        with cf1:
            f_search = st.text_input("🔍 Cerca Negozio (ID, Nome o Indirizzo)", "", key="anag_search", placeholder="Scrivi per filtrare...")
        with cf2:
            f_giro = st.selectbox("Filtra Giro", ["TUTTI"] + giri_avail, key="anag_f_giro")
        with cf3:
            all_brands = sorted([b for b in df_stores["brand"].dropna().unique().tolist() if str(b).strip()]) if not df_stores.empty else []
            f_brand = st.selectbox("Filtra Brand", ["TUTTI"] + all_brands, key="anag_f_brand")
        with cf4:
            f_lav = st.selectbox("Lavorazione", ["TUTTI", "SI TESSILE", "SI HOME", "NO"], key="anag_f_lav")
        with cf5:
            f_sdop = st.selectbox("Giri Doppi (/9)", ["TUTTI", "SOLO GIRI DOPPI (B /9)", "SOLO STANDARD (/0)"], key="anag_f_sdop")
        with cf6:
            f_att = st.selectbox("Stato Negozio", ["TUTTI", "SI (Operativo)", "NO (Standby)"], key="anag_f_att")

        df_filtered = df_stores.copy() if not df_stores.empty else pd.DataFrame()
        if not df_filtered.empty:
            if f_search:
                q = f_search.strip().lower()
                df_filtered = df_filtered[
                    df_filtered["store_id"].astype(str).str.lower().str.contains(q) |
                    df_filtered["store_name"].astype(str).str.lower().str.contains(q) |
                    df_filtered["indirizzo"].astype(str).str.lower().str.contains(q) |
                    df_filtered["cc"].astype(str).str.lower().str.contains(q)
                ]
            if f_giro != "TUTTI":
                df_filtered = df_filtered[df_filtered["giro"] == f_giro]
            if f_brand != "TUTTI":
                df_filtered = df_filtered[df_filtered["brand"] == f_brand]
            if f_lav != "TUTTI":
                df_filtered = df_filtered[df_filtered["lavorazione"].fillna("NO").str.upper() == f_lav]
            if f_sdop == "SOLO GIRI DOPPI (B /9)":
                df_filtered = df_filtered[df_filtered["store_id"].astype(str).str.endswith("B")]
            elif f_sdop == "SOLO STANDARD (/0)":
                df_filtered = df_filtered[~df_filtered["store_id"].astype(str).str.endswith("B")]
            if f_att == "SI (Operativo)":
                df_filtered = df_filtered[df_filtered["attivo"].fillna("SI").str.upper() == "SI"]
            elif f_att == "NO (Standby)":
                df_filtered = df_filtered[df_filtered["attivo"].fillna("SI").str.upper() == "NO"]

        col_save_s_top, col_cnt_s = st.columns([2.5, 3.5])
        with col_save_s_top:
            save_s = st.button("💾 SALVA MODIFICHE PUNTI VENDITA", type="primary", use_container_width=True, key="btn_save_stores_main")
        with col_cnt_s:
            st.markdown(f"<div style='margin-top:8px; font-size:13px; color:#64748B;'>Negozi visualizzati: <strong>{len(df_filtered)}</strong> / {len(df_stores)} ({att_st} operativi)</div>", unsafe_allow_html=True)

        cols_order = [
            "store_id", "store_name", "brand", "giro", "attivo", "vettore", "lavorazione",
            "scorporo_profumi", "formula", "tipo_mezzo",
            "sdoppiamento_b9",
            "indirizzo", "provincia", "cod_sga", "cc"
        ]
        df_grid_edit = df_filtered[[c for c in cols_order if c in df_filtered.columns]].copy() if not df_filtered.empty else pd.DataFrame(columns=cols_order)

        f_opts_grid = list(FORMULA_OPTIONS)
        for f_val in df_grid_edit["formula"].dropna().unique():
            if f_val and f_val not in f_opts_grid:
                f_opts_grid.append(str(f_val))

        edited_df = st.data_editor(
            df_grid_edit,
            column_config={
                "store_id": st.column_config.TextColumn("Store ID", disabled=True, width="small"),
                "store_name": st.column_config.TextColumn("Nome Negozio / Insegna", required=True, width="medium"),
                "brand": st.column_config.SelectboxColumn("Brand", options=["ZARA", "BERSHKA", "PULL&BEAR", "MASSIMO DUTTI", "OYSHO", "STRADIVARIUS", "ZARA HOME", "ALTRO"], required=True, width="small"),
                "giro": st.column_config.TextColumn("Giro", required=True, width="small"),
                "attivo": st.column_config.SelectboxColumn("Stato", options=["SI", "NO"], required=True, width="small"),
                "vettore": st.column_config.TextColumn("Vettore", width="medium"),
                "lavorazione": st.column_config.SelectboxColumn("Lavorazione Piattaforma", options=["NO", "SI TESSILE", "SI HOME"], required=True, width="medium"),
                "scorporo_profumi": st.column_config.SelectboxColumn("Scorporo Profumi", options=["NO", "SI"], required=True, width="small"),
                "formula": st.column_config.SelectboxColumn("Formula Pedane", options=f_opts_grid, required=True, width="medium"),
                "tipo_mezzo": st.column_config.SelectboxColumn("Tipo Mezzo", options=mezzi_list_full, width="medium"),
                "sdoppiamento_b9": st.column_config.SelectboxColumn("2ª Consegna (/9)", options=["NO", "SI"], required=True, width="small"),
                "indirizzo": st.column_config.TextColumn("Indirizzo Scarico", width="large"),
                "provincia": st.column_config.TextColumn("Prov.", width="small"),
                "cod_sga": st.column_config.NumberColumn("Cod. SGA", format="%d", width="small"),
                "cc": st.column_config.TextColumn("Centro Comm.", width="medium"),
            },
            use_container_width=True,
            height=520,
            key="anagrafica_editor_main",
        )

        if save_s:
            n_up = bulk_update_stores(edited_df)
            st.success(f"✅ Aggiornati con successo **{n_up}** punti vendita nel Database!")
            st.rerun()

        # SCHEDA DETTAGLIO / MODIFICA SINGOLO NEGOZIO
        with st.expander("🔍 Scheda Dettaglio / Modifica Singolo Negozio", expanded=False):
            st.caption("Seleziona qualsiasi negozio per visualizzarne la scheda completa, modificarne i parametri o scegliere la formula:")

            store_opts = [f"{r['store_id']} - {r['store_name']} ({r.get('brand', '')})" for _, r in df_stores.iterrows()] if not df_stores.empty else []
            sel_st_card = st.selectbox("Seleziona Punto Vendita da Modificare", store_opts, key="sel_st_card_edit")

            if sel_st_card:
                target_sid = sel_st_card.split(" - ")[0].strip()
                s_data = df_stores[df_stores["store_id"] == target_sid].iloc[0] if not df_stores[df_stores["store_id"] == target_sid].empty else None

                if s_data is not None:
                    ce1, ce2, ce3 = st.columns(3)
                    with ce1:
                        e_sn = st.text_input("Nome Negozio / Insegna", value=str(s_data.get("store_name", "")), key=f"e_sn_{target_sid}")
                        b_opts = ["ZARA", "BERSHKA", "PULL&BEAR", "MASSIMO DUTTI", "OYSHO", "STRADIVARIUS", "ZARA HOME", "ALTRO"]
                        curr_b = str(s_data.get("brand", "ZARA") or "ZARA").strip().upper()
                        idx_b = b_opts.index(curr_b) if curr_b in b_opts else 0
                        e_br = st.selectbox("Brand", b_opts, index=idx_b, key=f"e_br_{target_sid}")

                        att_opts = ["SI (Operativo)", "NO (Standby)"]
                        curr_att = "SI (Operativo)" if str(s_data.get("attivo", "SI")).strip().upper() == "SI" else "NO (Standby)"
                        e_att_sel = st.selectbox("Stato Negozio", att_opts, index=att_opts.index(curr_att), key=f"e_att_{target_sid}")
                        e_att_val = "SI" if "SI" in e_att_sel else "NO"

                        # FORMULA WITH PRESET OPTIONS
                        curr_form = str(s_data.get("formula", "MC/1,9") or "MC/1,9").strip()
                        f_opts = list(FORMULA_OPTIONS)
                        if curr_form and curr_form not in f_opts:
                            f_opts.append(curr_form)
                        idx_f = f_opts.index(curr_form) if curr_form in f_opts else 0
                        e_form = st.selectbox("Formula Calcolo Pedane", f_opts, index=idx_f, key=f"e_form_{target_sid}")

                    with ce2:
                        curr_g = str(s_data.get("giro", "ZA1") or "ZA1").strip()
                        e_g = st.text_input("Giro Assegnato", value=curr_g, key=f"e_g_{target_sid}").strip().upper()

                        curr_vett = str(s_data.get("vettore", "LACCHI SPA") or "LACCHI SPA").strip()
                        e_vett = st.text_input("Vettore Assegnato", value=curr_vett, key=f"e_vett_{target_sid}")

                        curr_m = str(s_data.get("tipo_mezzo", "MOTRICE 18 PLT") or "MOTRICE 18 PLT").strip()
                        idx_m = mezzi_list_full.index(curr_m) if curr_m in mezzi_list_full else 0
                        e_m = st.selectbox("Tipo Mezzo STD", options=mezzi_list_full, index=idx_m, key=f"e_m_{target_sid}")

                        lav_opts = ["NO", "SI TESSILE", "SI HOME"]
                        curr_lav = str(s_data.get("lavorazione", "NO") or "NO").strip().upper()
                        idx_lav = lav_opts.index(curr_lav) if curr_lav in lav_opts else 0
                        e_lav = st.selectbox("Lavorazione Piattaforma", lav_opts, index=idx_lav, key=f"e_lav_{target_sid}")

                    with ce3:
                        scorp_opts = ["NO", "SI"]
                        curr_scorp = str(s_data.get("scorporo_profumi", "NO") or "NO").strip().upper()
                        idx_scorp = scorp_opts.index(curr_scorp) if curr_scorp in scorp_opts else 0
                        e_scorp = st.selectbox("Scorporo Profumi", scorp_opts, index=idx_scorp, key=f"e_scorp_{target_sid}")

                        sdop_opts = ["NO", "SI"]
                        curr_sdop = str(s_data.get("sdoppiamento_b9", "NO") or "NO").strip().upper()
                        idx_sdop = sdop_opts.index(curr_sdop) if curr_sdop in sdop_opts else 0
                        e_sdop = st.selectbox("Sdoppiamento Barra 9 (/9)", sdop_opts, index=idx_sdop, key=f"e_sdop_{target_sid}")

                        curr_md = str(s_data.get("tipo_mezzo_doppia", "FURGONE 8") or "FURGONE 8").strip()
                        idx_md = mezzi_list_full.index(curr_md) if curr_md in mezzi_list_full else 0
                        e_md = st.selectbox("Mezzo /9", options=mezzi_list_full, index=idx_md, key=f"e_md_{target_sid}")

                        e_ind = st.text_input("Indirizzo Scarico", value=str(s_data.get("indirizzo", "") or ""), key=f"e_ind_{target_sid}")
                        e_cc = st.text_input("Centro Commerciale", value=str(s_data.get("cc", "") or ""), key=f"e_cc_{target_sid}")

                    if st.button(f"💾 SALVA MODIFICHE PER NEGOZIO {target_sid}", type="primary", use_container_width=True, key=f"btn_save_st_{target_sid}"):
                        update_store_record(target_sid, {
                            "store_name": e_sn.strip(),
                            "brand": e_br,
                            "punto_vendita": e_br,
                            "attivo": e_att_val,
                            "giro": e_g or "DA ASSEGNARE",
                            "vettore": e_vett.strip(),
                            "tipo_mezzo": e_m,
                            "lavorazione": e_lav,
                            "scorporo_profumi": e_scorp,
                            "sdoppiamento_b9": e_sdop,
                            "tipo_mezzo_doppia": e_md,
                            "formula": e_form.strip(),
                            "indirizzo": e_ind.strip(),
                            "cc": e_cc.strip(),
                        })
                        st.success(f"🎉 Negozio **{target_sid}** ({e_sn}) aggiornato con successo nel Database!")
                        st.rerun()

        st.markdown('</div>', unsafe_allow_html=True)

        # --- 4. GESTIONE AGGIUNTA & ELIMINAZIONE NEGOZI ---
        st.markdown('<div class="modern-card">', unsafe_allow_html=True)
        st.markdown('<div class="modern-section-title">⚡ Operazioni Rapide Negozi</div>', unsafe_allow_html=True)
        col_st_act1, col_st_act2 = st.columns([1.5, 1.5])

        with col_st_act1:
            st.markdown("##### ➕ Inserisci Nuovo Negozio")
            with st.form("form_add_new_store", clear_on_submit=True):
                ns1, ns2 = st.columns(2)
                with ns1:
                    new_sid = st.text_input("Store ID (Numero Univoco)").strip()
                    new_sname = st.text_input("Nome Negozio").strip()
                    new_b = st.selectbox("Brand", ["ZARA", "BERSHKA", "PULL&BEAR", "MASSIMO DUTTI", "OYSHO", "STRADIVARIUS", "ZARA HOME", "ALTRO"])
                    new_g = st.text_input("Giro Assegnato", value="ZA1").strip().upper()
                with ns2:
                    new_vet = st.text_input("Vettore", value="LACCHI SPA").strip()
                    new_mez = st.selectbox("Mezzo STD", options=mezzi_list_full)
                    new_form = st.selectbox("Formula Pedane", FORMULA_OPTIONS)
                    new_att = st.selectbox("Stato Negozio", ["SI", "NO"])
                btn_create_st = st.form_submit_button("➕ REGISTRA NEGOZIO", type="primary", use_container_width=True)
                if btn_create_st:
                    if not new_sid or not new_sname:
                        st.error("Inserisci almeno Store ID e Nome Negozio.")
                    elif not df_stores.empty and new_sid in df_stores["store_id"].values:
                        st.error(f"Lo Store ID {new_sid} è già presente in anagrafica!")
                    else:
                        add_store_record({
                            "store_id": new_sid,
                            "store_name": new_sname,
                            "punto_vendita": new_b,
                            "brand": new_b,
                            "giro": new_g or "DA ASSEGNARE",
                            "vettore": new_vet,
                            "tipo_mezzo": new_mez,
                            "formula": new_form,
                            "lavorazione": "NO",
                            "scorporo_profumi": "NO",
                            "sdoppiamento_b9": "NO",
                            "attivo": new_att,
                        })
                        st.success(f"✅ Negozio **{new_sid}** ({new_sname}) registrato con successo!")
                        st.rerun()

        with col_st_act2:
            st.markdown("##### 🗑️ Elimina Punto Vendita dal Database")
            del_opts = [f"{r['store_id']} - {r['store_name']} ({r.get('brand', '')})" for _, r in df_stores.iterrows()] if not df_stores.empty else []
            sel_st_del = st.selectbox("Seleziona Negozio da Rimuovere", del_opts, key="sel_st_to_del_box")
            st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
            if sel_st_del:
                del_id = sel_st_del.split(" - ")[0].strip()
                if st.button(f"🗑️ ELIMINA DEFINITIVAMENTE STORE {del_id}", type="primary", use_container_width=True, key="btn_confirm_del_st_direct"):
                    delete_store_record(del_id, blacklist=True)
                    st.success(f"✅ Negozio **{del_id}** rimosso definitivamente dall'archivio!")
                    st.rerun()

            st.markdown("---")
            excel_buf = io.BytesIO()
            with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
                df_export = df_stores.drop(columns=[c for c in ["autista", "cell_autista", "autista_doppia"] if c in df_stores.columns])
                df_export.to_excel(writer, index=False, sheet_name="Anagrafica Negozi")
            excel_buf.seek(0)
            st.download_button(
                "📥 Esporta Anagrafica Completa in Excel",
                data=excel_buf.read(),
                file_name="anagrafica_negozi_zara.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="btn_export_anag_xlsx",
            )

        st.markdown('</div>', unsafe_allow_html=True)

    with tab_mezzi:
        # --- 1. KPI TOP METRICS CARDS (MEZZI) ---
        tot_m = len(df_vehicles)
        att_m = int((df_vehicles["attivo"].fillna("SI").str.upper() == "SI").sum()) if not df_vehicles.empty else 0
        tipi_m = int(df_vehicles["tipo_mezzo"].nunique()) if not df_vehicles.empty else 0
        max_cap = int(df_vehicles[df_vehicles["attivo"] == "SI"]["capienza_pedane"].max()) if not df_vehicles.empty else 0
        tot_cap = int(df_vehicles[df_vehicles["attivo"] == "SI"]["capienza_pedane"].sum()) if not df_vehicles.empty else 0

        kpi_mezzi_html = f"""
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 20px;">
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🚛 Mezzi Censiti</div>
                <div style="font-size: 22px; font-weight: 800; color: #0284C7; margin-top: 4px;">{tot_m} Veicoli</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">{att_m} Operativi • {tot_m - att_m} Non Attivi</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">🏷️ Tipologie Mezzo</div>
                <div style="font-size: 22px; font-weight: 800; color: #0F172A; margin-top: 4px;">{tipi_m} Classi</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Bilico, Motrice, Eurocargo, Furgone</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">📦 Capienza Massima Singola</div>
                <div style="font-size: 22px; font-weight: 800; color: #10B981; margin-top: 4px;">{max_cap} PLT</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Max carico veicolo singolo</div>
            </div>
            <div class="modern-card" style="padding: 14px 18px; margin-bottom: 0;">
                <div style="font-size: 11px; font-weight: 700; color: #64748B; text-transform: uppercase;">📊 Flotta Totale Operativa</div>
                <div style="font-size: 22px; font-weight: 800; color: #6366F1; margin-top: 4px;">{tot_cap} PLT</div>
                <div style="font-size: 12px; color: #64748B; margin-top: 2px;">Capienza complessiva veicoli attivi</div>
            </div>
        </div>
        """
        st.markdown(kpi_mezzi_html, unsafe_allow_html=True)

        # --- 2. ELENCO & CONFIGURAZIONE PARCO MEZZI (UNIFICATO) ---
        st.markdown('<div class="modern-card">', unsafe_allow_html=True)
        st.markdown('<div class="modern-section-title">🚛 Parco Mezzi & Capienze Operative</div>', unsafe_allow_html=True)
        st.caption("Visualizza i veicoli della flotta e modifica direttamente tipologia, allestimento, capienza e stato operativo nelle celle. Clicca su **Salva Modifiche** per aggiornare:")

        col_save_v, col_cnt_v = st.columns([2.5, 3.5])
        with col_save_v:
            save_v = st.button("💾 SALVA MODIFICHE PARCO MEZZI", type="primary", use_container_width=True, key="btn_save_veh_main")
        with col_cnt_v:
            st.markdown(f"<div style='margin-top:8px; font-size:13px; color:#64748B;'>Veicoli registrati: <strong>{len(df_vehicles)}</strong> ({att_m} operativi) • Flotta totale: <strong>{tot_cap} PLT</strong></div>", unsafe_allow_html=True)

        edited_mezzi_df = st.data_editor(
            df_vehicles,
            column_config={
                "cod_mezzo": st.column_config.TextColumn("Codice Mezzo / Denominazione", disabled=True, width="medium"),
                "tipo_mezzo": st.column_config.SelectboxColumn("Tipologia", options=["BILICO", "MOTRICE", "EUROCARGO", "FURGONE", "ALTRO"], required=True, width="small"),
                "descrizione": st.column_config.TextColumn("Descrizione / Allestimento", width="large"),
                "capienza_pedane": st.column_config.NumberColumn("Capienza Pedane (PLT)", min_value=1, max_value=150, format="%d", required=True, width="small"),
                "attivo": st.column_config.SelectboxColumn("Stato", options=["SI", "NO"], required=True, width="small"),
                "note": st.column_config.TextColumn("Note Operative", width="medium"),
            },
            use_container_width=True,
            height=340,
            key="vehicles_editor_main",
        )

        if save_v:
            bulk_update_vehicles(edited_mezzi_df)
            st.success("✅ Parco Mezzi aggiornato con successo nel Database!")
            st.rerun()

        # SCHEDA MODIFICA / RINOMINA VEICOLO
        with st.expander("✏️ Rinomina Codice Mezzo / Dettaglio Singolo Veicolo", expanded=False):
            st.caption("Seleziona qualsiasi veicolo per modificarne la denominazione/codice identificativo. Se ridenomini il mezzo, l'anagrafica negozi aggiorna automaticamente i collegamenti:")

            veh_opts = df_vehicles["cod_mezzo"].tolist() if not df_vehicles.empty else []
            sel_veh_card = st.selectbox("Seleziona Veicolo da Modificare", veh_opts, key="sel_veh_card_edit")

            if sel_veh_card:
                v_match = df_vehicles[df_vehicles["cod_mezzo"] == sel_veh_card]
                if not v_match.empty:
                    v_row = v_match.iloc[0]
                    vm_c1, vm_c2, vm_c3 = st.columns(3)
                    with vm_c1:
                        e_v_cod = st.text_input("Codice Mezzo / Denominazione (Modificabile)", value=str(v_row.get("cod_mezzo", "")), key=f"v_c_cod_{sel_veh_card}").strip().upper()
                        t_opts = ["BILICO", "MOTRICE", "EUROCARGO", "FURGONE", "ALTRO"]
                        curr_t = str(v_row.get("tipo_mezzo", "MOTRICE") or "MOTRICE").strip().upper()
                        idx_t = t_opts.index(curr_t) if curr_t in t_opts else 1
                        e_v_tipo = st.selectbox("Tipologia Mezzo", t_opts, index=idx_t, key=f"v_c_tipo_{sel_veh_card}")

                    with vm_c2:
                        curr_cap_v = int(v_row.get("capienza_pedane", 18) or 18)
                        e_v_cap = st.number_input("Capienza Pedane (PLT)", min_value=1, max_value=150, value=curr_cap_v, step=1, key=f"v_c_cap_{sel_veh_card}")
                        att_v_opts = ["SI (Attivo)", "NO (Non Attivo)"]
                        curr_v_att = "SI (Attivo)" if str(v_row.get("attivo", "SI")).strip().upper() == "SI" else "NO (Non Attivo)"
                        e_v_att_sel = st.selectbox("Stato Operativo Veicolo", att_v_opts, index=att_v_opts.index(curr_v_att), key=f"v_c_att_{sel_veh_card}")
                        e_v_att = "SI" if "SI" in e_v_att_sel else "NO"

                    with vm_c3:
                        e_v_desc = st.text_input("Descrizione / Allestimento", value=str(v_row.get("descrizione", "") or ""), key=f"v_c_desc_{sel_veh_card}")
                        e_v_note = st.text_input("Note Operative", value=str(v_row.get("note", "") or ""), key=f"v_c_note_{sel_veh_card}")

                    if st.button(f"💾 SALVA MODIFICHE VEICOLO '{sel_veh_card}'", type="primary", use_container_width=True, key=f"btn_save_veh_card_{sel_veh_card}"):
                        if not e_v_cod:
                            st.error("Il codice del mezzo non può essere vuoto.")
                        else:
                            update_vehicle_record(sel_veh_card, {
                                "cod_mezzo": e_v_cod,
                                "tipo_mezzo": e_v_tipo,
                                "descrizione": e_v_desc,
                                "capienza_pedane": int(e_v_cap),
                                "attivo": e_v_att,
                                "note": e_v_note,
                            })
                            st.success(f"🎉 Veicolo **{e_v_cod}** salvato con successo nel Parco Mezzi!")
                            st.rerun()

        st.markdown('</div>', unsafe_allow_html=True)

        # --- 3. GESTIONE DIRETTA: AGGIUNGI & ELIMINA MEZZI (SEMPRE VISIBILE E IMMEDIATA) ---
        st.markdown('<div class="modern-card">', unsafe_allow_html=True)
        st.markdown('<div class="modern-section-title">⚡ Operazioni Rapide Parco Mezzi</div>', unsafe_allow_html=True)
        col_m_op1, col_m_op2 = st.columns([1.5, 1.5])

        with col_m_op1:
            st.markdown("##### ➕ Inserisci Nuovo Mezzo nel Parco")
            with st.form("form_add_new_vehicle", clear_on_submit=True):
                new_m_cod = st.text_input("Codice Mezzo (es. MOTRICE 20, BILICO 34)").strip().upper()
                vm1, vm2 = st.columns(2)
                with vm1:
                    new_m_tipo = st.selectbox("Tipologia", ["BILICO", "MOTRICE", "EUROCARGO", "FURGONE", "ALTRO"])
                    new_m_cap = st.number_input("Capienza Pedane (PLT)", min_value=1, max_value=150, value=18, step=1)
                with vm2:
                    new_m_att = st.selectbox("Stato Operativo", ["SI", "NO"])
                    new_m_desc = st.text_input("Descrizione / Allestimento").strip()
                new_m_note = st.text_input("Note Operative").strip()

                btn_add_veh_now = st.form_submit_button("➕ AGGIUNGI MEZZO AL PARCO", type="primary", use_container_width=True)
                if btn_add_veh_now:
                    if not new_m_cod:
                        st.error("Inserisci la denominazione del mezzo.")
                    elif not df_vehicles.empty and new_m_cod in df_vehicles["cod_mezzo"].values:
                        st.error(f"Il mezzo {new_m_cod} è già presente nel Parco Mezzi!")
                    else:
                        add_vehicle_record({
                            "cod_mezzo": new_m_cod,
                            "tipo_mezzo": new_m_tipo,
                            "descrizione": new_m_desc,
                            "capienza_pedane": int(new_m_cap),
                            "attivo": new_m_att,
                            "note": new_m_note,
                        })
                        st.success(f"✅ Mezzo **{new_m_cod}** ({new_m_cap} PLT) inserito con successo!")
                        st.rerun()

        with col_m_op2:
            st.markdown("##### 🗑️ Elimina Mezzo dal Parco")
            st.caption("Seleziona qualsiasi mezzo dalla lista (compresi quelli preimpostati che non usi) ed eliminalo con un clic:")
            m_del_options = df_vehicles["cod_mezzo"].tolist() if not df_vehicles.empty else []
            sel_v_to_delete = st.selectbox("Seleziona Veicolo da Eliminare", m_del_options, key="direct_del_veh_select")

            st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
            if sel_v_to_delete:
                if st.button(f"🗑️ ELIMINA MEZZO '{sel_v_to_delete}' ORA", type="primary", use_container_width=True, key="btn_direct_delete_veh_action"):
                    delete_vehicle_record(sel_v_to_delete)
                    st.success(f"✅ Mezzo **{sel_v_to_delete}** eliminato definitivamente dal Parco Mezzi!")
                    st.rerun()

            st.markdown("---")
            excel_m_buf = io.BytesIO()
            with pd.ExcelWriter(excel_m_buf, engine="openpyxl") as writer:
                df_vehicles.to_excel(writer, index=False, sheet_name="Parco Mezzi")
            excel_m_buf.seek(0)
            st.download_button(
                "📥 Esporta Parco Mezzi in Excel",
                data=excel_m_buf.read(),
                file_name="parco_mezzi_zara.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="btn_export_veh_xlsx",
            )

        st.markdown('</div>', unsafe_allow_html=True)


# PAGE 5: STORICO, CANCELLAZIONE MASSIVA & BACKUP CLOUD
# ==============================================================================
elif "Impostazioni" in menu or "Backup" in menu or "6." in menu:
    st.markdown('<div class="main-header">⚙️ Impostazioni, Invio Email, Cloud & Backup</div>', unsafe_allow_html=True)
    st.markdown('<div class="sub-header">Configurazione server SMTP per invio email operative, sincronizzazione Google Sheets, archivio storico e backup database.</div>', unsafe_allow_html=True)

    tab_email, tab_ftp_tms, tab_auto, tab_cloud_gs, tab_hist, tab_backup = st.tabs([
        "✉️ Posta & Parametri Invio Email",
        "📡 Connessione FTP TMS (BeOne)",
        "🤖 Automazione Martedì/Sabato & Cloud Sync",
        "🟢 Cloud Google Sheets (Apps Script)",
        "📊 Archivio & Storico Elaborazioni",
        "💾 Backup File Database (.db)",
    ])

    with tab_email:
        st.markdown("#### ✉️ Configurazione Invio Email & Parametri SMTP")
        st.markdown(
            "Configura i parametri del server di posta in uscita (SMTP) e gli indirizzi standard dei destinatari "
            "per l'inoltro automatico dei file dell'operativa (Sintesi e Flussi SGA)."
        )

        cfg_now = get_email_config()

        if "flash_preset_msg" in st.session_state:
            st.success(st.session_state.pop("flash_preset_msg"))

        # Inizializza chiavi in session_state se non presenti
        if "cfg_in_smtp_host" not in st.session_state:
            st.session_state["cfg_in_smtp_host"] = cfg_now.get("smtp_host", "")
        if "cfg_in_smtp_port" not in st.session_state:
            st.session_state["cfg_in_smtp_port"] = int(cfg_now.get("smtp_port", 587))
        if "cfg_in_smtp_sec" not in st.session_state:
            st.session_state["cfg_in_smtp_sec"] = cfg_now.get("smtp_security", "STARTTLS")
        if "cfg_in_sender_name" not in st.session_state:
            st.session_state["cfg_in_sender_name"] = cfg_now.get("sender_name", "Logistica Zara Hub")
        if "cfg_in_smtp_user" not in st.session_state:
            st.session_state["cfg_in_smtp_user"] = cfg_now.get("smtp_user", "")
        if "cfg_in_smtp_pass" not in st.session_state:
            st.session_state["cfg_in_smtp_pass"] = cfg_now.get("smtp_password", "")
        if "cfg_in_def_to" not in st.session_state:
            st.session_state["cfg_in_def_to"] = cfg_now.get("default_to", "operativa@trasporti.it, traffico@trasporti.it")
        if "cfg_in_def_cc" not in st.session_state:
            st.session_state["cfg_in_def_cc"] = cfg_now.get("default_cc", "")
        if "cfg_in_subj_tmpl" not in st.session_state:
            st.session_state["cfg_in_subj_tmpl"] = cfg_now.get("subject_template", "[ZARA LOGISTICS] File Operativa & Flussi SGA - Spedizione del {date}")

        def apply_preset(host: str, port: int, sec: str, prov_name: str):
            st.session_state["cfg_in_smtp_host"] = host
            st.session_state["cfg_in_smtp_port"] = port
            st.session_state["cfg_in_smtp_sec"] = sec
            cfg_now["smtp_host"] = host
            cfg_now["smtp_port"] = port
            cfg_now["smtp_security"] = sec
            save_email_config(cfg_now)
            st.session_state["flash_preset_msg"] = f"✅ Preimpostazione **{prov_name}** applicata nei campi: Host = `{host}`, Porta = `{port}`, Sicurezza = `{sec}`"
            st.rerun()

        # Preset rapidi
        st.markdown("##### 🚀 Preimpostazioni Rapide Provider (Clicca per compilare al volo i campi)")
        pr1, pr2, pr3, pr4, pr5 = st.columns(5)
        with pr1:
            if st.button("🔴 Gmail (Google)", use_container_width=True, key="preset_gmail"):
                apply_preset("smtp.gmail.com", 587, "STARTTLS", "Google Gmail")
        with pr2:
            if st.button("🔵 Microsoft 365", use_container_width=True, key="preset_m365"):
                apply_preset("smtp.office365.com", 587, "STARTTLS", "Microsoft 365 / Outlook")
        with pr3:
            if st.button("🟡 Aruba Webmail", use_container_width=True, key="preset_aruba"):
                apply_preset("smtps.aruba.it", 465, "SSL", "Aruba Webmail")
        with pr4:
            if st.button("🏢 Server Lacchi", use_container_width=True, key="preset_lacchi"):
                apply_preset("mail.lacchi.it", 587, "STARTTLS", "Server Lacchi SpA")
        with pr5:
            if st.button("🔄 Pulisci Host", use_container_width=True, key="preset_reset"):
                apply_preset("", 587, "STARTTLS", "Vuoto (Personalizzato)")

        st.markdown("<hr style='margin: 12px 0; border: none; border-top: 1px solid #E2E8F0;'>", unsafe_allow_html=True)

        col_s1, col_s2, col_s3 = st.columns([2, 1, 1.2])
        with col_s1:
            cfg_host = st.text_input("Server SMTP (Host)", placeholder="es. smtp.gmail.com o smtp.office365.com", key="cfg_in_smtp_host")
        with col_s2:
            cfg_port = st.number_input("Porta SMTP", min_value=1, max_value=65535, step=1, key="cfg_in_smtp_port")
        with col_s3:
            sec_opts = ["STARTTLS", "SSL", "NESSUNA"]
            curr_sec = str(st.session_state.get("cfg_in_smtp_sec", "STARTTLS")).upper()
            curr_sec_idx = sec_opts.index(curr_sec) if curr_sec in sec_opts else 0
            cfg_sec = st.selectbox("Protocollo Sicurezza", sec_opts, index=curr_sec_idx, key="cfg_in_smtp_sec")

        col_u1, col_u2, col_u3 = st.columns([1.5, 1.5, 1.5])
        with col_u1:
            cfg_name = st.text_input("Nome Visualizzato Mittente", value=cfg_now.get("sender_name", "Logistica Zara Hub"), key="cfg_in_sender_name")
        with col_u2:
            cfg_user = st.text_input("Indirizzo Email / Utente Login", value=cfg_now.get("smtp_user", ""), placeholder="es. operativa@lacchi.it", key="cfg_in_smtp_user")
        with col_u3:
            cfg_pass = st.text_input("Password SMTP / Password per le App", value=cfg_now.get("smtp_password", ""), type="password", key="cfg_in_smtp_pass")

        with st.expander("ℹ️ Istruzioni e Guida per le Password App (Gmail / Outlook / Aruba)", expanded=False):
            st.markdown("""
            - **Google Gmail**: Se sul tuo account Google è attiva l'autenticazione a 2 fattori, Google non consente di usare la password principale. Vai su *Gestisci il tuo Account Google > Sicurezza > Password per le app*, genera una nuova password denominata "Logistica Zara" (stringa di 16 lettere) e incollala qui. Host: `smtp.gmail.com`, Porta: `587`, Sicurezza: `STARTTLS`.
            - **Microsoft 365 / Outlook**: Richiede analogamente una *Password per le app* o abilitazione SMTP AUTH nel tenant aziendale. Host: `smtp.office365.com`, Porta: `587`, Sicurezza: `STARTTLS`.
            - **Aruba**: Host: `smtps.aruba.it`, Porta: `465`, Sicurezza: `SSL` (oppure Porta: `587`, Sicurezza: `STARTTLS`).
            """)

        st.markdown("<hr style='margin: 16px 0; border: none; border-top: 1px solid #E2E8F0;'>", unsafe_allow_html=True)
        st.markdown("##### 👥 Indirizzi di Invio Standard & Modello Predefinito")
        st.caption("Questi indirizzi appariranno precompilati in automatico ogni volta che generi i file dell'operativa in 'Previsione Arrivi':")

        col_d1, col_d2 = st.columns(2)
        with col_d1:
            cfg_to = st.text_input(
                "Destinatari Principali (A / TO - separati da virgola)",
                value=cfg_now.get("default_to", "operativa@trasporti.it, traffico@trasporti.it"),
                placeholder="es. operativa@lacchi.it, traffico@lacchi.it",
                key="cfg_in_def_to"
            )
        with col_d2:
            cfg_cc = st.text_input(
                "Destinatari in Copia (CC - separati da virgola, opzionale)",
                value=cfg_now.get("default_cc", ""),
                placeholder="es. direzione@lacchi.it, logistica@lacchi.it",
                key="cfg_in_def_cc"
            )

        cfg_subj = st.text_input(
            "Modello Oggetto Email (supporta placeholder {date})",
            value=cfg_now.get("subject_template", "[ZARA LOGISTICS] File Operativa & Flussi SGA - Spedizione del {date}"),
            key="cfg_in_subj_tmpl"
        )

        with st.expander("🛡️ Come rendere le credenziali email permanenti al 100% su Streamlit Cloud (Secrets)", expanded=False):
            st.markdown(
                "I parametri salvati vengono memorizzati nel database, nel file locale protetto e sincronizzati sul tuo Google Sheets.<br>"
                "Tuttavia, poiché Streamlit Cloud ricrea i container Linux ad ogni nuovo aggiornamento del codice su GitHub, "
                "il metodo raccomandato e **definitivo** per non doverli mai più reinserire è salvarli nei **Secrets di Streamlit**:<br><br>"
                "1. In basso a destra dell'app, clicca su <strong>'Manage app'</strong>.<br>"
                "2. Clicca su <strong>'Settings'</strong> (o icona ⚙️ / ⋮) e seleziona la scheda <strong>'Secrets'</strong>.<br>"
                "3. Incolla questo blocco e premi <strong>Save</strong>:<br>",
                unsafe_allow_html=True
            )
            secrets_example = (
                "[smtp]\n"
                f'smtp_host = "{cfg_host or "smtp.gmail.com"}"\n'
                f'smtp_port = {int(cfg_port) if cfg_port else 587}\n'
                f'smtp_user = "{cfg_user or "tua_email@gmail.com"}"\n'
                f'smtp_password = "{cfg_pass or "tua_password_app_16_caratteri"}"\n'
                f'smtp_security = "{cfg_sec or "STARTTLS"}"\n'
                f'sender_name = "{cfg_name or "Logistica Zara Hub"}"\n'
                f'default_to = "{cfg_to or "operativa@trasporti.it, traffico@trasporti.it"}"\n'
                f'default_cc = "{cfg_cc or ""}"\n'
            )
            st.code(secrets_example, language="toml")

        st.markdown("<hr style='margin: 16px 0; border: none; border-top: 1px solid #E2E8F0;'>", unsafe_allow_html=True)

        # Test Connessione & Salvataggio
        col_act1, col_act2 = st.columns([1.5, 2])
        with col_act1:
            st.markdown("##### 💾 Salvataggio Configurazione")
            if st.button("💾 SALVA CONFIGURAZIONE EMAIL", type="primary", use_container_width=True, key="btn_save_email_cfg"):
                updated_cfg = {
                    "smtp_host": cfg_host.strip(),
                    "smtp_port": int(cfg_port),
                    "smtp_security": cfg_sec,
                    "sender_name": cfg_name.strip(),
                    "smtp_user": cfg_user.strip(),
                    "smtp_password": cfg_pass.strip(),
                    "default_to": cfg_to.strip(),
                    "default_cc": cfg_cc.strip(),
                    "subject_template": cfg_subj.strip(),
                    "body_template": cfg_now.get("body_template", "")
                }
                save_email_config(updated_cfg)
                st.success("✅ Configurazione email salvata nel database, nel file locale e sincronizzata su Google Sheets!")
                st.rerun()

        with col_act2:
            st.markdown("##### 🧪 Test Connessione & Invio Prova")
            col_t_in, col_t_btn = st.columns([2, 1.2])
            with col_t_in:
                test_addr = st.text_input("Invia email di prova a:", value=cfg_user if cfg_user else "", placeholder="indirizzo@dominio.it", key="cfg_test_email_addr")
            with col_t_btn:
                st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                test_clicked = st.button("🧪 Invia Test Ora", use_container_width=True, key="btn_exec_test_email")

            if test_clicked:
                if not test_addr:
                    st.warning("Inserisci un indirizzo email a cui inviare la prova.")
                else:
                    curr_test_cfg = {
                        "smtp_host": cfg_host.strip(),
                        "smtp_port": int(cfg_port),
                        "smtp_security": cfg_sec,
                        "sender_name": cfg_name.strip(),
                        "smtp_user": cfg_user.strip(),
                        "smtp_password": cfg_pass.strip(),
                    }
                    with st.spinner(f"Tentativo di connessione a {cfg_host.strip()}:{cfg_port}..."):
                        ok_test, msg_test = send_test_email(test_addr, smtp_config=curr_test_cfg)
                        if ok_test:
                            st.success(f"🎉 **{msg_test}**")
                        else:
                            st.error(f"❌ **{msg_test}**")


    with tab_ftp_tms:
        st.markdown("#### 📡 Server FTP TMS — Invio Telematico File XML (BeOne / Nova Systems)")
        st.markdown(
            "Configurazione del server FTP aziendale per l'inoltro a **singolo click** dei file XML "
            "non compressi direttamente nella cartella di ricezione ordini del TMS."
        )

        from src.ftp_uploader import get_tms_ftp_config, save_tms_ftp_config, diagnose_tms_ftp_connection, get_outbound_ip_info
        ftp_cfg_view = get_tms_ftp_config()
        egress_info = get_outbound_ip_info()

        st_stat_badge = "🟢 IP STATICO AZIENDALE" if egress_info["is_static"] else "🟡 IP DINAMICO (POOL CLOUD)"
        st.markdown(f"""
        <div style="background: #F0F9FF; border: 2px solid #BAE6FD; border-radius: 10px; padding: 14px 18px; margin: 12px 0 16px 0;">
            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;">
                <span style="font-size: 13px; font-weight: 800; color: #0369A1; text-transform: uppercase;">🌐 TELEMETRIA IP PUBBLICO DI USCITA (PER WHITELIST FIREWALL)</span>
                <span style="font-size: 11.5px; font-weight: 800; background: {'#DCFCE7' if egress_info['is_static'] else '#FEF3C7'}; color: {'#15803D' if egress_info['is_static'] else '#B45309'}; padding: 2px 10px; border-radius: 9999px;">{st_stat_badge}</span>
            </div>
            <div style="font-size: 24px; font-weight: 900; color: #0F172A; margin-top: 4px; letter-spacing: -0.5px;">
                {egress_info['ip']}
            </div>
            <div style="font-size: 12.5px; color: #334155; margin-top: 3px;">
                Provider Rilevato: <strong>{egress_info['provider']}</strong> &nbsp;|&nbsp; Reverse DNS: <code>{egress_info['reverse_dns']}</code>
            </div>
            <div style="font-size: 11.5px; color: #64748B; margin-top: 6px;">
                Se il server FTP aziendale di Lacchi è protetto da firewall perimetrale, questo è l'indirizzo IP da autorizzare (whitelisting) per accettare le connessioni in ingresso sulla porta {ftp_cfg_view['port']}.
            </div>
        </div>
        """, unsafe_allow_html=True)

        with st.form("form_ftp_settings"):
            cf1, cf2 = st.columns([1.5, 1.5])
            with cf1:
                in_f_host = st.text_input("Server Host FTP / Indirizzo IP", value=ftp_cfg_view["host"], key="cfg_view_ftp_host", help="Nome host (es. servizi.lacchi.com) oppure IP pubblico/interno (es. 46.44.235.41)")
                in_f_port = st.number_input("Porta FTP", min_value=1, max_value=65535, value=int(ftp_cfg_view["port"]), key="cfg_view_ftp_port")
                in_f_user = st.text_input("Nome Utente", value=ftp_cfg_view["user"], key="cfg_view_ftp_user")
            with cf2:
                in_f_pw = st.text_input("Password FTP", value=ftp_cfg_view["password"], type="password", key="cfg_view_ftp_pw")
                in_f_dir = st.text_input("Cartella Remota Destinazione", value=ftp_cfg_view["remote_dir"], key="cfg_view_ftp_dir")
                in_f_tls = st.checkbox("Usa crittografia FTPS (TLS/SSL esplicito)", value=bool(ftp_cfg_view.get("use_tls", False)), key="cfg_view_ftp_tls")
            
            c_btn_f1, c_btn_f2 = st.columns([1.5, 1.5])
            with c_btn_f1:
                btn_save_ftp = st.form_submit_button("💾 SALVA CONFIGURAZIONE FTP", type="primary", use_container_width=True)
            with c_btn_f2:
                btn_test_ftp = st.form_submit_button("🔌 ESEGUI DIAGNOSTICA DI RETE & FTP", use_container_width=True)

        if btn_save_ftp:
            new_ftp_data = {
                "host": in_f_host.strip(),
                "port": int(in_f_port),
                "user": in_f_user.strip(),
                "password": in_f_pw.strip(),
                "remote_dir": in_f_dir.strip(),
                "use_tls": in_f_tls,
                "timeout": 30,
                "passive_mode": True
            }
            save_tms_ftp_config(new_ftp_data)
            st.success("✅ Configurazione FTP salvata con successo!")
            st.rerun()

        if btn_test_ftp:
            test_cfg = {
                "host": in_f_host.strip(),
                "port": int(in_f_port),
                "user": in_f_user.strip(),
                "password": in_f_pw.strip(),
                "remote_dir": in_f_dir.strip(),
                "use_tls": in_f_tls,
                "timeout": 15
            }
            with st.spinner(f"Diagnostica di rete verso {test_cfg['host']}:{test_cfg['port']} in corso..."):
                diag = diagnose_tms_ftp_connection(test_cfg)
                st.markdown("##### 🔍 Risultati Diagnostica di Rete Passo-Passo:")
                for s in diag["steps"]:
                    if s["status"] == "ok":
                        st.markdown(f"✅ **{s['step']}**: {s['detail']}")
                    else:
                        st.markdown(f"❌ **{s['step']}**: <span style='color:#DC2626; font-weight:700;'>{s['detail']}</span>", unsafe_allow_html=True)
                if diag["status"] == "ok":
                    st.success(f"🎉 {diag['message']}")
                else:
                    st.error(f"❌ {diag['message']}")

        st.markdown("---")
        st.markdown("#### ☁️ Alternativa: Google Cloud Storage (Flusso PULL — Zero Porte Firewall)")
        st.markdown(
            "Se non desideri aprire porte in ingresso sul firewall WatchGuard, l'applicazione può depositare "
            "gli XML su un **Bucket Google Cloud Storage gratuito (5 GB/mese Free Tier)**. "
            "Dal tuo server o PC dell'ufficio puoi prelevare i file in automatico con un solo clic usando lo script Windows sottostante."
        )

        from src.gcs_storage import (
            get_gcs_config,
            save_gcs_config,
            generate_windows_download_script,
            generate_windows_unpacker_script,
        )
        gcs_cfg_view = get_gcs_config()

        unpacker_bat_code = generate_windows_unpacker_script(gcs_cfg_view)
        st.markdown("##### ⚡ Metodo 1 (Consigliato - Zero Cloud): Auto-Estrattore da Download in 1-Click")
        st.info(
            "Questo strumento **non richiede nessuna configurazione Google Cloud, né bucket, né permessi**.\n\n"
            "1. Clicca su **'Scarica Tutti gli XML (.zip)'** nel portale (il file finisce nei tuoi *Download*).\n"
            "2. Fai doppio clic su questo file `.bat` sul tuo desktop: cerca l'ultimo zip scaricato, estrae all'istante tutti gli XML singoli direttamente in `C:\\IMPORT_SGA\\RICEZIONE_ORDINI\\ZARA` ed elimina l'archivio temporaneo."
        )
        st.download_button(
            "⚡ Scarica Auto-Estrattore Download (.bat)",
            data=unpacker_bat_code.encode("utf-8"),
            file_name="estrai_xml_download.bat",
            mime="application/x-bat",
            type="primary",
            use_container_width=True,
            key="btn_dl_unpacker_bat",
        )

        st.markdown("---")
        st.markdown("##### ☁️ Metodo 2: Sincronizzazione da Google Cloud Storage")

        with st.form("form_gcs_settings"):
            cg1, cg2 = st.columns([1.5, 1.5])
            with cg1:
                in_gcs_bkt = st.text_input("Nome Bucket Google Cloud Storage", value=gcs_cfg_view["bucket_name"], key="cfg_gcs_bucket_in", help="Nome del bucket creato su Google Cloud Console (es. lacchi-tms-zara)")
                in_gcs_pfx = st.text_input("Prefisso Cartella Remota", value=gcs_cfg_view["remote_prefix"], key="cfg_gcs_prefix_in")
            with cg2:
                in_gcs_loc = st.text_input("Cartella Locale Server BeOne", value=gcs_cfg_view["local_destination_dir"], key="cfg_gcs_loc_in", help="Percorso fisico della cartella sul server Windows in cui depositare i file")

            btn_save_gcs = st.form_submit_button("💾 SALVA CONFIGURAZIONE GOOGLE CLOUD STORAGE", type="primary", use_container_width=True)
            if btn_save_gcs:
                save_gcs_config({
                    "bucket_name": in_gcs_bkt.strip(),
                    "remote_prefix": in_gcs_pfx.strip(),
                    "local_destination_dir": in_gcs_loc.strip(),
                })
                st.success("✅ Configurazione Google Cloud Storage salvata!")
                st.rerun()

        ps1_code, bat_code = generate_windows_download_script(gcs_cfg_view)
        st.caption("Il file `.bat` qui sotto e autonomo e mantiene la finestra aperta per mostrare chiaramente errori o conferme:")
        cs1, cs2 = st.columns(2)
        with cs1:
            st.download_button(
                "📥 Scarica Lanciatore GCS Autonomo (.bat)",
                data=bat_code.encode("utf-8"),
                file_name="scarica_xml_tms.bat",
                mime="application/x-bat",
                type="secondary",
                use_container_width=True,
                key="btn_dl_gcs_bat"
            )
        with cs2:
            st.download_button(
                "📥 Scarica Script PowerShell (.ps1)",
                data=ps1_code.encode("utf-8"),
                file_name="scarica_xml_tms.ps1",
                mime="text/plain",
                use_container_width=True,
                key="btn_dl_gcs_ps1"
            )

        st.markdown("---")
        st.markdown("##### 🤖 Metodo 3 (Trick A): Sincronizzazione Automatica Senza Toccare Nulla (Task Scheduler Windows)")
        st.info(
            "Installa un'attività pianificata invisibile su Windows che controlla ogni 10 minuti il Cloud Storage: "
            "appena l'operativa o l'automazione Martedì/Sabato genera i file XML, questi vengono depositati istantaneamente "
            "nella cartella locale del TMS BeOne (`C:\\IMPORT_SGA\\RICEZIONE_ORDINI\\ZARA`) senza alcun bisogno di aprire porte sul firewall."
        )
        from src.gcs_storage import generate_windows_autosync_installer_script
        autosync_bat = generate_windows_autosync_installer_script(gcs_cfg_view)
        st.download_button(
            "⚡ Scarica Installer Windows Sync Automatico (.bat) — Trick A",
            data=autosync_bat.encode("utf-8"),
            file_name="installa_sync_automatico_tms.bat",
            mime="application/x-bat",
            type="primary",
            use_container_width=True,
            key="btn_dl_autosync_ftp_bat",
        )

    with tab_auto:
        st.markdown("#### 🤖 Automazione Martedì & Venerdì (Estrazione Extranet + XML Cloud + Invio Email + Profumi)")
        st.markdown(
            "Questa automazione esegue il flusso completo nei giorni di arrivo dei mezzi (**Martedì** e **Venerdì**):\n"
            "1. **Scorporo Profumi da Email**: legge in automatico l'ultima email ricevuta con i quantitativi dei profumi;\n"
            "2. **Estrazione Extranet**: prelievo automatico degli ordini con le credenziali salvate;\n"
            "3. **Elaborazione Giri & Bolle**: calcolo consegne `/0 STD` e `/9 DOPPIA` e applicazione dei profumi;\n"
            "4. **File XML TMS**: generazione dei singoli file XML e upload sul Bucket Cloud (Trick A / PULL zero firewall);\n"
            "5. **Spedizione Email**: invio dell'email operativa con gli allegati selezionati ai destinatari configurati."
        )

        st.info(
            "📅 **Regola Consegne (Switch dal 13 Dicembre 2026):**\n"
            "- **Arrivi Martedì**: Consegne invariate tutto l'anno a **Mercoledì (`/0 STD`)** e **Giovedì (`/9 DOPPIA`)**.\n"
            "- **Arrivi Venerdì**: Fino al 12/12/2026 consegna **Sabato (`/0 STD`)** e **Domenica (`/9 DOPPIA`)**; "
            "dal **13 Dicembre 2026 in poi** diventa automaticamente **Domenica (`/0 STD`)** e **Lunedì (`/9 DOPPIA`)**."
        )

        auto_cfg_tab = get_auto_operativa_config()

        with st.form("form_auto_operativa_settings"):
            c_a1, c_a2, c_a3, c_a4 = st.columns([1.1, 1.1, 1.1, 1.2])
            with c_a1:
                t_au_en = st.checkbox("🟢 Attiva Scheduler Automatico", value=bool(auto_cfg_tab.get("enabled", True)), key="t_au_en")
            with c_a2:
                t_au_tue = st.checkbox("📅 Ogni Martedì (LUN-MER)", value=bool(auto_cfg_tab.get("run_on_tuesday", True)), key="t_au_tue")
            with c_a3:
                t_au_fri = st.checkbox("📅 Ogni Venerdì (GIOV-DOM)", value=bool(auto_cfg_tab.get("run_on_friday", True)), key="t_au_fri")
            with c_a4:
                t_au_time = st.text_input(
                    "⏰ Orario Avvio (HH:MM)",
                    value=str(auto_cfg_tab.get("schedule_time", "08:00")),
                    help="Orario italiano (Europe/Rome) in cui far partire il processo.",
                    key="t_au_time",
                )

            t_au_fetch_perf = st.checkbox(
                "📧 Scorporo Profumi Automatico da Email prima di ogni elaborazione",
                value=bool(auto_cfg_tab.get("auto_fetch_perfumes_from_email", True)),
                key="t_au_fetch_perf",
                help="Legge i pezzi profumi per negozio dall'ultima email ricevuta (oggetto contenente 'profumi', 'scorporo' o 'pezzi').",
            )

            st.markdown("**📎 Allegati Email:**")
            col_att1, col_att2, col_att3, col_att4 = st.columns(4)
            with col_att1:
                t_att_sin = st.checkbox("Sintesi_Operativa.xlsx", value=bool(auto_cfg_tab.get("attach_sintesi", True)), key="t_au_sin")
            with col_att2:
                t_att_zar = st.checkbox("ZARA.xlsx", value=bool(auto_cfg_tab.get("attach_zara", True)), key="t_au_zar")
            with col_att3:
                t_att_s0 = st.checkbox("barrazero_Sga.xlsx", value=bool(auto_cfg_tab.get("attach_sga0", False)), key="t_au_s0")
            with col_att4:
                t_att_s9 = st.checkbox("barranove_Sga.xlsx", value=bool(auto_cfg_tab.get("attach_sga9", False)), key="t_au_s9")

            btn_save_auto_tab = st.form_submit_button("💾 SALVA CONFIGURAZIONE SCHEDULER", type="primary", use_container_width=True)
            if btn_save_auto_tab:
                save_auto_operativa_config({
                    "enabled": bool(t_au_en),
                    "run_on_tuesday": bool(t_au_tue),
                    "run_on_friday": bool(t_au_fri),
                    "schedule_time": t_au_time.strip() or "08:00",
                    "auto_fetch_perfumes_from_email": bool(t_au_fetch_perf),
                    "attach_sintesi": bool(t_att_sin),
                    "attach_zara": bool(t_att_zar),
                    "attach_sga0": bool(t_att_s0),
                    "attach_sga9": bool(t_att_s9),
                })
                st.success("✅ Configurazione automazione salvata!")
                st.rerun()

        if auto_cfg_tab.get("last_auto_run_timestamp"):
            st.markdown(f"**📌 Ultima esecuzione registrata:** `{auto_cfg_tab.get('last_auto_run_timestamp')}` — {auto_cfg_tab.get('last_auto_run_summary', '')}")

        st.markdown("---")
        st.markdown("##### 📧 Parametri IMAP per Lettura Email Profumi")
        from src.perfume_inbox import get_perfume_inbox_config, save_perfume_inbox_config, fetch_latest_perfumes_from_email
        p_inbox_cfg = get_perfume_inbox_config()

        with st.form("form_perfume_inbox_settings"):
            cp1, cp2, cp3 = st.columns(3)
            with cp1:
                in_p_host = st.text_input("Host Server IMAP", value=p_inbox_cfg.get("imap_host", ""), help="es. imap.gmail.com, imaps.aruba.it, outlook.office365.com")
            with cp2:
                in_p_port = st.number_input("Porta IMAP (SSL)", min_value=1, max_value=65535, value=int(p_inbox_cfg.get("imap_port", 993)))
            with cp3:
                in_p_user = st.text_input("Utente / Email IMAP", value=p_inbox_cfg.get("imap_user", ""))

            cp4, cp5 = st.columns(2)
            with cp4:
                in_p_pass = st.text_input("Password IMAP / Password App", value=p_inbox_cfg.get("imap_password", ""), type="password")
            with cp5:
                in_p_kw = st.text_input("Parole chiave nell'oggetto (separate da virgola)", value=", ".join(p_inbox_cfg.get("subject_keywords", ["profum", "scorporo", "pezzi"])))

            c_btn_p1, c_btn_p2 = st.columns(2)
            with c_btn_p1:
                btn_save_p_inbox = st.form_submit_button("💾 SALVA PARAMETRI IMAP EMAIL PROFUMI", type="primary", use_container_width=True)
            with c_btn_p2:
                btn_test_p_inbox = st.form_submit_button("🔍 TEST LETTURA EMAIL PROFUMI ORA", use_container_width=True)

            if btn_save_p_inbox:
                kw_list = [x.strip() for x in in_p_kw.split(",") if x.strip()]
                save_perfume_inbox_config({
                    "imap_host": in_p_host.strip(),
                    "imap_port": int(in_p_port),
                    "imap_user": in_p_user.strip(),
                    "imap_password": in_p_pass.strip(),
                    "subject_keywords": kw_list or ["profum", "scorporo", "pezzi"],
                })
                st.success("✅ Parametri IMAP per lettura profumi salvati!")
                st.rerun()

            if btn_test_p_inbox:
                kw_list = [x.strip() for x in in_p_kw.split(",") if x.strip()]
                test_override = {
                    "imap_host": in_p_host.strip(),
                    "imap_port": int(in_p_port),
                    "imap_user": in_p_user.strip(),
                    "imap_password": in_p_pass.strip(),
                    "subject_keywords": kw_list,
                }
                with st.spinner("Connessione IMAP e scansione casella postale in corso..."):
                    test_p_res = fetch_latest_perfumes_from_email(test_override)
                    if test_p_res.get("status") == "ok":
                        p_it = test_p_res.get("perfumes", {})
                        st.success(f"🎉 Successo! Trovata email *'{test_p_res.get('subject')}'* inviata da *{test_p_res.get('sender')}* il {test_p_res.get('date')}.")
                        st.markdown("**🧴 Quantità profumi pervenute:**")
                        for sid, val in p_it.items():
                            st.write(f"- Negozio **{sid}**: `{int(val)}` pezzi")
                    else:
                        st.warning(f"ℹ️ {test_p_res.get('message')}")

        st.markdown("---")
        st.markdown("##### 📥 Trick A: Sincronizzazione Automatica XML su Server Windows BeOne (Zero Firewall)")
        st.caption("Scarica ed esegui una sola volta questo file `.bat` con diritti di amministratore sul server o PC locale per installare l'Attività Pianificata di Windows che scarica gli XML ogni 10 minuti in `C:\\IMPORT_SGA\\RICEZIONE_ORDINI\\ZARA`:")
        from src.gcs_storage import generate_windows_autosync_installer_script, get_gcs_config
        gcs_curr_cfg = get_gcs_config()
        auto_sync_installer_bat = generate_windows_autosync_installer_script(gcs_curr_cfg)
        st.download_button(
            "⚡ Scarica Installer Sincronizzazione Windows (.bat) — Trick A",
            data=auto_sync_installer_bat.encode("utf-8"),
            file_name="installa_sync_automatico_tms.bat",
            mime="application/x-bat",
            type="primary",
            use_container_width=True,
            key="btn_dl_autosync_tab_bat",
        )

        st.markdown("---")
        st.markdown("##### ⚡ Test Manuale Immediato")
        if st.button("🚀 Esegui Ora Ciclo Completo (Estrazione Extranet + XML + Invio Email)", type="secondary", use_container_width=True, key="btn_test_auto_tab"):
            with st.spinner("Esecuzione ciclo in corso (Scraping -> Pipeline -> XML -> Invio Email)..."):
                test_res = execute_auto_operativa_run(force=True)
                if test_res.get("status") == "ok":
                    st.success(f"🎉 Ciclo completato con successo! Run #{test_res['run_id']} generata. Controlla la casella email e la cartella XML.")
                else:
                    st.error(f"❌ Errore durante l'esecuzione del ciclo: {test_res.get('message')}")

    with tab_cloud_gs:
        st.markdown("#### 🟢 Collegamento Permanente a Google Sheets (tramite Apps Script)")
        st.info("""
        Collegando l'applicazione a un **Foglio Google** sul tuo Drive, ogni modifica a **Negozi, Giri, Autisti, Bolle e Previsioni** viene salvata in tempo reale anche sul tuo Google Sheet.
        Inoltre, quando l'app gira su **Streamlit Cloud**, ricarica automaticamente tutti i tuoi dati da Google Sheets ad ogni avvio.
        """)

        curr_url = get_cloud_url()
        new_url = st.text_input(
            "🔗 URL Web App di Google Apps Script (termina con `/exec`):",
            value=curr_url,
            placeholder="https://script.google.com/macros/s/AKfycb.../exec",
        )

        col_gs1, col_gs2, col_gs3 = st.columns(3)
        with col_gs1:
            if st.button("💾 Salva URL Google Script", type="primary", use_container_width=True):
                set_cloud_url(new_url)
                st.success("✅ URL Google Apps Script salvato!")
                st.rerun()
        with col_gs2:
            if st.button("☁️ Invia Dati Attuali a Google Sheets (Push)", use_container_width=True, disabled=not bool(curr_url)):
                with st.spinner("Invio di tutte le tabelle (Negozi, Bolle, Storico) al tuo Foglio Google..."):
                    res_push = push_tables_to_cloud()
                    if res_push.get("status") == "ok":
                        st.success(f"✅ Sincronizzazione completata! Fogli aggiornati: {', '.join(res_push.get('updated', []))}")
                    else:
                        st.error(f"❌ Errore sincronizzazione: {res_push.get('message')}")
        with col_gs3:
            if st.button("📥 Ricarica Dati da Google Sheets (Pull)", use_container_width=True, disabled=not bool(curr_url)):
                with st.spinner("Lettura tabelle dal Foglio Google..."):
                    res_pull = pull_all_from_cloud()
                    if res_pull.get("status") == "ok":
                        st.success(f"✅ Dati ricaricati da Google Sheets: {res_pull.get('restored')}")
                        st.rerun()
                    else:
                        st.error(f"❌ Errore lettura: {res_pull.get('message')}")

        with st.expander("📜 Clicca qui per copiare il codice Google Apps Script da incollare nel tuo Foglio Google"):
            script_path = Path(__file__).resolve().parent / "google_apps_script_db.js"
            if script_path.exists():
                st.code(script_path.read_text(encoding="utf-8"), language="javascript")

        with st.expander("🔐 Credenziali Extranet Inditex (Salvate per il Prelievo Automatico)"):
            st.caption("Queste credenziali sono già salvate nel sistema per non doverle mai inserire nella schermata giornaliera. Modificale qui solo in caso di cambio password su Inditex:")
            saved_u, saved_p = get_extranet_credentials()
            c_eu, c_ep = st.columns(2)
            with c_eu:
                new_ext_u = st.text_input("Utente Extranet", value=saved_u, key="cfg_ext_u")
            with c_ep:
                new_ext_p = st.text_input("Password Extranet", value=saved_p, type="password", key="cfg_ext_p")
            if st.button("💾 Salva Credenziali Extranet", type="primary", key="btn_save_ext_creds"):
                set_extranet_credentials(new_ext_u, new_ext_p)
                st.success("✅ Credenziali Extranet salvate con successo!")

    with tab_hist:
        runs = get_all_runs()
        if runs.empty:
            st.info("Nessuna elaborazione salvata nello storico.")
        else:
            # Cancellazione Massiva in primo piano
            st.markdown("#### 🗑️ Cancellazione Massiva Elaborazioni")
            run_id_list = [int(r["id"]) for _, r in runs.iterrows()]
            run_label_map = {
                int(r["id"]): f"Run #{int(r['id'])} - {format_date_it(r['run_date'])} ({r['cycle_type']}) : {format_number_it(r['total_bultos'], 0)} colli | {format_number_it(r['total_volume'], 2)} m³"
                for _, r in runs.iterrows()
            }

            cs_b1, cs_b2, cs_b3, cs_b4 = st.columns([1.2, 1.2, 1.8, 1.8])
            with cs_b1:
                if st.button("☑️ Seleziona Tutte", use_container_width=True, key="btn_sel_all_runs"):
                    st.session_state["mass_del_sel_runs"] = list(run_id_list)
                    st.rerun()
            with cs_b2:
                if st.button("🔄 Deseleziona Tutte", use_container_width=True, key="btn_desel_all_runs"):
                    st.session_state["mass_del_sel_runs"] = []
                    st.rerun()

            default_sel = [x for x in st.session_state.get("mass_del_sel_runs", []) if x in run_id_list]
            selected_mass_ids = st.multiselect(
                "Seleziona le elaborazioni da eliminare:",
                options=run_id_list,
                default=default_sel,
                format_func=lambda x: run_label_map.get(x, f"Run #{x}"),
                key="mass_del_multiselect",
            )
            st.session_state["mass_del_sel_runs"] = selected_mass_ids

            with cs_b3:
                if selected_mass_ids:
                    with st.popover(f"🗑️ Elimina Selezionate ({len(selected_mass_ids)})", use_container_width=True):
                        st.warning(f"Confermi l'eliminazione definitiva di **{len(selected_mass_ids)}** elaborazioni?")
                        if st.button("Conferma Eliminazione Multipla", type="primary", use_container_width=True, key="btn_confirm_mass_del"):
                            with st.spinner(f"🗑️ Eliminazione di {len(selected_mass_ids)} elaborazioni in corso... Attendere prego"):
                                n_del = delete_runs(selected_mass_ids)
                                st.session_state["mass_del_sel_runs"] = []
                                if "last_run" in st.session_state and st.session_state["last_run"].get("run_id") in selected_mass_ids:
                                    del st.session_state["last_run"]
                                st.success(f"Eliminate {n_del} elaborazioni!")
                                st.rerun()
                else:
                    st.button("🗑️ Elimina Selezionate (0)", disabled=True, use_container_width=True)

            with cs_b4:
                with st.popover("⚠️ Svuota Intero Storico", use_container_width=True):
                    st.error("Questa azione azzera tutte le elaborazioni dallo storico (anagrafica e bolle restano intatte).")
                    if st.button("Conferma Svuotamento Totale", type="primary", use_container_width=True, key="btn_confirm_clear_all"):
                        with st.spinner("⚠️ Svuotamento totale dello storico in corso... Attendere prego"):
                            n_del = clear_all_runs()
                            st.session_state["mass_del_sel_runs"] = []
                            if "last_run" in st.session_state:
                                del st.session_state["last_run"]
                            st.success(f"Storico azzerato ({n_del} run eliminate)!")
                            st.rerun()

            st.markdown("---")
            runs_disp = runs.copy()
            runs_disp["run_date"] = runs_disp["run_date"].apply(format_date_it)
            show_cols = [c for c in ["id", "run_date", "cycle_type", "total_bultos", "total_volume", "total_weight", "total_pedane", "notes", "created_at"] if c in runs_disp.columns]
            st.dataframe(runs_disp[show_cols], use_container_width=True, height=320)

    with tab_backup:
        st.markdown("#### ☁️ Portabilità del Sistema (Indipendenza dal Singolo PC)")
        st.info("""
        Tutti i dati dell'applicazione (**Anagrafica Negozi, Giri, Autisti, Bolle di Consegna e Storico Previsioni**) sono contenuti in un unico database portabile SQLite (`zara_history.db`).
        - Puoi **scaricare una copia di backup** in qualsiasi momento.
        - Puoi **ripristinare il database** su qualsiasi altro PC o server cloud semplicemente caricando il file `.db` qui sotto.
        """)

        cb1, cb2 = st.columns(2)
        with cb1:
            st.markdown("##### 📥 1. Scarica Backup Completo Database")
            if DB_PATH.exists():
                with open(DB_PATH, "rb") as f_db:
                    st.download_button(
                        "💾 SCARICA DATABASE COMPLETO (zara_history.db)",
                        data=f_db.read(),
                        file_name=f"zara_history_backup_{datetime.now().strftime('%Y%m%d')}.db",
                        mime="application/octet-stream",
                        type="primary",
                        use_container_width=True,
                    )
        with cb2:
            st.markdown("##### 📤 2. Ripristina Database da File `.db`")
            up_db = st.file_uploader("Seleziona file database (.db / .sqlite)", type=["db", "sqlite", "sqlite3"], key="restore_db_uploader")
            if up_db is not None:
                if st.button("🔄 RIPRISTINA DATABASE CARICATO", type="primary", use_container_width=True):
                    raw_db = up_db.read()
                    with open(DB_PATH, "wb") as f_out:
                        f_out.write(raw_db)
                    init_db()
                    init_bolle_tables()
                    st.success("✅ Database ripristinato con successo!")
                    st.rerun()


# ==============================================================================
# BARRA DI NAVIGAZIONE MOBILE TOUCH FISSA IN BASSO (SOLO SE PIU' MODULI ATTIVI)
# ==============================================================================
if len(MENU_OPTIONS) > 1:
    st.markdown('<div class="mobile-bottom-nav">', unsafe_allow_html=True)
    mob_bot_cols = st.columns(len(MENU_OPTIONS))
    for mb_idx, mb_opt in enumerate(MENU_OPTIONS):
        mb_short = mb_opt.split(". ")[-1] if ". " in mb_opt else mb_opt
        mb_icon = mb_opt.split(" ")[0] if " " in mb_opt else "📌"
        mb_is_act = (st.session_state.get("active_nav") == mb_opt)
        with mob_bot_cols[mb_idx]:
            if st.button(f"{mb_icon} {mb_short}", key=f"mob_fixed_bot_{mb_idx}", type="primary" if mb_is_act else "secondary", use_container_width=True):
                st.session_state["active_nav"] = mb_opt
                st.session_state["nav_menu"] = mb_opt
                st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)
