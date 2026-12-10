import os
from typing import Any, Dict, List, Tuple
import streamlit as st

from complaints_module import get_complaints_notifications_count, render_complaints_module
from kpi_module import get_lab_logo_data_uri
from db import fetch_table, insert_record, update_record, write_audit_log
from regulations_module import render_regulations_module
from ui_components import (
    get_employee_pr_adv_notifications_count,
    get_pending_approvals_count,
    render_admin_and_staff,
    render_approvals_inbox,
    render_attendance_and_payroll,
    render_basic_employee_profile,
    render_dashboard,
    render_kpis_module,
    render_leaves_module,
    render_penalties_rewards_advances,
    render_reports_module,
)

st.set_page_config(
    page_title="معامل أ.د. أسامة عبد المتعال منصور",
    page_icon="🏥",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800&display=swap');

        [data-testid="stSidebar"], [data-testid="collapsedControl"] {
            display: none !important;
        }

        html, body, .stApp, .main, [data-testid="stAppViewContainer"], [data-testid="stHeader"],
        [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
        [data-testid="stText"], p, span, div, label, h1, h2, h3, h4, h5, h6 {
            font-family: 'Cairo', sans-serif !important;
            font-size: 14px !important;
            direction: rtl !important;
            text-align: right !important;
        }

        .stApp {
            background-color: #f4f7f9 !important;
        }

        input, textarea, select,
        [data-testid="stTextInput"] input,
        [data-testid="stNumberInput"] input,
        [data-testid="stDateInput"] input,
        [data-testid="stTimeInput"] input,
        [data-testid="stTextArea"] textarea {
            text-align: center !important;
            font-weight: 800 !important;
            font-size: 14.5px !important;
            color: #0f172a !important;
            -webkit-text-fill-color: #0f172a !important;
        }
        input:disabled, textarea:disabled,
        [data-testid="stTextInput"] input:disabled,
        [data-testid="stNumberInput"] input:disabled,
        [data-testid="stDateInput"] input:disabled,
        [data-testid="stTimeInput"] input:disabled {
            text-align: center !important;
            font-weight: 800 !important;
            font-size: 14.5px !important;
            color: #0f4c5c !important;
            -webkit-text-fill-color: #0f4c5c !important;
            opacity: 1 !important;
        }
        input::placeholder, textarea::placeholder {
            text-align: center !important;
            font-weight: 700 !important;
            color: #64748b !important;
            -webkit-text-fill-color: #64748b !important;
            opacity: 1 !important;
        }
        [data-baseweb="select"] > div,
        [data-baseweb="select"] [class*='valueContainer'],
        [data-baseweb="select"] [class*='singleValue'],
        [data-baseweb="select"] span {
            text-align: center !important;
            justify-content: center !important;
            font-weight: 800 !important;
            color: #0f172a !important;
        }


        .main .block-container {
            padding-top: 0.9rem !important;
            padding-bottom: 2.5rem !important;
            max-width: 1260px !important;
            margin: 0 auto !important;
        }

        /* ================= الشريط العلوي الموحد (Top Bar داخل شريط واحد) ================= */
        .st-key-unified_top_bar {
            background: linear-gradient(135deg, #0d4b58 0%, #115c6b 60%, #156c7d 100%) !important;
            border-radius: 14px !important;
            padding: 12px 22px !important;
            margin-bottom: 16px !important;
            box-shadow: 0 6px 18px rgba(13, 75, 88, 0.20) !important;
            border: 1px solid rgba(255, 255, 255, 0.14) !important;
        }

        .st-key-unified_top_bar [data-testid="stHorizontalBlock"] {
            display: flex !important;
            align-items: center !important;
            justify-content: space-between !important;
            gap: 10px !important;
            margin: 0 !important;
        }

        .st-key-unified_top_bar [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
            display: flex !important;
            align-items: center !important;
            padding: 0 !important;
            margin: 0 !important;
        }

        .hr-topbar-brand-box {
            display: flex !important;
            align-items: center !important;
            gap: 12px !important;
            width: 100% !important;
        }

        .hr-topbar-microscope-icon {
            width: 40px !important;
            height: 40px !important;
            border-radius: 11px !important;
            background: rgba(255, 255, 255, 0.15) !important;
            border: 1px solid rgba(255, 255, 255, 0.28) !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            font-size: 21px !important;
            color: #ffffff !important;
            flex-shrink: 0 !important;
        }

        .hr-topbar-org-name {
            font-size: 19px !important;
            font-weight: 800 !important;
            color: #ffffff !important;
            white-space: nowrap !important;
            margin: 0 !important;
        }

        /* زر الرئيسية داخل الشريط العلوي */
        .st-key-top_home_wrap {
            display: flex !important;
            justify-content: flex-end !important;
            width: 100% !important;
        }

        .st-key-top_home_wrap .stButton {
            width: auto !important;
            margin: 0 !important;
        }

        .st-key-top_home_wrap .stButton > button {
            background-color: rgba(255, 255, 255, 0.15) !important;
            color: #ffffff !important;
            border: 1.5px solid rgba(255, 255, 255, 0.38) !important;
            border-radius: 10px !important;
            padding: 0.34rem 1.0rem !important;
            min-height: 38px !important;
            font-size: 14px !important;
            font-weight: 800 !important;
            white-space: nowrap !important;
            box-shadow: none !important;
        }

        .st-key-top_home_wrap .stButton > button p,
        .st-key-top_home_wrap .stButton > button span {
            color: #ffffff !important;
            font-weight: 800 !important;
            font-size: 14px !important;
        }

        .st-key-top_home_wrap .stButton > button:hover {
            background-color: rgba(255, 255, 255, 0.26) !important;
            border-color: #ffffff !important;
        }

        /* بيانات المستخدم والصورة الشخصية داخل الشريط العلوي */
        .hr-topbar-user-card {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            gap: 10px !important;
            padding: 2px 10px !important;
            border-left: 1px solid rgba(255, 255, 255, 0.22) !important;
            width: 100% !important;
        }

        .hr-topbar-avatar-ring {
            width: 38px !important;
            height: 38px !important;
            border-radius: 50% !important;
            background: #e0f2fe !important;
            border: 2px solid #ffffff !important;
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            overflow: hidden !important;
            flex-shrink: 0 !important;
            box-shadow: 0 2px 6px rgba(0, 0, 0, 0.18) !important;
        }

        .hr-topbar-avatar-ring img {
            width: 100% !important;
            height: 100% !important;
            object-fit: cover !important;
            display: block !important;
        }

        .hr-topbar-avatar-fallback {
            font-size: 18px !important;
            color: #0d4b58 !important;
            font-weight: 800 !important;
            line-height: 1 !important;
        }

        .hr-topbar-user-text {
            display: flex !important;
            flex-direction: column !important;
            align-items: flex-start !important;
            line-height: 1.25 !important;
        }

        .hr-topbar-uname {
            font-size: 14px !important;
            font-weight: 800 !important;
            color: #ffffff !important;
            white-space: nowrap !important;
        }

        .hr-topbar-urole {
            font-size: 11.5px !important;
            font-weight: 700 !important;
            color: #bae6fd !important;
            white-space: nowrap !important;
        }

        /* زر خروج مدمج تحذيري هادئ داخل الشريط العلوي */
        .st-key-top_logout_wrap {
            display: flex !important;
            justify-content: flex-end !important;
            width: 100% !important;
        }

        .st-key-top_logout_wrap .stButton {
            width: auto !important;
            margin: 0 !important;
        }

        .st-key-top_logout_wrap .stButton > button {
            background-color: rgba(239, 68, 68, 0.14) !important;
            color: #fecaca !important;
            border: 1.5px solid rgba(248, 113, 113, 0.65) !important;
            border-radius: 9px !important;
            padding: 0.3rem 0.85rem !important;
            min-height: 36px !important;
            font-size: 13px !important;
            font-weight: 800 !important;
            white-space: nowrap !important;
            box-shadow: none !important;
        }

        .st-key-top_logout_wrap .stButton > button p,
        .st-key-top_logout_wrap .stButton > button span {
            color: #fecaca !important;
            font-weight: 800 !important;
            font-size: 13px !important;
        }

        .st-key-top_logout_wrap .stButton > button:hover {
            background-color: rgba(239, 68, 68, 0.32) !important;
            border-color: #fca5a5 !important;
            color: #ffffff !important;
        }

        .st-key-top_logout_wrap .stButton > button:hover p,
        .st-key-top_logout_wrap .stButton > button:hover span {
            color: #ffffff !important;
        }

        /* مسار التنقل المختصر والعنوان الترحيبي */
        .hr-breadcrumb-line {
            font-size: 12.5px !important;
            font-weight: 700 !important;
            color: #64748b !important;
            margin: 2px 2px 2px 2px !important;
        }

        .hr-welcome-heading {
            font-size: 22px !important;
            font-weight: 800 !important;
            color: #0f172a !important;
            margin: 0 2px 16px 2px !important;
        }

        .hr-screen-center-heading {
            font-size: 23px !important;
            font-weight: 800 !important;
            color: #0d4b58 !important;
            text-align: center !important;
            width: 100% !important;
            display: block !important;
            margin: 4px auto 14px auto !important;
        }

        /* ================= مجموعات الكروت المدمجة للقائمة الرئيسية (نفس حجم الصورة المرجعية) ================= */
        .hr-group-heading {
            font-size: 16px !important;
            font-weight: 800 !important;
            color: #0f4c5c !important;
            margin: 16px 0 12px 0 !important;
            padding-bottom: 6px !important;
            border-bottom: 1.5px solid #e2e8f0 !important;
        }

        [class*="st-key-cards_grid_row_"] [data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-wrap: wrap !important;
            gap: 16px !important;
            margin-bottom: 14px !important;
            align-items: stretch !important;
            justify-content: flex-start !important;
        }

        [class*="st-key-cards_grid_row_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
            flex: 0 0 calc(25% - 12px) !important;
            width: calc(25% - 12px) !important;
            max-width: calc(25% - 12px) !important;
            min-width: 220px !important;
            padding: 0 !important;
            margin: 0 !important;
        }

        [class*="st-key-card_box_"] {
            position: relative !important;
            width: 100% !important;
            margin: 0 !important;
            padding: 0 !important;
            gap: 0 !important;
        }

        [class*="st-key-card_box_"] > [data-testid="stElementContainer"]:has(.hr-notif-badge) {
            position: absolute !important;
            top: -10px !important;
            left: 12px !important;
            z-index: 25 !important;
            width: auto !important;
            height: 0 !important;
            margin: 0 !important;
            padding: 0 !important;
            pointer-events: none !important;
        }

        .hr-notif-badge {
            display: inline-block !important;
            background: #dc2626 !important;
            color: #ffffff !important;
            font-size: 12.5px !important;
            font-weight: 800 !important;
            padding: 2px 9px !important;
            border-radius: 999px !important;
            box-shadow: 0 2px 6px rgba(220, 38, 38, 0.35) !important;
            line-height: 1.35 !important;
            text-align: center !important;
        }

        [class*="st-key-card_box_"] .stButton {
            width: 100% !important;
            margin: 0 !important;
        }

        [class*="st-key-card_box_"] .stButton > button {
            width: 100% !important;
            height: 88px !important;
            min-height: 88px !important;
            padding: 0.8rem 1.05rem !important;
            border-radius: 15px !important;
            border: 1.5px solid #cbd5e1 !important;
            border-bottom: 4.5px solid #0f5f73 !important;
            background: linear-gradient(180deg, #ffffff 0%, #f1f7f9 100%) !important;
            color: #0f172a !important;
            box-shadow:
                0 6px 14px rgba(13, 75, 88, 0.11),
                0 2px 4px rgba(15, 23, 42, 0.06),
                inset 0 1px 0 rgba(255, 255, 255, 0.95) !important;
            transition: all 0.16s ease-in-out !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            text-align: center !important;
            margin: 0 !important;
        }

        [class*="st-key-card_box_"] .stButton > button [data-testid="stMarkdownContainer"],
        [class*="st-key-card_box_"] .stButton > button p,
        [class*="st-key-card_box_"] .stButton > button span,
        [class*="st-key-card_box_"] .stButton > button div {
            position: static !important;
            font-weight: 800 !important;
            font-size: 18.5px !important;
            color: #0f172a !important;
            text-align: center !important;
            justify-content: center !important;
            align-items: center !important;
            margin: 0 !important;
            padding: 0 !important;
            line-height: 1.35 !important;
            width: 100% !important;
        }

        [class*="st-key-card_box_"] .stButton > button p::first-letter {
            font-size: 25px !important;
            line-height: 1 !important;
        }

        [class*="st-key-card_box_"] .stButton > button:hover {
            border-color: #0f5f73 !important;
            border-bottom: 4.5px solid #0b3c47 !important;
            background: linear-gradient(180deg, #f0f9fc 0%, #e0f1f6 100%) !important;
            box-shadow:
                0 10px 20px rgba(13, 75, 88, 0.18),
                0 3px 6px rgba(15, 23, 42, 0.08),
                inset 0 1px 0 #ffffff !important;
            transform: translateY(-2px) !important;
        }

        [class*="st-key-card_box_"] .stButton > button:active {
            transform: translateY(2px) !important;
            border-bottom-width: 2px !important;
            box-shadow: 0 2px 6px rgba(13, 75, 88, 0.12) !important;
        }

        [class*="st-key-card_box_"] .stButton > button:hover p,
        [class*="st-key-card_box_"] .stButton > button:hover span {
            color: #0d4b58 !important;
        }

        @media (max-width: 1024px) {
            [class*="st-key-cards_grid_row_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 calc(50% - 8px) !important;
                width: calc(50% - 8px) !important;
                max-width: calc(50% - 8px) !important;
            }
        }

        @media (max-width: 600px) {
            [class*="st-key-cards_grid_row_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 100% !important;
                width: 100% !important;
                max-width: 100% !important;
            }
        }

        /* ================= حاوية شريط التبويبات الفرعية المتقاربة في جميع الشاشات ================= */
        [class*="st-key-subtabs_pill_"] {
            width: fit-content !important;
            max-width: 100% !important;
            margin: 6px auto 16px auto !important;
            padding: 6px 12px !important;
            background-color: #f8fafc !important;
            border: 1.5px solid #cbd5e1 !important;
            border-radius: 12px !important;
            box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05) !important;
        }

        [class*="st-key-subtabs_pill_"] [data-testid="stHorizontalBlock"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-leaves_sub_btn_"]),
        [data-testid="stHorizontalBlock"]:has([class*="st-key-pr_adv_active_sub_btn_"]),
        [data-testid="stHorizontalBlock"]:has([class*="st-key-att_pay_active_sub_btn_"]),
        [data-testid="stHorizontalBlock"]:has([class*="st-key-admin_staff_active_btn_"]),
        [data-testid="stHorizontalBlock"]:has([class*="st-key-cmp_tab_btn_"]) {
            display: flex !important;
            flex-wrap: wrap !important;
            justify-content: center !important;
            align-items: center !important;
            gap: 8px !important;
            width: fit-content !important;
            max-width: 100% !important;
            margin: 0 auto !important;
        }

        [class*="st-key-subtabs_pill_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-leaves_sub_btn_"]) > div[data-testid="stColumn"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-pr_adv_active_sub_btn_"]) > div[data-testid="stColumn"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-att_pay_active_sub_btn_"]) > div[data-testid="stColumn"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-admin_staff_active_btn_"]) > div[data-testid="stColumn"],
        [data-testid="stHorizontalBlock"]:has([class*="st-key-cmp_tab_btn_"]) > div[data-testid="stColumn"] {
            flex: 0 0 auto !important;
            width: auto !important;
            min-width: fit-content !important;
            max-width: none !important;
            padding: 0 !important;
            margin: 0 !important;
        }

        [class*="st-key-subtabs_pill_"] .stButton,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-leaves_sub_btn_"]) .stButton,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-pr_adv_active_sub_btn_"]) .stButton,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-att_pay_active_sub_btn_"]) .stButton,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-admin_staff_active_btn_"]) .stButton,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-cmp_tab_btn_"]) .stButton {
            width: auto !important;
            margin: 0 !important;
        }

        [class*="st-key-subtabs_pill_"] .stButton > button,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-leaves_sub_btn_"]) .stButton > button,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-pr_adv_active_sub_btn_"]) .stButton > button,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-att_pay_active_sub_btn_"]) .stButton > button,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-admin_staff_active_btn_"]) .stButton > button,
        [data-testid="stHorizontalBlock"]:has([class*="st-key-cmp_tab_btn_"]) .stButton > button {
            width: auto !important;
            min-height: 38px !important;
            padding: 0.36rem 0.9rem !important;
            font-size: 14.5px !important;
            font-weight: 800 !important;
            border-radius: 9px !important;
            white-space: nowrap !important;
            margin: 0 !important;
        }

        .stButton > button,
        .stButton > button p,
        .stButton > button span,
        .stButton > button div {
            font-weight: 800 !important;
            text-align: center !important;
            justify-content: center !important;
        }

        [data-testid="stDataFrame"], [data-testid="stDataEditor"],
        [data-testid="stDataFrame"] > div, [data-testid="stDataEditor"] > div {
            direction: rtl !important;
        }

        [data-testid="stDataFrame"] th,
        [data-testid="stDataFrame"] [role="columnheader"],
        [data-testid="stDataEditor"] th,
        [data-testid="stDataEditor"] [role="columnheader"] {
            text-align: center !important;
            justify-content: center !important;
            font-weight: 800 !important;
            font-size: 14px !important;
            background-color: #dbeafe !important;
            color: #0f172a !important;
            border-bottom: 2px solid #0f4c5c !important;
        }

        [data-testid="stDataFrame"] td,
        [data-testid="stDataFrame"] [role="gridcell"],
        [data-testid="stDataEditor"] td,
        [data-testid="stDataEditor"] [role="gridcell"] {
            text-align: center !important;
            justify-content: center !important;
            font-size: 14px !important;
        }
    </style>
    """,
    unsafe_allow_html=True,
)


def _ensure_bootstrap_gm(employees: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """إنشاء حساب مدير عام أولي إذا كان جدول الموظفين فارغاً تماماً."""
    if employees:
        return employees
    created = insert_record(
        "employees",
        {
            "employee_no": "1",
            "name_ar": "محمد النصيري عبده النصيري",
            "job_title": "مدير عام",
            "role": "general_manager",
            "hire_date": "2020-01-01",
            "base_salary": 15000,
            "pin_code": "1234",
            "status": "active",
        },
    )
    write_audit_log("employees", "bootstrap_gm", "إضافة", "إنشاء حساب المدير العام الأولي")
    return [created] if created else fetch_table("employees", limit=1500)


def _format_user_role_ar(emp_obj: Dict[str, Any]) -> str:
    role_map = {
        "general_manager": "مدير النظام",
        "chairman": "رئيس مجلس الإدارة",
        "vice_chairman": "نائب رئيس مجلس الإدارة",
        "hr": "الموارد البشرية",
        "manager": "مدير مباشر",
        "senior": "سينيور",
        "employee": "موظف",
    }
    r_code = str(emp_obj.get("role") or "employee").strip().lower()
    if r_code in role_map:
        return role_map[r_code]
    jt = str(emp_obj.get("job_title") or "").strip()
    return jt if jt else "موظف"


def main() -> None:
    try:
        employees = _ensure_bootstrap_gm(fetch_table("employees", order_by="employee_no", limit=1500))
        try:
            import json as _u_hyd_json
            _u_hyd_path = "/tmp/osama_lab_usernames_map.json"
            _u_hyd_map = {}
            if os.path.exists(_u_hyd_path):
                with open(_u_hyd_path, "r", encoding="utf-8") as _fh_u:
                    _u_hyd_map = _u_hyd_json.load(_fh_u) or {}
            if not _u_hyd_map:
                _al_u_rows = fetch_table("audit_log", order_by="created_at", desc=True, limit=300)
                for _al_u in _al_u_rows:
                    if isinstance(_al_u, dict) and str(_al_u.get("action") or "") == "save_emp_username":
                        _det_u = str(_al_u.get("details") or "")
                        if "::" in _det_u:
                            _k_u, _v_u = _det_u.split("::", 1)
                            if _k_u.strip() and _v_u.strip():
                                _u_hyd_map.setdefault(_k_u.strip(), _v_u.strip())
            if _u_hyd_map:
                _hyd_emps = []
                for _e_row in employees:
                    if not str(_e_row.get("username") or "").strip():
                        _m_u = str(
                            _u_hyd_map.get(str(_e_row.get("id") or ""))
                            or _u_hyd_map.get(f"eno_{str(_e_row.get('employee_no') or '').strip()}")
                            or ""
                        ).strip()
                        if _m_u:
                            _e_row = {**_e_row, "username": _m_u}
                    _hyd_emps.append(_e_row)
                employees = _hyd_emps
        except Exception:
            pass
        departments = fetch_table("departments", order_by="code", limit=200)
        shifts = fetch_table("shifts", order_by="name", limit=200)
        leave_types = fetch_table("leave_types", order_by="id", limit=100)
        leave_balances = fetch_table("leave_balances", limit=1500)
        leave_requests = fetch_table("leave_requests", order_by="created_at", desc=True, limit=3000)
        penalties_rewards = fetch_table("penalties_rewards", order_by="created_at", desc=True, limit=3000)
        advances = fetch_table("advances", order_by="created_at", desc=True, limit=2000)
        attendance_logs = fetch_table("attendance_logs", order_by="work_date", desc=True, limit=10000)
        official_holidays = fetch_table("official_holidays", order_by="holiday_date", limit=200)
        payroll_runs = fetch_table("payroll_runs", order_by="payroll_month", desc=True, limit=5000)
        kpi_evaluations = fetch_table("kpi_evaluations", order_by="created_at", desc=True, limit=2000)
        org_rows = fetch_table("org_settings", limit=5)
        org_settings: Dict[str, Any] = org_rows[0] if org_rows else {"org_name": "معامل أ.د. أسامة عبد المتعال منصور"}

        if "current_user" in st.session_state and st.session_state["current_user"]:
            cur_uid = str(st.session_state["current_user"].get("id") or "")
            cur_tuid = str(st.session_state["current_user"].get("team_user_id") or "")
            matched_emp = next(
                (
                    e for e in employees
                    if str(e.get("id") or "") == cur_uid
                    or (cur_tuid and str(e.get("team_user_id") or "") == cur_tuid)
                ),
                None,
            )
            if matched_emp:
                st.session_state["current_user"] = matched_emp
    except Exception as exc:
        st.error("تعذر تحميل البيانات من Supabase.")
        st.code(str(exc), language="text")
        return

    org_title = org_settings.get("org_name") or "معامل أ.د. أسامة عبد المتعال منصور"

    if "current_user" not in st.session_state:
        import re as _re_login
        logo_uri = get_lab_logo_data_uri(org_settings)
        brand_hero_img = (
            f'<img src="{logo_uri}" alt="معامل ا.د أسامة عبد المتعال منصور" style="width:148px;height:118px;object-fit:contain;background:#ffffff;border-radius:16px;padding:10px 14px;box-shadow:0 10px 24px rgba(0,0,0,0.22);" />'
            if logo_uri
            else '<div style="font-size:52px;">🔬</div>'
        )
        right_brand_heading = "معامل ا.د أسامة عبد المتعال منصور"

        rem_file = "/tmp/osama_lab_remembered_user.txt"
        saved_rem_user = str(st.session_state.get("remembered_login_user") or "").strip()
        if not saved_rem_user and os.path.exists(rem_file):
            try:
                with open(rem_file, "r", encoding="utf-8") as f_rm:
                    saved_rem_user = f_rm.read().strip()
            except Exception:
                saved_rem_user = ""

        st.markdown(
            """
            <style>
                .stApp {
                    background: linear-gradient(135deg, #e8f1f8 0%, #f4f8fb 55%, #e3eef6 100%) !important;
                }
                .main .block-container {
                    padding-top: 2.2rem !important;
                    padding-bottom: 2rem !important;
                    max-width: 980px !important;
                }
                [data-testid="stVerticalBlockBorderWrapper"]:has(.login-right-brand-panel) {
                    background: #ffffff !important;
                    border-radius: 18px !important;
                    border: 1.5px solid #cbd5e1 !important;
                    box-shadow: 0 12px 32px rgba(11, 61, 92, 0.10) !important;
                    padding: 18px !important;
                }
                [data-testid="stHorizontalBlock"]:has(.login-right-brand-panel) {
                    align-items: stretch !important;
                    gap: 18px !important;
                }
                [data-testid="stHorizontalBlock"]:has(.login-right-brand-panel) > div[data-testid="stColumn"] {
                    display: flex !important;
                    flex-direction: column !important;
                    justify-content: center !important;
                }
                .login-right-brand-panel {
                    background: linear-gradient(155deg, #0b3d5c 0%, #0f4c5c 52%, #136f82 100%) !important;
                    padding: 36px 24px !important;
                    height: 100% !important;
                    min-height: 455px !important;
                    display: flex !important;
                    flex-direction: column !important;
                    align-items: center !important;
                    justify-content: center !important;
                    text-align: center !important;
                    color: #ffffff !important;
                    gap: 16px !important;
                    border-radius: 14px !important;
                }
                .login-right-brand-panel div,
                .login-right-brand-panel p,
                .login-right-brand-panel span {
                    text-align: center !important;
                    color: #ffffff !important;
                }
                .login-brand-title-big {
                    font-size: 21px !important;
                    font-weight: 800 !important;
                    line-height: 1.5 !important;
                    margin-top: 4px !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stForm"] {
                    border: none !important;
                    padding: 0 !important;
                    background: transparent !important;
                    box-shadow: none !important;
                }
                .login-left-panel-box {
                    padding: 10px 14px 4px 14px !important;
                    max-width: 340px !important;
                    width: 100% !important;
                    margin: 0 auto !important;
                }
                .login-top-badge-icon {
                    display: flex !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    font-size: 28px !important;
                    margin: 0 auto 4px auto !important;
                }
                .login-form-heading {
                    font-size: 22px !important;
                    font-weight: 800 !important;
                    color: #0b3d5c !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin-bottom: 2px !important;
                }
                .login-form-sub {
                    font-size: 13px !important;
                    font-weight: 700 !important;
                    color: #64748b !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin-bottom: 14px !important;
                }
                .login-field-lbl-center {
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    width: 100% !important;
                    max-width: 280px !important;
                    margin: 10px auto 5px auto !important;
                    display: block !important;
                }
                /* توحيد صندوقي اسم المستخدم وكلمة السر كقطعة واحدة متناسقة */
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] {
                    max-width: 280px !important;
                    width: 280px !important;
                    margin: 0 auto 8px auto !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] > div,
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] [data-baseweb="input"],
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-baseweb="base-input"] {
                    min-height: 44px !important;
                    height: 44px !important;
                    width: 100% !important;
                    border-radius: 11px !important;
                    border: 1.5px solid #cbd5e1 !important;
                    background-color: #f8fafc !important;
                    box-shadow: none !important;
                    overflow: hidden !important;
                    display: flex !important;
                    align-items: center !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] input {
                    width: 100% !important;
                    flex: 1 1 auto !important;
                    min-width: 0 !important;
                    text-align: center !important;
                    font-weight: 800 !important;
                    font-size: 15px !important;
                    min-height: 42px !important;
                    height: 42px !important;
                    padding: 0 12px !important;
                    background: transparent !important;
                    background-color: transparent !important;
                    border: none !important;
                    color: #0f172a !important;
                    -webkit-text-fill-color: #0f172a !important;
                    caret-color: #0b3d5c !important;
                    opacity: 1 !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] button,
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] [data-testid="stIconMaterial"],
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stTextInput"] svg,
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="InputInstructions"] {
                    display: none !important;
                    width: 0 !important;
                    height: 0 !important;
                    opacity: 0 !important;
                    overflow: hidden !important;
                    pointer-events: none !important;
                }
                /* تذكرني أسفل حقل كلمة السر مباشرة بمحاذاة متناسقة */
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stCheckbox"] {
                    max-width: 280px !important;
                    width: 280px !important;
                    margin: 4px auto 10px auto !important;
                    padding: 0 2px !important;
                    display: flex !important;
                    justify-content: flex-start !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stCheckbox"] label {
                    display: flex !important;
                    flex-direction: row !important;
                    align-items: center !important;
                    justify-content: flex-start !important;
                    gap: 8px !important;
                    width: 100% !important;
                    margin: 0 !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stCheckbox"] label p {
                    font-weight: 800 !important;
                    font-size: 13.5px !important;
                    color: #0f172a !important;
                    margin: 0 !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stFormSubmitButton"] {
                    max-width: 205px !important;
                    width: 205px !important;
                    margin: 6px auto 0 auto !important;
                }
                [data-testid="stColumn"]:has(.login-left-panel-box) [data-testid="stFormSubmitButton"] button,
                [data-testid="stForm"] [data-testid="stBaseButton-primary"] > button,
                [data-testid="stForm"] button[kind="primaryFormSubmit"] {
                    background: linear-gradient(90deg, #0b3d5c 0%, #0e7490 100%) !important;
                    border: none !important;
                    border-radius: 11px !important;
                    min-height: 42px !important;
                    height: 42px !important;
                    font-size: 15px !important;
                    font-weight: 800 !important;
                    color: #ffffff !important;
                    box-shadow: 0 4px 12px rgba(11, 61, 92, 0.22) !important;
                }
                .login-security-footer {
                    margin-top: 16px !important;
                    padding-top: 10px !important;
                    border-top: 1px solid #e2e8f0 !important;
                    text-align: center !important;
                    font-size: 12px !important;
                    font-weight: 700 !important;
                    color: #64748b !important;
                    width: 100% !important;
                }
                .login-security-footer div,
                .login-security-footer span {
                    text-align: center !important;
                    color: #64748b !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        def _clean_username_input(raw_val: str) -> str:
            s_no_space = _re_login.sub(r"\s+", "", str(raw_val or "")).lower().strip()
            return s_no_space

        def _collapse_extra_chars(s_val: str) -> str:
            return _re_login.sub(r"(.)\1+", r"\1", s_val)

        _, center_wrap_col, _ = st.columns([0.4, 9.2, 0.4])
        with center_wrap_col:
            with st.container(border=True):
                col_right_info, col_left_login = st.columns([1.0, 1.0])
                with col_right_info:
                    st.markdown(
                        f"""
                        <div class="login-right-brand-panel">
                            {brand_hero_img}
                            <div class="login-brand-title-big">{right_brand_heading}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                with col_left_login:
                    st.markdown('<div class="login-left-panel-box">', unsafe_allow_html=True)
                    st.markdown('<div class="login-top-badge-icon">🧬🔬</div>', unsafe_allow_html=True)
                    st.markdown('<div class="login-form-heading">تسجيل الدخول</div>', unsafe_allow_html=True)
                    st.markdown('<div class="login-form-sub">أهلاً بك مجدداً! يرجى إدخال بيانات حسابك</div>', unsafe_allow_html=True)
                    with st.form("login_form"):
                        st.markdown('<div class="login-field-lbl-center">👤 اسم المستخدم</div>', unsafe_allow_html=True)
                        user_inp = st.text_input(
                            "اسم المستخدم",
                            value=saved_rem_user,
                            placeholder="أدخل اسم المستخدم",
                            label_visibility="collapsed",
                        )

                        st.markdown('<div class="login-field-lbl-center">🔒 كلمة السر</div>', unsafe_allow_html=True)
                        pin_inp = st.text_input(
                            "كلمة السر",
                            type="password",
                            placeholder="أدخل كلمة السر",
                            label_visibility="collapsed",
                        )

                        rem_chk = st.checkbox("تذكرني", value=bool(saved_rem_user), key="login_remember_me_chk")

                        submitted_login = st.form_submit_button("تسجيل الدخول", type="primary", use_container_width=True)

                        if submitted_login:
                            entered_u = _clean_username_input(user_inp)
                            entered_u_collapsed = _collapse_extra_chars(entered_u)
                            entered_p = str(pin_inp or "").strip()

                            active_emps = [e for e in employees if (e.get("status") or "active") != "inactive"] or list(employees)
                            matched_user = None
                            target_gm_username = "m.elnosary"

                            _u_map_login = {}
                            try:
                                import json as _u_json_lg
                                _u_p_lg = "/tmp/osama_lab_usernames_map.json"
                                if os.path.exists(_u_p_lg):
                                    with open(_u_p_lg, "r", encoding="utf-8") as _flg:
                                        _u_map_login = _u_json_lg.load(_flg) or {}
                            except Exception:
                                _u_map_login = {}

                            for emp_cand in active_emps:
                                raw_db_u = str(emp_cand.get("username") or "").strip()
                                if not raw_db_u:
                                    raw_db_u = str(
                                        _u_map_login.get(str(emp_cand.get("id") or ""))
                                        or _u_map_login.get(f"eno_{str(emp_cand.get('employee_no') or '').strip()}")
                                        or ""
                                    ).strip()
                                raw_u_clean = _clean_username_input(raw_db_u)
                                eno_clean = str(emp_cand.get("employee_no") or "").strip().lstrip("0")
                                is_gm_acc = (eno_clean == "1") or (str(emp_cand.get("role") or "").strip().lower() == "general_manager")
                                if is_gm_acc:
                                    raw_u_clean = target_gm_username
                                cand_collapsed = _collapse_extra_chars(raw_u_clean)

                                valid_keys = {k for k in (raw_u_clean, cand_collapsed) if k}
                                if is_gm_acc:
                                    valid_keys.add(target_gm_username)

                                if entered_u and (
                                    entered_u in valid_keys
                                    or entered_u_collapsed in valid_keys
                                ):
                                    matched_user = {**emp_cand, "username": raw_db_u or raw_u_clean}
                                    break

                            if not matched_user:
                                st.error("اسم المستخدم غير صحيح.")
                            else:
                                saved_pin = str(matched_user.get("pin_code") or "").strip()
                                if not saved_pin or entered_p == saved_pin:
                                    eno_m = str(matched_user.get("employee_no") or "").strip().lstrip("0")
                                    is_gm_m = (eno_m == "1") or (str(matched_user.get("role") or "").strip().lower() == "general_manager")
                                    final_u_val = target_gm_username if is_gm_m else _clean_username_input(matched_user.get("username") or entered_u)
                                    if is_gm_m and str(matched_user.get("username") or "").strip() != target_gm_username:
                                        try:
                                            update_record("employees", matched_user["id"], {"username": target_gm_username})
                                            matched_user = {**matched_user, "username": target_gm_username}
                                        except Exception:
                                            pass
                                    if rem_chk:
                                        st.session_state["remembered_login_user"] = final_u_val
                                        try:
                                            with open(rem_file, "w", encoding="utf-8") as f_ws:
                                                f_ws.write(final_u_val)
                                        except Exception:
                                            pass
                                    else:
                                        st.session_state.pop("remembered_login_user", None)
                                        try:
                                            if os.path.exists(rem_file):
                                                os.remove(rem_file)
                                        except Exception:
                                            pass

                                    st.session_state["current_user"] = matched_user
                                    st.session_state["active_page"] = "الرئيسية"
                                    st.rerun()
                                else:
                                    st.error("كلمة السر غير صحيحة.")

                    st.markdown(
                        '<div class="login-security-footer">🛡️ بوابة الموظفين والمديرين • نظام آمن ومحمي</div>',
                        unsafe_allow_html=True,
                    )
                    st.markdown('</div>', unsafe_allow_html=True)
        return

    current_user = st.session_state["current_user"]
    if "active_page" not in st.session_state:
        st.session_state["active_page"] = "الرئيسية"

    pending_cnt = get_pending_approvals_count(
        current_user,
        leave_requests,
        penalties_rewards,
        advances,
        attendance_logs,
        employees=employees,
        org_settings=org_settings,
    )

    emp_display_name = str(current_user.get("name_ar") or "الموظف").strip()
    emp_role_ar = _format_user_role_ar(current_user)
    avatar_url = str(
        current_user.get("avatar_url")
        or current_user.get("photo_url")
        or current_user.get("image_url")
        or ""
    ).strip()
    avatar_inner_html = (
        f'<img src="{avatar_url}" alt="{emp_display_name}" />'
        if avatar_url
        else '<span class="hr-topbar-avatar-fallback">👤</span>'
    )

    page = st.session_state["active_page"]

    page_top_titles = {
        "الإجازات والأرصدة": "نظام الإجازات والأرصدة",
        "الجزاءات والمكافآت والسلف": "الجزاءات والمكافآت والسلف",
        "البصمة والـ Payroll": "البصمة والمرتبات",
        "الموافقات": "الموافقات",
        "التقارير": "التقارير",
        "اللوائح": "لوائح المعمل",
        "الشكاوى": "الشكاوى والاقتراحات",
        "الـ KPIs": "تقييم الأداء",
        "البيانات الأساسية للموظف": "البيانات الأساسية",
        "الموظفون والفروع والصلاحيات": "الإعدادات والصلاحيات",
    }

    # الشريط العلوي الموحد: في اليمين شعار واسم المعمل، وفي اليسار زر الرئيسية + اسم الموظف وصورته + زر خروج داخل نفس الشريط
    with st.container(key="unified_top_bar"):
        col_brand, col_home, col_user, col_logout = st.columns([4.4, 1.4, 3.0, 1.2])
        with col_brand:
            _top_logo_uri = get_lab_logo_data_uri(org_settings)
            _top_logo_html = (
                f'<img src="{_top_logo_uri}" alt="{org_title}" style="width:42px;height:42px;object-fit:contain;background:#ffffff;border-radius:10px;padding:3px;flex-shrink:0;" />'
                if _top_logo_uri
                else '<span class="hr-topbar-microscope-icon">🔬</span>'
            )
            st.markdown(
                f"""
                <div class="hr-topbar-brand-box">
                    {_top_logo_html}
                    <span class="hr-topbar-org-name">{org_title}</span>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with col_home:
            with st.container(key="top_home_wrap"):
                if st.button("🏠 الرئيسية", key="top_home_btn"):
                    st.session_state["active_page"] = "الرئيسية"
                    st.rerun()
        with col_user:
            st.markdown(
                f"""
                <div class="hr-topbar-user-card">
                    <div class="hr-topbar-avatar-ring">{avatar_inner_html}</div>
                    <div class="hr-topbar-user-text">
                        <span class="hr-topbar-uname">{emp_display_name}</span>
                        <span class="hr-topbar-urole">{emp_role_ar}</span>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with col_logout:
            with st.container(key="top_logout_wrap"):
                if st.button("↪ خروج", key="top_logout_btn"):
                    del st.session_state["current_user"]
                    st.session_state.pop("active_page", None)
                    st.rerun()

    # مسار التنقل المختصر والعنوان الترحيبي
    cur_section_label = "القائمة الرئيسية" if page == "الرئيسية" else page_top_titles.get(page, page)
    st.markdown(
        f'<div class="hr-breadcrumb-line">الرئيسية / {cur_section_label}</div>',
        unsafe_allow_html=True,
    )
    if page == "الرئيسية":
        first_two_words = " ".join(emp_display_name.split()[:2]) if emp_display_name else "الموظف"
        st.markdown(
            f'<div class="hr-welcome-heading">مرحباً بك، {first_two_words}</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f'<div class="hr-screen-center-heading">{cur_section_label}</div>',
            unsafe_allow_html=True,
        )

    def _has_screen_perm(emp_obj: Dict[str, Any], s_key: str, default_enabled: bool = True) -> bool:
        import json as _json_p
        r_code = str(emp_obj.get("role") or "employee").strip().lower()
        top_leadership_roles = {"general_manager", "chairman", "vice_chairman"}
        if s_key in ("screen_dashboard", "screen_admin"):
            return r_code in top_leadership_roles
        if r_code == "general_manager":
            return True
        raw_p = emp_obj.get("permissions")
        if isinstance(raw_p, dict):
            p_dict = raw_p
        elif isinstance(raw_p, str) and raw_p.strip():
            try:
                loaded_p = _json_p.loads(raw_p)
                p_dict = loaded_p if isinstance(loaded_p, dict) else {}
            except Exception:
                p_dict = {}
        else:
            p_dict = {}

        def _as_b(v: Any) -> bool:
            if isinstance(v, bool):
                return v
            if isinstance(v, str):
                return v.strip().lower() in ("true", "1", "yes", "on")
            return bool(v)

        if s_key in p_dict and p_dict[s_key] is not None:
            return _as_b(p_dict[s_key])
        return bool(default_enabled)

    if page == "الرئيسية":
        complaints_notif_cnt = get_complaints_notifications_count(current_user, employees)
        pr_adv_notif_cnt = get_employee_pr_adv_notifications_count(current_user, penalties_rewards, advances)

        # تقسيم الأقسام إلى مجموعات وظيفية بكروت مدمجة متناسقة الحجم والمحاذاة
        grouped_menu_sections: List[Tuple[str, List[Tuple[str, str, str, str, bool, int]]]] = [
            (
                "المتابعة اليومية والعمليات",
                [
                    ("screen_dashboard", "الداش بورد", "📊 الداش بورد", "home_mod_btn_الداش بورد", True, 0),
                    ("screen_approvals", "الموافقات", "🔔 الموافقات", "home_mod_btn_الموافقات", True, int(pending_cnt or 0)),
                    ("screen_leaves", "الإجازات والأرصدة", "🗓️ الإجازات والأرصدة", "home_mod_btn_الإجازات والأرصدة", True, 0),
                    ("screen_att_pay", "البصمة والـ Payroll", "⏱️ البصمة والمرتبات", "home_mod_btn_البصمة والـ Payroll", True, 0),
                ],
            ),
            (
                "الماليات واللوائح",
                [
                    ("screen_pr_adv", "الجزاءات والمكافآت والسلف", "💰 الجزاءات والمكافآت والسلف", "home_mod_btn_الجزاءات والمكافآت والسلف", True, int(pr_adv_notif_cnt or 0)),
                    ("screen_regulations", "اللوائح", "📜 اللوائح", "home_mod_btn_اللوائح", True, 0),
                    ("screen_kpis", "الـ KPIs", "🎯 تقييم الأداء", "home_mod_btn_الـ KPIs", True, 0),
                ],
            ),
            (
                "البيانات والإدارة",
                [
                    ("screen_profile", "البيانات الأساسية للموظف", "🪪 البيانات الأساسية للموظف", "home_mod_btn_البيانات الأساسية للموظف", True, 0),
                    ("screen_reports", "التقارير", "📑 التقارير", "home_mod_btn_التقارير", True, 0),
                    ("screen_complaints", "الشكاوى", "📩 الشكاوى والاقتراحات", "home_mod_btn_الشكاوى", True, int(complaints_notif_cnt or 0)),
                    (
                        "screen_admin",
                        "الموظفون والفروع والصلاحيات",
                        "⚙️ الإعدادات والصلاحيات",
                        "home_mod_btn_الموظفون والفروع والصلاحيات",
                        str(current_user.get("role") or "").lower() in ("general_manager", "hr"),
                        0,
                    ),
                ],
            ),
        ]

        cards_per_row = 4

        for grp_idx, (grp_title, grp_candidates) in enumerate(grouped_menu_sections):
            allowed_cards = [
                (p_key, p_lbl, b_key, b_cnt)
                for s_k, p_key, p_lbl, b_key, def_en, b_cnt in grp_candidates
                if _has_screen_perm(current_user, s_k, def_en)
            ]
            if not allowed_cards:
                continue

            st.markdown(f'<div class="hr-group-heading">{grp_title}</div>', unsafe_allow_html=True)

            for row_idx, start_idx in enumerate(range(0, len(allowed_cards), cards_per_row)):
                row_slice = allowed_cards[start_idx : start_idx + cards_per_row]
                with st.container(key=f"cards_grid_row_{grp_idx}_{row_idx}"):
                    grid_cols = st.columns(len(row_slice))
                    for col_i, (c_page_key, c_lbl, c_btn_key, c_badge_cnt) in enumerate(row_slice):
                        with grid_cols[col_i]:
                            with st.container(key=f"card_box_{grp_idx}_{row_idx}_{col_i}"):
                                if c_badge_cnt > 0:
                                    st.markdown(
                                        f'<span class="hr-notif-badge">({c_badge_cnt})</span>',
                                        unsafe_allow_html=True,
                                    )
                                if st.button(c_lbl, key=c_btn_key, use_container_width=True):
                                    st.session_state["active_page"] = c_page_key
                                    st.rerun()
        return

    page_screen_map = {
        "الداش بورد": ("screen_dashboard", True),
        "الإجازات والأرصدة": ("screen_leaves", True),
        "الجزاءات والمكافآت والسلف": ("screen_pr_adv", True),
        "البصمة والـ Payroll": ("screen_att_pay", True),
        "الموافقات": ("screen_approvals", True),
        "التقارير": ("screen_reports", True),
        "اللوائح": ("screen_regulations", True),
        "الشكاوى": ("screen_complaints", True),
        "الـ KPIs": ("screen_kpis", True),
        "البيانات الأساسية للموظف": ("screen_profile", True),
        "الموظفون والفروع والصلاحيات": ("screen_admin", str(current_user.get("role") or "").lower() in ("general_manager", "hr")),
    }
    if page in page_screen_map:
        s_k, s_def = page_screen_map[page]
        if not _has_screen_perm(current_user, s_k, s_def):
            st.session_state["active_page"] = "الرئيسية"
            st.rerun()

    if page == "البيانات الأساسية للموظف":
        render_basic_employee_profile(current_user=current_user, employees=employees)
    elif page == "الداش بورد":
        render_dashboard(employees, departments, shifts, leave_requests, attendance_logs, advances)
    elif page == "الإجازات والأرصدة":
        render_leaves_module(current_user, employees, departments, leave_types, leave_balances, leave_requests, org_settings)
    elif page == "الموافقات":
        render_approvals_inbox(
            current_user,
            employees,
            leave_balances,
            leave_requests,
            penalties_rewards,
            advances,
            attendance_logs,
        )
    elif page == "الجزاءات والمكافآت والسلف":
        render_penalties_rewards_advances(current_user, employees, penalties_rewards, advances)
    elif page == "البصمة والـ Payroll":
        render_attendance_and_payroll(
            current_user,
            employees,
            shifts,
            attendance_logs,
            penalties_rewards,
            advances,
            official_holidays,
            payroll_runs,
            org_settings,
            leave_requests=leave_requests,
        )
    elif page == "التقارير":
        render_reports_module(
            current_user,
            employees,
            leave_requests,
            attendance_logs,
            penalties_rewards,
            advances,
            kpi_evaluations,
        )
    elif page == "الـ KPIs":
        render_kpis_module(
            current_user,
            employees,
            leave_requests,
            attendance_logs,
            penalties_rewards,
            advances,
            kpi_evaluations,
            org_settings,
        )
    elif page == "الموظفون والفروع والصلاحيات":
        render_admin_and_staff(
            current_user,
            employees,
            departments,
            shifts,
            org_settings,
            official_holidays=official_holidays,
            leave_types=leave_types,
        )
    elif page == "اللوائح":
        render_regulations_module(current_user=current_user, org_settings=org_settings)
    elif page == "الشكاوى":
        render_complaints_module(current_user=current_user, employees=employees, penalties_rewards=penalties_rewards, departments=departments)


if __name__ == "__main__":
    main()
