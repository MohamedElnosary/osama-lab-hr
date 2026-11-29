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
