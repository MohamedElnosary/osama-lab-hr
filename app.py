from typing import Any, Dict, List
import streamlit as st

from complaints_module import get_complaints_notifications_count, render_complaints_module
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
    page_title="معامل ا.د أسامة عبد المتعال منصور",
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

        .main .block-container {
            padding-top: 1.0rem !important;
            padding-bottom: 2.2rem !important;
            max-width: 1180px !important;
            margin: 0 auto !important;
        }

        .lab-center-title {
            background: linear-gradient(135deg, #0f4c5c 0%, #1c7285 100%);
            padding: 14px 20px;
            border-radius: 12px;
            margin-bottom: 12px;
            box-shadow: 0 3px 10px rgba(15, 76, 92, 0.14);
        }

        .lab-center-title h2 {
            margin: 0 !important;
            font-size: 20px !important;
            font-weight: 800 !important;
            color: #ffffff !important;
            text-align: center !important;
            width: 100% !important;
            display: block !important;
        }

        .top-user-center {
            font-size: 16px !important;
            font-weight: 800 !important;
            color: #0f172a;
            text-align: center !important;
            width: 100% !important;
            display: block !important;
            padding-top: 8px !important;
        }

        .main-menu-heading {
            font-size: 18px !important;
            font-weight: 800 !important;
            color: #0f4c5c !important;
            text-align: center !important;
            width: 100% !important;
            display: block !important;
            margin: 8px 0 14px 0 !important;
        }

        .stButton > button,
        .stButton > button p,
        .stButton > button span,
        .stButton > button div {
            font-weight: 800 !important;
            font-size: 15px !important;
            text-align: center !important;
            justify-content: center !important;
        }

        .stButton > button {
            border-radius: 10px !important;
            padding: 0.42rem 0.85rem !important;
            min-height: 42px !important;
            line-height: 1.25 !important;
        }

        /* حاوية شريط التبويبات الفرعية المتقاربة في جميع الشاشات */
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

        .home-menu-wrapper [data-testid="stHorizontalBlock"] {
            max-width: 620px !important;
            margin: 0 auto 10px auto !important;
            gap: 14px !important;
            align-items: center !important;
            justify-content: center !important;
        }

        .home-menu-wrapper [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
        }

        .home-menu-wrapper .stButton {
            width: 100% !important;
            margin: 0 !important;
        }

        .home-menu-wrapper .stButton > button {
            width: 100% !important;
            min-height: 46px !important;
            margin: 0 !important;
            border: 1.5px solid #cbd5e1 !important;
            background-color: #ffffff !important;
            color: #0f172a !important;
            box-shadow: 0 2px 6px rgba(15, 76, 92, 0.06) !important;
            transition: all 0.15s ease-in-out !important;
        }

        .home-menu-wrapper .stButton > button:hover {
            border-color: #0f4c5c !important;
            background-color: #f0f9ff !important;
            color: #0f4c5c !important;
            transform: translateY(-1px) !important;
        }

        .home-dash-center {
            max-width: 303px !important;
            margin: 0 auto 12px auto !important;
        }

        .home-dash-center .stButton > button {
            width: 100% !important;
            min-height: 46px !important;
            border: 1.5px solid #0f4c5c !important;
            background-color: #f0f9ff !important;
            color: #0f4c5c !important;
            box-shadow: 0 3px 8px rgba(15, 76, 92, 0.10) !important;
        }

        .home-dash-center .stButton > button:hover {
            background-color: #0f4c5c !important;
            color: #ffffff !important;
        }

        .home-dash-center .stButton > button:hover p,
        .home-dash-center .stButton > button:hover span {
            color: #ffffff !important;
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


def main() -> None:
    try:
        employees = _ensure_bootstrap_gm(fetch_table("employees", order_by="employee_no", limit=1500))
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
        org_settings: Dict[str, Any] = org_rows[0] if org_rows else {"org_name": "معامل ا.د أسامة عبد المتعال منصور"}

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

    org_title = org_settings.get("org_name") or "معامل ا.د أسامة عبد المتعال منصور"

    if "current_user" not in st.session_state:
        st.markdown(
            f'<div class="lab-center-title"><h2>{org_title}</h2></div>',
            unsafe_allow_html=True,
        )
        active_emps = [e for e in employees if (e.get("status") or "active") == "active"]
        labels = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in active_emps}
        if not labels:
            st.warning("لا يوجد موظفون نشطون.")
            return

        with st.form("login_form"):
            chosen_lbl = st.selectbox("اختر الحساب", list(labels.keys()))
            pin_inp = st.text_input("رمز الدخول / الباسورد", type="password", placeholder="الافتراضي 1234")
            if st.form_submit_button("دخول", type="primary"):
                emp_sel = labels[chosen_lbl]
                saved_pin = str(emp_sel.get("pin_code") or "").strip()
                if not saved_pin or pin_inp.strip() == saved_pin:
                    st.session_state["current_user"] = emp_sel
                    st.session_state["active_page"] = "الرئيسية"
                    st.rerun()
                else:
                    st.error("رمز الدخول غير صحيح.")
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
    )
    approvals_lbl = f"🔔 الموافقات ({pending_cnt})" if pending_cnt > 0 else "🔔 الموافقات"

    st.markdown(
        f'<div class="lab-center-title"><h2>{org_title}</h2></div>',
        unsafe_allow_html=True,
    )

    page = st.session_state["active_page"]
    emp_display_name = str(current_user.get("name_ar") or "الموظف").strip()
    page_top_titles = {
        "الإجازات والأرصدة": "نظام الإجازات والأرصدة",
        "الجزاءات والمكافآت والسلف": "الجزاءات والمكافآت والسلف",
        "البصمة والـ Payroll": "البصمة والـ Payroll",
        "الموافقات": "الموافقات",
        "التقارير": "التقارير",
        "اللوائح": "لوائح المعمل",
        "الشكاوى": "الشكاوى والاقتراحات",
        "الـ KPIs": "تقييم الأداء",
        "البيانات الأساسية للموظف": "البيانات الأساسية",
        "الموظفون والفروع والصلاحيات": "الإعدادات والصلاحيات",
    }
    center_banner_text = page_top_titles.get(page, f"👤 {current_user.get('name_ar')}")

    bar_right_home, bar_center_user, bar_left_exit = st.columns([1.4, 7.2, 1.4])
    with bar_right_home:
        if st.button("🏠 الرئيسية", key="top_home_btn", use_container_width=True):
            st.session_state["active_page"] = "الرئيسية"
            st.rerun()
    with bar_center_user:
        st.markdown(f'<div class="top-user-center">{center_banner_text}</div>', unsafe_allow_html=True)
    with bar_left_exit:
        if st.button("خروج", key="top_logout_btn", use_container_width=True):
            del st.session_state["current_user"]
            st.session_state.pop("active_page", None)
            st.rerun()

    def _has_screen_perm(emp_obj: Dict[str, Any], s_key: str, default_enabled: bool = True) -> bool:
        import json as _json_p
        r_code = str(emp_obj.get("role") or "employee").strip().lower()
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
        if s_key == "screen_admin":
            if "manage_settings" in p_dict and p_dict["manage_settings"] is not None:
                return _as_b(p_dict["manage_settings"])
            return r_code == "hr"
        return bool(default_enabled)

    dash_allowed = _has_screen_perm(current_user, "screen_dashboard", True)

    if page == "الرئيسية":
        st.markdown('<div class="main-menu-heading">القائمة الرئيسية</div>', unsafe_allow_html=True)

        if dash_allowed:
            with st.container():
                st.markdown('<div class="home-dash-center">', unsafe_allow_html=True)
                if st.button("📊 الداش بورد", key="home_mod_btn_الداش بورد", use_container_width=True):
                    st.session_state["active_page"] = "الداش بورد"
                    st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

        complaints_notif_cnt = get_complaints_notifications_count(current_user, employees)
        complaints_home_lbl = (
            f"🔔📩 الشكاوى والاقتراحات ({complaints_notif_cnt})"
            if complaints_notif_cnt > 0
            else "📩 الشكاوى والاقتراحات"
        )
        pr_adv_notif_cnt = get_employee_pr_adv_notifications_count(current_user, penalties_rewards, advances)
        pr_adv_home_lbl = (
            f"🔔💰 الجزاءات والمكافآت والسلف ({pr_adv_notif_cnt})"
            if pr_adv_notif_cnt > 0
            else "💰 الجزاءات والمكافآت والسلف"
        )

        ordered_menu_candidates = [
            ("screen_leaves", "الإجازات والأرصدة", "🗓️ الإجازات والأرصدة", True),
            ("screen_pr_adv", "الجزاءات والمكافآت والسلف", pr_adv_home_lbl, True),
            ("screen_att_pay", "البصمة والـ Payroll", "⏱️ البصمة والـ Payroll", True),
            ("screen_approvals", "الموافقات", approvals_lbl, True),
            ("screen_reports", "التقارير", "📑 التقارير", True),
            ("screen_regulations", "اللوائح", "📜 اللوائح", True),
            ("screen_complaints", "الشكاوى", complaints_home_lbl, True),
            ("screen_kpis", "الـ KPIs", "🎯 الـ KPIs", True),
            ("screen_profile", "البيانات الأساسية للموظف", "🪪 البيانات الأساسية للموظف", True),
            ("screen_admin", "الموظفون والفروع والصلاحيات", "👥 الإعدادات والصلاحيات", str(current_user.get("role") or "").lower() in ("general_manager", "hr")),
        ]

        visible_home_items = [
            (p_key, p_lbl)
            for s_k, p_key, p_lbl, def_en in ordered_menu_candidates
            if _has_screen_perm(current_user, s_k, def_en)
        ]

        st.markdown('<div class="home-menu-wrapper">', unsafe_allow_html=True)
        for idx_row in range(0, len(visible_home_items), 2):
            col_right, col_left = st.columns(2)
            r_key, r_lbl = visible_home_items[idx_row]
            with col_right:
                if st.button(r_lbl, key=f"home_mod_btn_{r_key}", use_container_width=True):
                    st.session_state["active_page"] = r_key
                    st.rerun()
            if idx_row + 1 < len(visible_home_items):
                l_key, l_lbl = visible_home_items[idx_row + 1]
                with col_left:
                    if st.button(l_lbl, key=f"home_mod_btn_{l_key}", use_container_width=True):
                        st.session_state["active_page"] = l_key
                        st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)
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
