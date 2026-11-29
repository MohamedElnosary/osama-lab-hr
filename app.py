from typing import Any, Dict, List
import streamlit as st

from complaints_module import render_complaints_module
from db import fetch_table, insert_record, update_record, write_audit_log
from kpi_module import apply_full_rtl_styles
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
    page_title="معامل ا.د أسامة عبد المتعال منصور",
    page_icon="🏥",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700&display=swap');

        html, body, [class*="css"] {
            font-family: 'Cairo', sans-serif;
            font-size: 14px;
            direction: rtl;
            text-align: right;
        }

        .main .block-container {
            padding-top: 1rem;
            padding-bottom: 2rem;
            max-width: 1380px;
        }

        .centered-brand-banner {
            background: linear-gradient(135deg, #0b3c49 0%, #156073 60%, #1d788c 100%);
            color: #ffffff;
            padding: 16px 24px;
            border-radius: 14px;
            margin-bottom: 16px;
            text-align: center !important;
            box-shadow: 0 6px 18px rgba(11, 60, 73, 0.16);
            border: 1px solid rgba(255, 255, 255, 0.14);
        }

        .centered-brand-banner h2 {
            margin: 0;
            font-size: 21px;
            font-weight: 700;
            color: #ffffff !important;
            text-align: center !important;
            letter-spacing: 0.2px;
        }

        [data-testid="stSidebar"] {
            background: linear-gradient(180deg, #f8fafc 0%, #f1f5f9 100%);
            border-left: 1px solid #cbd5e1;
        }

        .sidebar-user-card {
            background: #ffffff;
            border: 1px solid #cbd5e1;
            border-right: 5px solid #0f4c5c;
            border-radius: 12px;
            padding: 12px 14px;
            margin-bottom: 12px;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05);
        }

        .sidebar-user-name {
            font-size: 16px;
            font-weight: 700;
            color: #0f172a;
            margin: 0 0 4px 0;
        }

        .sidebar-user-meta {
            font-size: 13px;
            color: #475569;
            margin: 0;
        }

        .sidebar-menu-heading {
            font-size: 16px;
            font-weight: 700;
            color: #0f4c5c;
            margin: 6px 0 10px 0;
            padding-bottom: 6px;
            border-bottom: 2px solid #cbd5e1;
        }

        [data-testid="stSidebar"] .stButton > button {
            width: 100%;
            border-radius: 10px;
            font-size: 16px !important;
            font-weight: 700 !important;
            padding: 0.55rem 0.9rem !important;
            margin-bottom: 6px;
            text-align: right !important;
            justify-content: flex-start !important;
            transition: all 0.16s ease;
        }

        .main .stButton > button {
            border-radius: 9px;
            font-weight: 700;
            font-size: 14px;
            padding: 0.4rem 0.9rem;
        }

        [data-testid="stTextInput"] > div > div > input,
        [data-testid="stNumberInput"] > div > div > input {
            max-width: 340px;
            font-size: 14px;
        }

        @media (max-width: 768px) {
            .centered-brand-banner h2 {
                font-size: 17px;
            }
            .main .block-container {
                padding-left: 0.7rem;
                padding-right: 0.7rem;
            }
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
    apply_full_rtl_styles()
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

    brand_title = str(org_settings.get("org_name") or "معامل ا.د أسامة عبد المتعال منصور").strip()

    if "current_user" not in st.session_state:
        st.markdown(
            f"""
            <div class="centered-brand-banner">
                <h2>{brand_title}</h2>
            </div>
            """,
            unsafe_allow_html=True,
        )
        active_emps = [e for e in employees if (e.get("status") or "active") == "active"]
        labels = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in active_emps}
        if not labels:
            st.warning("لا يوجد موظفون نشطون.")
            return

        with st.form("login_form"):
            chosen_lbl = st.selectbox("اختر الحساب", list(labels.keys()))
            pin_inp = st.text_input("رمز الدخول (PIN)", type="password", placeholder="الافتراضي 1234")
            if st.form_submit_button("دخول", type="primary"):
                emp_sel = labels[chosen_lbl]
                saved_pin = str(emp_sel.get("pin_code") or "").strip()
                if not saved_pin or pin_inp.strip() == saved_pin:
                    st.session_state["current_user"] = emp_sel
                    st.session_state["active_page"] = "الداش بورد"
                    st.rerun()
                else:
                    st.error("رمز الدخول غير صحيح.")
        return

    current_user = st.session_state["current_user"]
    if "active_page" not in st.session_state:
        st.session_state["active_page"] = "الداش بورد"

    pending_cnt = get_pending_approvals_count(
        current_user,
        leave_requests,
        penalties_rewards,
        advances,
        attendance_logs,
        employees=employees,
    )
    approvals_btn_label = f"🔔 الموافقات ({pending_cnt})" if pending_cnt > 0 else "🔔 الموافقات"

    main_menu_items = [
        ("الداش بورد", "📊 الداش بورد"),
        ("الإجازات والأرصدة", "🗓️ الإجازات والأرصدة"),
        ("الجزاءات والمكافآت والسلف", "💰 الجزاءات والمكافآت والسلف"),
        ("البصمة والـ Payroll", "⏱️ البصمة والـ Payroll"),
        ("التقارير", "📑 التقارير"),
        ("الـ KPIs", "🎯 الـ KPIs"),
        ("الموظفون والفروع والصلاحيات", "👥 الموظفون والصلاحيات"),
        ("اللوائح", "📜 اللوائح"),
        ("الشكاوى", "📩 الشكاوى"),
    ]

    with st.sidebar:
        st.markdown(
            f"""
            <div class="sidebar-user-card">
                <p class="sidebar-user-name">👤 {current_user.get('name_ar') or ''}</p>
                <p class="sidebar-user-meta">الوظيفة: {current_user.get('job_title') or current_user.get('role') or ''} | رقم: {current_user.get('employee_no') or ''}</p>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="sidebar-menu-heading">القائمة الرئيسية</div>', unsafe_allow_html=True)

        active_pg_cur = st.session_state["active_page"]
        for page_key, page_btn_lbl in main_menu_items:
            is_cur_pg = active_pg_cur == page_key
            btn_txt = f"▸ {page_btn_lbl}" if is_cur_pg else page_btn_lbl
            if st.button(
                btn_txt,
                key=f"side_nav_btn_{page_key}",
                type="primary" if is_cur_pg else "secondary",
                use_container_width=True,
            ):
                st.session_state["active_page"] = page_key
                st.rerun()

        if st.button(
            approvals_btn_label,
            key="nav_approvals_btn",
            type="primary" if active_pg_cur == "الموافقات" else "secondary",
            use_container_width=True,
        ):
            st.session_state["active_page"] = "الموافقات"
            st.rerun()

        with st.expander("🔑 تغيير كلمة السر (PIN)", expanded=False):
            with st.form("change_my_pin_form", clear_on_submit=True):
                old_pin_inp = st.text_input("كلمة السر الحالية", type="password")
                new_pin_inp = st.text_input("كلمة السر الجديدة", type="password")
                confirm_pin_inp = st.text_input("تأكيد كلمة السر الجديدة", type="password")
                if st.form_submit_button("💾 حفظ كلمة السر", type="primary"):
                    cur_saved_pin = str(current_user.get("pin_code") or "").strip()
                    if cur_saved_pin and old_pin_inp.strip() != cur_saved_pin:
                        st.error("كلمة السر الحالية غير صحيحة.")
                    elif len(new_pin_inp.strip()) < 4:
                        st.error("كلمة السر الجديدة يجب ألا تقل عن 4 أحرف/أرقام.")
                    elif new_pin_inp.strip() != confirm_pin_inp.strip():
                        st.error("تأكيد كلمة السر غير مطابق.")
                    else:
                        update_record("employees", current_user["id"], {"pin_code": new_pin_inp.strip()})
                        st.session_state["current_user"] = {**current_user, "pin_code": new_pin_inp.strip()}
                        write_audit_log(
                            "employees",
                            "change_pin",
                            "تعديل",
                            f"تغيير كلمة السر للحساب {current_user.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=str(current_user.get("id") or ""),
                        )
                        st.success("✅ تم تغيير كلمة السر بنجاح.")
                        st.rerun()

        st.divider()
        if st.button("🔄 تحديث البيانات", use_container_width=True):
            for k in [
                "live_org_patch",
                "local_regulations_store",
                "local_complaints_store",
                "calculated_leave_days",
            ]:
                st.session_state.pop(k, None)
            st.cache_data.clear()
            st.rerun()
        if st.button("تسجيل الخروج", use_container_width=True):
            del st.session_state["current_user"]
            st.session_state.pop("active_page", None)
            st.rerun()

    page = st.session_state["active_page"]

    st.markdown(
        f"""
        <div class="centered-brand-banner">
            <h2>{brand_title}</h2>
        </div>
        """,
        unsafe_allow_html=True,
    )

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
