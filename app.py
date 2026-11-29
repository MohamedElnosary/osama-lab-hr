from typing import Any, Dict, List
import streamlit as st

from complaints_module import render_complaints_module
from db import fetch_table, insert_record, update_record, write_audit_log
from regulations_module import render_regulations_module
from ui_components import (
    get_pending_approvals_count,
    render_admin_and_staff,
    render_approvals_inbox,
    render_attendance_and_payroll,
    render_dashboard,
    render_kpis_module,
    render_leaves_module,
    render_penalties_rewards_advances,
    render_reports_module,
)

st.set_page_config(
    page_title="نظام HR — معامل ا.د أسامة عبد المتعال منصور",
    page_icon="🏥",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700&display=swap');

        [data-testid="stSidebar"], [data-testid="collapsedControl"] {
            display: none !important;
        }

        html, body, .stApp, .main, [data-testid="stAppViewContainer"], [class*="css"] {
            font-family: 'Cairo', sans-serif !important;
            font-size: 14px !important;
            direction: rtl !important;
            text-align: right !important;
        }

        .main .block-container {
            padding-top: 1.1rem !important;
            padding-bottom: 2.2rem !important;
            max-width: 1180px !important;
            margin: 0 auto !important;
        }

        .lab-center-title {
            background: linear-gradient(135deg, #0f4c5c 0%, #1c7285 100%);
            color: #ffffff !important;
            padding: 15px 22px;
            border-radius: 14px;
            margin-bottom: 16px;
            text-align: center !important;
            box-shadow: 0 4px 14px rgba(15, 76, 92, 0.14);
        }

        .lab-center-title h2 {
            margin: 0 !important;
            font-size: 20px !important;
            font-weight: 700 !important;
            color: #ffffff !important;
            text-align: center !important;
        }

        .user-bar-card {
            background: #f8fafc;
            border: 1px solid #cbd5e1;
            border-radius: 12px;
            padding: 10px 16px;
            margin-bottom: 16px;
        }

        .stButton > button {
            border-radius: 10px !important;
            font-weight: 700 !important;
            font-size: 16px !important;
            padding: 0.55rem 0.95rem !important;
            min-height: 46px;
        }

        [data-testid="stDataFrame"] th {
            text-align: right !important;
            font-size: 14px !important;
            font-weight: 700 !important;
        }

        [data-testid="stDataFrame"] td {
            text-align: right !important;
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
            matched_emp = next((e for e in employees if str(e.get("id") or "") == cur_uid), None)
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
    if "show_change_pwd_card" not in st.session_state:
        st.session_state["show_change_pwd_card"] = False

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

    with st.container():
        u_c1, u_c2, u_c3, u_c4, u_c5 = st.columns([2.6, 1.2, 1.3, 1.2, 1.2])
        u_c1.markdown(f"**👤 {current_user.get('name_ar')}** (`{current_user.get('role')}`)")
        if u_c2.button("🏠 الرئيسية", key="top_home_btn", use_container_width=True):
            st.session_state["active_page"] = "الرئيسية"
            st.session_state["show_change_pwd_card"] = False
            st.rerun()
        if u_c3.button("🔑 تغيير الباسورد", key="top_pwd_btn", use_container_width=True):
            st.session_state["show_change_pwd_card"] = not st.session_state.get("show_change_pwd_card", False)
            st.rerun()
        if u_c4.button("🔄 تحديث", key="top_refresh_btn", use_container_width=True):
            for k in [
                "live_org_patch",
                "local_regulations_store",
                "local_complaints_store",
                "calculated_leave_days",
                "show_leave_create_modal",
                "show_pr_create_modal",
            ]:
                st.session_state.pop(k, None)
            st.cache_data.clear()
            st.rerun()
        if u_c5.button("خروج", key="top_logout_btn", use_container_width=True):
            del st.session_state["current_user"]
            st.session_state.pop("active_page", None)
            st.session_state.pop("show_change_pwd_card", None)
            st.rerun()

    if st.session_state.get("show_change_pwd_card"):
        with st.container(border=True):
            st.markdown("#### 🔑 تغيير رمز الدخول / الباسورد")
            with st.form("self_change_password_form", clear_on_submit=True):
                old_p = st.text_input("الباسورد الحالي", type="password")
                new_p = st.text_input("الباسورد الجديد", type="password")
                conf_p = st.text_input("تأكيد الباسورد الجديد", type="password")
                sc1, sc2 = st.columns([1.4, 1.4])
                save_p_btn = sc1.form_submit_button("حفظ الباسورد الجديد", type="primary")
                close_p_btn = sc2.form_submit_button("إغلاق")

                if save_p_btn:
                    cur_saved = str(current_user.get("pin_code") or "").strip()
                    if cur_saved and old_p.strip() != cur_saved:
                        st.error("الباسورد الحالي غير صحيح.")
                    elif len(new_p.strip()) < 3:
                        st.error("يرجى إدخال باسورد جديد لا يقل عن 3 أحرف/أرقام.")
                    elif new_p.strip() != conf_p.strip():
                        st.error("الباسورد الجديد غير متطابق مع التأكيد.")
                    else:
                        update_record("employees", current_user["id"], {"pin_code": new_p.strip()})
                        st.session_state["current_user"] = {**current_user, "pin_code": new_p.strip()}
                        st.session_state["show_change_pwd_card"] = False
                        write_audit_log(
                            "employees",
                            "change_password",
                            "تعديل",
                            f"تغيير الباسورد للموظف {current_user.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=str(current_user.get("id") or ""),
                        )
                        st.success("✅ تم تحديث الباسورد بنجاح.")
                        st.rerun()

                if close_p_btn:
                    st.session_state["show_change_pwd_card"] = False
                    st.rerun()

    page = st.session_state["active_page"]

    if page == "الرئيسية":
        st.markdown("### 🎛️ القائمة الرئيسية")
        home_modules = [
            ("الداش بورد", "📊 الداش بورد"),
            ("الإجازات والأرصدة", "🗓️ الإجازات والأرصدة"),
            ("الجزاءات والمكافآت والسلف", "💰 الجزاءات والمكافآت والسلف"),
            ("البصمة والـ Payroll", "⏱️ البصمة والـ Payroll"),
            ("التقارير", "📑 التقارير"),
            ("الـ KPIs", "🎯 الـ KPIs"),
            ("الموظفون والفروع والصلاحيات", "👥 الموظفون والفروع والصلاحيات"),
            ("اللوائح", "📜 اللوائح"),
            ("الشكاوى", "📩 الشكاوى"),
            ("الموافقات", approvals_lbl),
        ]
        for row_start in range(0, len(home_modules), 2):
            cols = st.columns(2)
            for idx_c in range(2):
                if row_start + idx_c < len(home_modules):
                    p_key, p_lbl = home_modules[row_start + idx_c]
                    with cols[idx_c]:
                        if st.button(p_lbl, key=f"home_mod_btn_{p_key}", use_container_width=True):
                            st.session_state["active_page"] = p_key
                            st.session_state["show_change_pwd_card"] = False
                            st.rerun()
        return

    if page == "الداش بورد":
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
        )
    elif page == "اللوائح":
        render_regulations_module(current_user=current_user, org_settings=org_settings)
    elif page == "الشكاوى":
        render_complaints_module(current_user=current_user, employees=employees)


if __name__ == "__main__":
    main()
