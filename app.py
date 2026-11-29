from typing import Any, Dict, List
import streamlit as st

from theme import apply_global_theme, render_brand_header

from complaints_module import render_complaints_module
from db import fetch_table, insert_record, update_record, write_audit_log
from regulations_module import render_regulations_module
from ui_components import (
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
    page_icon="logo.png",
    layout="wide",
    initial_sidebar_state="collapsed",
)

apply_global_theme()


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
        # Optional read-only datasets used only for executive dashboard summaries.
        try:
            complaints = fetch_table("complaints", order_by="created_at", desc=True, limit=1500)
        except Exception:
            complaints = []
        try:
            regulations = fetch_table("regulations", order_by="created_at", desc=True, limit=500)
        except Exception:
            regulations = []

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
        render_brand_header(org_title, "بوابة الموظفين والإدارة")
        st.markdown('<div class="login-subtitle">يرجى اختيار الحساب وإدخال رمز الدخول للمتابعة</div>', unsafe_allow_html=True)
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

    render_brand_header(org_title, "نظام إدارة الموارد البشرية")

    _, bar_right_user, bar_left_home, bar_left_exit = st.columns([4.4, 3.0, 1.3, 1.2])
    with bar_right_user:
        user_name = str(current_user.get("name_ar") or "مستخدم النظام").replace("<", "&lt;").replace(">", "&gt;")
        user_role = str(current_user.get("job_title") or current_user.get("role") or "")
        user_role = user_role.replace("<", "&lt;").replace(">", "&gt;")
        st.markdown(f'<div class="top-user-right">👤 {user_name}<small>{user_role}</small></div>', unsafe_allow_html=True)
    with bar_left_home:
        if st.button("🏠 الرئيسية", key="top_home_btn", use_container_width=True):
            st.session_state["active_page"] = "الرئيسية"
            st.rerun()
    with bar_left_exit:
        if st.button("خروج", key="top_logout_btn", use_container_width=True):
            del st.session_state["current_user"]
            st.session_state.pop("active_page", None)
            st.rerun()

    page = st.session_state["active_page"]

    if page == "الرئيسية":
        st.markdown('<div class="home-page-title">القائمة الرئيسية</div>', unsafe_allow_html=True)
        st.caption("اختر اسم الوحدة التي تريد العمل عليها.")
        home_modules = [
            ("الداش بورد", "📊 الداش بورد", "مؤشرات الأداء والمتابعة التنفيذية"),
            ("الإجازات والأرصدة", "🗓️ الإجازات والأرصدة", "طلبات الإجازات والأرصدة والمتابعة"),
            ("الجزاءات والمكافآت والسلف", "💰 الجزاءات والمكافآت والسلف", "القرارات المالية والسلف"),
            ("البصمة والـ Payroll", "⏱️ البصمة والـ Payroll", "الحضور والانصراف ومسير الرواتب"),
            ("التقارير", "📑 التقارير", "التقارير الإدارية والمالية"),
            ("الـ KPIs", "🎯 الـ KPIs", "تقييم الأداء ومؤشرات الموظفين"),
            ("الموظفون والفروع والصلاحيات", "👥 الموظفون والفروع والصلاحيات", "بيانات العاملين والهيكل التنظيمي"),
            ("اللوائح", "📜 اللوائح", "اللوائح والقرارات المعتمدة"),
            ("الشكاوى", "📩 الشكاوى", "تسجيل الشكاوى ومتابعة نتائجها"),
            ("الموافقات", approvals_lbl, "الطلبات التي تتطلب إجراءً أو اعتمادًا"),
            ("البيانات الأساسية للموظف", "🪪 البيانات الأساسية للموظف", "الملف الوظيفي والبيانات الشخصية"),
        ]
        for row_start in range(0, len(home_modules), 2):
            cols = st.columns(2, gap="large")
            for idx_c in range(2):
                if row_start + idx_c < len(home_modules):
                    p_key, p_lbl, p_desc = home_modules[row_start + idx_c]
                    with cols[idx_c]:
                        with st.container(border=True):
                            # The module name itself is the navigation control; no separate "open" button.
                            if st.button(p_lbl, key=f"home_mod_btn_{p_key}", use_container_width=True, type="secondary"):
                                st.session_state["active_page"] = p_key
                                st.rerun()
                            st.caption(p_desc)
        return

    if page == "البيانات الأساسية للموظف":
        render_basic_employee_profile(current_user=current_user, employees=employees)
    elif page == "الداش بورد":
        render_dashboard(
            employees, departments, shifts, leave_requests, attendance_logs, advances,
            penalties_rewards=penalties_rewards,
            payroll_runs=payroll_runs,
            kpi_evaluations=kpi_evaluations,
            complaints=complaints,
            regulations=regulations,
            pending_approvals=pending_cnt,
        )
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
