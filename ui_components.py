from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple
import io
import os
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from db import (
    delete_record,
    insert_record,
    update_record,
    upsert_record,
    upload_attachment,
    write_audit_log,
)
from kpi_module import (
    apply_full_rtl_styles,
    get_effective_org_state,
    render_kpi_settings_tab,
    render_kpis_module as _render_kpis_from_module,
    save_org_settings_patch,
)
from payroll_engine import (
    calculate_advance_schedule,
    calculate_penalty_or_reward_amount,
    compute_employee_monthly_payroll,
    evaluate_attendance_record,
    extract_active_fixed_allowances,
    get_employee_monthly_advances_summary,
)
from rules_engine import (
    calculate_prorated_leave_entitlement,
    determine_initial_approval_route,
    get_effective_permissions,
    get_payroll_cycle_key_for_date,
    parse_date_safe,
    round_half_up_2,
    validate_leave_request,
)

EGYPT_OFFICIAL_HOLIDAYS: List[str] = [
    "عيد الميلاد المجيد",
    "عيد الشرطة / ثورة 25 يناير",
    "عيد الفطر المبارك",
    "شم النسيم",
    "عيد تحرير سيناء",
    "عيد العمال",
    "عيد الأضحى المبارك",
    "رأس السنة الهجرية",
    "ثورة 30 يونيو",
    "عيد الثورة (23 يوليو)",
    "المولد النبوي الشريف",
    "عيد القوات المسلحة (6 أكتوبر)",
    "إجازة رسمية أخرى (مخصصة)",
]

DEFAULT_FIXED_ALLOWANCE_TYPES: List[str] = [
    "مكافأة ثابتة تحفيزية",
    "مكافأة ثابتة للسينيور",
    "مكافأة ثابتة للمدير المباشر",
    "مواصلات",
]

EMPLOYEE_JOB_TITLES: List[str] = [
    "موظف استقبال",
    "موظف استقبال وسحب عينات",
    "موظف خدمة عملاء",
    "كيميائي",
    "سينيور",
    "مدير مباشر",
    "مدير عام",
]


def _render_button_tabs(tab_defs: List[Tuple[str, str]], state_key: str) -> str:
    """عرض التبويبات الفرعية كأزرار متناسقة وواضحة بحجم الخط وإرجاع المفتاح النشط."""
    if not tab_defs:
        return ""
    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get(state_key) not in valid_keys:
        st.session_state[state_key] = valid_keys[0]

    cols = st.columns(len(tab_defs))
    for idx, (t_key, t_lbl) in enumerate(tab_defs):
        is_sel = st.session_state[state_key] == t_key
        with cols[idx]:
            if st.button(
                t_lbl,
                key=f"{state_key}_btn_{t_key}",
                type="primary" if is_sel else "secondary",
            ):
                st.session_state[state_key] = t_key
                st.rerun()

    return str(st.session_state[state_key])


def _get_fixed_allowance_types(org_settings: Dict[str, Any]) -> List[str]:
    eff_org = get_effective_org_state(org_settings)
    merged: List[str] = list(DEFAULT_FIXED_ALLOWANCE_TYPES)
    custom_list = eff_org.get("fixed_allowance_types")
    if isinstance(custom_list, list):
        for item in custom_list:
            lbl = str(item or "").strip()
            if lbl and lbl not in merged:
                merged.append(lbl)
    return merged


def _dept_map(departments: List[Dict[str, Any]]) -> Dict[str, str]:
    return {str(d["id"]): d.get("name", "") for d in departments if d.get("id")}


def _emp_identifiers(emp: Dict[str, Any]) -> set:
    ids = set()
    if emp.get("id"):
        ids.add(str(emp["id"]).strip())
    if emp.get("team_user_id"):
        ids.add(str(emp["team_user_id"]).strip())
    return {x for x in ids if x}


def _calculate_work_hours(start_t: time, end_t: time) -> float:
    start_mins = start_t.hour * 60 + start_t.minute
    end_mins = end_t.hour * 60 + end_t.minute
    if end_mins < start_mins:
        end_mins += 24 * 60
    diff_mins = end_mins - start_mins
    return round_half_up_2(diff_mins / 60.0)


def _parse_time_safe(val: Any, default_t: time) -> time:
    if isinstance(val, time):
        return val
    if isinstance(val, datetime):
        return val.time()
    if isinstance(val, str):
        txt = val.strip()[:5]
        try:
            return datetime.strptime(txt, "%H:%M").time()
        except ValueError:
            pass
        try:
            return datetime.strptime(val.strip()[:8], "%H:%M:%S").time()
        except ValueError:
            pass
    return default_t


def _to_minutes_from_any_time(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        t = val.time()
        return t.hour * 60 + t.minute
    if isinstance(val, time):
        return val.hour * 60 + val.minute
    if isinstance(val, str):
        txt = val.strip()
        if not txt or txt.lower() in ("none", "nan", "—", "-"):
            return None
        parts = txt.split(":")
        if len(parts) >= 2:
            try:
                hh = int(parts[0])
                mm = int(parts[1])
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    return hh * 60 + mm
            except ValueError:
                return None
    return None


def _compute_attendance_breakdown(
    rec: Dict[str, Any],
    emp: Dict[str, Any],
    grace_late_minutes: int = 15,
    grace_early_minutes: int = 5,
) -> Dict[str, int]:
    s_start_m = _to_minutes_from_any_time(rec.get("scheduled_start") or emp.get("work_start_time") or "09:00:00")
    if s_start_m is None:
        s_start_m = 9 * 60

    s_end_m = _to_minutes_from_any_time(rec.get("scheduled_end") or emp.get("work_end_time") or "17:00:00")
    if s_end_m is None:
        s_end_m = 17 * 60
    if s_end_m <= s_start_m:
        s_end_m += 24 * 60

    cin_m = _to_minutes_from_any_time(rec.get("check_in"))
    cout_m = _to_minutes_from_any_time(rec.get("check_out"))

    late_grace = max(0, int(grace_late_minutes or 0))
    early_grace = max(0, int(grace_early_minutes or 0))

    late_in = 0
    early_in = 0
    if cin_m is not None:
        diff_in = cin_m - s_start_m
        if diff_in > late_grace:
            late_in = int(diff_in - late_grace)
        elif diff_in < 0:
            early_in = int(abs(diff_in))
    else:
        raw_l = int(rec.get("late_minutes") or 0)
        late_in = max(0, raw_l - late_grace) if raw_l > late_grace else 0

    early_out = 0
    overtime_out = 0
    if cout_m is not None:
        w_cout_m = cout_m + (24 * 60 if cout_m < s_start_m else 0)
        if w_cout_m < s_end_m:
            raw_e = int(s_end_m - w_cout_m)
            if raw_e > early_grace:
                early_out = int(raw_e - early_grace)
        elif w_cout_m > s_end_m:
            overtime_out = int(w_cout_m - s_end_m)
    else:
        raw_e = int(rec.get("early_leave_minutes") or 0)
        early_out = max(0, raw_e - early_grace) if raw_e > early_grace else 0
        if int(rec.get("overtime_minutes") or 0) > 0:
            overtime_out = int(rec.get("overtime_minutes") or 0)

    return {
        "late_in": late_in,
        "early_in": early_in,
        "early_out": early_out,
        "overtime_out": overtime_out,
    }


def _normalize_time_text(raw_val: Any) -> Optional[str]:
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if not s or s.lower() in ("none", "nan", "—", "-"):
        return None
    parts = s.split(":")
    if len(parts) < 2:
        return None
    try:
        hh = int(parts[0])
        mm = int(parts[1])
        ss = int(parts[2]) if len(parts) >= 3 else 0
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            return None
        return f"{hh:02d}:{mm:02d}:{ss:02d}"
    except ValueError:
        return None


def _get_holiday_period_bounds(hol: Dict[str, Any]) -> tuple:
    s_dt = parse_date_safe(hol.get("start_date")) or parse_date_safe(hol.get("holiday_date"))
    e_dt = parse_date_safe(hol.get("end_date")) or s_dt
    if s_dt and e_dt and e_dt >= s_dt:
        cnt = int((e_dt - s_dt).days + 1)
        return s_dt, e_dt, cnt
    cnt_saved = int(hol.get("days_count") or 1)
    return s_dt, e_dt, max(1, cnt_saved)


def _get_non_payroll_holiday_map(official_holidays: List[Dict[str, Any]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for hol in official_holidays:
        if hol.get("active", True) is False:
            continue
        if bool(hol.get("add_day_to_payroll", False)):
            continue
        s_dt, e_dt, _ = _get_holiday_period_bounds(hol)
        if not s_dt or not e_dt or e_dt < s_dt:
            continue
        h_name = (hol.get("name_ar") or "إجازة رسمية").strip()
        cur = s_dt
        while cur <= e_dt:
            out[cur.isoformat()] = f"إجازة رسمية ({h_name})"
            cur += timedelta(days=1)
    return out


def _sync_leave_days_state() -> None:
    s = parse_date_safe(st.session_state.get("lr_start_date_input"))
    e = parse_date_safe(st.session_state.get("lr_end_date_input"))
    if not s or not e or e < s:
        st.session_state["calculated_leave_days"] = 0
    else:
        st.session_state["calculated_leave_days"] = int((e - s).days + 1)


def _add_months_ym(ym_str: str, offset_months: int) -> str:
    try:
        parts = str(ym_str or "").strip()[:7].split("-")
        yr = int(parts[0])
        mo = int(parts[1])
    except Exception:
        today_dt = date.today()
        yr = today_dt.year
        mo = today_dt.month

    total_months = (yr * 12 + (mo - 1)) + int(offset_months)
    new_yr = total_months // 12
    new_mo = (total_months % 12) + 1
    return f"{new_yr:04d}-{new_mo:02d}"


def validate_advance_start_month(start_ym_str: str, ref_date: Optional[date] = None) -> Tuple[bool, str]:
    txt = str(start_ym_str or "").strip()[:7]
    parts = txt.split("-")
    if len(parts) != 2:
        return False, "يرجى إدخال شهر بداية الخصم بصيغة صحيحة (YYYY-MM)."
    try:
        yr = int(parts[0])
        mo = int(parts[1])
        if not (1 <= mo <= 12 and 2000 <= yr <= 2100):
            return False, "يرجى إدخال شهر بداية الخصم بصيغة صحيحة (YYYY-MM)."
    except ValueError:
        return False, "يرجى إدخال شهر بداية الخصم بصيغة صحيحة (YYYY-MM)."

    chosen_val = yr * 12 + (mo - 1)
    cur_cycle_ym = get_payroll_cycle_key_for_date(ref_date or date.today())
    c_parts = cur_cycle_ym.split("-")
    current_val = int(c_parts[0]) * 12 + (int(c_parts[1]) - 1)

    if chosen_val < current_val:
        return (
            False,
            f"لا يمكن بدء خصم السلفة من شهر ({txt}) لأنه أقدم من الشهر الإداري الحالي ({cur_cycle_ym})؛ يرجى تغيير الشهر.",
        )
    return True, "مقبول"


def _get_cycle_dates_for_month(ym_str: str) -> List[date]:
    try:
        parts = str(ym_str or "").strip()[:7].split("-")
        yr = int(parts[0])
        mo = int(parts[1])
        end_dt = date(yr, mo, 20)
    except Exception:
        today_dt = date.today()
        end_dt = date(today_dt.year, today_dt.month, 20)

    prev_yr = end_dt.year - 1 if end_dt.month == 1 else end_dt.year
    prev_mo = 12 if end_dt.month == 1 else end_dt.month - 1
    start_dt = date(prev_yr, prev_mo, 21)

    days_list: List[date] = []
    cur = start_dt
    while cur <= end_dt:
        days_list.append(cur)
        cur += timedelta(days=1)
    return days_list


def _get_leave_map_for_employee(
    emp: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
) -> Dict[str, str]:
    emp_ids = _emp_identifiers(emp)
    leave_by_day: Dict[str, str] = {}

    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "")
        req_user = str(lr.get("employee_user_id") or "")
        if req_emp not in emp_ids and (not req_user or req_user not in emp_ids):
            continue

        status = (lr.get("status") or "").strip().lower()
        if status.startswith("rejected") or status.startswith("cancelled"):
            continue

        s_dt = parse_date_safe(lr.get("start_date"))
        e_dt = parse_date_safe(lr.get("end_date"))
        if not s_dt or not e_dt or e_dt < s_dt:
            continue

        t_name = (lr.get("type_name") or "").strip()
        t_code = (lr.get("type_code") or "").strip().lower()
        if not t_name:
            t_name = {
                "casual": "عارضة",
                "regular": "اعتيادي",
                "annual": "سنوي",
                "sick": "مرضي",
                "unpaid": "إجازة بالخصم",
                "deduction": "إجازة بالخصم",
            }.get(t_code, t_code or "إجازة")

        lbl = f"إجازة — {t_name}" + (" (قيد الاعتماد)" if status != "approved" else "")
        cur = s_dt
        while cur <= e_dt:
            leave_by_day[cur.isoformat()] = lbl
            cur += timedelta(days=1)

    return leave_by_day


def _build_advance_installments_preview(
    total_amount: float,
    start_ym: str,
    installments_count: int,
    monthly_installment: float,
    last_installment_amount: float,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for idx in range(1, max(1, int(installments_count)) + 1):
        amt = last_installment_amount if idx == int(installments_count) else monthly_installment
        rows.append({
            "قيمة القسط (ج)": amt,
            "الشهر": _add_months_ym(start_ym, idx - 1),
            "رقم القسط": idx,
        })
    return rows


def _build_remaining_schedule_for_employee(
    emp_id: str,
    target_ym: str,
    advances: List[Dict[str, Any]],
) -> Dict[str, Any]:
    monthly_totals: Dict[str, float] = {}
    total_remaining_all = 0.0

    for adv in advances:
        if str(adv.get("employee_id") or "") != str(emp_id):
            continue
        st_val = (adv.get("status") or "").lower()
        if st_val in ("rejected", "cancelled", "settled"):
            continue

        rem = round_half_up_2(float(adv.get("remaining_amount") or 0))
        if rem <= 0:
            continue

        total_remaining_all = round_half_up_2(total_remaining_all + rem)
        cnt = max(1, int(adv.get("installments_count") or 1))
        m_inst = round_half_up_2(float(adv.get("monthly_installment") or rem))
        l_inst = round_half_up_2(float(adv.get("last_installment_amount") or m_inst))
        start_m = str(adv.get("start_payroll_month") or target_ym)[:7]

        base_m = max(start_m, target_ym[:7])
        rem_left = rem
        for idx in range(cnt):
            if rem_left <= 0:
                break
            inst_amt = l_inst if (idx == cnt - 1 and l_inst > 0) else m_inst
            inst_amt = min(inst_amt, rem_left)
            ym_slot = _add_months_ym(base_m, idx)
            monthly_totals[ym_slot] = round_half_up_2(monthly_totals.get(ym_slot, 0.0) + inst_amt)
            rem_left = round_half_up_2(rem_left - inst_amt)

    sorted_months = sorted(monthly_totals.keys())
    schedule_rows = [
        {
            "قيمة القسط / السلفة (ج)": monthly_totals[ym],
            "الشهر": ym,
        }
        for ym in sorted_months
    ]
    end_ym = sorted_months[-1] if sorted_months else "—"
    return {
        "total_remaining": total_remaining_all,
        "schedule_rows": schedule_rows,
        "end_month": end_ym,
    }


def _get_subordinate_employees(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    my_dept = str(current_user.get("department_id") or "")

    if user_role == "general_manager":
        return [
            e for e in employees
            if (e.get("status") or "active") == "active"
            and not (_emp_identifiers(e) & my_ids)
        ]

    subordinates: List[Dict[str, Any]] = []
    for e in employees:
        if (e.get("status") or "active") != "active":
            continue
        e_ids = _emp_identifiers(e)
        if e_ids & my_ids:
            continue

        e_role = (e.get("role") or "employee").strip().lower()
        if user_role == "senior":
            if str(e.get("senior_id") or "") in my_ids:
                subordinates.append(e)
        elif user_role == "manager":
            if e_role in ("general_manager", "chairman", "vice_chairman"):
                continue
            is_direct = str(e.get("direct_manager_id") or "") in my_ids
            same_dept = bool(my_dept) and str(e.get("department_id") or "") == my_dept
            if is_direct or same_dept:
                subordinates.append(e)

    return subordinates


def _get_advance_eligible_targets(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)

    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return [e for e in employees if (e.get("status") or "active") == "active"]

    targets: List[Dict[str, Any]] = []
    seen_ids = set()

    if current_user.get("id"):
        targets.append(current_user)
        seen_ids.update(my_ids)

    if user_role == "manager":
        for se in _get_subordinate_employees(current_user, employees):
            se_ids = _emp_identifiers(se)
            if not (se_ids & seen_ids):
                targets.append(se)
                seen_ids.update(se_ids)

    return targets


def _filter_visible_advances(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return advances

    my_ids = _emp_identifiers(current_user)
    if user_role == "manager":
        allowed_ids = set(my_ids)
        for se in _get_subordinate_employees(current_user, employees):
            allowed_ids.update(_emp_identifiers(se))
        return [
            adv for adv in advances
            if str(adv.get("employee_id") or "") in allowed_ids
            or str(adv.get("created_by") or "") in my_ids
        ]

    return [
        adv for adv in advances
        if str(adv.get("employee_id") or "") in my_ids
        or str(adv.get("created_by") or "") in my_ids
    ]


def _filter_visible_penalties_rewards(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return penalties_rewards

    my_ids = _emp_identifiers(current_user)
    if user_role == "employee":
        return [
            pr for pr in penalties_rewards
            if str(pr.get("employee_id") or "") in my_ids
        ]

    allowed_emp_ids = set(my_ids)
    for se in _get_subordinate_employees(current_user, employees):
        allowed_emp_ids.update(_emp_identifiers(se))

    return [
        pr for pr in penalties_rewards
        if str(pr.get("employee_id") or "") in allowed_emp_ids
    ]


def get_pending_items_bundle(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    perms = get_effective_permissions(current_user)
    if perms.get("is_monitor_only"):
        return {"leaves": [], "pr": [], "advances": [], "overtime": []}

    user_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    all_emps = employees or []
    emp_by_any_id: Dict[str, Dict[str, Any]] = {}
    for e in all_emps:
        for k in _emp_identifiers(e):
            emp_by_any_id[k] = e

    pending_leaves: List[Dict[str, Any]] = []
    for lr in leave_requests:
        st_val = (lr.get("status") or "").strip().lower()
        backup_id = str(lr.get("backup_employee_id") or "").strip()

        req_emp_obj = emp_by_any_id.get(str(lr.get("employee_id") or "").strip()) or emp_by_any_id.get(
            str(lr.get("employee_user_id") or "").strip()
        ) or {}
        eff_senior_id = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip()
        eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()

        if st_val == "pending_backup":
            if backup_id and backup_id in user_ids:
                pending_leaves.append(lr)
            elif not backup_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val == "pending_senior":
            if eff_senior_id and eff_senior_id in user_ids:
                pending_leaves.append(lr)
            elif not eff_senior_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val == "pending_manager":
            if eff_mgr_id and eff_mgr_id in user_ids:
                pending_leaves.append(lr)
            elif not eff_mgr_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val in ("pending_gm", "pending"):
            if user_role == "general_manager" and perms.get("approve_leaves"):
                pending_leaves.append(lr)

    pending_pr: List[Dict[str, Any]] = []
    if perms.get("approve_penalties") or perms.get("approve_rewards"):
        for pr in penalties_rewards:
            if (pr.get("status") or "").lower() != "pending":
                continue
            etype = (pr.get("entry_type") or "").lower()
            if user_role == "general_manager":
                pending_pr.append(pr)
            elif etype == "reward" and perms.get("approve_rewards"):
                pending_pr.append(pr)
            elif etype == "penalty" and perms.get("approve_penalties"):
                pending_pr.append(pr)

    pending_adv: List[Dict[str, Any]] = []
    if user_role in ("manager", "general_manager"):
        for adv in advances:
            st_val = (adv.get("status") or "").strip().lower()
            if st_val in ("rejected", "cancelled", "cancelled_by_employee", "settled", "gm_approved"):
                continue

            req_emp_id = str(adv.get("employee_id") or "").strip()
            req_emp_obj = emp_by_any_id.get(req_emp_id, {})
            req_emp_ids = _emp_identifiers(req_emp_obj) if req_emp_obj else ({req_emp_id} if req_emp_id else set())

            created_by_str = str(adv.get("created_by") or "").strip()
            created_by_emp = emp_by_any_id.get(created_by_str, {})
            created_by_role = str(created_by_emp.get("role") or "").strip().lower()

            created_by_manager_for_sub = (
                created_by_role == "manager"
                and bool(created_by_str)
                and created_by_str not in req_emp_ids
            )

            req_mgr_id = str(req_emp_obj.get("direct_manager_id") or "").strip()
            mgr_emp_obj = emp_by_any_id.get(req_mgr_id, {}) if req_mgr_id else {}
            mgr_ids = _emp_identifiers(mgr_emp_obj) if mgr_emp_obj else ({req_mgr_id} if req_mgr_id else set())
            mgr_role = str(mgr_emp_obj.get("role") or "").strip().lower()

            has_direct_mgr_step = (
                not created_by_manager_for_sub
                and bool(mgr_ids)
                and mgr_role != "general_manager"
                and not (req_emp_ids & mgr_ids)
            )

            if st_val == "pending":
                if has_direct_mgr_step:
                    if user_role == "manager" and (user_ids & mgr_ids):
                        pending_adv.append(adv)
                else:
                    if user_role == "general_manager":
                        pending_adv.append(adv)
            elif st_val == "manager_approved":
                if user_role == "general_manager":
                    pending_adv.append(adv)

    pending_ot: List[Dict[str, Any]] = []
    for att in attendance_logs:
        if int(att.get("overtime_minutes") or 0) <= 0:
            continue
        st_ot = (att.get("overtime_status") or "").strip().lower()
        if st_ot in ("approved", "rejected", "none", ""):
            continue

        req_emp_id = str(att.get("employee_id") or "")
        req_emp_obj = emp_by_any_id.get(req_emp_id, {})
        req_senior_id = str(req_emp_obj.get("senior_id") or "").strip()
        req_mgr_id = str(req_emp_obj.get("direct_manager_id") or "").strip()

        if st_ot == "pending_senior":
            is_my_senior = bool(req_senior_id and req_senior_id in user_ids)
            if is_my_senior or (user_role == "general_manager" and not req_senior_id):
                pending_ot.append(att)
        elif st_ot == "pending_manager":
            is_my_mgr = bool(req_mgr_id and req_mgr_id in user_ids)
            if is_my_mgr or (user_role == "manager" and not req_mgr_id):
                pending_ot.append(att)
        elif st_ot == "pending_gm":
            if user_role == "general_manager":
                pending_ot.append(att)

    return {
        "leaves": pending_leaves,
        "pr": pending_pr,
        "advances": pending_adv,
        "overtime": pending_ot,
    }



import json as _notif_json

_NOTIF_SEEN_PATH = "/tmp/osama_lab_seen_pr_adv_notifs.json"


def _load_persisted_seen_notifs(uid: str) -> set:
    out = set(st.session_state.get(f"seen_pr_adv_notif_ids_{uid}") or [])
    try:
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                raw_m = _notif_json.load(f)
            if isinstance(raw_m, dict) and isinstance(raw_m.get(uid), list):
                out.update(str(x) for x in raw_m[uid])
    except Exception:
        pass
    return out


def _save_persisted_seen_notifs(uid: str, seen_set: set) -> None:
    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(seen_set)
    try:
        raw_m: Dict[str, Any] = {}
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                loaded = _notif_json.load(f)
            if isinstance(loaded, dict):
                raw_m = loaded
        raw_m[uid] = list(seen_set)
        with open(_NOTIF_SEEN_PATH, "w", encoding="utf-8") as f:
            _notif_json.dump(raw_m, f, ensure_ascii=False)
    except Exception:
        pass


def _build_pr_notif_key(pr: Dict[str, Any]) -> str:
    return (
        f"pr_{str(pr.get('id') or '')}_"
        f"{str(pr.get('entry_type') or '')}_"
        f"{str(pr.get('calculated_amount') or pr.get('value') or '')}_"
        f"{str(pr.get('status') or '').strip().lower()}"
    )


def _build_adv_notif_key(adv: Dict[str, Any]) -> str:
    return (
        f"adv_{str(adv.get('id') or '')}_"
        f"{str(adv.get('total_amount') or '')}_"
        f"{str(adv.get('status') or '').strip().lower()}"
    )


def _collect_employee_pr_adv_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p == "approved":
            keys_out.append(_build_pr_notif_key(pr))

    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        if aid_emp not in my_ids:
            continue
        creator_a = str(adv.get("created_by") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if (creator_a and creator_a not in my_ids) or st_a == "gm_approved":
            keys_out.append(_build_adv_notif_key(adv))

    return keys_out


def mark_employee_pr_adv_notifications_seen(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    uid = str(current_user.get("id") or "")
    if not uid:
        return
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances)
    seen_set = _load_persisted_seen_notifs(uid)
    seen_set.update(all_keys)
    _save_persisted_seen_notifs(uid, seen_set)
    st.session_state[f"pr_adv_notif_acked_len_{uid}"] = len(all_keys)


def get_employee_pr_adv_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت والسلف التي أنشأها أو اعتمدها المدير/السينيور."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0

    uid = str(current_user.get("id") or "")
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances)
    acked_len = st.session_state.get(f"pr_adv_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(all_keys) <= acked_len:
        return 0

    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in all_keys if k not in seen_ids)


def get_pending_approvals_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees
    )
    return (
        len(bundle["leaves"])
        + len(bundle["pr"])
        + len(bundle["advances"])
        + len(bundle["overtime"])
    )


def _filter_visible_leave_requests(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return leave_requests

    my_ids = _emp_identifiers(current_user)
    subordinate_ids = set(my_ids)

    for e in employees:
        e_ids = _emp_identifiers(e)
        if user_role == "senior":
            if str(e.get("senior_id") or "") in my_ids:
                subordinate_ids.update(e_ids)
        elif user_role == "manager":
            same_dept = (
                bool(current_user.get("department_id"))
                and str(e.get("department_id") or "") == str(current_user.get("department_id") or "")
            )
            is_direct = str(e.get("direct_manager_id") or "") in my_ids
            if is_direct or same_dept:
                subordinate_ids.update(e_ids)

    visible = []
    for lr in leave_requests:
        req_emp_id = str(lr.get("employee_id") or "")
        req_user_id = str(lr.get("employee_user_id") or "")
        req_senior_id = str(lr.get("senior_id") or "")
        req_mgr_id = str(lr.get("direct_manager_id") or "")
        req_backup_id = str(lr.get("backup_employee_id") or "")

        if (
            req_emp_id in subordinate_ids
            or (req_user_id and req_user_id in subordinate_ids)
            or (req_senior_id and req_senior_id in my_ids)
            or (req_mgr_id and req_mgr_id in my_ids)
            or (req_backup_id and req_backup_id in my_ids)
        ):
            visible.append(lr)
    return visible


# =====================================================================
# البيانات الأساسية للموظف (تغيير الباسورد وتحديث البيانات)
# =====================================================================
def render_basic_employee_profile(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    st.markdown("### 🪪 البيانات الأساسية للموظف")

    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in _emp_identifiers(e):
            emp_by_any[k] = e

    sen_ref = str(current_user.get("senior_id") or "").strip()
    mgr_ref = str(current_user.get("direct_manager_id") or "").strip()
    senior_name = emp_by_any.get(sen_ref, {}).get("name_ar") or "لا يوجد"
    manager_name = emp_by_any.get(mgr_ref, {}).get("name_ar") or "لا يوجد"

    w_start_disp = str(current_user.get("work_start_time") or "09:00")[:5]
    w_end_disp = str(current_user.get("work_end_time") or "17:00")[:5]
    w_hrs_val = current_user.get("work_hours")
    if w_hrs_val is None:
        w_hrs_val = _calculate_work_hours(
            _parse_time_safe(current_user.get("work_start_time"), time(9, 0)),
            _parse_time_safe(current_user.get("work_end_time"), time(17, 0)),
        )
    base_sal_val = float(current_user.get("base_salary") or 0)

    with st.container(border=True):
        c1, c2 = st.columns(2)
        c1.markdown(f"**اسم الموظف:** {current_user.get('name_ar') or '—'}")
        c2.markdown(f"**الدرجة الوظيفية:** {current_user.get('job_title') or current_user.get('role') or '—'}")

        c3, c4 = st.columns(2)
        c3.markdown(f"**السينيور:** {senior_name}")
        c4.markdown(f"**المدير المباشر:** {manager_name}")

        c5, c6 = st.columns(2)
        c5.markdown(f"**وقت العمل:** من `{w_start_disp}` إلى `{w_end_disp}`")
        c6.markdown(f"**عدد ساعات العمل:** `{float(w_hrs_val):g}` ساعات")

        st.markdown(f"**المرتب الأساسي:** `{base_sal_val:,.2f}` جنيه")

    st.divider()
    st.markdown("#### 🔑 تغيير الباسورد وتحديث البيانات")
    with st.form("profile_pwd_update_form", clear_on_submit=True):
        old_p = st.text_input("الباسورد الحالي", type="password")
        new_p = st.text_input("الباسورد الجديد", type="password")
        conf_p = st.text_input("تأكيد الباسورد الجديد", type="password")

        b_upd, b_pwd = st.columns([1.4, 1.4])
        do_refresh_btn = b_upd.form_submit_button("🔄 تحديث البيانات")
        do_save_pwd_btn = b_pwd.form_submit_button("💾 تغيير الباسورد", type="primary")

        if do_refresh_btn:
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
            st.success("✅ تم تحديث البيانات.")
            st.rerun()

        if do_save_pwd_btn:
            cur_saved = str(current_user.get("pin_code") or "").strip()
            if cur_saved and old_p.strip() != cur_saved:
                st.error("❌ الباسورد الحالي غير صحيح.")
            elif len(new_p.strip()) < 3:
                st.error("❌ يرجى إدخال باسورد جديد لا يقل عن 3 أحرف/أرقام.")
            elif new_p.strip() != conf_p.strip():
                st.error("❌ الباسورد الجديد غير متطابق مع التأكيد.")
            else:
                update_record("employees", current_user["id"], {"pin_code": new_p.strip()})
                st.session_state["current_user"] = {**current_user, "pin_code": new_p.strip()}
                write_audit_log(
                    "employees",
                    "change_password",
                    "تعديل",
                    f"تغيير الباسورد للموظف {current_user.get('name_ar')}",
                    by_name=current_user.get("name_ar", ""),
                    by_user_id=str(current_user.get("id") or ""),
                )
                st.success("✅ تم تغيير الباسورد بنجاح.")
                st.rerun()


# =====================================================================
# 1. الداش بورد التنفيذية
# =====================================================================
def render_dashboard(
    employees: List[Dict[str, Any]],
    departments: List[Dict[str, Any]],
    shifts: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    st.markdown("### 📊 الداش بورد التنفيذية للمعمل")

    active_emps = [e for e in employees if (e.get("status") or "active") == "active"]
    dept_names = _dept_map(departments)
    today = date.today()
    today_iso = today.isoformat()
    current_ym = get_payroll_cycle_key_for_date(today)

    on_leave_today = []
    for lr in leave_requests:
        if (lr.get("status") or "").lower() != "approved":
            continue
        s_dt = str(lr.get("start_date") or "")[:10]
        e_dt = str(lr.get("end_date") or "")[:10]
        if s_dt <= today_iso <= e_dt:
            on_leave_today.append(lr)

    total_adv_due = sum(
        get_employee_monthly_advances_summary(str(e["id"]), current_ym, advances)["total_due"]
        for e in active_emps
        if e.get("id")
    )

    late_by_emp: Dict[str, Dict[str, Any]] = {}
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    for att in attendance_logs:
        if str(att.get("work_date") or "")[:7] != today.strftime("%Y-%m"):
            continue
        lm = int(att.get("late_minutes") or 0)
        if lm > 0:
            eid = str(att.get("employee_id"))
            emp_info = emp_by_id.get(eid, {})
            if eid not in late_by_emp:
                late_by_emp[eid] = {
                    "إجمالي دقائق التأخير": 0,
                    "مرات التأخير": 0,
                    "الفرع": dept_names.get(str(emp_info.get("department_id") or ""), "—"),
                    "الرقم الوظيفي": emp_info.get("employee_no", ""),
                    "الموظف": emp_info.get("name_ar", "غير معروف"),
                }
            late_by_emp[eid]["مرات التأخير"] += 1
            late_by_emp[eid]["إجمالي دقائق التأخير"] += lm

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("إجمالي الموظفين النشطين", len(active_emps))
    c2.metric("في إجازة اليوم", len(on_leave_today))
    c3.metric("سلف مستحقة للشهر", f"{round_half_up_2(total_adv_due):,.2f} ج")
    c4.metric("موظفون لديهم تأخيرات الشهر", len(late_by_emp))

    st.divider()

    col_left, col_right = st.columns(2)

    with col_left:
        st.markdown("#### 🌴 الموظفون في إجازة اليوم ومواقعهم")
        if on_leave_today:
            leave_today_table = []
            for lr in on_leave_today:
                emp_obj = emp_by_id.get(str(lr.get("employee_id") or ""), {})
                leave_today_table.append({
                    "إلى تاريخ": str(lr.get("end_date") or "")[:10],
                    "الفرع": dept_names.get(str(lr.get("department_id") or emp_obj.get("department_id") or ""), "—"),
                    "نوع الإجازة": lr.get("type_name") or lr.get("type_code", ""),
                    "الموظف": lr.get("employee_name") or emp_obj.get("name_ar", ""),
                })
            st.dataframe(leave_today_table, use_container_width=True, hide_index=True)
        else:
            st.success("لا يوجد موظفون في إجازة معتمدة اليوم.")

    with col_right:
        st.markdown("#### ⏱️ رادار أكثر الموظفين تأخيراً (الشهر الحالي)")
        if late_by_emp:
            sorted_late = sorted(
                late_by_emp.values(),
                key=lambda x: x["إجمالي دقائق التأخير"],
                reverse=True,
            )[:10]
            st.dataframe(sorted_late, use_container_width=True, hide_index=True)
        else:
            st.success("لا توجد تأخيرات مسجلة خلال الشهر الحالي.")


# =====================================================================
# 2. الشاشة الموحدة الوحيدة للموافقات
# =====================================================================
def render_approvals_inbox(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_balances: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    if perms.get("is_monitor_only"):
        st.info("حساب رئيس مجلس الإدارة / نائب الرئيس مخصص للمتابعة والاطلاع فقط بدون صلاحية موافقات.")
        return

    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees
    )
    total_pending = (
        len(bundle["leaves"])
        + len(bundle["pr"])
        + len(bundle["advances"])
        + len(bundle["overtime"])
    )

    st.markdown(
        """
        <style>
            .app-inbox-metric-bold [data-testid="stMetricLabel"],
            .app-inbox-metric-bold [data-testid="stMetricLabel"] p,
            .app-inbox-metric-bold [data-testid="stMetricValue"] {
                font-weight: 800 !important;
                text-align: center !important;
                justify-content: center !important;
                width: 100% !important;
            }
            .app-inbox-lbl-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .app-inbox-sec-center {
                font-size: 17px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 12px 0 8px 0 !important;
            }
            .app-inbox-tbl-wrap {
                width: 100% !important;
                overflow-x: auto !important;
                direction: rtl !important;
                margin: 6px 0 10px 0 !important;
            }
            .app-inbox-tbl {
                width: 100% !important;
                border-collapse: collapse !important;
                direction: rtl !important;
                font-family: 'Cairo', sans-serif !important;
                background: #ffffff !important;
                border-radius: 8px !important;
                overflow: hidden !important;
            }
            .app-inbox-tbl th {
                background: #dbeafe !important;
                color: #0f172a !important;
                font-weight: 800 !important;
                font-size: 14px !important;
                padding: 10px 8px !important;
                border: 1px solid #cbd5e1 !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
            .app-inbox-tbl td {
                padding: 9px 8px !important;
                border: 1px solid #e2e8f0 !important;
                font-size: 14px !important;
                font-weight: 700 !important;
                color: #0f172a !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="app-inbox-metric-bold">', unsafe_allow_html=True)
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("إجمالي المنتظر", total_pending)
    m2.metric("الإجازات", len(bundle["leaves"]))
    m3.metric("الجزاءات والمكافآت", len(bundle["pr"]))
    m4.metric("السلف", len(bundle["advances"]))
    m5.metric("الوقت الإضافي", len(bundle["overtime"]))
    st.markdown("</div>", unsafe_allow_html=True)

    if total_pending == 0:
        st.success("لا توجد أي طلبات موافقة معلقة لحسابك حالياً.")
        return

    # تحديد نطاق الموظفين الظاهرين في الفلتر حسب الدور الوظيفي (سينيور، مدير مباشر، مدير عام/HR)
    allowed_filter_emp_ids = set()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        for e in employees:
            allowed_filter_emp_ids.update(_emp_identifiers(e))
    elif user_role in ("senior", "manager"):
        for se in _get_subordinate_employees(current_user, employees):
            allowed_filter_emp_ids.update(_emp_identifiers(se))
        allowed_filter_emp_ids.update(_emp_identifiers(current_user))
    else:
        allowed_filter_emp_ids.update(_emp_identifiers(current_user))

    candidate_names = set()
    for lr in bundle["leaves"]:
        e_ids_lr = {str(lr.get("employee_id") or "").strip(), str(lr.get("employee_user_id") or "").strip()} - {""}
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (e_ids_lr & allowed_filter_emp_ids):
            nm = str(lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for pr in bundle["pr"]:
        eid_pr = str(pr.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_pr in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_pr, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for adv in bundle["advances"]:
        eid_adv = str(adv.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_adv in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_adv, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for rec in bundle["overtime"]:
        eid_ot = str(rec.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_ot in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_ot, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    emp_filter_options = ["الكل"] + sorted(candidate_names)
    type_filter_options = ["الكل", "الإجازات", "الجزاءات والمكافآت", "السلف", "الوقت الإضافي"]

    fl_c1, fl_c2 = st.columns(2)
    with fl_c1:
        st.markdown('<div class="app-inbox-lbl-center">فلتر بأسماء الموظفين</div>', unsafe_allow_html=True)
        sel_emp_inbox = st.selectbox("فلتر بأسماء الموظفين", emp_filter_options, key="inbox_emp_filter", label_visibility="collapsed")
    with fl_c2:
        st.markdown('<div class="app-inbox-lbl-center">فلتر بنوع الموافقة</div>', unsafe_allow_html=True)
        sel_type_inbox = st.selectbox("فلتر بنوع الموافقة", type_filter_options, key="inbox_type_filter", label_visibility="collapsed")

    def _matches_emp_filter(emp_name_str: str, emp_id_str: str, emp_user_str: str = "") -> bool:
        ids_set = {x for x in [str(emp_id_str or "").strip(), str(emp_user_str or "").strip()] if x}
        if user_role not in ("general_manager", "chairman", "vice_chairman", "hr"):
            if ids_set and not (ids_set & allowed_filter_emp_ids):
                return False
        if sel_emp_inbox == "الكل":
            return True
        return str(emp_name_str or "").strip() == sel_emp_inbox

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    # 1. موافقات الإجازات
    filtered_leaves = [
        lr for lr in bundle["leaves"]
        if _matches_emp_filter(
            lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar", ""),
            str(lr.get("employee_id") or ""),
            str(lr.get("employee_user_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الإجازات") and filtered_leaves:
        st.markdown('<div class="app-inbox-sec-center">موافقات الإجازات</div>', unsafe_allow_html=True)
        for lr in filtered_leaves:
            st_val = (lr.get("status") or "").strip().lower()
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
            stage_badge = {
                "pending_backup": "موافقة الموظف البديل",
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_val, st_val)

            s_p = parse_date_safe(lr.get("start_date"))
            e_p = parse_date_safe(lr.get("end_date"))
            period_txt = f"من {s_p.strftime('%d/%m/%Y') if s_p else str(lr.get('start_date'))[:10]} إلى {e_p.strftime('%d/%m/%Y') if e_p else str(lr.get('end_date'))[:10]}"

            th_lr = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "نوع الإجازة", "تاريخ الإجازة", "عدد الأيام", "البديل", "الحالة"])
            td_lr = "".join(f"<td>{v}</td>" for v in [
                lr.get("employee_name") or req_emp_obj.get("name_ar") or "—",
                lr.get("type_name") or "—",
                period_txt,
                f"{lr.get('days')} يوم",
                lr.get("backup_employee_name") or "بدون بديل",
                stage_badge,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_lr}</tr></thead><tbody><tr>{td_lr}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if lr.get("reason"):
                st.caption(f"السبب: {lr.get('reason')}")
            if lr.get("attachment_url"):
                st.markdown(f"[📎 عرض التقرير المرفق]({lr.get('attachment_url')})")

            col_n, col_a, col_r = st.columns([3.4, 1.3, 1.3])
            with col_n:
                note_inp = st.text_input("ملاحظة الاعتماد/الرفض", key=f"unif_note_lr_{lr['id']}", placeholder="ملاحظة (اختياري)", label_visibility="collapsed")
            with col_a:
                app_btn_lbl = "✅ موافقة كبديل" if st_val == "pending_backup" else "✅ موافقة"
                if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    if st_val == "pending_backup":
                        stage = "backup"
                        if lr.get("senior_id") or req_emp_obj.get("senior_id"):
                            next_status = "pending_senior"
                        elif eff_mgr_id:
                            next_status = "pending_manager"
                        else:
                            next_status = "pending_gm"
                    elif st_val == "pending_senior":
                        stage = "senior"
                        next_status = "pending_manager" if eff_mgr_id else "pending_gm"
                    elif st_val == "pending_manager":
                        stage = "manager"
                        next_status = "pending_gm"
                    else:
                        stage = "gm"
                        next_status = "approved"

                    approvals.append({
                        "at": datetime.utcnow().isoformat() + "Z",
                        "name": current_user.get("name_ar"),
                        "stage": stage,
                        "decision": "approved",
                        "notes": note_inp,
                    })
                    update_record("leave_requests", lr["id"], {
                        "status": next_status,
                        "approvals": approvals,
                    })

                    if next_status == "approved" and lr.get("deducts"):
                        emp_key = str(lr.get("employee_id"))
                        bal_rec = bal_by_emp.get(emp_key) or bal_by_emp.get(str(lr.get("employee_user_id") or ""))
                        if bal_rec and bal_rec.get("id"):
                            bf = (lr.get("balance_field") or "annual").lower()
                            d_amt = float(lr.get("days") or 0)
                            if bf == "casual":
                                new_used = round_half_up_2(float(bal_rec.get("used_casual") or 0) + d_amt)
                                update_record("leave_balances", bal_rec["id"], {"used_casual": new_used})
                            else:
                                new_used = round_half_up_2(float(bal_rec.get("used_annual") or 0) + d_amt)
                                update_record("leave_balances", bal_rec["id"], {"used_annual": new_used})

                    write_audit_log(
                        "leave_requests",
                        f"{stage}_approved",
                        "اعتماد",
                        f"اعتماد طلب إجازة {lr.get('employee_name')} ({lr.get('type_name')}) -> {next_status}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
            with col_r:
                if st.button("❌ رفض", key=f"unif_rej_lr_{lr['id']}", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    stage = (
                        "backup"
                        if st_val == "pending_backup"
                        else ("senior" if st_val == "pending_senior" else ("manager" if st_val == "pending_manager" else "gm"))
                    )
                    rej_status = f"rejected_{stage}"
                    approvals.append({
                        "at": datetime.utcnow().isoformat() + "Z",
                        "name": current_user.get("name_ar"),
                        "stage": stage,
                        "decision": "rejected",
                        "notes": note_inp,
                    })
                    update_record("leave_requests", lr["id"], {
                        "status": rej_status,
                        "approvals": approvals,
                    })
                    write_audit_log(
                        "leave_requests",
                        rej_status,
                        "رفض",
                        f"رفض طلب إجازة {lr.get('employee_name')} ({lr.get('type_name')})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()

    # 2. موافقات الجزاءات والمكافآت
    filtered_pr = [
        pr for pr in bundle["pr"]
        if _matches_emp_filter(
            emp_by_id.get(str(pr.get("employee_id") or ""), {}).get("name_ar", ""),
            str(pr.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الجزاءات والمكافآت") and filtered_pr:
        st.markdown('<div class="app-inbox-sec-center">موافقات الجزاءات والمكافآت</div>', unsafe_allow_html=True)
        for pr in filtered_pr:
            emp_o = emp_by_id.get(str(pr.get("employee_id") or ""), {})
            kind_ar = "جزاء" if pr.get("entry_type") == "penalty" else "مكافأة"
            val_unit = "أيام" if pr.get("calc_mode") == "days" else "جنيه"
            th_pr = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "النوع", "القيمة", "الإجمالي (ج)", "الشهر", "الحالة"])
            td_pr = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                kind_ar,
                f"{pr.get('value')} {val_unit}",
                f"{pr.get('calculated_amount')} ج",
                pr.get("payroll_month") or "—",
                "بانتظار الاعتماد",
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_pr}</tr></thead><tbody><tr>{td_pr}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if pr.get("title") or pr.get("reason"):
                st.caption(f"{pr.get('title') or ''} — {pr.get('reason') or ''}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st.button("✅ موافقة", key=f"unif_app_pr_{pr['id']}", type="primary", use_container_width=True):
                    update_record("penalties_rewards", pr["id"], {"status": "approved", "approved_by_gm": user_id})
                    write_audit_log(
                        "penalties_rewards",
                        "approve_pr",
                        "اعتماد",
                        f"اعتماد {kind_ar} للموظف {emp_o.get('name_ar', '')} بقيمة {pr.get('calculated_amount')} ج",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_rej_pr_{pr['id']}", use_container_width=True):
                    update_record("penalties_rewards", pr["id"], {"status": "rejected"})
                    write_audit_log(
                        "penalties_rewards",
                        "reject_pr",
                        "رفض",
                        f"رفض {kind_ar} للموظف {emp_o.get('name_ar', '')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()

    # 3. موافقات السلف
    filtered_adv = [
        adv for adv in bundle["advances"]
        if _matches_emp_filter(
            emp_by_id.get(str(adv.get("employee_id") or ""), {}).get("name_ar", ""),
            str(adv.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "السلف") and filtered_adv:
        st.markdown('<div class="app-inbox-sec-center">موافقات السلف</div>', unsafe_allow_html=True)
        for adv in filtered_adv:
            emp_o = emp_by_id.get(str(adv.get("employee_id") or ""), {})
            st_val = (adv.get("status") or "").strip().lower()
            mode_ar = (
                "خصم كامل في نفس الشهر"
                if adv.get("repayment_mode") == "single_month"
                else f"تقسيط على {adv.get('installments_count')} شهر"
            )
            stage_adv_ar = "في انتظار موافقة المدير المباشر" if st_val == "pending" and user_role == "manager" else "في انتظار اعتماد المدير العام"
            th_adv = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "الإجمالي (ج)", "نظام السداد", "القسط الشهري", "بداية الخصم", "الحالة"])
            td_adv = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                f"{adv.get('total_amount')} ج",
                mode_ar,
                f"{adv.get('monthly_installment')} ج",
                adv.get("start_payroll_month") or "—",
                stage_adv_ar,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_adv}</tr></thead><tbody><tr>{td_adv}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if adv.get("reason"):
                st.caption(f"السبب: {adv.get('reason')}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st_val == "pending" and user_role == "manager":
                    if st.button("✅ موافقة", key=f"unif_mgr_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "manager_approved",
                            "manager_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "manager_approved_advance",
                            "اعتماد",
                            f"موافقة المدير المباشر على سلفة {emp_o.get('name_ar', '')} -> manager_approved",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_gm_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "gm_approved_advance",
                            "اعتماد",
                            f"اعتماد المدير العام النهائي لسلفة {emp_o.get('name_ar', '')} (إشعار للموظف بالاعتماد)",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}", use_container_width=True):
                    update_record("advances", adv["id"], {"status": "rejected"})
                    st.rerun()

    # 4. موافقات الوقت الإضافي
    filtered_ot = [
        rec for rec in bundle["overtime"]
        if _matches_emp_filter(
            emp_by_id.get(str(rec.get("employee_id") or ""), {}).get("name_ar", ""),
            str(rec.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الوقت الإضافي") and filtered_ot:
        st.markdown('<div class="app-inbox-sec-center">موافقات الوقت الإضافي</div>', unsafe_allow_html=True)
        for rec in filtered_ot:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            st_ot = (rec.get("overtime_status") or "").strip().lower()
            has_mgr = bool(str(emp_o.get("direct_manager_id") or "").strip())

            stage_label_ar = {
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_ot, st_ot)

            w_d = parse_date_safe(rec.get("work_date"))
            dt_str = w_d.strftime("%d/%m/%Y") if w_d else str(rec.get("work_date") or "")[:10]

            th_ot = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "التاريخ", "الانصراف", "نهاية الدوام", "الوقت الإضافي", "الحالة"])
            td_ot = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                dt_str,
                str(rec.get("check_out") or "")[:5] or "—",
                str(rec.get("scheduled_end") or "")[:5] or "—",
                f"{rec.get('overtime_minutes')} دقيقة",
                stage_label_ar,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_ot}</tr></thead><tbody><tr>{td_ot}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )

            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st_ot == "pending_senior":
                    if st.button("✅ موافقة", key=f"unif_ot_sen_{rec['id']}", type="primary", use_container_width=True):
                        next_ot_st = "pending_manager" if has_mgr else "pending_gm"
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": next_ot_st,
                            "overtime_senior_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_senior_approved",
                            "اعتماد",
                            f"موافقة السينيور على وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')} -> {next_ot_st}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_mgr_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "pending_gm",
                            "overtime_manager_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_manager_approved",
                            "اعتماد",
                            f"موافقة المدير المباشر على وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')} -> pending_gm",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_gm" and user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_gm_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "approved",
                            "overtime_gm_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_gm_approved",
                            "اعتماد",
                            f"اعتماد المدير العام النهائي لوقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_ot_rej_{rec['id']}", use_container_width=True):
                    update_record("attendance_logs", rec["id"], {"overtime_status": "rejected"})
                    write_audit_log(
                        "attendance_logs",
                        "ot_rejected",
                        "رفض",
                        f"رفض وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
# =====================================================================
# 3. منظومة الإجازات والأرصدة
# =====================================================================
def _render_centered_html_table(rows: List[Dict[str, Any]], columns_rtl: List[str]) -> None:
    if not rows:
        return
    th_html = "".join(f"<th>{col}</th>" for col in columns_rtl)
    body_html: List[str] = []
    for r in rows:
        tds = []
        for col in columns_rtl:
            val = r.get(col)
            disp = "—" if val is None or val == "" else str(val)
            tds.append(f"<td>{disp}</td>")
        body_html.append(f"<tr>{''.join(tds)}</tr>")

    tbl_html = (
        "<style>"
        ".lv-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
        ".lv-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:8px;overflow:hidden;}"
        ".lv-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14px !important;padding:10px 8px;border:1px solid #cbd5e1;text-align:center !important;white-space:nowrap;}"
        ".lv-tbl td{padding:9px 8px;border:1px solid #e2e8f0;font-size:14px !important;font-weight:600;color:#0f172a;text-align:center !important;white-space:nowrap;}"
        ".lv-tbl tbody tr:nth-child(even) td{background:#f8fafc;}"
        ".lv-tbl tbody tr:hover td{background:#eff6ff;}"
        "</style>"
        f"<div class='lv-tbl-wrap'><table class='lv-tbl'><thead><tr>{th_html}</tr></thead><tbody>{''.join(body_html)}</tbody></table></div>"
    )
    st.markdown(tbl_html, unsafe_allow_html=True)


def render_leaves_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    departments: List[Dict[str, Any]],
    leave_types: List[Dict[str, Any]],
    leave_balances: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    dept_names = _dept_map(departments)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_team_id = str(current_user.get("team_user_id") or "")
    user_role = (current_user.get("role") or "employee").lower()

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    my_bal = bal_by_emp.get(user_id) or bal_by_emp.get(user_team_id) or {}
    ann_total = float(my_bal.get("annual") or 0)
    ann_used = float(my_bal.get("used_annual") or 0)
    annual_rem = ann_total - ann_used

    cas_total = float(my_bal.get("casual") or 0)
    cas_used = float(my_bal.get("used_casual") or 0)
    casual_rem = cas_total - cas_used

    raw_p_lv = current_user.get("permissions") if isinstance(current_user.get("permissions"), dict) else {}
    if user_role == "general_manager":
        can_manage_all_balances = True
        show_lv_create = True
        show_lv_log = True
        show_lv_bal = True
    else:
        if "sub_leaves_all_bal" in raw_p_lv and raw_p_lv["sub_leaves_all_bal"] is not None:
            can_manage_all_balances = bool(raw_p_lv["sub_leaves_all_bal"])
        else:
            can_manage_all_balances = user_role in ("chairman", "vice_chairman", "hr")

        show_lv_create = bool(raw_p_lv["sub_leaves_create"]) if ("sub_leaves_create" in raw_p_lv and raw_p_lv["sub_leaves_create"] is not None) else True
        show_lv_log = bool(raw_p_lv["sub_leaves_log"]) if ("sub_leaves_log" in raw_p_lv and raw_p_lv["sub_leaves_log"] is not None) else True
        show_lv_bal = bool(raw_p_lv["sub_leaves_bal"]) if ("sub_leaves_bal" in raw_p_lv and raw_p_lv["sub_leaves_bal"] is not None) else True

    tab_defs: List[Tuple[str, str]] = []
    if show_lv_create:
        tab_defs.append(("create", "➕ تقديم طلب إجازة"))
    if show_lv_log:
        tab_defs.append(("log", "📋 سجل الإجازات"))
    if show_lv_bal:
        tab_defs.append(("bal", "⚖️ الرصيد"))
    if can_manage_all_balances:
        tab_defs.append(("all_bal", "⚖️ أرصدة الإجازات"))
    if not tab_defs:
        if show_lv_log:
            tab_defs.append(("log", "📋 سجل الإجازات"))
        if show_lv_bal:
            tab_defs.append(("bal", "⚖️ الرصيد"))
        if can_manage_all_balances:
            tab_defs.append(("all_bal", "⚖️ أرصدة الإجازات"))
        if not tab_defs:
            tab_defs = [("log", "📋 سجل الإجازات")]

    st.markdown(
        """
        <style>
            .leaves-subtabs-box [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 8px !important;
                justify-content: center !important;
                align-items: center !important;
                margin: 6px auto 14px auto !important;
            }
            .leaves-subtabs-box [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .leaves-subtabs-box .stButton > button {
                font-weight: 800 !important;
                font-size: 14.5px !important;
                padding: 0.36rem 0.78rem !important;
                min-height: 38px !important;
            }
            .lv-center-heading {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 14px 0 !important;
            }
            .lv-field-label-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 5px 0 !important;
            }
            .lv-compact-box-col {
                max-width: 320px !important;
                margin: 0 auto !important;
            }
            .lv-dates-row-wrap [data-testid="stHorizontalBlock"] {
                max-width: 560px !important;
                margin: 0 auto 8px auto !important;
                gap: 10px !important;
                justify-content: center !important;
            }
            .lv-narrow-form-wrap {
                max-width: 560px !important;
                margin: 0 auto !important;
            }
            .lv-narrow-form-wrap input,
            .lv-narrow-form-wrap select,
            .lv-narrow-form-wrap textarea,
            .lv-narrow-form-wrap [data-baseweb="select"] > div,
            .lv-narrow-form-wrap [data-baseweb="select"] span,
            .lv-narrow-form-wrap [data-testid="stDateInput"] input {
                text-align: center !important;
                justify-content: center !important;
                font-weight: 700 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get("leaves_active_sub_btn") not in valid_keys:
        st.session_state["leaves_active_sub_btn"] = valid_keys[0]

    st.markdown('<div class="leaves-subtabs-box">', unsafe_allow_html=True)
    sub_cols = st.columns(len(tab_defs))
    for idx_t, (t_key, t_lbl) in enumerate(tab_defs):
        is_sel = st.session_state["leaves_active_sub_btn"] == t_key
        with sub_cols[idx_t]:
            if st.button(
                t_lbl,
                key=f"leaves_sub_btn_{t_key}",
                type="primary" if is_sel else "secondary",
            ):
                st.session_state["leaves_active_sub_btn"] = t_key
                st.session_state["show_leave_create_modal"] = (t_key == "create")
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    active_sub = str(st.session_state.get("leaves_active_sub_btn") or "create")
    if active_sub == "create":
        st.session_state["show_leave_create_modal"] = True
    else:
        st.session_state["show_leave_create_modal"] = False

    if active_sub == "create" and st.session_state.get("show_leave_create_modal"):
        active_types = [lt for lt in leave_types if lt.get("active", True)]
        with st.container(border=True):
            st.markdown('<div class="lv-center-heading">طلب إجازة</div>', unsafe_allow_html=True)

            if not active_types:
                st.warning("لا توجد أنواع إجازات مفعّلة حالياً.")
            else:
                st.markdown('<div class="lv-narrow-form-wrap">', unsafe_allow_html=True)
                type_labels = {str(lt.get('name_ar') or '').strip(): lt for lt in active_types if str(lt.get('name_ar') or '').strip()}

                st.markdown('<div class="lv-field-label-center">نوع الإجازة</div>', unsafe_allow_html=True)
                st.markdown('<div class="lv-compact-box-col">', unsafe_allow_html=True)
                selected_label = st.selectbox(
                    "نوع الإجازة",
                    list(type_labels.keys()),
                    key="leave_type_select",
                    label_visibility="collapsed",
                )
                st.markdown("</div>", unsafe_allow_html=True)
                chosen_type = type_labels[selected_label]

                if "lr_start_date_input" not in st.session_state:
                    st.session_state["lr_start_date_input"] = date.today()
                if "lr_end_date_input" not in st.session_state:
                    st.session_state["lr_end_date_input"] = date.today()
                if "calculated_leave_days" not in st.session_state:
                    _sync_leave_days_state()

                st.markdown('<div class="lv-dates-row-wrap">', unsafe_allow_html=True)
                d_col1, d_col2, d_col3 = st.columns(3)
                with d_col1:
                    st.markdown('<div class="lv-field-label-center">تاريخ البداية</div>', unsafe_allow_html=True)
                    start_dt = st.date_input(
                        "تاريخ البداية",
                        key="lr_start_date_input",
                        on_change=_sync_leave_days_state,
                        label_visibility="collapsed",
                    )
                with d_col2:
                    st.markdown('<div class="lv-field-label-center">تاريخ النهاية</div>', unsafe_allow_html=True)
                    end_dt = st.date_input(
                        "تاريخ النهاية",
                        key="lr_end_date_input",
                        on_change=_sync_leave_days_state,
                        label_visibility="collapsed",
                    )

                _sync_leave_days_state()
                days_int = int(st.session_state.get("calculated_leave_days", 0))

                with d_col3:
                    st.markdown('<div class="lv-field-label-center">عدد أيام الإجازة</div>', unsafe_allow_html=True)
                    st.text_input(
                        "عدد أيام الإجازة",
                        value=str(days_int),
                        disabled=True,
                        key=f"lr_days_box_{days_int}",
                        label_visibility="collapsed",
                    )
                st.markdown("</div>", unsafe_allow_html=True)

                backup_choices: Dict[str, Any] = {"بدون بديل (اختياري)": None}
                for e in employees:
                    if str(e.get("id")) == user_id:
                        continue
                    if (e.get("status") or "active") != "active":
                        continue
                    b_lbl = f"{e.get('name_ar')} (#{e.get('employee_no')})"
                    backup_choices[b_lbl] = e

                with st.form("submit_leave_form", clear_on_submit=False):
                    st.markdown('<div class="lv-field-label-center">البديل</div>', unsafe_allow_html=True)
                    st.markdown('<div class="lv-compact-box-col">', unsafe_allow_html=True)
                    backup_lbl = st.selectbox(
                        "البديل",
                        list(backup_choices.keys()),
                        key="lr_backup_emp_box",
                        label_visibility="collapsed",
                    )
                    st.markdown("</div>", unsafe_allow_html=True)

                    st.markdown('<div class="lv-field-label-center">السبب / ملاحظات</div>', unsafe_allow_html=True)
                    reason_val = st.text_area(
                        "السبب / ملاحظات",
                        placeholder="اكتب السبب (مطلوب للإجازة المرضية أو التوضيح)",
                        label_visibility="collapsed",
                    )

                    st.markdown('<div class="lv-field-label-center">إرفاق تقرير / مستند</div>', unsafe_allow_html=True)
                    uploaded_file = st.file_uploader(
                        "إرفاق تقرير / مستند (مطلوب للتقرير المرضي)",
                        type=["pdf", "jpg", "jpeg", "png"],
                        label_visibility="collapsed",
                    )

                    _, btn_mid, _ = st.columns([1.0, 2.0, 1.0])
                    with btn_mid:
                        submitted = st.form_submit_button("إرسال طلب الإجازة", type="primary", use_container_width=True)

                    if submitted:
                        _sync_leave_days_state()
                        final_days = float(st.session_state.get("calculated_leave_days", 0))
                        t_code_low = str(chosen_type.get("code") or "").strip().lower()
                        t_name_clean = str(chosen_type.get("name_ar") or "").strip()
                        is_deduction_leave = (
                            t_code_low in ("unpaid", "deduction", "salary_deduction", "without_pay", "خصم")
                            or "بالخصم" in t_name_clean
                            or "خصم" in t_name_clean
                        )
                        if is_deduction_leave:
                            if not start_dt or not end_dt or end_dt < start_dt or final_days <= 0:
                                ok, msg = False, "تاريخ النهاية يجب أن يكون مساوياً أو بعد تاريخ البداية."
                            else:
                                my_emp_ids = _emp_identifiers(current_user)
                                has_overlap = False
                                for ex_lr in leave_requests:
                                    ex_emp = str(ex_lr.get("employee_id") or "").strip()
                                    ex_usr = str(ex_lr.get("employee_user_id") or "").strip()
                                    if ex_emp not in my_emp_ids and (not ex_usr or ex_usr not in my_emp_ids):
                                        continue
                                    ex_st = str(ex_lr.get("status") or "").strip().lower()
                                    if ex_st.startswith("rejected") or ex_st.startswith("cancelled"):
                                        continue
                                    ex_s = parse_date_safe(ex_lr.get("start_date"))
                                    ex_e = parse_date_safe(ex_lr.get("end_date"))
                                    if ex_s and ex_e and not (end_dt < ex_s or start_dt > ex_e):
                                        has_overlap = True
                                        break
                                if has_overlap:
                                    ok, msg = False, "يوجد تداخل مع طلب إجازة آخر لنفس الموظف في نفس الفترة."
                                else:
                                    ok, msg = True, "مقبول"
                        else:
                            ok, msg = validate_leave_request(
                                employee=current_user,
                                leave_type=chosen_type,
                                start_date=start_dt,
                                end_date=end_dt,
                                days_requested=final_days,
                                existing_requests=leave_requests,
                                leave_balance=my_bal,
                                has_attachment=uploaded_file is not None,
                                reason_text=reason_val,
                            )
                        if not ok:
                            st.error(f"❌ تعذر قبول الطلب: {msg}")
                        else:
                            att_url = ""
                            if uploaded_file is not None:
                                att_url = (
                                    upload_attachment(
                                        uploaded_file.getvalue(),
                                        uploaded_file.name,
                                        uploaded_file.type or "application/octet-stream",
                                    )
                                    or ""
                                )

                            chosen_backup = backup_choices.get(backup_lbl)
                            route = determine_initial_approval_route(current_user, employees, backup_employee=chosen_backup)
                            backup_target_id = str(chosen_backup.get("id")) if chosen_backup else None
                            payload = {
                                "employee_id": current_user.get("id"),
                                "employee_user_id": current_user.get("team_user_id") or current_user.get("id"),
                                "employee_name": current_user.get("name_ar"),
                                "department_id": current_user.get("department_id"),
                                "shift_id": current_user.get("shift_id"),
                                "backup_employee_id": backup_target_id,
                                "backup_employee_name": chosen_backup.get("name_ar") if chosen_backup else "",
                                "type_code": chosen_type.get("code"),
                                "type_name": chosen_type.get("name_ar"),
                                "start_date": start_dt.isoformat(),
                                "end_date": end_dt.isoformat(),
                                "days": final_days,
                                "reason": reason_val.strip(),
                                "attachment_url": att_url,
                                "deducts": bool(chosen_type.get("deducts")),
                                "balance_field": chosen_type.get("balance_field"),
                                "status": route["status"],
                                "senior_id": route["senior_id"],
                                "direct_manager_id": route["direct_manager_id"],
                                "approvals": [],
                                "created_by": current_user.get("id"),
                            }
                            insert_record("leave_requests", payload)
                            write_audit_log(
                                "leave_requests",
                                "create_leave_request",
                                "إضافة",
                                f"تقديم طلب {chosen_type.get('name_ar')} ({int(final_days)} يوم) للموظف {current_user.get('name_ar')}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.session_state["show_leave_create_modal"] = False
                            st.session_state["leaves_active_sub_btn"] = "log"
                            st.success("✅ تم إرسال طلب الإجازة بنجاح.")
                            st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

    if active_sub == "log":
        visible_requests = _filter_visible_leave_requests(current_user, employees, leave_requests)
        if visible_requests:
            log_cols_rtl = [
                "الموظف",
                "الفرع",
                "البديل",
                "نوع الإجازة",
                "من",
                "إلى",
                "الأيام",
                "السبب",
                "الموافقة",
            ]
            enriched_rows = []
            for lr in visible_requests:
                branch_label = dept_names.get(str(lr.get("department_id") or ""), "بدون فرع")
                emp_label = lr.get("employee_name") or "غير محدد"
                type_label = lr.get("type_name") or lr.get("type_code") or "غير محدد"
                status_label = lr.get("status") or "—"
                s_p = parse_date_safe(lr.get("start_date"))
                e_p = parse_date_safe(lr.get("end_date"))
                enriched_rows.append({
                    "الموظف": emp_label,
                    "الفرع": branch_label,
                    "البديل": lr.get("backup_employee_name") or "—",
                    "نوع الإجازة": type_label,
                    "من": s_p.strftime("%d/%m/%Y") if s_p else str(lr.get("start_date") or "")[:10],
                    "إلى": e_p.strftime("%d/%m/%Y") if e_p else str(lr.get("end_date") or "")[:10],
                    "الأيام": lr.get("days"),
                    "السبب": lr.get("reason") or "—",
                    "الموافقة": status_label,
                })

            f1, f2, f3, f4 = st.columns(4)
            emp_filter_opts = ["الكل"] + sorted({r["الموظف"] for r in enriched_rows})
            branch_filter_opts = ["الكل"] + sorted({r["الفرع"] for r in enriched_rows})
            type_filter_opts = ["الكل"] + sorted({r["نوع الإجازة"] for r in enriched_rows})
            status_filter_opts = ["الكل"] + sorted({r["الموافقة"] for r in enriched_rows})

            sel_emp_f = f1.selectbox("فلتر باسم الموظف", emp_filter_opts, key="lf_emp")
            sel_branch_f = f2.selectbox("فلتر باسم الفرع", branch_filter_opts, key="lf_branch")
            sel_type_f = f3.selectbox("فلتر بنوع الإجازة", type_filter_opts, key="lf_type")
            sel_status_f = f4.selectbox("فلتر بالموافقة", status_filter_opts, key="lf_status")

            filtered_table = [
                r for r in enriched_rows
                if (sel_emp_f == "الكل" or r["الموظف"] == sel_emp_f)
                and (sel_branch_f == "الكل" or r["الفرع"] == sel_branch_f)
                and (sel_type_f == "الكل" or r["نوع الإجازة"] == sel_type_f)
                and (sel_status_f == "الكل" or r["الموافقة"] == sel_status_f)
            ]

            st.caption(f"عدد السجلات المعروضة: {len(filtered_table)} من {len(enriched_rows)}")
            if filtered_table:
                _render_centered_html_table(filtered_table, log_cols_rtl)
            else:
                st.info("لا توجد نتائج مطابقة للفلاتر المختارة.")

            cancellable_leaves = [
                lr for lr in visible_requests
                if (
                    str(lr.get("employee_id") or "") in my_ids
                    or str(lr.get("employee_user_id") or "") in my_ids
                    or str(lr.get("created_by") or "") in my_ids
                )
                and str(lr.get("status") or "").strip().lower() in (
                    "pending",
                    "pending_backup",
                    "pending_senior",
                    "pending_manager",
                )
            ]
            if cancellable_leaves:
                st.divider()
                st.markdown("##### إلغاء طلبات الإجازة المعلقة (قبل موافقة الأعلى)")
                for lr in cancellable_leaves:
                    lc1, lc2 = st.columns([4.0, 1.5])
                    lc1.write(
                        f"**{lr.get('type_name')}** — من `{str(lr.get('start_date'))[:10]}` إلى `{str(lr.get('end_date'))[:10]}` "
                        f"(`{lr.get('days')} يوم`) | الحالة: `{lr.get('status')}`"
                    )
                    if lc2.button("❌ إلغاء الطلب", key=f"cancel_lr_btn_{lr['id']}"):
                        update_record("leave_requests", lr["id"], {"status": "cancelled_by_employee"})
                        write_audit_log(
                            "leave_requests",
                            "cancel_leave",
                            "إلغاء",
                            f"إلغاء طلب إجازة ({lr.get('type_name')}) بواسطة {current_user.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success("✅ تم إلغاء طلب الإجازة.")
                        st.rerun()
        else:
            st.info("لا توجد طلبات إجازات ضمن نطاق صلاحياتك حالياً.")

    elif active_sub == "bal":
        st.markdown('<div class="lv-center-heading">رصيد إجازاتي الحالي</div>', unsafe_allow_html=True)

        bal_summary_cols = [
            "الاعتيادي / السنوي المستحق",
            "المستخدم من الاعتيادي / السنوي",
            "المتبقي من الاعتيادي / السنوي",
            "العارضة المستحق",
            "المستخدم من العارضة",
            "المتبقي من العارضة",
        ]
        bal_summary_row = [{
            "الاعتيادي / السنوي المستحق": int(round(ann_total)),
            "المستخدم من الاعتيادي / السنوي": int(round(ann_used)),
            "المتبقي من الاعتيادي / السنوي": int(round(annual_rem)),
            "العارضة المستحق": int(round(cas_total)),
            "المستخدم من العارضة": int(round(cas_used)),
            "المتبقي من العارضة": int(round(casual_rem)),
        }]
        _render_centered_html_table(bal_summary_row, bal_summary_cols)

    elif active_sub == "all_bal" and can_manage_all_balances:
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        c_r1, c_r2, c_r3, c_r4 = st.columns([2.2, 1.3, 1.3, 1.8])
        with c_r1:
            is_reset_mode = st.checkbox("تفعيل وضع (تصفير/تجديد بداية السنة للجميع بالتساوي)", value=False)
        with c_r2:
            new_ann_bal_val = st.number_input(
                "الاعتيادي للسنة الجديدة",
                min_value=0.0,
                max_value=90.0,
                value=float(def_ann),
                step=1.0,
                key="new_year_ann_balance_inp",
            )
        with c_r3:
            new_cas_bal_val = st.number_input(
                "العارضة للسنة الجديدة",
                min_value=0.0,
                max_value=30.0,
                value=float(def_cas),
                step=1.0,
                key="new_year_cas_balance_inp",
            )
        with c_r4:
            st.write("")
            if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث أرصدة الإجازات", type="primary"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        eff_ann_base = float(new_ann_bal_val) if is_reset_mode else def_ann
                        eff_cas_base = float(new_cas_bal_val) if is_reset_mode else def_cas
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=eff_ann_base,
                            casual_base=eff_cas_base,
                            is_annual_reset=is_reset_mode,
                        )
                        existing_b = bal_by_emp.get(str(emp["id"])) or bal_by_emp.get(str(emp.get("team_user_id") or ""))
                        if existing_b and existing_b.get("id"):
                            payload_b = {
                                "id": existing_b["id"],
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0.0 if is_reset_mode else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0.0 if is_reset_mode else float(existing_b.get("used_casual") or 0),
                            }
                            upsert_record("leave_balances", payload_b, on_conflict="id")
                        else:
                            insert_record("leave_balances", {
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0.0,
                                "used_casual": 0.0,
                            })
                    write_audit_log(
                        "leave_balances",
                        "sync_leave_balances",
                        "تحديث",
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} (اعتيادي: {new_ann_bal_val:g}، عارضة: {new_cas_bal_val:g}، تصفير: {is_reset_mode})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث وتصفير أرصدة الإجازات (الاعتيادي والعارضة) بنجاح.")
                    st.rerun()

        bal_cols_rtl = [
            "الاسم",
            "الرقم الوظيفي",
            "تاريخ التعيين",
            "اعتيادي/سنوي مستحق",
            "مستخدم",
            "متبقي",
            "عارضة مستحق",
            "مستخدم عارضة",
            "متبقي عارضة",
        ]
        bal_rows = []
        for emp in employees:
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = int(round(float(b.get("annual") or 0)))
            ann_u = int(round(float(b.get("used_annual") or 0)))
            cas_t = int(round(float(b.get("casual") or 0)))
            cas_u = int(round(float(b.get("used_casual") or 0)))
            h_d = parse_date_safe(emp.get("hire_date"))
            bal_rows.append({
                "الاسم": emp.get("name_ar"),
                "الرقم الوظيفي": emp.get("employee_no"),
                "تاريخ التعيين": h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "")[:10],
                "اعتيادي/سنوي مستحق": ann_t,
                "مستخدم": ann_u,
                "متبقي": ann_t - ann_u,
                "عارضة مستحق": cas_t,
                "مستخدم عارضة": cas_u,
                "متبقي عارضة": cas_t - cas_u,
            })
        _render_centered_html_table(bal_rows, bal_cols_rtl)
# =====================================================================
# 4. الجزاءات والمكافآت والسلف
# =====================================================================
def render_penalties_rewards_advances(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    mark_employee_pr_adv_notifications_seen(current_user, penalties_rewards, advances)
    perms = get_effective_permissions(current_user)
    if perms.get("is_monitor_only"):
        return {"leaves": [], "pr": [], "advances": [], "overtime": []}

    user_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    all_emps = employees or []
    emp_by_any_id: Dict[str, Dict[str, Any]] = {}
    for e in all_emps:
        for k in _emp_identifiers(e):
            emp_by_any_id[k] = e

    pending_leaves: List[Dict[str, Any]] = []
    for lr in leave_requests:
        st_val = (lr.get("status") or "").strip().lower()
        backup_id = str(lr.get("backup_employee_id") or "").strip()

        req_emp_obj = emp_by_any_id.get(str(lr.get("employee_id") or "").strip()) or emp_by_any_id.get(
            str(lr.get("employee_user_id") or "").strip()
        ) or {}
        eff_senior_id = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip()
        eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()

        if st_val == "pending_backup":
            if backup_id and backup_id in user_ids:
                pending_leaves.append(lr)
            elif not backup_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val == "pending_senior":
            if eff_senior_id and eff_senior_id in user_ids:
                pending_leaves.append(lr)
            elif not eff_senior_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val == "pending_manager":
            if eff_mgr_id and eff_mgr_id in user_ids:
                pending_leaves.append(lr)
            elif not eff_mgr_id and user_role == "general_manager":
                pending_leaves.append(lr)
        elif st_val in ("pending_gm", "pending"):
            if user_role == "general_manager" and perms.get("approve_leaves"):
                pending_leaves.append(lr)

    pending_pr: List[Dict[str, Any]] = []
    if perms.get("approve_penalties") or perms.get("approve_rewards"):
        for pr in penalties_rewards:
            if (pr.get("status") or "").lower() != "pending":
                continue
            etype = (pr.get("entry_type") or "").lower()
            if user_role == "general_manager":
                pending_pr.append(pr)
            elif etype == "reward" and perms.get("approve_rewards"):
                pending_pr.append(pr)
            elif etype == "penalty" and perms.get("approve_penalties"):
                pending_pr.append(pr)

    pending_adv: List[Dict[str, Any]] = []
    if user_role in ("manager", "general_manager"):
        for adv in advances:
            st_val = (adv.get("status") or "").strip().lower()
            if st_val in ("rejected", "cancelled", "cancelled_by_employee", "settled", "gm_approved"):
                continue

            req_emp_id = str(adv.get("employee_id") or "").strip()
            req_emp_obj = emp_by_any_id.get(req_emp_id, {})
            req_emp_ids = _emp_identifiers(req_emp_obj) if req_emp_obj else ({req_emp_id} if req_emp_id else set())

            created_by_str = str(adv.get("created_by") or "").strip()
            created_by_emp = emp_by_any_id.get(created_by_str, {})
            created_by_role = str(created_by_emp.get("role") or "").strip().lower()

            created_by_manager_for_sub = (
                created_by_role == "manager"
                and bool(created_by_str)
                and created_by_str not in req_emp_ids
            )

            req_mgr_id = str(req_emp_obj.get("direct_manager_id") or "").strip()
            mgr_emp_obj = emp_by_any_id.get(req_mgr_id, {}) if req_mgr_id else {}
            mgr_ids = _emp_identifiers(mgr_emp_obj) if mgr_emp_obj else ({req_mgr_id} if req_mgr_id else set())
            mgr_role = str(mgr_emp_obj.get("role") or "").strip().lower()

            has_direct_mgr_step = (
                not created_by_manager_for_sub
                and bool(mgr_ids)
                and mgr_role != "general_manager"
                and not (req_emp_ids & mgr_ids)
            )

            if st_val == "pending":
                if has_direct_mgr_step:
                    if user_role == "manager" and (user_ids & mgr_ids):
                        pending_adv.append(adv)
                else:
                    if user_role == "general_manager":
                        pending_adv.append(adv)
            elif st_val == "manager_approved":
                if user_role == "general_manager":
                    pending_adv.append(adv)

    pending_ot: List[Dict[str, Any]] = []
    for att in attendance_logs:
        if int(att.get("overtime_minutes") or 0) <= 0:
            continue
        st_ot = (att.get("overtime_status") or "").strip().lower()
        if st_ot in ("approved", "rejected", "none", ""):
            continue

        req_emp_id = str(att.get("employee_id") or "")
        req_emp_obj = emp_by_any_id.get(req_emp_id, {})
        req_senior_id = str(req_emp_obj.get("senior_id") or "").strip()
        req_mgr_id = str(req_emp_obj.get("direct_manager_id") or "").strip()

        if st_ot == "pending_senior":
            is_my_senior = bool(req_senior_id and req_senior_id in user_ids)
            if is_my_senior or (user_role == "general_manager" and not req_senior_id):
                pending_ot.append(att)
        elif st_ot == "pending_manager":
            is_my_mgr = bool(req_mgr_id and req_mgr_id in user_ids)
            if is_my_mgr or (user_role == "manager" and not req_mgr_id):
                pending_ot.append(att)
        elif st_ot == "pending_gm":
            if user_role == "general_manager":
                pending_ot.append(att)

    return {
        "leaves": pending_leaves,
        "pr": pending_pr,
        "advances": pending_adv,
        "overtime": pending_ot,
    }



import json as _notif_json

_NOTIF_SEEN_PATH = "/tmp/osama_lab_seen_pr_adv_notifs.json"


def _load_persisted_seen_notifs(uid: str) -> set:
    out = set(st.session_state.get(f"seen_pr_adv_notif_ids_{uid}") or [])
    try:
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                raw_m = _notif_json.load(f)
            if isinstance(raw_m, dict) and isinstance(raw_m.get(uid), list):
                out.update(str(x) for x in raw_m[uid])
    except Exception:
        pass
    return out


def _save_persisted_seen_notifs(uid: str, seen_set: set) -> None:
    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(seen_set)
    try:
        raw_m: Dict[str, Any] = {}
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                loaded = _notif_json.load(f)
            if isinstance(loaded, dict):
                raw_m = loaded
        raw_m[uid] = list(seen_set)
        with open(_NOTIF_SEEN_PATH, "w", encoding="utf-8") as f:
            _notif_json.dump(raw_m, f, ensure_ascii=False)
    except Exception:
        pass


def _build_pr_notif_key(pr: Dict[str, Any]) -> str:
    return (
        f"pr_{str(pr.get('id') or '')}_"
        f"{str(pr.get('entry_type') or '')}_"
        f"{str(pr.get('calculated_amount') or pr.get('value') or '')}_"
        f"{str(pr.get('status') or '').strip().lower()}"
    )


def _build_adv_notif_key(adv: Dict[str, Any]) -> str:
    return (
        f"adv_{str(adv.get('id') or '')}_"
        f"{str(adv.get('total_amount') or '')}_"
        f"{str(adv.get('status') or '').strip().lower()}"
    )


def _collect_employee_pr_adv_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p == "approved":
            keys_out.append(_build_pr_notif_key(pr))

    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        if aid_emp not in my_ids:
            continue
        creator_a = str(adv.get("created_by") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if (creator_a and creator_a not in my_ids) or st_a == "gm_approved":
            keys_out.append(_build_adv_notif_key(adv))

    return keys_out


def mark_employee_pr_adv_notifications_seen(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    uid = str(current_user.get("id") or "")
    if not uid:
        return
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances)
    seen_set = _load_persisted_seen_notifs(uid)
    seen_set.update(all_keys)
    _save_persisted_seen_notifs(uid, seen_set)
    st.session_state[f"pr_adv_notif_acked_len_{uid}"] = len(all_keys)


def get_employee_pr_adv_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت والسلف التي أنشأها أو اعتمدها المدير/السينيور."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0

    uid = str(current_user.get("id") or "")
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances)
    acked_len = st.session_state.get(f"pr_adv_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(all_keys) <= acked_len:
        return 0

    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in all_keys if k not in seen_ids)


def get_pending_approvals_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees
    )
    return (
        len(bundle["leaves"])
        + len(bundle["pr"])
        + len(bundle["advances"])
        + len(bundle["overtime"])
    )


def _filter_visible_leave_requests(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return leave_requests

    my_ids = _emp_identifiers(current_user)
    subordinate_ids = set(my_ids)

    for e in employees:
        e_ids = _emp_identifiers(e)
        if user_role == "senior":
            if str(e.get("senior_id") or "") in my_ids:
                subordinate_ids.update(e_ids)
        elif user_role == "manager":
            same_dept = (
                bool(current_user.get("department_id"))
                and str(e.get("department_id") or "") == str(current_user.get("department_id") or "")
            )
            is_direct = str(e.get("direct_manager_id") or "") in my_ids
            if is_direct or same_dept:
                subordinate_ids.update(e_ids)

    visible = []
    for lr in leave_requests:
        req_emp_id = str(lr.get("employee_id") or "")
        req_user_id = str(lr.get("employee_user_id") or "")
        req_senior_id = str(lr.get("senior_id") or "")
        req_mgr_id = str(lr.get("direct_manager_id") or "")
        req_backup_id = str(lr.get("backup_employee_id") or "")

        if (
            req_emp_id in subordinate_ids
            or (req_user_id and req_user_id in subordinate_ids)
            or (req_senior_id and req_senior_id in my_ids)
            or (req_mgr_id and req_mgr_id in my_ids)
            or (req_backup_id and req_backup_id in my_ids)
        ):
            visible.append(lr)
    return visible


# =====================================================================
# البيانات الأساسية للموظف (تغيير الباسورد وتحديث البيانات)
# =====================================================================
def render_basic_employee_profile(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    st.markdown("### 🪪 البيانات الأساسية للموظف")

    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in _emp_identifiers(e):
            emp_by_any[k] = e

    sen_ref = str(current_user.get("senior_id") or "").strip()
    mgr_ref = str(current_user.get("direct_manager_id") or "").strip()
    senior_name = emp_by_any.get(sen_ref, {}).get("name_ar") or "لا يوجد"
    manager_name = emp_by_any.get(mgr_ref, {}).get("name_ar") or "لا يوجد"

    w_start_disp = str(current_user.get("work_start_time") or "09:00")[:5]
    w_end_disp = str(current_user.get("work_end_time") or "17:00")[:5]
    w_hrs_val = current_user.get("work_hours")
    if w_hrs_val is None:
        w_hrs_val = _calculate_work_hours(
            _parse_time_safe(current_user.get("work_start_time"), time(9, 0)),
            _parse_time_safe(current_user.get("work_end_time"), time(17, 0)),
        )
    base_sal_val = float(current_user.get("base_salary") or 0)

    with st.container(border=True):
        c1, c2 = st.columns(2)
        c1.markdown(f"**اسم الموظف:** {current_user.get('name_ar') or '—'}")
        c2.markdown(f"**الدرجة الوظيفية:** {current_user.get('job_title') or current_user.get('role') or '—'}")

        c3, c4 = st.columns(2)
        c3.markdown(f"**السينيور:** {senior_name}")
        c4.markdown(f"**المدير المباشر:** {manager_name}")

        c5, c6 = st.columns(2)
        c5.markdown(f"**وقت العمل:** من `{w_start_disp}` إلى `{w_end_disp}`")
        c6.markdown(f"**عدد ساعات العمل:** `{float(w_hrs_val):g}` ساعات")

        st.markdown(f"**المرتب الأساسي:** `{base_sal_val:,.2f}` جنيه")

    st.divider()
    st.markdown("#### 🔑 تغيير الباسورد وتحديث البيانات")
    with st.form("profile_pwd_update_form", clear_on_submit=True):
        old_p = st.text_input("الباسورد الحالي", type="password")
        new_p = st.text_input("الباسورد الجديد", type="password")
        conf_p = st.text_input("تأكيد الباسورد الجديد", type="password")

        b_upd, b_pwd = st.columns([1.4, 1.4])
        do_refresh_btn = b_upd.form_submit_button("🔄 تحديث البيانات")
        do_save_pwd_btn = b_pwd.form_submit_button("💾 تغيير الباسورد", type="primary")

        if do_refresh_btn:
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
            st.success("✅ تم تحديث البيانات.")
            st.rerun()

        if do_save_pwd_btn:
            cur_saved = str(current_user.get("pin_code") or "").strip()
            if cur_saved and old_p.strip() != cur_saved:
                st.error("❌ الباسورد الحالي غير صحيح.")
            elif len(new_p.strip()) < 3:
                st.error("❌ يرجى إدخال باسورد جديد لا يقل عن 3 أحرف/أرقام.")
            elif new_p.strip() != conf_p.strip():
                st.error("❌ الباسورد الجديد غير متطابق مع التأكيد.")
            else:
                update_record("employees", current_user["id"], {"pin_code": new_p.strip()})
                st.session_state["current_user"] = {**current_user, "pin_code": new_p.strip()}
                write_audit_log(
                    "employees",
                    "change_password",
                    "تعديل",
                    f"تغيير الباسورد للموظف {current_user.get('name_ar')}",
                    by_name=current_user.get("name_ar", ""),
                    by_user_id=str(current_user.get("id") or ""),
                )
                st.success("✅ تم تغيير الباسورد بنجاح.")
                st.rerun()


# =====================================================================
# 1. الداش بورد التنفيذية
# =====================================================================
def render_dashboard(
    employees: List[Dict[str, Any]],
    departments: List[Dict[str, Any]],
    shifts: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    st.markdown("### 📊 الداش بورد التنفيذية للمعمل")

    active_emps = [e for e in employees if (e.get("status") or "active") == "active"]
    dept_names = _dept_map(departments)
    today = date.today()
    today_iso = today.isoformat()
    current_ym = get_payroll_cycle_key_for_date(today)

    on_leave_today = []
    for lr in leave_requests:
        if (lr.get("status") or "").lower() != "approved":
            continue
        s_dt = str(lr.get("start_date") or "")[:10]
        e_dt = str(lr.get("end_date") or "")[:10]
        if s_dt <= today_iso <= e_dt:
            on_leave_today.append(lr)

    total_adv_due = sum(
        get_employee_monthly_advances_summary(str(e["id"]), current_ym, advances)["total_due"]
        for e in active_emps
        if e.get("id")
    )

    late_by_emp: Dict[str, Dict[str, Any]] = {}
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    for att in attendance_logs:
        if str(att.get("work_date") or "")[:7] != today.strftime("%Y-%m"):
            continue
        lm = int(att.get("late_minutes") or 0)
        if lm > 0:
            eid = str(att.get("employee_id"))
            emp_info = emp_by_id.get(eid, {})
            if eid not in late_by_emp:
                late_by_emp[eid] = {
                    "إجمالي دقائق التأخير": 0,
                    "مرات التأخير": 0,
                    "الفرع": dept_names.get(str(emp_info.get("department_id") or ""), "—"),
                    "الرقم الوظيفي": emp_info.get("employee_no", ""),
                    "الموظف": emp_info.get("name_ar", "غير معروف"),
                }
            late_by_emp[eid]["مرات التأخير"] += 1
            late_by_emp[eid]["إجمالي دقائق التأخير"] += lm

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("إجمالي الموظفين النشطين", len(active_emps))
    c2.metric("في إجازة اليوم", len(on_leave_today))
    c3.metric("سلف مستحقة للشهر", f"{round_half_up_2(total_adv_due):,.2f} ج")
    c4.metric("موظفون لديهم تأخيرات الشهر", len(late_by_emp))

    st.divider()

    col_left, col_right = st.columns(2)

    with col_left:
        st.markdown("#### 🌴 الموظفون في إجازة اليوم ومواقعهم")
        if on_leave_today:
            leave_today_table = []
            for lr in on_leave_today:
                emp_obj = emp_by_id.get(str(lr.get("employee_id") or ""), {})
                leave_today_table.append({
                    "إلى تاريخ": str(lr.get("end_date") or "")[:10],
                    "الفرع": dept_names.get(str(lr.get("department_id") or emp_obj.get("department_id") or ""), "—"),
                    "نوع الإجازة": lr.get("type_name") or lr.get("type_code", ""),
                    "الموظف": lr.get("employee_name") or emp_obj.get("name_ar", ""),
                })
            st.dataframe(leave_today_table, use_container_width=True, hide_index=True)
        else:
            st.success("لا يوجد موظفون في إجازة معتمدة اليوم.")

    with col_right:
        st.markdown("#### ⏱️ رادار أكثر الموظفين تأخيراً (الشهر الحالي)")
        if late_by_emp:
            sorted_late = sorted(
                late_by_emp.values(),
                key=lambda x: x["إجمالي دقائق التأخير"],
                reverse=True,
            )[:10]
            st.dataframe(sorted_late, use_container_width=True, hide_index=True)
        else:
            st.success("لا توجد تأخيرات مسجلة خلال الشهر الحالي.")


# =====================================================================
# 2. الشاشة الموحدة الوحيدة للموافقات
# =====================================================================
def render_approvals_inbox(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_balances: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    if perms.get("is_monitor_only"):
        st.info("حساب رئيس مجلس الإدارة / نائب الرئيس مخصص للمتابعة والاطلاع فقط بدون صلاحية موافقات.")
        return

    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees
    )
    total_pending = (
        len(bundle["leaves"])
        + len(bundle["pr"])
        + len(bundle["advances"])
        + len(bundle["overtime"])
    )

    st.markdown(
        """
        <style>
            .app-inbox-metric-bold [data-testid="stMetricLabel"],
            .app-inbox-metric-bold [data-testid="stMetricLabel"] p,
            .app-inbox-metric-bold [data-testid="stMetricValue"] {
                font-weight: 800 !important;
                text-align: center !important;
                justify-content: center !important;
                width: 100% !important;
            }
            .app-inbox-lbl-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .app-inbox-sec-center {
                font-size: 17px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 12px 0 8px 0 !important;
            }
            .app-inbox-tbl-wrap {
                width: 100% !important;
                overflow-x: auto !important;
                direction: rtl !important;
                margin: 6px 0 10px 0 !important;
            }
            .app-inbox-tbl {
                width: 100% !important;
                border-collapse: collapse !important;
                direction: rtl !important;
                font-family: 'Cairo', sans-serif !important;
                background: #ffffff !important;
                border-radius: 8px !important;
                overflow: hidden !important;
            }
            .app-inbox-tbl th {
                background: #dbeafe !important;
                color: #0f172a !important;
                font-weight: 800 !important;
                font-size: 14px !important;
                padding: 10px 8px !important;
                border: 1px solid #cbd5e1 !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
            .app-inbox-tbl td {
                padding: 9px 8px !important;
                border: 1px solid #e2e8f0 !important;
                font-size: 14px !important;
                font-weight: 700 !important;
                color: #0f172a !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="app-inbox-metric-bold">', unsafe_allow_html=True)
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("إجمالي المنتظر", total_pending)
    m2.metric("الإجازات", len(bundle["leaves"]))
    m3.metric("الجزاءات والمكافآت", len(bundle["pr"]))
    m4.metric("السلف", len(bundle["advances"]))
    m5.metric("الوقت الإضافي", len(bundle["overtime"]))
    st.markdown("</div>", unsafe_allow_html=True)

    if total_pending == 0:
        st.success("لا توجد أي طلبات موافقة معلقة لحسابك حالياً.")
        return

    # تحديد نطاق الموظفين الظاهرين في الفلتر حسب الدور الوظيفي (سينيور، مدير مباشر، مدير عام/HR)
    allowed_filter_emp_ids = set()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        for e in employees:
            allowed_filter_emp_ids.update(_emp_identifiers(e))
    elif user_role in ("senior", "manager"):
        for se in _get_subordinate_employees(current_user, employees):
            allowed_filter_emp_ids.update(_emp_identifiers(se))
        allowed_filter_emp_ids.update(_emp_identifiers(current_user))
    else:
        allowed_filter_emp_ids.update(_emp_identifiers(current_user))

    candidate_names = set()
    for lr in bundle["leaves"]:
        e_ids_lr = {str(lr.get("employee_id") or "").strip(), str(lr.get("employee_user_id") or "").strip()} - {""}
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (e_ids_lr & allowed_filter_emp_ids):
            nm = str(lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for pr in bundle["pr"]:
        eid_pr = str(pr.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_pr in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_pr, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for adv in bundle["advances"]:
        eid_adv = str(adv.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_adv in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_adv, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    for rec in bundle["overtime"]:
        eid_ot = str(rec.get("employee_id") or "").strip()
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (eid_ot in allowed_filter_emp_ids):
            nm = str(emp_by_id.get(eid_ot, {}).get("name_ar") or "").strip()
            if nm:
                candidate_names.add(nm)

    emp_filter_options = ["الكل"] + sorted(candidate_names)
    type_filter_options = ["الكل", "الإجازات", "الجزاءات والمكافآت", "السلف", "الوقت الإضافي"]

    fl_c1, fl_c2 = st.columns(2)
    with fl_c1:
        st.markdown('<div class="app-inbox-lbl-center">فلتر بأسماء الموظفين</div>', unsafe_allow_html=True)
        sel_emp_inbox = st.selectbox("فلتر بأسماء الموظفين", emp_filter_options, key="inbox_emp_filter", label_visibility="collapsed")
    with fl_c2:
        st.markdown('<div class="app-inbox-lbl-center">فلتر بنوع الموافقة</div>', unsafe_allow_html=True)
        sel_type_inbox = st.selectbox("فلتر بنوع الموافقة", type_filter_options, key="inbox_type_filter", label_visibility="collapsed")

    def _matches_emp_filter(emp_name_str: str, emp_id_str: str, emp_user_str: str = "") -> bool:
        ids_set = {x for x in [str(emp_id_str or "").strip(), str(emp_user_str or "").strip()] if x}
        if user_role not in ("general_manager", "chairman", "vice_chairman", "hr"):
            if ids_set and not (ids_set & allowed_filter_emp_ids):
                return False
        if sel_emp_inbox == "الكل":
            return True
        return str(emp_name_str or "").strip() == sel_emp_inbox

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    # 1. موافقات الإجازات
    filtered_leaves = [
        lr for lr in bundle["leaves"]
        if _matches_emp_filter(
            lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar", ""),
            str(lr.get("employee_id") or ""),
            str(lr.get("employee_user_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الإجازات") and filtered_leaves:
        st.markdown('<div class="app-inbox-sec-center">موافقات الإجازات</div>', unsafe_allow_html=True)
        for lr in filtered_leaves:
            st_val = (lr.get("status") or "").strip().lower()
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
            stage_badge = {
                "pending_backup": "موافقة الموظف البديل",
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_val, st_val)

            s_p = parse_date_safe(lr.get("start_date"))
            e_p = parse_date_safe(lr.get("end_date"))
            period_txt = f"من {s_p.strftime('%d/%m/%Y') if s_p else str(lr.get('start_date'))[:10]} إلى {e_p.strftime('%d/%m/%Y') if e_p else str(lr.get('end_date'))[:10]}"

            th_lr = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "نوع الإجازة", "تاريخ الإجازة", "عدد الأيام", "البديل", "الحالة"])
            td_lr = "".join(f"<td>{v}</td>" for v in [
                lr.get("employee_name") or req_emp_obj.get("name_ar") or "—",
                lr.get("type_name") or "—",
                period_txt,
                f"{lr.get('days')} يوم",
                lr.get("backup_employee_name") or "بدون بديل",
                stage_badge,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_lr}</tr></thead><tbody><tr>{td_lr}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if lr.get("reason"):
                st.caption(f"السبب: {lr.get('reason')}")
            if lr.get("attachment_url"):
                st.markdown(f"[📎 عرض التقرير المرفق]({lr.get('attachment_url')})")

            col_n, col_a, col_r = st.columns([3.4, 1.3, 1.3])
            with col_n:
                note_inp = st.text_input("ملاحظة الاعتماد/الرفض", key=f"unif_note_lr_{lr['id']}", placeholder="ملاحظة (اختياري)", label_visibility="collapsed")
            with col_a:
                app_btn_lbl = "✅ موافقة كبديل" if st_val == "pending_backup" else "✅ موافقة"
                if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    if st_val == "pending_backup":
                        stage = "backup"
                        if lr.get("senior_id") or req_emp_obj.get("senior_id"):
                            next_status = "pending_senior"
                        elif eff_mgr_id:
                            next_status = "pending_manager"
                        else:
                            next_status = "pending_gm"
                    elif st_val == "pending_senior":
                        stage = "senior"
                        next_status = "pending_manager" if eff_mgr_id else "pending_gm"
                    elif st_val == "pending_manager":
                        stage = "manager"
                        next_status = "pending_gm"
                    else:
                        stage = "gm"
                        next_status = "approved"

                    approvals.append({
                        "at": datetime.utcnow().isoformat() + "Z",
                        "name": current_user.get("name_ar"),
                        "stage": stage,
                        "decision": "approved",
                        "notes": note_inp,
                    })
                    update_record("leave_requests", lr["id"], {
                        "status": next_status,
                        "approvals": approvals,
                    })

                    if next_status == "approved" and lr.get("deducts"):
                        emp_key = str(lr.get("employee_id"))
                        bal_rec = bal_by_emp.get(emp_key) or bal_by_emp.get(str(lr.get("employee_user_id") or ""))
                        if bal_rec and bal_rec.get("id"):
                            bf = (lr.get("balance_field") or "annual").lower()
                            d_amt = float(lr.get("days") or 0)
                            if bf == "casual":
                                new_used = round_half_up_2(float(bal_rec.get("used_casual") or 0) + d_amt)
                                update_record("leave_balances", bal_rec["id"], {"used_casual": new_used})
                            else:
                                new_used = round_half_up_2(float(bal_rec.get("used_annual") or 0) + d_amt)
                                update_record("leave_balances", bal_rec["id"], {"used_annual": new_used})

                    write_audit_log(
                        "leave_requests",
                        f"{stage}_approved",
                        "اعتماد",
                        f"اعتماد طلب إجازة {lr.get('employee_name')} ({lr.get('type_name')}) -> {next_status}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
            with col_r:
                if st.button("❌ رفض", key=f"unif_rej_lr_{lr['id']}", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    stage = (
                        "backup"
                        if st_val == "pending_backup"
                        else ("senior" if st_val == "pending_senior" else ("manager" if st_val == "pending_manager" else "gm"))
                    )
                    rej_status = f"rejected_{stage}"
                    approvals.append({
                        "at": datetime.utcnow().isoformat() + "Z",
                        "name": current_user.get("name_ar"),
                        "stage": stage,
                        "decision": "rejected",
                        "notes": note_inp,
                    })
                    update_record("leave_requests", lr["id"], {
                        "status": rej_status,
                        "approvals": approvals,
                    })
                    write_audit_log(
                        "leave_requests",
                        rej_status,
                        "رفض",
                        f"رفض طلب إجازة {lr.get('employee_name')} ({lr.get('type_name')})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()

    # 2. موافقات الجزاءات والمكافآت
    filtered_pr = [
        pr for pr in bundle["pr"]
        if _matches_emp_filter(
            emp_by_id.get(str(pr.get("employee_id") or ""), {}).get("name_ar", ""),
            str(pr.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الجزاءات والمكافآت") and filtered_pr:
        st.markdown('<div class="app-inbox-sec-center">موافقات الجزاءات والمكافآت</div>', unsafe_allow_html=True)
        for pr in filtered_pr:
            emp_o = emp_by_id.get(str(pr.get("employee_id") or ""), {})
            kind_ar = "جزاء" if pr.get("entry_type") == "penalty" else "مكافأة"
            val_unit = "أيام" if pr.get("calc_mode") == "days" else "جنيه"
            th_pr = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "النوع", "القيمة", "الإجمالي (ج)", "الشهر", "الحالة"])
            td_pr = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                kind_ar,
                f"{pr.get('value')} {val_unit}",
                f"{pr.get('calculated_amount')} ج",
                pr.get("payroll_month") or "—",
                "بانتظار الاعتماد",
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_pr}</tr></thead><tbody><tr>{td_pr}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if pr.get("title") or pr.get("reason"):
                st.caption(f"{pr.get('title') or ''} — {pr.get('reason') or ''}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st.button("✅ موافقة", key=f"unif_app_pr_{pr['id']}", type="primary", use_container_width=True):
                    update_record("penalties_rewards", pr["id"], {"status": "approved", "approved_by_gm": user_id})
                    write_audit_log(
                        "penalties_rewards",
                        "approve_pr",
                        "اعتماد",
                        f"اعتماد {kind_ar} للموظف {emp_o.get('name_ar', '')} بقيمة {pr.get('calculated_amount')} ج",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_rej_pr_{pr['id']}", use_container_width=True):
                    update_record("penalties_rewards", pr["id"], {"status": "rejected"})
                    write_audit_log(
                        "penalties_rewards",
                        "reject_pr",
                        "رفض",
                        f"رفض {kind_ar} للموظف {emp_o.get('name_ar', '')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()

    # 3. موافقات السلف
    filtered_adv = [
        adv for adv in bundle["advances"]
        if _matches_emp_filter(
            emp_by_id.get(str(adv.get("employee_id") or ""), {}).get("name_ar", ""),
            str(adv.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "السلف") and filtered_adv:
        st.markdown('<div class="app-inbox-sec-center">موافقات السلف</div>', unsafe_allow_html=True)
        for adv in filtered_adv:
            emp_o = emp_by_id.get(str(adv.get("employee_id") or ""), {})
            st_val = (adv.get("status") or "").strip().lower()
            mode_ar = (
                "خصم كامل في نفس الشهر"
                if adv.get("repayment_mode") == "single_month"
                else f"تقسيط على {adv.get('installments_count')} شهر"
            )
            stage_adv_ar = "في انتظار موافقة المدير المباشر" if st_val == "pending" and user_role == "manager" else "في انتظار اعتماد المدير العام"
            th_adv = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "الإجمالي (ج)", "نظام السداد", "القسط الشهري", "بداية الخصم", "الحالة"])
            td_adv = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                f"{adv.get('total_amount')} ج",
                mode_ar,
                f"{adv.get('monthly_installment')} ج",
                adv.get("start_payroll_month") or "—",
                stage_adv_ar,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_adv}</tr></thead><tbody><tr>{td_adv}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if adv.get("reason"):
                st.caption(f"السبب: {adv.get('reason')}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st_val == "pending" and user_role == "manager":
                    if st.button("✅ موافقة", key=f"unif_mgr_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "manager_approved",
                            "manager_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "manager_approved_advance",
                            "اعتماد",
                            f"موافقة المدير المباشر على سلفة {emp_o.get('name_ar', '')} -> manager_approved",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_gm_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "gm_approved_advance",
                            "اعتماد",
                            f"اعتماد المدير العام النهائي لسلفة {emp_o.get('name_ar', '')} (إشعار للموظف بالاعتماد)",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}", use_container_width=True):
                    update_record("advances", adv["id"], {"status": "rejected"})
                    st.rerun()

    # 4. موافقات الوقت الإضافي
    filtered_ot = [
        rec for rec in bundle["overtime"]
        if _matches_emp_filter(
            emp_by_id.get(str(rec.get("employee_id") or ""), {}).get("name_ar", ""),
            str(rec.get("employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الوقت الإضافي") and filtered_ot:
        st.markdown('<div class="app-inbox-sec-center">موافقات الوقت الإضافي</div>', unsafe_allow_html=True)
        for rec in filtered_ot:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            st_ot = (rec.get("overtime_status") or "").strip().lower()
            has_mgr = bool(str(emp_o.get("direct_manager_id") or "").strip())

            stage_label_ar = {
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_ot, st_ot)

            w_d = parse_date_safe(rec.get("work_date"))
            dt_str = w_d.strftime("%d/%m/%Y") if w_d else str(rec.get("work_date") or "")[:10]

            th_ot = "".join(f"<th>{c}</th>" for c in ["اسم الموظف", "التاريخ", "الانصراف", "نهاية الدوام", "الوقت الإضافي", "الحالة"])
            td_ot = "".join(f"<td>{v}</td>" for v in [
                emp_o.get("name_ar") or "—",
                dt_str,
                str(rec.get("check_out") or "")[:5] or "—",
                str(rec.get("scheduled_end") or "")[:5] or "—",
                f"{rec.get('overtime_minutes')} دقيقة",
                stage_label_ar,
            ])
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_ot}</tr></thead><tbody><tr>{td_ot}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )

            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if st_ot == "pending_senior":
                    if st.button("✅ موافقة", key=f"unif_ot_sen_{rec['id']}", type="primary", use_container_width=True):
                        next_ot_st = "pending_manager" if has_mgr else "pending_gm"
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": next_ot_st,
                            "overtime_senior_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_senior_approved",
                            "اعتماد",
                            f"موافقة السينيور على وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')} -> {next_ot_st}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_mgr_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "pending_gm",
                            "overtime_manager_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_manager_approved",
                            "اعتماد",
                            f"موافقة المدير المباشر على وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')} -> pending_gm",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_gm" and user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_gm_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "approved",
                            "overtime_gm_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_gm_approved",
                            "اعتماد",
                            f"اعتماد المدير العام النهائي لوقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if st.button("❌ رفض", key=f"unif_ot_rej_{rec['id']}", use_container_width=True):
                    update_record("attendance_logs", rec["id"], {"overtime_status": "rejected"})
                    write_audit_log(
                        "attendance_logs",
                        "ot_rejected",
                        "رفض",
                        f"رفض وقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.rerun()
# =====================================================================
# 3. منظومة الإجازات والأرصدة
# =====================================================================
def _render_centered_html_table(rows: List[Dict[str, Any]], columns_rtl: List[str]) -> None:
    if not rows:
        return
    th_html = "".join(f"<th>{col}</th>" for col in columns_rtl)
    body_html: List[str] = []
    for r in rows:
        tds = []
        for col in columns_rtl:
            val = r.get(col)
            disp = "—" if val is None or val == "" else str(val)
            tds.append(f"<td>{disp}</td>")
        body_html.append(f"<tr>{''.join(tds)}</tr>")

    tbl_html = (
        "<style>"
        ".lv-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
        ".lv-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:8px;overflow:hidden;}"
        ".lv-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14px !important;padding:10px 8px;border:1px solid #cbd5e1;text-align:center !important;white-space:nowrap;}"
        ".lv-tbl td{padding:9px 8px;border:1px solid #e2e8f0;font-size:14px !important;font-weight:600;color:#0f172a;text-align:center !important;white-space:nowrap;}"
        ".lv-tbl tbody tr:nth-child(even) td{background:#f8fafc;}"
        ".lv-tbl tbody tr:hover td{background:#eff6ff;}"
        "</style>"
        f"<div class='lv-tbl-wrap'><table class='lv-tbl'><thead><tr>{th_html}</tr></thead><tbody>{''.join(body_html)}</tbody></table></div>"
    )
    st.markdown(tbl_html, unsafe_allow_html=True)


def render_leaves_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    departments: List[Dict[str, Any]],
    leave_types: List[Dict[str, Any]],
    leave_balances: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    dept_names = _dept_map(departments)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_team_id = str(current_user.get("team_user_id") or "")
    user_role = (current_user.get("role") or "employee").lower()

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    my_bal = bal_by_emp.get(user_id) or bal_by_emp.get(user_team_id) or {}
    ann_total = float(my_bal.get("annual") or 0)
    ann_used = float(my_bal.get("used_annual") or 0)
    annual_rem = ann_total - ann_used

    cas_total = float(my_bal.get("casual") or 0)
    cas_used = float(my_bal.get("used_casual") or 0)
    casual_rem = cas_total - cas_used

    can_manage_all_balances = user_role in ("general_manager", "chairman", "vice_chairman", "hr")
    tab_defs: List[Tuple[str, str]] = [
        ("create", "➕ تقديم طلب إجازة"),
        ("log", "📋 سجل الإجازات"),
        ("bal", "⚖️ الرصيد"),
    ]
    if can_manage_all_balances:
        tab_defs.append(("all_bal", "⚖️ أرصدة الإجازات"))

    st.markdown(
        """
        <style>
            .leaves-subtabs-box [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 8px !important;
                justify-content: center !important;
                align-items: center !important;
                margin: 6px auto 14px auto !important;
            }
            .leaves-subtabs-box [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .leaves-subtabs-box .stButton > button {
                font-weight: 800 !important;
                font-size: 14.5px !important;
                padding: 0.36rem 0.78rem !important;
                min-height: 38px !important;
            }
            .lv-center-heading {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 14px 0 !important;
            }
            .lv-field-label-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 5px 0 !important;
            }
            .lv-compact-box-col {
                max-width: 320px !important;
                margin: 0 auto !important;
            }
            .lv-dates-row-wrap [data-testid="stHorizontalBlock"] {
                max-width: 560px !important;
                margin: 0 auto 8px auto !important;
                gap: 10px !important;
                justify-content: center !important;
            }
            .lv-narrow-form-wrap {
                max-width: 560px !important;
                margin: 0 auto !important;
            }
            .lv-narrow-form-wrap input,
            .lv-narrow-form-wrap select,
            .lv-narrow-form-wrap textarea,
            .lv-narrow-form-wrap [data-baseweb="select"] > div,
            .lv-narrow-form-wrap [data-baseweb="select"] span,
            .lv-narrow-form-wrap [data-testid="stDateInput"] input {
                text-align: center !important;
                justify-content: center !important;
                font-weight: 700 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get("leaves_active_sub_btn") not in valid_keys:
        st.session_state["leaves_active_sub_btn"] = valid_keys[0]

    st.markdown('<div class="leaves-subtabs-box">', unsafe_allow_html=True)
    sub_cols = st.columns(len(tab_defs))
    for idx_t, (t_key, t_lbl) in enumerate(tab_defs):
        is_sel = st.session_state["leaves_active_sub_btn"] == t_key
        with sub_cols[idx_t]:
            if st.button(
                t_lbl,
                key=f"leaves_sub_btn_{t_key}",
                type="primary" if is_sel else "secondary",
            ):
                st.session_state["leaves_active_sub_btn"] = t_key
                st.session_state["show_leave_create_modal"] = (t_key == "create")
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    active_sub = str(st.session_state.get("leaves_active_sub_btn") or "create")
    if active_sub == "create":
        st.session_state["show_leave_create_modal"] = True
    else:
        st.session_state["show_leave_create_modal"] = False

    if active_sub == "create" and st.session_state.get("show_leave_create_modal"):
        active_types = [lt for lt in leave_types if lt.get("active", True)]
        with st.container(border=True):
            st.markdown('<div class="lv-center-heading">طلب إجازة</div>', unsafe_allow_html=True)

            if not active_types:
                st.warning("لا توجد أنواع إجازات مفعّلة حالياً.")
            else:
                st.markdown('<div class="lv-narrow-form-wrap">', unsafe_allow_html=True)
                type_labels = {f"{lt.get('name_ar')} ({lt.get('code')})": lt for lt in active_types}

                st.markdown('<div class="lv-field-label-center">نوع الإجازة</div>', unsafe_allow_html=True)
                st.markdown('<div class="lv-compact-box-col">', unsafe_allow_html=True)
                selected_label = st.selectbox(
                    "نوع الإجازة",
                    list(type_labels.keys()),
                    key="leave_type_select",
                    label_visibility="collapsed",
                )
                st.markdown("</div>", unsafe_allow_html=True)
                chosen_type = type_labels[selected_label]

                if "lr_start_date_input" not in st.session_state:
                    st.session_state["lr_start_date_input"] = date.today()
                if "lr_end_date_input" not in st.session_state:
                    st.session_state["lr_end_date_input"] = date.today()
                if "calculated_leave_days" not in st.session_state:
                    _sync_leave_days_state()

                st.markdown('<div class="lv-dates-row-wrap">', unsafe_allow_html=True)
                d_col1, d_col2, d_col3 = st.columns(3)
                with d_col1:
                    st.markdown('<div class="lv-field-label-center">تاريخ البداية</div>', unsafe_allow_html=True)
                    start_dt = st.date_input(
                        "تاريخ البداية",
                        key="lr_start_date_input",
                        on_change=_sync_leave_days_state,
                        label_visibility="collapsed",
                    )
                with d_col2:
                    st.markdown('<div class="lv-field-label-center">تاريخ النهاية</div>', unsafe_allow_html=True)
                    end_dt = st.date_input(
                        "تاريخ النهاية",
                        key="lr_end_date_input",
                        on_change=_sync_leave_days_state,
                        label_visibility="collapsed",
                    )

                _sync_leave_days_state()
                days_int = int(st.session_state.get("calculated_leave_days", 0))

                with d_col3:
                    st.markdown('<div class="lv-field-label-center">عدد أيام الإجازة</div>', unsafe_allow_html=True)
                    st.text_input(
                        "عدد أيام الإجازة",
                        value=str(days_int),
                        disabled=True,
                        key=f"lr_days_box_{days_int}",
                        label_visibility="collapsed",
                    )
                st.markdown("</div>", unsafe_allow_html=True)

                backup_choices: Dict[str, Any] = {"بدون بديل (اختياري)": None}
                for e in employees:
                    if str(e.get("id")) == user_id:
                        continue
                    if (e.get("status") or "active") != "active":
                        continue
                    b_lbl = f"{e.get('name_ar')} (#{e.get('employee_no')})"
                    backup_choices[b_lbl] = e

                with st.form("submit_leave_form", clear_on_submit=False):
                    st.markdown('<div class="lv-field-label-center">البديل</div>', unsafe_allow_html=True)
                    st.markdown('<div class="lv-compact-box-col">', unsafe_allow_html=True)
                    backup_lbl = st.selectbox(
                        "البديل",
                        list(backup_choices.keys()),
                        key="lr_backup_emp_box",
                        label_visibility="collapsed",
                    )
                    st.markdown("</div>", unsafe_allow_html=True)

                    st.markdown('<div class="lv-field-label-center">السبب / ملاحظات</div>', unsafe_allow_html=True)
                    reason_val = st.text_area(
                        "السبب / ملاحظات",
                        placeholder="اكتب السبب (مطلوب للإجازة المرضية أو التوضيح)",
                        label_visibility="collapsed",
                    )

                    st.markdown('<div class="lv-field-label-center">إرفاق تقرير / مستند</div>', unsafe_allow_html=True)
                    uploaded_file = st.file_uploader(
                        "إرفاق تقرير / مستند (مطلوب للتقرير المرضي)",
                        type=["pdf", "jpg", "jpeg", "png"],
                        label_visibility="collapsed",
                    )

                    _, btn_mid, _ = st.columns([1.0, 2.0, 1.0])
                    with btn_mid:
                        submitted = st.form_submit_button("إرسال طلب الإجازة", type="primary", use_container_width=True)

                    if submitted:
                        _sync_leave_days_state()
                        final_days = float(st.session_state.get("calculated_leave_days", 0))
                        t_code_low = str(chosen_type.get("code") or "").strip().lower()
                        t_name_clean = str(chosen_type.get("name_ar") or "").strip()
                        is_deduction_leave = (
                            t_code_low in ("unpaid", "deduction", "salary_deduction", "without_pay", "خصم")
                            or "بالخصم" in t_name_clean
                            or "خصم" in t_name_clean
                        )
                        if is_deduction_leave:
                            if not start_dt or not end_dt or end_dt < start_dt or final_days <= 0:
                                ok, msg = False, "تاريخ النهاية يجب أن يكون مساوياً أو بعد تاريخ البداية."
                            else:
                                my_emp_ids = _emp_identifiers(current_user)
                                has_overlap = False
                                for ex_lr in leave_requests:
                                    ex_emp = str(ex_lr.get("employee_id") or "").strip()
                                    ex_usr = str(ex_lr.get("employee_user_id") or "").strip()
                                    if ex_emp not in my_emp_ids and (not ex_usr or ex_usr not in my_emp_ids):
                                        continue
                                    ex_st = str(ex_lr.get("status") or "").strip().lower()
                                    if ex_st.startswith("rejected") or ex_st.startswith("cancelled"):
                                        continue
                                    ex_s = parse_date_safe(ex_lr.get("start_date"))
                                    ex_e = parse_date_safe(ex_lr.get("end_date"))
                                    if ex_s and ex_e and not (end_dt < ex_s or start_dt > ex_e):
                                        has_overlap = True
                                        break
                                if has_overlap:
                                    ok, msg = False, "يوجد تداخل مع طلب إجازة آخر لنفس الموظف في نفس الفترة."
                                else:
                                    ok, msg = True, "مقبول"
                        else:
                            ok, msg = validate_leave_request(
                                employee=current_user,
                                leave_type=chosen_type,
                                start_date=start_dt,
                                end_date=end_dt,
                                days_requested=final_days,
                                existing_requests=leave_requests,
                                leave_balance=my_bal,
                                has_attachment=uploaded_file is not None,
                                reason_text=reason_val,
                            )
                        if not ok:
                            st.error(f"❌ تعذر قبول الطلب: {msg}")
                        else:
                            att_url = ""
                            if uploaded_file is not None:
                                att_url = (
                                    upload_attachment(
                                        uploaded_file.getvalue(),
                                        uploaded_file.name,
                                        uploaded_file.type or "application/octet-stream",
                                    )
                                    or ""
                                )

                            chosen_backup = backup_choices.get(backup_lbl)
                            route = determine_initial_approval_route(current_user, employees, backup_employee=chosen_backup)
                            backup_target_id = str(chosen_backup.get("id")) if chosen_backup else None
                            payload = {
                                "employee_id": current_user.get("id"),
                                "employee_user_id": current_user.get("team_user_id") or current_user.get("id"),
                                "employee_name": current_user.get("name_ar"),
                                "department_id": current_user.get("department_id"),
                                "shift_id": current_user.get("shift_id"),
                                "backup_employee_id": backup_target_id,
                                "backup_employee_name": chosen_backup.get("name_ar") if chosen_backup else "",
                                "type_code": chosen_type.get("code"),
                                "type_name": chosen_type.get("name_ar"),
                                "start_date": start_dt.isoformat(),
                                "end_date": end_dt.isoformat(),
                                "days": final_days,
                                "reason": reason_val.strip(),
                                "attachment_url": att_url,
                                "deducts": bool(chosen_type.get("deducts")),
                                "balance_field": chosen_type.get("balance_field"),
                                "status": route["status"],
                                "senior_id": route["senior_id"],
                                "direct_manager_id": route["direct_manager_id"],
                                "approvals": [],
                                "created_by": current_user.get("id"),
                            }
                            insert_record("leave_requests", payload)
                            write_audit_log(
                                "leave_requests",
                                "create_leave_request",
                                "إضافة",
                                f"تقديم طلب {chosen_type.get('name_ar')} ({int(final_days)} يوم) للموظف {current_user.get('name_ar')}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.session_state["show_leave_create_modal"] = False
                            st.session_state["leaves_active_sub_btn"] = "log"
                            st.success("✅ تم إرسال طلب الإجازة بنجاح.")
                            st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

    if active_sub == "log":
        visible_requests = _filter_visible_leave_requests(current_user, employees, leave_requests)
        if visible_requests:
            log_cols_rtl = [
                "الموظف",
                "الفرع",
                "البديل",
                "نوع الإجازة",
                "من",
                "إلى",
                "الأيام",
                "السبب",
                "الموافقة",
            ]
            enriched_rows = []
            for lr in visible_requests:
                branch_label = dept_names.get(str(lr.get("department_id") or ""), "بدون فرع")
                emp_label = lr.get("employee_name") or "غير محدد"
                type_label = lr.get("type_name") or lr.get("type_code") or "غير محدد"
                status_label = lr.get("status") or "—"
                s_p = parse_date_safe(lr.get("start_date"))
                e_p = parse_date_safe(lr.get("end_date"))
                enriched_rows.append({
                    "الموظف": emp_label,
                    "الفرع": branch_label,
                    "البديل": lr.get("backup_employee_name") or "—",
                    "نوع الإجازة": type_label,
                    "من": s_p.strftime("%d/%m/%Y") if s_p else str(lr.get("start_date") or "")[:10],
                    "إلى": e_p.strftime("%d/%m/%Y") if e_p else str(lr.get("end_date") or "")[:10],
                    "الأيام": lr.get("days"),
                    "السبب": lr.get("reason") or "—",
                    "الموافقة": status_label,
                })

            f1, f2, f3, f4 = st.columns(4)
            emp_filter_opts = ["الكل"] + sorted({r["الموظف"] for r in enriched_rows})
            branch_filter_opts = ["الكل"] + sorted({r["الفرع"] for r in enriched_rows})
            type_filter_opts = ["الكل"] + sorted({r["نوع الإجازة"] for r in enriched_rows})
            status_filter_opts = ["الكل"] + sorted({r["الموافقة"] for r in enriched_rows})

            sel_emp_f = f1.selectbox("فلتر باسم الموظف", emp_filter_opts, key="lf_emp")
            sel_branch_f = f2.selectbox("فلتر باسم الفرع", branch_filter_opts, key="lf_branch")
            sel_type_f = f3.selectbox("فلتر بنوع الإجازة", type_filter_opts, key="lf_type")
            sel_status_f = f4.selectbox("فلتر بالموافقة", status_filter_opts, key="lf_status")

            filtered_table = [
                r for r in enriched_rows
                if (sel_emp_f == "الكل" or r["الموظف"] == sel_emp_f)
                and (sel_branch_f == "الكل" or r["الفرع"] == sel_branch_f)
                and (sel_type_f == "الكل" or r["نوع الإجازة"] == sel_type_f)
                and (sel_status_f == "الكل" or r["الموافقة"] == sel_status_f)
            ]

            st.caption(f"عدد السجلات المعروضة: {len(filtered_table)} من {len(enriched_rows)}")
            if filtered_table:
                _render_centered_html_table(filtered_table, log_cols_rtl)
            else:
                st.info("لا توجد نتائج مطابقة للفلاتر المختارة.")

            cancellable_leaves = [
                lr for lr in visible_requests
                if (
                    str(lr.get("employee_id") or "") in my_ids
                    or str(lr.get("employee_user_id") or "") in my_ids
                    or str(lr.get("created_by") or "") in my_ids
                )
                and str(lr.get("status") or "").strip().lower() in (
                    "pending",
                    "pending_backup",
                    "pending_senior",
                    "pending_manager",
                )
            ]
            if cancellable_leaves:
                st.divider()
                st.markdown("##### إلغاء طلبات الإجازة المعلقة (قبل موافقة الأعلى)")
                for lr in cancellable_leaves:
                    lc1, lc2 = st.columns([4.0, 1.5])
                    lc1.write(
                        f"**{lr.get('type_name')}** — من `{str(lr.get('start_date'))[:10]}` إلى `{str(lr.get('end_date'))[:10]}` "
                        f"(`{lr.get('days')} يوم`) | الحالة: `{lr.get('status')}`"
                    )
                    if lc2.button("❌ إلغاء الطلب", key=f"cancel_lr_btn_{lr['id']}"):
                        update_record("leave_requests", lr["id"], {"status": "cancelled_by_employee"})
                        write_audit_log(
                            "leave_requests",
                            "cancel_leave",
                            "إلغاء",
                            f"إلغاء طلب إجازة ({lr.get('type_name')}) بواسطة {current_user.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success("✅ تم إلغاء طلب الإجازة.")
                        st.rerun()
        else:
            st.info("لا توجد طلبات إجازات ضمن نطاق صلاحياتك حالياً.")

    elif active_sub == "bal":
        st.markdown('<div class="lv-center-heading">رصيد إجازاتي الحالي</div>', unsafe_allow_html=True)

        bal_summary_cols = [
            "الاعتيادي / السنوي المستحق",
            "المستخدم من الاعتيادي / السنوي",
            "المتبقي من الاعتيادي / السنوي",
            "العارضة المستحق",
            "المستخدم من العارضة",
            "المتبقي من العارضة",
        ]
        bal_summary_row = [{
            "الاعتيادي / السنوي المستحق": int(round(ann_total)),
            "المستخدم من الاعتيادي / السنوي": int(round(ann_used)),
            "المتبقي من الاعتيادي / السنوي": int(round(annual_rem)),
            "العارضة المستحق": int(round(cas_total)),
            "المستخدم من العارضة": int(round(cas_used)),
            "المتبقي من العارضة": int(round(casual_rem)),
        }]
        _render_centered_html_table(bal_summary_row, bal_summary_cols)

    elif active_sub == "all_bal" and can_manage_all_balances:
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        c_r1, c_r2, c_r3, c_r4 = st.columns([2.2, 1.3, 1.3, 1.8])
        with c_r1:
            is_reset_mode = st.checkbox("تفعيل وضع (تصفير/تجديد بداية السنة للجميع بالتساوي)", value=False)
        with c_r2:
            new_ann_bal_val = st.number_input(
                "الاعتيادي للسنة الجديدة",
                min_value=0.0,
                max_value=90.0,
                value=float(def_ann),
                step=1.0,
                key="new_year_ann_balance_inp",
            )
        with c_r3:
            new_cas_bal_val = st.number_input(
                "العارضة للسنة الجديدة",
                min_value=0.0,
                max_value=30.0,
                value=float(def_cas),
                step=1.0,
                key="new_year_cas_balance_inp",
            )
        with c_r4:
            st.write("")
            if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث أرصدة الإجازات", type="primary"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        eff_ann_base = float(new_ann_bal_val) if is_reset_mode else def_ann
                        eff_cas_base = float(new_cas_bal_val) if is_reset_mode else def_cas
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=eff_ann_base,
                            casual_base=eff_cas_base,
                            is_annual_reset=is_reset_mode,
                        )
                        existing_b = bal_by_emp.get(str(emp["id"])) or bal_by_emp.get(str(emp.get("team_user_id") or ""))
                        if existing_b and existing_b.get("id"):
                            payload_b = {
                                "id": existing_b["id"],
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0.0 if is_reset_mode else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0.0 if is_reset_mode else float(existing_b.get("used_casual") or 0),
                            }
                            upsert_record("leave_balances", payload_b, on_conflict="id")
                        else:
                            insert_record("leave_balances", {
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0.0,
                                "used_casual": 0.0,
                            })
                    write_audit_log(
                        "leave_balances",
                        "sync_leave_balances",
                        "تحديث",
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} (اعتيادي: {new_ann_bal_val:g}، عارضة: {new_cas_bal_val:g}، تصفير: {is_reset_mode})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث وتصفير أرصدة الإجازات (الاعتيادي والعارضة) بنجاح.")
                    st.rerun()

        bal_cols_rtl = [
            "الاسم",
            "الرقم الوظيفي",
            "تاريخ التعيين",
            "اعتيادي/سنوي مستحق",
            "مستخدم",
            "متبقي",
            "عارضة مستحق",
            "مستخدم عارضة",
            "متبقي عارضة",
        ]
        bal_rows = []
        for emp in employees:
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = int(round(float(b.get("annual") or 0)))
            ann_u = int(round(float(b.get("used_annual") or 0)))
            cas_t = int(round(float(b.get("casual") or 0)))
            cas_u = int(round(float(b.get("used_casual") or 0)))
            h_d = parse_date_safe(emp.get("hire_date"))
            bal_rows.append({
                "الاسم": emp.get("name_ar"),
                "الرقم الوظيفي": emp.get("employee_no"),
                "تاريخ التعيين": h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "")[:10],
                "اعتيادي/سنوي مستحق": ann_t,
                "مستخدم": ann_u,
                "متبقي": ann_t - ann_u,
                "عارضة مستحق": cas_t,
                "مستخدم عارضة": cas_u,
                "متبقي عارضة": cas_t - cas_u,
            })
        _render_centered_html_table(bal_rows, bal_cols_rtl)
# =====================================================================
# 4. الجزاءات والمكافآت والسلف
# =====================================================================
def render_penalties_rewards_advances(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    _uid_mark = str(current_user.get("id") or "")
    _my_ids_mark = _emp_identifiers(current_user)
    if _my_ids_mark:
        _seen_all = _load_persisted_seen_notifs(_uid_mark)
        for _pr_m in penalties_rewards:
            if str(_pr_m.get("employee_id") or "").strip() in _my_ids_mark:
                _cr_m = str(_pr_m.get("created_by") or "").strip()
                _st_m = str(_pr_m.get("status") or "").strip().lower()
                if (_cr_m and _cr_m not in _my_ids_mark) or _st_m == "approved":
                    _seen_all.add(_build_pr_notif_key(_pr_m))
        for _adv_m in advances:
            if str(_adv_m.get("employee_id") or "").strip() in _my_ids_mark:
                _cra_m = str(_adv_m.get("created_by") or "").strip()
                _sta_m = str(_adv_m.get("status") or "").strip().lower()
                if (_cra_m and _cra_m not in _my_ids_mark) or _sta_m == "gm_approved":
                    _seen_all.add(_build_adv_notif_key(_adv_m))
        _save_persisted_seen_notifs(_uid_mark, _seen_all)
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    raw_p_pr = current_user.get("permissions") if isinstance(current_user.get("permissions"), dict) else {}
    can_create_pr = (
        user_role in ("general_manager", "manager", "senior")
        or perms.get("approve_penalties")
        or perms.get("approve_rewards")
        or bool(raw_p_pr.get("sub_pr_add"))
    ) and not perms.get("is_monitor_only")

    can_view_hr_settle = user_role in ("hr", "general_manager") or bool(raw_p_pr.get("sub_adv_settle"))

    tab_defs: List[Tuple[str, str]] = []
    if can_create_pr:
        tab_defs.append(("add_pr", "➕ إنشاء الجزاءات والمكافآت"))
    if raw_p_pr.get("sub_adv_req", True):
        tab_defs.append(("req_adv", "💳 طلب سلفة"))
    if raw_p_pr.get("sub_pr_track", True):
        tab_defs.append(("track_pr", "📊 تتبع الجزاءات والمكافآت"))
    if raw_p_pr.get("sub_adv_track", True):
        tab_defs.append(("track_adv", "📌 تتبع السلف"))
    if can_view_hr_settle:
        tab_defs.append(("settle_adv", "🏦 سداد السلف"))
    if not tab_defs:
        tab_defs = [("req_adv", "💳 طلب سلفة"), ("track_pr", "📊 تتبع الجزاءات والمكافآت"), ("track_adv", "📌 تتبع السلف")]

    st.markdown(
        """
        <style>
            .pr-subtabs-box [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 8px !important;
                justify-content: center !important;
                align-items: center !important;
                margin: 6px auto 14px auto !important;
            }
            .pr-subtabs-box [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .pr-subtabs-box .stButton > button {
                font-weight: 800 !important;
                font-size: 14.5px !important;
                padding: 0.36rem 0.78rem !important;
                min-height: 38px !important;
            }
            .pr-adv-title-center {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 10px 0 12px 0 !important;
            }
            .pr-adv-sec-bold {
                font-size: 16px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 10px 0 8px 0 !important;
            }
            .pr-adv-lbl-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .pr-adv-box-narrow {
                max-width: 260px !important;
                margin: 0 auto !important;
            }
            .pr-adv-form-wrap {
                max-width: 720px !important;
                margin: 0 auto !important;
            }
            .pr-adv-form-wrap input,
            .pr-adv-form-wrap textarea,
            .pr-adv-form-wrap [data-baseweb="select"] > div,
            .pr-adv-form-wrap [data-baseweb="select"] span,
            .pr-adv-form-wrap [data-testid="stDateInput"] input {
                text-align: center !important;
                justify-content: center !important;
                font-weight: 700 !important;
            }
            .pr-adv-inline-row [data-testid="stHorizontalBlock"] {
                gap: 12px !important;
                justify-content: center !important;
                align-items: flex-end !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_pr_keys = [k for k, _ in tab_defs]
    if st.session_state.get("pr_adv_active_sub_btn") not in valid_pr_keys:
        st.session_state["pr_adv_active_sub_btn"] = valid_pr_keys[0]

    st.markdown('<div class="pr-subtabs-box">', unsafe_allow_html=True)
    pr_cols = st.columns(len(tab_defs))
    for idx_pt, (t_key, t_lbl) in enumerate(tab_defs):
        is_sel = st.session_state["pr_adv_active_sub_btn"] == t_key
        with pr_cols[idx_pt]:
            if st.button(
                t_lbl,
                key=f"pr_adv_active_sub_btn_btn_{t_key}",
                type="primary" if is_sel else "secondary",
            ):
                st.session_state["pr_adv_active_sub_btn"] = t_key
                st.session_state["show_pr_create_modal"] = (t_key == "add_pr")
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    active_sub = str(st.session_state.get("pr_adv_active_sub_btn") or valid_pr_keys[0])
    cur_cycle_ym = get_payroll_cycle_key_for_date(date.today())

    if active_sub == "add_pr" and can_create_pr:
        st.session_state["show_pr_create_modal"] = True
    else:
        st.session_state["show_pr_create_modal"] = False

    if active_sub == "add_pr" and st.session_state.get("show_pr_create_modal") and can_create_pr:
        subordinate_emps = _get_subordinate_employees(current_user, employees)
        emp_options = {
            f"{e.get('name_ar')} (#{e.get('employee_no')})": e
            for e in subordinate_emps
        }
        with st.container(border=True):
            if not emp_options:
                st.info("لا يوجد موظفون تابعون تحت سلطتك لإضافة جزاء أو مكافأة لهم.")
            else:
                st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
                with st.form("add_pr_form", clear_on_submit=True):
                    c1, c2, c3 = st.columns(3)
                    with c1:
                        st.markdown('<div class="pr-adv-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
                        sel_emp_lbl = st.selectbox("اسم الموظف", list(emp_options.keys()), label_visibility="collapsed")
                    with c2:
                        st.markdown('<div class="pr-adv-lbl-center">النوع</div>', unsafe_allow_html=True)
                        entry_type = st.selectbox(
                            "النوع",
                            ["penalty", "reward"],
                            format_func=lambda x: "جزاء" if x == "penalty" else "مكافأة",
                            label_visibility="collapsed",
                        )
                    with c3:
                        st.markdown('<div class="pr-adv-lbl-center">طريقة الحساب</div>', unsafe_allow_html=True)
                        calc_mode = st.selectbox(
                            "طريقة الحساب",
                            ["amount", "days"],
                            format_func=lambda x: "مبلغ مالي (جنيه)" if x == "amount" else "بعدد الأيام",
                            label_visibility="collapsed",
                        )

                    c4, c5, c6 = st.columns(3)
                    with c4:
                        st.markdown('<div class="pr-adv-lbl-center">القيمة جنيه أو عدد أيام</div>', unsafe_allow_html=True)
                        val_inp = st.number_input("القيمة جنيه أو عدد أيام", min_value=0.5, value=100.0, step=10.0, label_visibility="collapsed")
                    with c5:
                        st.markdown('<div class="pr-adv-lbl-center">تاريخ الصدور</div>', unsafe_allow_html=True)
                        issue_dt = st.date_input("تاريخ الصدور", value=date.today(), label_visibility="collapsed")
                    with c6:
                        st.markdown('<div class="pr-adv-lbl-center">شهر الخصم الإضافة</div>', unsafe_allow_html=True)
                        pay_month = st.text_input("شهر الخصم الإضافة", value=cur_cycle_ym, label_visibility="collapsed")

                    _, mid_title_col, _ = st.columns([1.0, 1.4, 1.0])
                    with mid_title_col:
                        st.markdown('<div class="pr-adv-lbl-center">السبب</div>', unsafe_allow_html=True)
                        reason_inp = st.text_input("السبب", placeholder="السبب", label_visibility="collapsed")

                    _, mid_btn_col, _ = st.columns([1.0, 2.0, 1.0])
                    with mid_btn_col:
                        sub_pr_btn = st.form_submit_button("حفظ وإرسال للموافقات", type="primary", use_container_width=True)

                    if sub_pr_btn:
                        target_emp = emp_options[sel_emp_lbl]
                        calc_amt = calculate_penalty_or_reward_amount(
                            float(target_emp.get("base_salary") or 0),
                            calc_mode,
                            float(val_inp),
                        )
                        clean_reason = reason_inp.strip()
                        insert_record("penalties_rewards", {
                            "employee_id": target_emp["id"],
                            "entry_type": entry_type,
                            "calc_mode": calc_mode,
                            "issue_date": issue_dt.isoformat(),
                            "payroll_month": pay_month.strip()[:7],
                            "value": float(val_inp),
                            "calculated_amount": calc_amt,
                            "title": clean_reason,
                            "reason": clean_reason,
                            "status": "pending",
                            "created_by": user_id,
                        })
                        write_audit_log(
                            "penalties_rewards",
                            f"create_{entry_type}",
                            "إضافة",
                            f"إضافة {'جزاء' if entry_type == 'penalty' else 'مكافأة'} ({calc_amt} ج) للموظف {target_emp.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.session_state["show_pr_create_modal"] = False
                        st.session_state["pr_adv_active_sub_btn"] = "track_pr"
                        st.success("✅ تم حفظ الطلب وإغلاق نافذة الإدخال.")
                        st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

    if active_sub == "track_pr":
        visible_pr = _filter_visible_penalties_rewards(current_user, employees, penalties_rewards)
        if visible_pr:
            pr_cols_rtl = [
                "الموظف",
                "النوع",
                "الشهر",
                "القيمة",
                "طريقة الحساب",
                "الإجمالي (ج)",
                "العنوان",
                "السبب",
                "الحالة",
            ]
            pr_rows = []
            for pr in visible_pr:
                emp_o = emp_by_id.get(str(pr.get("employee_id") or ""), {})
                kind_ar = "جزاء" if (pr.get("entry_type") or "").lower() == "penalty" else "مكافأة"
                month_val = str(pr.get("payroll_month") or pr.get("issue_date") or "")[:7]
                pr_rows.append({
                    "الموظف": emp_o.get("name_ar") or "غير محدد",
                    "النوع": kind_ar,
                    "الشهر": month_val or "—",
                    "القيمة": pr.get("value"),
                    "طريقة الحساب": "أيام" if pr.get("calc_mode") == "days" else "مبلغ مالي",
                    "الإجمالي (ج)": pr.get("calculated_amount"),
                    "العنوان": pr.get("title") or "—",
                    "السبب": pr.get("reason") or "—",
                    "الحالة": pr.get("status"),
                })

            f1, f2, f3 = st.columns(3)
            emp_opts = ["الكل"] + sorted({r["الموظف"] for r in pr_rows})
            type_opts = ["الكل", "جزاء", "مكافأة"]
            month_opts = ["الكل"] + sorted({r["الشهر"] for r in pr_rows if r["الشهر"] != "—"}, reverse=True)

            with f1:
                st.markdown('<div class="pr-adv-lbl-center">فلتر باسم الموظف</div>', unsafe_allow_html=True)
                sel_emp_pr = st.selectbox("فلتر باسم الموظف", emp_opts, key="pr_f_emp", label_visibility="collapsed")
            with f2:
                st.markdown('<div class="pr-adv-lbl-center">فلتر بالنوع (مكافأة / جزاء)</div>', unsafe_allow_html=True)
                sel_type_pr = st.selectbox("فلتر بالنوع (مكافأة / جزاء)", type_opts, key="pr_f_type", label_visibility="collapsed")
            with f3:
                st.markdown('<div class="pr-adv-lbl-center">فلتر بالشهر</div>', unsafe_allow_html=True)
                sel_month_pr = st.selectbox("فلتر بالشهر", month_opts, key="pr_f_month", label_visibility="collapsed")

            filtered_pr = [
                r for r in pr_rows
                if (sel_emp_pr == "الكل" or r["الموظف"] == sel_emp_pr)
                and (sel_type_pr == "الكل" or r["النوع"] == sel_type_pr)
                and (sel_month_pr == "الكل" or r["الشهر"] == sel_month_pr)
            ]

            st.caption(f"عدد السجلات المعروضة: {len(filtered_pr)} من {len(pr_rows)}")
            if filtered_pr:
                _render_centered_html_table(filtered_pr, pr_cols_rtl)
            else:
                st.info("لا توجد سجلات مطابقة للفلاتر المختارة.")
        else:
            st.info("لا توجد سجلات جزاءات أو مكافآت ضمن نطاق صلاحياتك حالياً.")

    elif active_sub == "req_adv":
        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
        eligible_targets = _get_advance_eligible_targets(current_user, employees)
        target_map: Dict[str, Dict[str, Any]] = {}
        for te in eligible_targets:
            t_lbl = f"{te.get('name_ar')} (#{te.get('employee_no')})"
            target_map[t_lbl] = te

        # اسم الموظف ونظام السداد على نفس السطر
        st.markdown('<div class="pr-adv-inline-row">', unsafe_allow_html=True)
        r1_c1, r1_c2 = st.columns(2)
        with r1_c1:
            st.markdown('<div class="pr-adv-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
            chosen_adv_target_lbl = st.selectbox(
                "اسم الموظف",
                list(target_map.keys()),
                key="adv_target_emp_sel",
                label_visibility="collapsed",
            )
        with r1_c2:
            st.markdown('<div class="pr-adv-lbl-center">نظام السداد</div>', unsafe_allow_html=True)
            rep_mode = st.selectbox(
                "نظام السداد",
                ["single_month", "installments_count"],
                format_func=lambda x: {
                    "single_month": "خصم كامل في نفس الشهر",
                    "installments_count": "تقسيط على عدد الشهور",
                }[x],
                key="adv_repayment_mode_sel",
                label_visibility="collapsed",
            )
        st.markdown("</div>", unsafe_allow_html=True)

        chosen_adv_emp = target_map[chosen_adv_target_lbl]

        if rep_mode == "installments_count":
            c1, c2, c3, c4 = st.columns(4)
            with c1:
                st.markdown('<div class="pr-adv-lbl-center">إجمالي السلف</div>', unsafe_allow_html=True)
                tot_amt = st.number_input("إجمالي السلف", min_value=50.0, value=1000.0, step=50.0, key="adv_tot_amt_inp", label_visibility="collapsed")
            with c2:
                st.markdown('<div class="pr-adv-lbl-center">شهر بداية الخصم</div>', unsafe_allow_html=True)
                start_ym = st.text_input("شهر بداية الخصم", value=cur_cycle_ym, key="adv_start_ym_inp", label_visibility="collapsed")
            with c3:
                st.markdown('<div class="pr-adv-lbl-center">عدد الشهور</div>', unsafe_allow_html=True)
                inst_cnt = st.number_input("عدد الشهور", min_value=2, max_value=36, value=2, step=1, key="adv_inst_cnt_inp", label_visibility="collapsed")
            sched = calculate_advance_schedule(tot_amt, "installments_count", int(inst_cnt), 0.0)
            with c4:
                st.markdown('<div class="pr-adv-lbl-center">قيمة القسط الشهري</div>', unsafe_allow_html=True)
                st.text_input(
                    "قيمة القسط الشهري",
                    value=f"{sched['monthly_installment']:g} ج",
                    disabled=True,
                    key=f"adv_monthly_preview_{sched['monthly_installment']}",
                    label_visibility="collapsed",
                )
        else:
            # إجمالي السلف وشهر بداية الخصم على نفس السطر
            c1, c2 = st.columns(2)
            with c1:
                st.markdown('<div class="pr-adv-lbl-center">إجمالي السلف</div>', unsafe_allow_html=True)
                tot_amt = st.number_input("إجمالي السلف", min_value=50.0, value=1000.0, step=50.0, key="adv_tot_amt_single", label_visibility="collapsed")
            with c2:
                st.markdown('<div class="pr-adv-lbl-center">شهر بداية الخصم</div>', unsafe_allow_html=True)
                start_ym = st.text_input("شهر بداية الخصم", value=cur_cycle_ym, key="adv_start_ym_single", label_visibility="collapsed")
            sched = calculate_advance_schedule(tot_amt, "single_month", 1, 0.0)

        preview_rows = _build_advance_installments_preview(
            total_amount=float(tot_amt),
            start_ym=start_ym,
            installments_count=int(sched["installments_count"]),
            monthly_installment=float(sched["monthly_installment"]),
            last_installment_amount=float(sched["last_installment_amount"]),
        )
        if rep_mode == "installments_count":
            st.markdown('<div class="pr-adv-sec-bold">جدول تقسيم الأقساط بالترتيب على الشهور</div>', unsafe_allow_html=True)
            _render_centered_html_table(preview_rows, ["رقم القسط", "الشهر", "قيمة القسط (ج)"])

        with st.form("add_advance_form", clear_on_submit=True):
            _, mid_adv_reason_col, _ = st.columns([1.0, 1.4, 1.0])
            with mid_adv_reason_col:
                st.markdown('<div class="pr-adv-lbl-center">السبب</div>', unsafe_allow_html=True)
                adv_reason = st.text_input("السبب", placeholder="السبب", label_visibility="collapsed")

            _, mid_adv_btn, _ = st.columns([1.0, 2.0, 1.0])
            with mid_adv_btn:
                sub_adv_btn = st.form_submit_button("إرسال طلب السلفة", type="primary", use_container_width=True)

            if sub_adv_btn:
                m_ok, m_err = validate_advance_start_month(start_ym, ref_date=date.today())
                if not m_ok:
                    st.error(f"❌ {m_err}")
                else:
                    insert_record("advances", {
                        "employee_id": chosen_adv_emp["id"],
                        "request_date": date.today().isoformat(),
                        "total_amount": float(tot_amt),
                        "repayment_mode": rep_mode,
                        "installments_count": int(sched["installments_count"]),
                        "monthly_installment": float(sched["monthly_installment"]),
                        "last_installment_amount": float(sched["last_installment_amount"]),
                        "remaining_amount": float(tot_amt),
                        "start_payroll_month": start_ym.strip()[:7],
                        "reason": adv_reason.strip(),
                        "status": "pending",
                        "created_by": user_id,
                    })
                    write_audit_log(
                        "advances",
                        "create_advance",
                        "إضافة",
                        f"طلب سلفة بقيمة {tot_amt} ج ({int(sched['installments_count'])} شهر) للموظف {chosen_adv_emp.get('name_ar')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.session_state["pr_adv_active_sub_btn"] = "track_adv"
                    st.session_state["show_pr_create_modal"] = False
                    st.success("✅ تم إرسال طلب السلفة.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_sub == "track_adv":
        seen_key_adv = f"seen_pr_adv_notif_ids_{user_id}"
        seen_set_adv = set(st.session_state.get(seen_key_adv) or [])
        my_adv_notifs = [
            a for a in advances
            if str(a.get("employee_id") or "").strip() in my_ids
            and ((str(a.get("created_by") or "").strip() and str(a.get("created_by") or "").strip() not in my_ids) or str(a.get("status") or "").strip().lower() == "gm_approved")
        ]
        if my_adv_notifs:
            for a_it in my_adv_notifs:
                a_k = f"adv_{str(a_it.get('id') or '')}_{str(a_it.get('status') or '').strip().lower()}"
                seen_set_adv.add(a_k)
            st.session_state[seen_key_adv] = list(seen_set_adv)
            st.info(f"🔔 يوجد ({len(my_adv_notifs)}) تحديث/إشعار مسجل لك في السلف.")
        st.markdown('<div class="pr-adv-lbl-center">الشهر المستهدف</div>', unsafe_allow_html=True)
        st.markdown('<div class="pr-adv-box-narrow">', unsafe_allow_html=True)
        track_ym = st.text_input("الشهر المستهدف", value=cur_cycle_ym, key="adv_track_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        visible_advances = _filter_visible_advances(current_user, employees, advances)
        adv_emp_ids_avail = sorted({str(a.get("employee_id") or "") for a in visible_advances if a.get("employee_id")})
        adv_emp_labels_map: Dict[str, str] = {}
        cur_emp_lbl = f"{current_user.get('name_ar')} (#{current_user.get('employee_no')})"
        adv_emp_labels_map[cur_emp_lbl] = user_id
        for eid_a in adv_emp_ids_avail:
            if eid_a == user_id:
                continue
            eo = emp_by_id.get(eid_a)
            if eo:
                adv_emp_labels_map[f"{eo.get('name_ar')} (#{eo.get('employee_no')})"] = eid_a

        if user_role in ("manager", "general_manager", "hr", "chairman", "vice_chairman") and len(adv_emp_labels_map) > 1:
            st.markdown('<div class="pr-adv-lbl-center">اختر الموظف لمتابعة تفاصيل السلف والأقساط المتبقية</div>', unsafe_allow_html=True)
            st.markdown('<div class="pr-adv-box-narrow">', unsafe_allow_html=True)
            sel_track_emp_lbl = st.selectbox(
                "اختر الموظف لمتابعة تفاصيل السلف والأقساط المتبقية",
                list(adv_emp_labels_map.keys()),
                key="adv_track_emp_sel",
                label_visibility="collapsed",
            )
            st.markdown("</div>", unsafe_allow_html=True)
            inspected_emp_id = adv_emp_labels_map[sel_track_emp_lbl]
        else:
            inspected_emp_id = user_id

        month_summ = get_employee_monthly_advances_summary(inspected_emp_id, track_ym, advances)

        approved_my_advs = [
            a for a in advances
            if str(a.get("employee_id") or "") in my_ids
            and str(a.get("status") or "").strip().lower() == "gm_approved"
        ]
        if approved_my_advs:
            for a_item in approved_my_advs:
                st.success(
                    f"🔔 إشعار سلفة معتمدة: تم اعتماد سلفة بقيمة **{float(a_item.get('total_amount') or 0):,.2f} ج** "
                    f"(بداية الخصم: `{a_item.get('start_payroll_month')}`)."
                )

        st.markdown('<div class="pr-adv-title-center">سلف الشهر</div>', unsafe_allow_html=True)
        if month_summ["items"]:
            month_table_rows = [
                {
                    "رقم القسط": f"{sub['installment_no']}/{sub['installments_count']}",
                    "قيمة المستحق في الشهر (ج)": sub["due_amount"],
                }
                for sub in month_summ["items"]
            ]
            month_total_val = round_half_up_2(sum(float(sub.get("due_amount") or 0) for sub in month_summ["items"]))
            month_table_rows.append({
                "رقم القسط": "إجمالي",
                "قيمة المستحق في الشهر (ج)": f"{month_total_val:,.2f}",
            })
            _render_centered_html_table(month_table_rows, ["رقم القسط", "قيمة المستحق في الشهر (ج)"])
        else:
            st.info(f"لا توجد سلف مستحقة في شهر {track_ym} للمحدد.")

        rem_info = _build_remaining_schedule_for_employee(inspected_emp_id, track_ym, advances)
        st.markdown('<div class="pr-adv-title-center">السلف المتبقية</div>', unsafe_allow_html=True)

        if rem_info["schedule_rows"]:
            rem_table_rows = [dict(r_item) for r_item in rem_info["schedule_rows"]]
            rem_total_val = round_half_up_2(rem_info.get("total_remaining") or 0)
            rem_table_rows.append({
                "الشهر": "إجمالي السلف المتبقية",
                "قيمة القسط / السلفة (ج)": f"{rem_total_val:,.2f}",
            })
            _render_centered_html_table(rem_table_rows, ["الشهر", "قيمة القسط / السلفة (ج)"])
        else:
            st.success("لا توجد أقساط سلف متبقية.")

        my_cancellable_advs = [
            a for a in advances
            if str(a.get("employee_id") or "") in my_ids
            and str(a.get("created_by") or "") in my_ids
            and str(a.get("status") or "").strip().lower() == "pending"
        ]
        if my_cancellable_advs:
            st.divider()
            st.markdown('<div class="pr-adv-sec-bold">إلغاء طلبات السلفة المعلقة (قبل موافقة الأعلى)</div>', unsafe_allow_html=True)
            for idx_ca, a_can in enumerate(my_cancellable_advs):
                ac1, ac2 = st.columns([4.0, 1.5])
                ac1.write(
                    f"سلفة بقيمة **`{a_can.get('total_amount')} ج`** | بداية الخصم: `{a_can.get('start_payroll_month')}` | الحالة: `{a_can.get('status')}`"
                )
                if ac2.button("❌ إلغاء السلفة", key=f"cancel_my_adv_{a_can.get('id') or idx_ca}_{idx_ca}"):
                    update_record("advances", a_can["id"], {"status": "cancelled_by_employee"})
                    write_audit_log(
                        "advances",
                        "cancel_advance",
                        "إلغاء",
                        f"إلغاء طلب سلفة بقيمة {a_can.get('total_amount')} ج بواسطة {current_user.get('name_ar')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم إلغاء طلب السلفة.")
                    st.rerun()

        st.divider()
        st.markdown('<div class="pr-adv-sec-bold">سجل السلف وحالاتها</div>', unsafe_allow_html=True)
        if visible_advances:
            _render_centered_html_table(
                [
                    {
                        "الموظف": emp_by_id.get(str(adv.get("employee_id") or ""), {}).get("name_ar", ""),
                        "الإجمالي (ج)": adv.get("total_amount"),
                        "المتبقي (ج)": adv.get("remaining_amount"),
                        "نظام السداد": "خصم كامل في نفس الشهر" if adv.get("repayment_mode") == "single_month" else "تقسيط على عدد الشهور",
                        "عدد الشهور": adv.get("installments_count"),
                        "القسط الشهري": adv.get("monthly_installment"),
                        "بداية الخصم": adv.get("start_payroll_month"),
                        "الحالة": adv.get("status"),
                    }
                    for adv in visible_advances
                ],
                ["الموظف", "الإجمالي (ج)", "المتبقي (ج)", "نظام السداد", "عدد الشهور", "القسط الشهري", "بداية الخصم", "الحالة"],
            )
        else:
            st.info("لا توجد طلبات سلف مسجلة ضمن نطاق صلاحياتك حالياً.")

        if user_role == "general_manager" and advances:
            st.divider()
            st.markdown('<div class="pr-adv-title-center">إدارة السلفة</div>', unsafe_allow_html=True)
            gm_adv_map: Dict[str, Dict[str, Any]] = {}
            for idx_ga, ga in enumerate(advances):
                e_ga = emp_by_id.get(str(ga.get("employee_id") or ""), {})
                lbl_ga = (
                    f"{e_ga.get('name_ar') or ga.get('employee_id')} | "
                    f"إجمالي: {ga.get('total_amount')} ج | متبقي: {ga.get('remaining_amount')} ج | "
                    f"بداية: {ga.get('start_payroll_month')} | حالة: {ga.get('status')} (#{idx_ga + 1})"
                )
                gm_adv_map[lbl_ga] = ga

            st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
            st.markdown('<div class="pr-adv-lbl-center">اختيار السلفة</div>', unsafe_allow_html=True)
            sel_gm_adv_lbl = st.selectbox("اختيار السلفة", list(gm_adv_map.keys()), key="gm_edit_del_adv_sel", label_visibility="collapsed")
            picked_ga = gm_adv_map[sel_gm_adv_lbl]

            with st.form("gm_edit_advance_form"):
                ge1, ge2, ge3, ge4 = st.columns(4)
                with ge1:
                    st.markdown('<div class="pr-adv-lbl-center">الإجمالي</div>', unsafe_allow_html=True)
                    ed_tot = st.number_input("الإجمالي", min_value=0.0, value=float(picked_ga.get("total_amount") or 0), step=50.0, label_visibility="collapsed")
                with ge2:
                    st.markdown('<div class="pr-adv-lbl-center">المتبقي</div>', unsafe_allow_html=True)
                    ed_rem = st.number_input("المتبقي", min_value=0.0, value=float(picked_ga.get("remaining_amount") or 0), step=50.0, label_visibility="collapsed")
                with ge3:
                    st.markdown('<div class="pr-adv-lbl-center">بداية الخصم</div>', unsafe_allow_html=True)
                    ed_start_m = st.text_input("بداية الخصم", value=str(picked_ga.get("start_payroll_month") or cur_cycle_ym), label_visibility="collapsed")
                with ge4:
                    st.markdown('<div class="pr-adv-lbl-center">الحالة</div>', unsafe_allow_html=True)
                    st_choices = ["pending", "manager_approved", "gm_approved", "settled", "rejected", "cancelled_by_employee"]
                    cur_st_ga = str(picked_ga.get("status") or "pending").strip().lower()
                    st_idx_ga = st_choices.index(cur_st_ga) if cur_st_ga in st_choices else 0
                    ed_status_ga = st.selectbox("الحالة", st_choices, index=st_idx_ga, label_visibility="collapsed")

                ge5, ge6 = st.columns(2)
                with ge5:
                    st.markdown('<div class="pr-adv-lbl-center">نظام السداد</div>', unsafe_allow_html=True)
                    mode_choices_ga = ["single_month", "installments_count"]
                    ed_mode_ga = st.selectbox(
                        "نظام السداد",
                        mode_choices_ga,
                        format_func=lambda m: "خصم كامل في نفس الشهر" if m == "single_month" else "تقسيط على عدد الشهور",
                        index=0 if str(picked_ga.get("repayment_mode") or "single_month") == "single_month" else 1,
                        label_visibility="collapsed",
                    )
                with ge6:
                    st.markdown('<div class="pr-adv-lbl-center">عدد الشهور</div>', unsafe_allow_html=True)
                    ed_cnt_ga = st.number_input("عدد الشهور", min_value=1, max_value=36, value=max(1, int(picked_ga.get("installments_count") or 1)), step=1, label_visibility="collapsed")

                st.markdown('<div class="pr-adv-lbl-center">السبب</div>', unsafe_allow_html=True)
                ed_reason_ga = st.text_input("السبب", value=str(picked_ga.get("reason") or ""), label_visibility="collapsed")

                st.write("")
                _, b_col_save, b_col_gap, b_col_del, _ = st.columns([0.6, 1.5, 0.5, 1.5, 1.4])
                with b_col_save:
                    save_ga_btn = st.form_submit_button("💾 حفظ تعديل السلفة", type="primary", use_container_width=True)
                with b_col_del:
                    del_ga_btn = st.form_submit_button("🗑️ حذف السلفة نهائياً", use_container_width=True)

                if save_ga_btn:
                    recalc = calculate_advance_schedule(float(ed_tot), ed_mode_ga, int(ed_cnt_ga), 0.0)
                    update_record("advances", picked_ga["id"], {
                        "total_amount": float(ed_tot),
                        "remaining_amount": float(ed_rem),
                        "start_payroll_month": str(ed_start_m).strip()[:7],
                        "status": ed_status_ga,
                        "repayment_mode": ed_mode_ga,
                        "installments_count": int(recalc["installments_count"]),
                        "monthly_installment": float(recalc["monthly_installment"]),
                        "last_installment_amount": float(recalc["last_installment_amount"]),
                        "reason": ed_reason_ga.strip(),
                    })
                    write_audit_log(
                        "advances",
                        "gm_update_advance",
                        "تعديل",
                        f"تعديل سلفة بواسطة المدير العام (إجمالي: {ed_tot} ج، متبقي: {ed_rem} ج، حالة: {ed_status_ga})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تعديل السلفة بنجاح.")
                    st.rerun()

                if del_ga_btn:
                    delete_record("advances", picked_ga["id"])
                    write_audit_log(
                        "advances",
                        "gm_delete_advance",
                        "حذف",
                        f"حذف سلفة بواسطة المدير العام (إجمالي: {picked_ga.get('total_amount')} ج)",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حذف السلفة نهائياً.")
                    st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

    elif active_sub == "settle_adv" and can_view_hr_settle:
        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
        fc1, fc2 = st.columns(2)
        with fc1:
            st.markdown('<div class="pr-adv-lbl-center">الشهر المستهدف</div>', unsafe_allow_html=True)
            settle_month = st.text_input("الشهر المستهدف", value=cur_cycle_ym, key="hr_adv_ym", label_visibility="collapsed")
        with fc2:
            st.markdown('<div class="pr-adv-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
            hr_emp_filter_opts = ["الكل"] + [
                f"{e.get('name_ar')} (#{e.get('employee_no')})"
                for e in employees
                if (e.get("status") or "active") == "active"
            ]
            sel_hr_emp = st.selectbox("اسم الموظف", hr_emp_filter_opts, key="hr_adv_emp_filter", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        can_settle = perms.get("manage_payroll") or user_role in ("hr", "general_manager")

        rows_summary = []
        for emp in employees:
            emp_lbl = f"{emp.get('name_ar')} (#{emp.get('employee_no')})"
            if sel_hr_emp != "الكل" and emp_lbl != sel_hr_emp:
                continue
            summ = get_employee_monthly_advances_summary(str(emp["id"]), settle_month, advances)
            if summ["total_due"] > 0:
                rows_summary.append({"emp": emp, "summ": summ})

        if not rows_summary:
            st.info(f"لا توجد سلف مستحقة مجمّعة لشهر {settle_month} حسب الفلتر المختار.")
        else:
            for item in rows_summary:
                emp = item["emp"]
                summ = item["summ"]
                with st.container(border=True):
                    # في RTL العمود الأول يمين والعمود الثاني أقصى اليسار
                    info_col, act_left_col = st.columns([4.2, 1.5])
                    with info_col:
                        st.markdown(f"**{emp.get('name_ar')} (#{emp.get('employee_no')})** — إجمالي المستحق شهرياً: **`{summ['total_due']} ج`**")
                        for sub in summ["items"]:
                            st.caption(f"• سلفة `{sub['advance_id'][:8]}` — قسط {sub['installment_no']}/{sub['installments_count']}: {sub['due_amount']} ج")
                    with act_left_col:
                        st.write("")
                        if can_settle and st.button("سداد السلفة", key=f"settle_btn_{emp['id']}_{settle_month}", type="primary", use_container_width=True):
                            for sub in summ["items"]:
                                adv_rec = next((a for a in advances if str(a["id"]) == str(sub["advance_id"])), None)
                                if adv_rec:
                                    new_rem = round_half_up_2(max(0.0, float(adv_rec.get("remaining_amount") or 0) - float(sub["due_amount"])))
                                    new_status = "settled" if new_rem <= 0 else adv_rec.get("status")
                                    update_record("advances", adv_rec["id"], {
                                        "remaining_amount": new_rem,
                                        "status": new_status,
                                        "settled_at": datetime.utcnow().isoformat() + "Z" if new_rem <= 0 else adv_rec.get("settled_at"),
                                        "settled_by": user_id if new_rem <= 0 else adv_rec.get("settled_by"),
                                    })
                            write_audit_log(
                                "advances",
                                "settle_monthly_advances",
                                "سداد",
                                f"تأكيد سداد سلف شهر {settle_month} بقيمة {summ['total_due']} ج للموظف {emp.get('name_ar')}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.success(f"✅ تم تسجيل سداد سلف {emp.get('name_ar')} للشهر.")
                            st.rerun()
# =====================================================================
# 5. البصمة والـ Payroll
# =====================================================================
def render_attendance_and_payroll(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    shifts: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    official_holidays: List[Dict[str, Any]],
    payroll_runs: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
    leave_requests: Optional[List[Dict[str, Any]]] = None,
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    all_leaves = leave_requests or []
    non_pay_holiday_map = _get_non_payroll_holiday_map(official_holidays)

    emp_by_no = {str(e.get("employee_no") or "").strip(): e for e in employees if e.get("employee_no")}
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    grace_late = int(org_settings.get("grace_late_minutes") if org_settings.get("grace_late_minutes") is not None else 15)
    grace_early = int(org_settings.get("grace_early_minutes") if org_settings.get("grace_early_minutes") is not None else 5)

    raw_p_att = current_user.get("permissions") if isinstance(current_user.get("permissions"), dict) else {}
    can_upload_att = user_role in ("general_manager", "hr") or perms.get("manage_payroll") or bool(raw_p_att.get("sub_att_upload"))
    can_view_ot_log = user_role in ("general_manager", "hr") or perms.get("manage_payroll") or bool(raw_p_att.get("sub_att_ot"))
    can_view_all_payroll_sheet = user_role in ("general_manager", "hr", "chairman") or bool(raw_p_att.get("sub_pay_all"))

    att_by_emp_date: Dict[tuple, Dict[str, Any]] = {}
    for rec in attendance_logs:
        eid_k = str(rec.get("employee_id") or "")
        dt_k = str(rec.get("work_date") or "")[:10]
        if eid_k and dt_k:
            att_by_emp_date[(eid_k, dt_k)] = rec

    tab_defs: List[Tuple[str, str]] = []
    if raw_p_att.get("sub_att_sheet", True):
        tab_defs.append(("sheet", "📋 شيت البصمة"))
    if can_upload_att:
        tab_defs.append(("upload", "📥 رفع البصمة"))
    if can_view_ot_log:
        tab_defs.append(("ot", "🕒 سجل الوقت الإضافي"))
    if raw_p_att.get("sub_pay_my", True):
        tab_defs.append(("my_pay", "💵 شيت المرتب"))
    if can_view_all_payroll_sheet:
        tab_defs.append(("all_pay", "📊 شيت المرتبات"))
    if not tab_defs:
        tab_defs = [("sheet", "📋 شيت البصمة"), ("my_pay", "💵 شيت المرتب")]

    st.markdown(
        """
        <style>
            .att-subtabs-box [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 8px !important;
                justify-content: center !important;
                align-items: center !important;
                margin: 6px auto 14px auto !important;
            }
            .att-subtabs-box [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .att-subtabs-box .stButton > button {
                font-weight: 800 !important;
                font-size: 14.5px !important;
                padding: 0.36rem 0.78rem !important;
                min-height: 38px !important;
            }
            .att-lbl-bold-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .att-small-box-center {
                max-width: 220px !important;
                margin: 0 auto 10px auto !important;
            }
            .att-small-box-center input {
                text-align: center !important;
                font-weight: 700 !important;
            }
            .att-full-tbl-wrap {
                width: 100% !important;
                overflow-x: auto !important;
                direction: rtl !important;
                margin: 10px 0 14px 0 !important;
            }
            .att-full-tbl {
                width: 100% !important;
                border-collapse: collapse !important;
                direction: rtl !important;
                font-family: 'Cairo', sans-serif !important;
                background: #ffffff !important;
                border-radius: 8px !important;
                overflow: hidden !important;
            }
            .att-full-tbl th {
                background: #dbeafe !important;
                color: #0f172a !important;
                font-weight: 800 !important;
                font-size: 14px !important;
                padding: 10px 8px !important;
                border: 1px solid #cbd5e1 !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
            .att-full-tbl td {
                padding: 9px 8px !important;
                border: 1px solid #e2e8f0 !important;
                font-size: 14px !important;
                font-weight: 600 !important;
                color: #0f172a !important;
                text-align: center !important;
                white-space: nowrap !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_att_keys = [k for k, _ in tab_defs]
    if st.session_state.get("att_pay_active_sub_btn") not in valid_att_keys:
        st.session_state["att_pay_active_sub_btn"] = valid_att_keys[0]

    st.markdown('<div class="att-subtabs-box">', unsafe_allow_html=True)
    att_cols = st.columns(len(tab_defs))
    for idx_at, (t_key, t_lbl) in enumerate(tab_defs):
        is_sel = st.session_state["att_pay_active_sub_btn"] == t_key
        with att_cols[idx_at]:
            if st.button(
                t_lbl,
                key=f"att_pay_active_sub_btn_btn_{t_key}",
                type="primary" if is_sel else "secondary",
            ):
                st.session_state["att_pay_active_sub_btn"] = t_key
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

    active_sub = str(st.session_state.get("att_pay_active_sub_btn") or valid_att_keys[0])
    cur_cycle_ym = get_payroll_cycle_key_for_date(date.today())

    if active_sub == "sheet":
        st.markdown('<div class="att-lbl-bold-center">اختر الشهر</div>', unsafe_allow_html=True)
        st.markdown('<div class="att-small-box-center">', unsafe_allow_html=True)
        sheet_ym = st.text_input("اختر الشهر", value=cur_cycle_ym, key="att_sheet_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        cycle_days = _get_cycle_dates_for_month(sheet_ym)
        my_leave_map = _get_leave_map_for_employee(current_user, all_leaves)

        sheet_cols_rtl = [
            "التاريخ",
            "الحالة / الإجازة",
            "دخول",
            "انصراف",
            "تأخير دخول",
            "إضافي دخول",
            "انصراف مبكر",
            "إضافي الحضور والانصراف",
        ]
        th_cells = "".join(f"<th>{c}</th>" for c in sheet_cols_rtl)
        body_tr_list: List[str] = []

        for d_item in cycle_days:
            d_iso = d_item.isoformat()
            d_disp = d_item.strftime("%d/%m/%Y")
            is_fri = d_item.weekday() == 4
            non_pay_hol_txt = non_pay_holiday_map.get(d_iso, "")
            leave_txt = my_leave_map.get(d_iso, "")

            rec: Dict[str, Any] = {}
            for candidate_id in my_ids:
                if (candidate_id, d_iso) in att_by_emp_date:
                    rec = att_by_emp_date[(candidate_id, d_iso)]
                    break

            has_att = bool(rec.get("check_in") or rec.get("check_out"))
            bd = _compute_attendance_breakdown(rec, current_user, grace_late, grace_early) if has_att else {
                "late_in": 0,
                "early_in": 0,
                "early_out": 0,
                "overtime_out": 0,
            }

            if is_fri:
                day_state = "جمعة"
            elif non_pay_hol_txt:
                day_state = non_pay_hol_txt
            elif leave_txt:
                day_state = leave_txt
            elif has_att:
                day_state = "حضور / دوام"
            else:
                day_state = "—"

            blocked_day = is_fri or bool(non_pay_hol_txt) or bool(leave_txt)
            cin_disp = str(rec.get("check_in") or "")[:5] if rec.get("check_in") else ("ممنوع البصمة" if blocked_day else "—")
            cout_disp = str(rec.get("check_out") or "")[:5] if rec.get("check_out") else ("ممنوع البصمة" if blocked_day else "—")

            row_vals = [
                d_disp,
                day_state,
                cin_disp,
                cout_disp,
                str(bd["late_in"]),
                str(bd["early_in"]),
                str(bd["early_out"]),
                str(bd["overtime_out"]),
            ]

            if day_state == "جمعة" or day_state.startswith("إجازة رسمية"):
                row_bg = "background-color: #fee2e2; color: #991b1b; font-weight: 700;"
            elif day_state.startswith("إجازة"):
                row_bg = "background-color: #fef9c3; color: #854d0e; font-weight: 700;"
            else:
                row_bg = ""

            tds_html = "".join(
                f"<td style='text-align:center !important; {row_bg}'>{v_cell}</td>"
                for v_cell in row_vals
            )
            body_tr_list.append(f"<tr>{tds_html}</tr>")

        att_table_html = (
            f"<div class='att-full-tbl-wrap'>"
            f"<table class='att-full-tbl'>"
            f"<thead><tr>{th_cells}</tr></thead>"
            f"<tbody>{''.join(body_tr_list)}</tbody>"
            f"</table>"
            f"</div>"
        )
        st.markdown(att_table_html, unsafe_allow_html=True)

    elif active_sub == "upload" and can_upload_att:
        st.markdown('<div class="att-lbl-bold-center">رفع وإدخال البصمة</div>', unsafe_allow_html=True)

        st.markdown(
            """
            <style>
                .att-upload-radio-center [data-testid="stRadio"] > label {
                    font-weight: 800 !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                }
                .att-upload-radio-center [role="radiogroup"] {
                    justify-content: center !important;
                    gap: 24px !important;
                }
                .att-upload-radio-center [role="radiogroup"] label p {
                    font-weight: 800 !important;
                    font-size: 14.5px !important;
                }
                /* إصلاح تكرار كلمة Upload داخل مربع رفع الملف في Streamlit وتنسيق الخط */
                [data-testid="stFileUploader"] button,
                [data-testid="stFileUploaderDropzone"] button,
                [data-testid="stFileUploader"] [data-testid="stBaseButton-secondary"] {
                    font-size: 0 !important;
                    line-height: 0 !important;
                    position: relative !important;
                }
                [data-testid="stFileUploader"] button::after,
                [data-testid="stFileUploaderDropzone"] button::after,
                [data-testid="stFileUploader"] [data-testid="stBaseButton-secondary"]::after {
                    content: "Upload" !important;
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    line-height: 1.2 !important;
                    display: inline-block !important;
                }
                [data-testid="stFileUploaderDropzone"] small,
                [data-testid="stFileUploaderDropzone"] span {
                    font-weight: 700 !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="att-upload-radio-center">', unsafe_allow_html=True)
        att_mode = st.radio(
            "طريقة إدخال البصمة",
            ["رفع ملف البصمة (Excel / CSV)", "إدخال يدوي"],
            horizontal=True,
            key="att_input_mode_radio",
            label_visibility="collapsed",
        )
        st.markdown("</div>", unsafe_allow_html=True)

        if att_mode == "رفع ملف البصمة (Excel / CSV)":
            st.markdown('<div class="att-lbl-bold-center">رفع ملف البصمة (Excel / CSV)</div>', unsafe_allow_html=True)

            sample_df = pd.DataFrame([
                {"employee_no": "1", "work_date": "2026-11-21", "check_in": "09:00", "check_out": "17:00"},
                {"employee_no": "2", "work_date": "2026-11-21", "check_in": "09:10", "check_out": "17:30"},
            ])
            sample_xl_buf = io.BytesIO()
            with pd.ExcelWriter(sample_xl_buf, engine="openpyxl") as writer:
                sample_df.to_excel(writer, index=False, sheet_name="Attendance")

            up_col_file, up_col_ex = st.columns([4.2, 1.4])
            with up_col_file:
                att_file = st.file_uploader(
                    "رفع ملف البصمة (Excel / CSV)",
                    type=["xlsx", "xls", "csv"],
                    key="att_excel_uploader",
                    label_visibility="collapsed",
                )
            with up_col_ex:
                st.write("")
                st.download_button(
                    "📄 مثال (Excel)",
                    data=sample_xl_buf.getvalue(),
                    file_name="attendance_example.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_att_example_xl_btn",
                    use_container_width=True,
                )

            if att_file is not None:
                if att_file.name.lower().endswith(".csv"):
                    df_att = pd.read_csv(att_file)
                else:
                    df_att = pd.read_excel(att_file)

                _render_centered_html_table(df_att.head(25).to_dict(orient="records"), list(df_att.columns))

                if st.button("معالجة وحفظ سجلات البصمة في قاعدة البيانات", type="primary", key="save_uploaded_att_btn"):
                    blocked_upload_dates: List[str] = []
                    for _, r in df_att.iterrows():
                        eno = str(r.get("employee_no") or "").strip()
                        emp = emp_by_no.get(eno)
                        w_dt = parse_date_safe(r.get("work_date"))
                        if emp and w_dt:
                            emp_lv_map = _get_leave_map_for_employee(emp, all_leaves)
                            if w_dt.weekday() == 4 or w_dt.isoformat() in emp_lv_map or w_dt.isoformat() in non_pay_holiday_map:
                                blocked_upload_dates.append(f"{eno} ({w_dt.strftime('%d/%m/%Y')})")

                    if blocked_upload_dates:
                        st.error(
                            f"🚫 ممنوع تسجيل بصمة في أيام الجمعة أو الإجازات؛ تم إيقاف الحفظ لوجود: {', '.join(blocked_upload_dates)}. يرجى حذف هذه الأيام من الملف ثم إعادة المحاولة."
                        )
                    else:
                        saved_cnt = 0
                        for _, r in df_att.iterrows():
                            eno = str(r.get("employee_no") or "").strip()
                            emp = emp_by_no.get(eno)
                            if not emp:
                                continue
                            w_dt = parse_date_safe(r.get("work_date"))
                            if not w_dt:
                                continue
                            s_start = str(emp.get("work_start_time") or "09:00:00")
                            s_end = str(emp.get("work_end_time") or "17:00:00")
                            cin_norm = _normalize_time_text(r.get("check_in"))
                            cout_norm = _normalize_time_text(r.get("check_out"))

                            eval_res = evaluate_attendance_record(
                                cin_norm or "",
                                cout_norm or "",
                                s_start,
                                s_end,
                                grace_late_minutes=grace_late,
                                grace_early_minutes=grace_early,
                                is_leave_day=False,
                                employee=emp,
                            )
                            upsert_record(
                                "attendance_logs",
                                {
                                    "employee_id": emp["id"],
                                    "work_date": w_dt.isoformat(),
                                    "check_in": cin_norm,
                                    "check_out": cout_norm,
                                    "scheduled_start": s_start,
                                    "scheduled_end": s_end,
                                    "late_minutes": eval_res["late_minutes"],
                                    "early_leave_minutes": eval_res["early_leave_minutes"],
                                    "overtime_minutes": eval_res["overtime_minutes"],
                                    "overtime_status": eval_res["overtime_status"],
                                },
                                on_conflict="employee_id,work_date",
                            )
                            saved_cnt += 1

                        write_audit_log(
                            "attendance_logs",
                            "upload_attendance",
                            "استيراد",
                            f"رفع ومعالجة {saved_cnt} سجل بصمة من الملف {att_file.name}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم حفظ ومعالجة {saved_cnt} سجل بصمة بنجاح.")
                        st.rerun()

        else:
            import json as _json_man

            mc1, mc2 = st.columns(2)
            with mc1:
                st.markdown('<div class="att-lbl-bold-center">الشهر</div>', unsafe_allow_html=True)
                man_ym = st.text_input("الشهر", value=cur_cycle_ym, key="man_att_ym", label_visibility="collapsed")
            with mc2:
                st.markdown('<div class="att-lbl-bold-center">اسم الموظف</div>', unsafe_allow_html=True)
                active_emp_list = [e for e in employees if (e.get("status") or "active") == "active"]
                man_emp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in active_emp_list}
                sel_man_emp_lbl = st.selectbox("اسم الموظف", list(man_emp_map.keys()), key="man_att_emp_sel", label_visibility="collapsed")

            man_emp = man_emp_map[sel_man_emp_lbl]
            man_emp_id = str(man_emp["id"])
            man_emp_all_ids = _emp_identifiers(man_emp)
            man_days = _get_cycle_dates_for_month(man_ym)
            man_leave_map = _get_leave_map_for_employee(man_emp, all_leaves)

            s_start = str(man_emp.get("work_start_time") or "09:00:00")
            s_end = str(man_emp.get("work_end_time") or "17:00:00")

            grid_seed = []
            blocked_reason_by_disp: Dict[str, str] = {}
            disp_to_date_obj: Dict[str, date] = {}
            man_rows_payload = []

            for d_obj in man_days:
                d_iso = d_obj.isoformat()
                d_disp = d_obj.strftime("%d/%m/%Y")
                disp_to_date_obj[d_disp] = d_obj
                is_fri = d_obj.weekday() == 4
                non_pay_hol_txt = non_pay_holiday_map.get(d_iso, "")
                lv_label = man_leave_map.get(d_iso, "")

                if is_fri:
                    blocked_reason_by_disp[d_disp] = "يوم جمعة"
                elif non_pay_hol_txt:
                    blocked_reason_by_disp[d_disp] = non_pay_hol_txt
                elif lv_label:
                    blocked_reason_by_disp[d_disp] = lv_label

                existing_rec: Dict[str, Any] = {}
                for cid in man_emp_all_ids:
                    if (cid, d_iso) in att_by_emp_date:
                        existing_rec = att_by_emp_date[(cid, d_iso)]
                        break

                has_rec = bool(existing_rec.get("check_in") or existing_rec.get("check_out"))
                bd = _compute_attendance_breakdown(existing_rec, man_emp, grace_late, grace_early) if has_rec else {
                    "late_in": 0,
                    "early_in": 0,
                    "early_out": 0,
                    "overtime_out": 0,
                }

                if is_fri:
                    status_col = "جمعة"
                elif non_pay_hol_txt:
                    status_col = non_pay_hol_txt
                elif lv_label:
                    status_col = lv_label
                else:
                    status_col = "—"

                cin_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_in") or "")[:5]
                cout_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_out") or "")[:5]

                if status_col == "جمعة" or status_col.startswith("إجازة رسمية"):
                    bg_c = "#fee2e2"
                    fg_c = "#991b1b"
                elif status_col.startswith("إجازة"):
                    bg_c = "#fef9c3"
                    fg_c = "#854d0e"
                else:
                    bg_c = "#ffffff"
                    fg_c = "#0f172a"

                grid_seed.append({
                    "إضافي الحضور والانصراف": bd["overtime_out"],
                    "انصراف مبكر": bd["early_out"],
                    "إضافي دخول": bd["early_in"],
                    "تأخير دخول": bd["late_in"],
                    "انصراف": cout_clean,
                    "دخول": cin_clean,
                    "الحالة / الإجازة": status_col,
                    "التاريخ": d_disp,
                })

                man_rows_payload.append({
                    "date_disp": d_disp,
                    "status": status_col,
                    "cin": cin_clean,
                    "cout": cout_clean,
                    "late": int(bd["late_in"]),
                    "ein": int(bd["early_in"]),
                    "eout": int(bd["early_out"]),
                    "ot": int(bd["overtime_out"]),
                    "blocked": d_disp in blocked_reason_by_disp,
                    "bg": bg_c,
                    "fg": fg_c,
                })

            man_cols_rtl = [
                "التاريخ",
                "الحالة / الإجازة",
                "دخول",
                "انصراف",
                "تأخير دخول",
                "إضافي دخول",
                "انصراف مبكر",
                "إضافي الحضور والانصراف",
            ]
            man_th_html = "".join(
                f"<th style='background:#dbeafe; color:#0f172a; font-weight:800; font-size:14px; padding:10px 8px; border:1px solid #cbd5e1; text-align:center; white-space:nowrap;'>{c}</th>"
                for c in man_cols_rtl
            )
            man_tr_html_list: List[str] = []
            for r_p in man_rows_payload:
                row_bg_style = f"background-color:{r_p['bg']}; color:{r_p['fg']}; font-weight:800;"
                dis_attr = " disabled" if r_p["blocked"] else ""
                cin_box = (
                    f"<input type='text' value='{r_p['cin']}' placeholder='09:00'{dis_attr} "
                    f"style='width:86px; padding:4px 6px; border:1.5px solid #94a3b8; border-radius:6px; "
                    f"font-family:Cairo,sans-serif; font-size:14px; font-weight:800; text-align:center; "
                    f"color:{'#94a3b8' if r_p['blocked'] else '#0f172a'}; background:{'#f1f5f9' if r_p['blocked'] else '#ffffff'};' />"
                )
                cout_box = (
                    f"<input type='text' value='{r_p['cout']}' placeholder='17:00'{dis_attr} "
                    f"style='width:86px; padding:4px 6px; border:1.5px solid #94a3b8; border-radius:6px; "
                    f"font-family:Cairo,sans-serif; font-size:14px; font-weight:800; text-align:center; "
                    f"color:{'#94a3b8' if r_p['blocked'] else '#0f172a'}; background:{'#f1f5f9' if r_p['blocked'] else '#ffffff'};' />"
                )
                tds = [
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['date_disp']}</td>",
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['status']}</td>",
                    f"<td style='{row_bg_style} padding:6px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{cin_box}</td>",
                    f"<td style='{row_bg_style} padding:6px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{cout_box}</td>",
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['late']}</td>",
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['ein']}</td>",
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['eout']}</td>",
                    f"<td style='{row_bg_style} padding:8px 8px; border:1px solid #e2e8f0; text-align:center; font-size:14px; white-space:nowrap;'>{r_p['ot']}</td>",
                ]
                man_tr_html_list.append(f"<tr>{''.join(tds)}</tr>")

            st.markdown(
                f"<div style='width:100%; overflow-x:auto; direction:rtl; margin:8px 0 12px 0;'>"
                f"<table style='width:100%; border-collapse:collapse; direction:rtl; font-family:Cairo,sans-serif; background:#ffffff; border-radius:8px; overflow:hidden;'>"
                f"<thead><tr>{man_th_html}</tr></thead>"
                f"<tbody>{''.join(man_tr_html_list)}</tbody>"
                f"</table>"
                f"</div>",
                unsafe_allow_html=True,
            )

            st.markdown('<div class="att-lbl-bold-center">لصق مواعيد عدة أيام (Copy / Paste)</div>', unsafe_allow_html=True)
            bulk_paste_box = st.text_area(
                "لصق مواعيد عدة أيام (Copy / Paste)",
                placeholder="مثال (سطر لكل يوم): 09:00\t17:00 أو 09:00,17:00",
                height=72,
                key=f"man_paste_area_{man_emp_id}_{man_ym}",
                label_visibility="collapsed",
            )

            _, mid_save_man_col, _ = st.columns([1.5, 2.0, 1.5])
            with mid_save_man_col:
                save_man_clicked = st.button("💾 حفظ بصمات الشهر اليدوية", type="primary", key="save_manual_att_btn", use_container_width=True)

            if save_man_clicked:
                rows_to_process = [
                    {
                        "date_disp": r_p["date_disp"],
                        "cin": r_p["cin"],
                        "cout": r_p["cout"],
                        "blocked": r_p["blocked"],
                        "status": r_p["status"],
                    }
                    for r_p in man_rows_payload
                ]

                if str(bulk_paste_box or "").strip():
                    pasted_lines = [ln.strip() for ln in str(bulk_paste_box).splitlines() if ln.strip()]
                    p_idx = 0
                    for r_item in rows_to_process:
                        if p_idx >= len(pasted_lines):
                            break
                        if r_item["blocked"]:
                            continue
                        parts = [
                            seg.strip()
                            for seg in pasted_lines[p_idx].replace(",", "\t").replace(";", "\t").split("\t")
                            if seg.strip()
                        ]
                        if len(parts) >= 1:
                            r_item["cin"] = parts[0][:5]
                        if len(parts) >= 2:
                            r_item["cout"] = parts[1][:5]
                        p_idx += 1

                blocked_hits: List[str] = []
                invalid_hits: List[str] = []
                valid_to_save: List[Dict[str, Any]] = []

                for row_item in rows_to_process:
                    d_disp = str(row_item.get("date_disp") or "").strip()
                    raw_cin = str(row_item.get("cin") or "").strip()
                    raw_cout = str(row_item.get("cout") or "").strip()
                    if not raw_cin and not raw_cout:
                        continue

                    if d_disp in blocked_reason_by_disp:
                        blocked_hits.append(f"{d_disp} ({blocked_reason_by_disp[d_disp]})")
                        continue

                    cin_norm = _normalize_time_text(raw_cin) if raw_cin else None
                    cout_norm = _normalize_time_text(raw_cout) if raw_cout else None

                    if (raw_cin and not cin_norm) or (raw_cout and not cout_norm):
                        invalid_hits.append(d_disp)
                        continue

                    w_dt = disp_to_date_obj.get(d_disp)
                    if not w_dt:
                        try:
                            w_dt = datetime.strptime(d_disp, "%d/%m/%Y").date()
                        except ValueError:
                            w_dt = parse_date_safe(d_disp)
                    if not w_dt:
                        continue

                    eval_res = evaluate_attendance_record(
                        cin_norm or "",
                        cout_norm or "",
                        s_start,
                        s_end,
                        grace_late_minutes=grace_late,
                        grace_early_minutes=grace_early,
                        is_leave_day=False,
                        employee=man_emp,
                    )
                    valid_to_save.append({
                        "employee_id": man_emp["id"],
                        "work_date": w_dt.isoformat(),
                        "check_in": cin_norm,
                        "check_out": cout_norm,
                        "scheduled_start": s_start,
                        "scheduled_end": s_end,
                        "late_minutes": eval_res["late_minutes"],
                        "early_leave_minutes": eval_res["early_leave_minutes"],
                        "overtime_minutes": eval_res["overtime_minutes"],
                        "overtime_status": eval_res["overtime_status"],
                    })

                if blocked_hits:
                    st.error(
                        f"🚫 ممنوع تسجيل بصمة في الأيام التالية وتم إيقاف الحفظ بالكامل ولم يسمع شيء في الشيتات:\n"
                        f"{' | '.join(blocked_hits)}\n"
                        f"يرجى مسح القيم المدخلة/الملصوقة في هذه الأيام ثم الضغط على حفظ بصمات الشهر اليدوية."
                    )
                elif invalid_hits:
                    st.error(
                        f"⚠️ صيغة وقت غير صحيحة وتم إيقاف الحفظ في التواريخ: {', '.join(invalid_hits)} — يرجى الكتابة بصيغة HH:MM مثل 09:00 و 17:00."
                    )
                else:
                    for rec_payload in valid_to_save:
                        upsert_record(
                            "attendance_logs",
                            rec_payload,
                            on_conflict="employee_id,work_date",
                        )

                    if valid_to_save:
                        write_audit_log(
                            "attendance_logs",
                            "manual_attendance",
                            "تعديل",
                            f"إدخال/تحديث {len(valid_to_save)} سجل بصمة يدوياً للموظف {man_emp.get('name_ar')} لشهر {man_ym}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم حفظ {len(valid_to_save)} سجل بصمة للموظف {man_emp.get('name_ar')} بنجاح.")
                        st.rerun()
                    else:
                        st.info("لم يتم إدخال مواعيد جديدة لحفظها.")

    elif active_sub == "ot" and can_view_ot_log:
        st.markdown('<div class="att-lbl-bold-center">سجل الوقت الإضافي</div>', unsafe_allow_html=True)
        ot_fc1, ot_fc2 = st.columns(2)
        with ot_fc1:
            st.markdown('<div class="att-lbl-bold-center">فلتر بالشهر</div>', unsafe_allow_html=True)
            ot_filter_ym = st.text_input("فلتر بالشهر", value=cur_cycle_ym, key="ot_f_ym", label_visibility="collapsed")
        with ot_fc2:
            st.markdown('<div class="att-lbl-bold-center">فلتر باسم الموظف</div>', unsafe_allow_html=True)
            ot_emp_opts = ["الكل"] + [
                f"{e.get('name_ar')} (#{e.get('employee_no')})"
                for e in employees
                if (e.get("status") or "active") == "active"
            ]
            sel_ot_emp = st.selectbox("فلتر باسم الموظف", ot_emp_opts, key="ot_f_emp", label_visibility="collapsed")

        ot_records = [a for a in attendance_logs if int(a.get("overtime_minutes") or 0) > 0]
        ot_rows = []
        ym_clean = ot_filter_ym.strip()[:7]
        for rec in ot_records:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            emp_lbl = f"{emp_o.get('name_ar', '')} (#{emp_o.get('employee_no', '')})"
            rec_ym = str(rec.get("work_date") or "")[:7]
            if ym_clean and ym_clean.lower() not in ("الكل", "all") and rec_ym != ym_clean:
                continue
            if sel_ot_emp != "الكل" and emp_lbl != sel_ot_emp:
                continue
            w_d = parse_date_safe(rec.get("work_date"))
            ot_rows.append({
                "الموظف": emp_o.get("name_ar", ""),
                "الشهر": rec_ym,
                "التاريخ": w_d.strftime("%d/%m/%Y") if w_d else str(rec.get("work_date") or "")[:10],
                "الانصراف": str(rec.get("check_out") or "")[:5],
                "نهاية الدوام": str(rec.get("scheduled_end") or "")[:5],
                "الوقت الإضافي (دقيقة)": rec.get("overtime_minutes"),
                "حالة الاعتماد": rec.get("overtime_status"),
            })

        if ot_rows:
            _render_centered_html_table(
                ot_rows,
                ["الموظف", "الشهر", "التاريخ", "الانصراف", "نهاية الدوام", "الوقت الإضافي (دقيقة)", "حالة الاعتماد"],
            )
        else:
            st.info("لا توجد سجلات وقت إضافي مطابقة للفلاتر المختارة.")

    elif active_sub == "my_pay":
        st.markdown('<div class="att-lbl-bold-center">شهر المرتب</div>', unsafe_allow_html=True)
        st.markdown('<div class="att-small-box-center">', unsafe_allow_html=True)
        my_pay_ym = st.text_input("شهر المرتب", value=cur_cycle_ym, key="my_pay_sheet_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        my_res = compute_employee_monthly_payroll(
            employee=current_user,
            payroll_month=my_pay_ym,
            shift=None,
            attendance_logs=attendance_logs,
            penalties_rewards=penalties_rewards,
            advances=advances,
            official_holidays=official_holidays,
            grace_late_minutes=grace_late,
            grace_early_minutes=grace_early,
            leave_requests=all_leaves,
        )

        emp_name_txt = my_res.get("name_ar") or current_user.get("name_ar") or "—"
        emp_job_txt = my_res.get("job_title") or current_user.get("job_title") or "موظف"
        emp_no_txt = my_res.get("employee_no") or current_user.get("employee_no") or "—"

        active_fa_my: Dict[str, float] = my_res.get("fixed_allowances") or {}
        fixed_rows_html = "".join(
            f"<tr><td>{fa_name}</td><td class='pay-plus'>+ {fa_amt:,.2f} ج</td></tr>"
            for fa_name, fa_amt in active_fa_my.items()
            if float(fa_amt or 0) > 0
        )

        pay_card_html = (
            "<style>"
            ".pay-card-box{background:#ffffff;border:1.5px solid #cbd5e1;border-radius:14px;padding:20px;margin-top:10px;box-shadow:0 4px 14px rgba(15,76,92,0.08);direction:rtl;font-family:'Cairo',sans-serif;}"
            ".pay-header-strip{background:linear-gradient(135deg,#0f4c5c 0%,#1c7285 100%);color:#ffffff;border-radius:10px;padding:12px 18px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px;}"
            ".pay-header-item{font-size:14.5px;font-weight:800;}"
            ".pay-items-table{width:100%;border-collapse:collapse;margin-bottom:0;border-radius:10px;overflow:hidden;border:1px solid #cbd5e1;}"
            ".pay-items-table th.pay-col-head{background:#dbeafe;color:#0f172a;font-weight:800;font-size:14.5px;padding:11px 12px;border:1px solid #cbd5e1;text-align:center;}"
            ".pay-items-table td{padding:10px 12px;border:1px solid #e2e8f0;font-size:14.5px;font-weight:700;text-align:center;color:#1e293b;background:#ffffff;}"
            ".pay-base-row th.pay-base-lbl{background:linear-gradient(135deg,#e0f2fe 0%,#bae6fd 100%);color:#0c4a6e;font-weight:800;font-size:15px;padding:11px 12px;border:1px solid #7dd3fc;border-bottom:2px solid #0284c7;text-align:center;}"
            ".pay-base-row th.pay-base-val{background:linear-gradient(135deg,#fef3c7 0%,#fde68a 100%);color:#78350f;font-weight:800;font-size:15px;padding:11px 12px;border:1px solid #fcd34d;border-bottom:2px solid #d97706;text-align:center;}"
            ".pay-plus{color:#15803d;font-weight:800;}"
            ".pay-minus{color:#b91c1c;font-weight:800;}"
            ".pay-net-row td{background:linear-gradient(135deg,#dcfce7 0%,#bbf7d0 100%);color:#14532d;font-weight:800;font-size:15.5px;padding:12px 12px;border:1px solid #86efac;border-top:2px solid #16a34a;text-align:center;}"
            "</style>"
            "<div class='pay-card-box'>"
            "<div class='pay-header-strip'>"
            f"<div class='pay-header-item'>👤 الاسم: {emp_name_txt}</div>"
            f"<div class='pay-header-item'>💼 الوظيفة: {emp_job_txt}</div>"
            f"<div class='pay-header-item'>🔢 الرقم الوظيفي: {emp_no_txt}</div>"
            "</div>"
            "<table class='pay-items-table'>"
            "<thead>"
            "<tr class='pay-base-row'><th class='pay-base-lbl'>💰 المرتب الأساسي</th><th class='pay-base-val'>" + f"{my_res['base_salary']:,.2f} جنيه" + "</th></tr>"
            "<tr><th class='pay-col-head'>البند</th><th class='pay-col-head'>القيمة (جنيه)</th></tr>"
            "</thead>"
            "<tbody>"
            f"<tr><td>إجازات رسمية (+يوم)</td><td class='pay-plus'>+ {my_res['holiday_bonus']:,.2f} ج</td></tr>"
            f"<tr><td>المكافآت</td><td class='pay-plus'>+ {my_res['variable_rewards_total']:,.2f} ج</td></tr>"
            f"{fixed_rows_html}"
            f"<tr><td>إضافي الحضور والانصراف</td><td class='pay-plus'>+ {my_res['overtime_pay']:,.2f} ج</td></tr>"
            f"<tr><td>خصم السلف</td><td class='pay-minus'>- {my_res['advances_deduction']:,.2f} ج</td></tr>"
            f"<tr><td>خصم الجزاءات</td><td class='pay-minus'>- {my_res['penalties_deduction']:,.2f} ج</td></tr>"
            f"<tr><td>إجازة بالخصم</td><td class='pay-minus'>- {my_res['unpaid_leave_deduction']:,.2f} ج</td></tr>"
            f"<tr><td>خصم التأخير / الانصراف</td><td class='pay-minus'>- {my_res['late_deduction']:,.2f} ج</td></tr>"
            "<tr class='pay-net-row'><td>✅ المرتب الفعلي</td><td>" + f"{my_res['net_salary']:,.2f} جنيه" + "</td></tr>"
            "</tbody>"
            "</table>"
            "</div>"
        )
        st.markdown(pay_card_html, unsafe_allow_html=True)

    elif active_sub == "all_pay" and can_view_all_payroll_sheet:
        st.markdown('<div class="att-lbl-bold-center">شهر المرتب</div>', unsafe_allow_html=True)
        st.markdown('<div class="att-small-box-center">', unsafe_allow_html=True)
        pay_ym = st.text_input("شهر المرتب", value=cur_cycle_ym, key="pay_sheet_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        target_payroll_emps = [e for e in employees if (e.get("status") or "active") == "active"]

        computed_list = []
        for emp in target_payroll_emps:
            res = compute_employee_monthly_payroll(
                employee=emp,
                payroll_month=pay_ym,
                shift=None,
                attendance_logs=attendance_logs,
                penalties_rewards=penalties_rewards,
                advances=advances,
                official_holidays=official_holidays,
                grace_late_minutes=grace_late,
                grace_early_minutes=grace_early,
                leave_requests=all_leaves,
            )
            computed_list.append(res)

        if computed_list:
            pay_cols_rtl = [
                "الاسم",
                "الرقم الوظيفي",
                "المسمى",
                "المرتب الأساسي",
                "إجازات رسمية (+يوم)",
                "المكافآت",
                "مكافأة ثابتة",
                "إضافي الحضور والانصراف",
                "خصم السلف",
                "خصم الجزاءات",
                "إجازة بالخصم",
                "خصم التأخير/الانصراف",
                "المرتب الفعلي",
            ]
            sheet_rows = [
                {
                    "الاسم": r["name_ar"],
                    "الرقم الوظيفي": r["employee_no"],
                    "المسمى": r["job_title"],
                    "المرتب الأساسي": r["base_salary"],
                    "إجازات رسمية (+يوم)": r["holiday_bonus"],
                    "المكافآت": r["variable_rewards_total"],
                    "مكافأة ثابتة": r["fixed_allowances_total"],
                    "إضافي الحضور والانصراف": r["overtime_pay"],
                    "خصم السلف": r["advances_deduction"],
                    "خصم الجزاءات": r["penalties_deduction"],
                    "إجازة بالخصم": r["unpaid_leave_deduction"],
                    "خصم التأخير/الانصراف": r["late_deduction"],
                    "المرتب الفعلي": r["net_salary"],
                }
                for r in computed_list
            ]

            tot_base = round_half_up_2(sum(float(r["base_salary"] or 0) for r in computed_list))
            tot_hol = round_half_up_2(sum(float(r["holiday_bonus"] or 0) for r in computed_list))
            tot_var_rew = round_half_up_2(sum(float(r["variable_rewards_total"] or 0) for r in computed_list))
            tot_fixed_all = round_half_up_2(sum(float(r["fixed_allowances_total"] or 0) for r in computed_list))
            tot_rew = round_half_up_2(sum(float(r["rewards_total"] or 0) for r in computed_list))
            tot_ot = round_half_up_2(sum(float(r["overtime_pay"] or 0) for r in computed_list))
            tot_adv = round_half_up_2(sum(float(r["advances_deduction"] or 0) for r in computed_list))
            tot_pen = round_half_up_2(sum(float(r["penalties_deduction"] or 0) for r in computed_list))
            tot_unpaid_lv = round_half_up_2(sum(float(r["unpaid_leave_deduction"] or 0) for r in computed_list))
            tot_late = round_half_up_2(sum(float(r["late_deduction"] or 0) for r in computed_list))
            tot_all_ded = round_half_up_2(tot_adv + tot_pen + tot_unpaid_lv + tot_late)
            tot_net = round_half_up_2(sum(float(r["net_salary"] or 0) for r in computed_list))

            total_row_dict = {
                "الاسم": "الإجمالي العام",
                "الرقم الوظيفي": "—",
                "المسمى": f"عدد: {len(computed_list)}",
                "المرتب الأساسي": tot_base,
                "إجازات رسمية (+يوم)": tot_hol,
                "المكافآت": tot_var_rew,
                "مكافأة ثابتة": tot_fixed_all,
                "إضافي الحضور والانصراف": tot_ot,
                "خصم السلف": tot_adv,
                "خصم الجزاءات": tot_pen,
                "إجازة بالخصم": tot_unpaid_lv,
                "خصم التأخير/الانصراف": tot_late,
                "المرتب الفعلي": tot_net,
            }

            _render_centered_html_table(sheet_rows + [total_row_dict], pay_cols_rtl)

            st.markdown('<div class="att-lbl-bold-center">ملخص الإجماليات النهائية للشيت</div>', unsafe_allow_html=True)
            g1, g2, g3, g4, g5, g6 = st.columns(6)
            g1.metric("إجمالي المرتبات الأساسية", f"{tot_base:,.2f} ج")
            g2.metric("إجمالي المكافآت", f"{tot_rew:,.2f} ج")
            g3.metric("إضافي الحضور والانصراف", f"{tot_ot:,.2f} ج")
            g4.metric("إجمالي الخصومات", f"{tot_all_ded:,.2f} ج")
            g5.metric("إجازة بالخصم", f"{tot_unpaid_lv:,.2f} ج")
            g6.metric("إجمالي المرتبات الفعلية", f"{tot_net:,.2f} ج")

            excel_buf = io.BytesIO()
            with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
                pd.DataFrame(sheet_rows + [total_row_dict]).to_excel(writer, index=False, sheet_name="Payroll")
            st.download_button(
                "📥 تحميل شيت المرتبات Excel",
                data=excel_buf.getvalue(),
                file_name=f"payroll_{pay_ym}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

            if (perms.get("manage_payroll") or user_role in ("hr", "general_manager")) and st.button(
                "🔒 حفظ وأرشفة مسير الشهر في الأرشيف", type="primary"
            ):
                for r in computed_list:
                    upsert_record(
                        "payroll_runs",
                        {
                            "payroll_month": pay_ym[:7],
                            "employee_id": r["employee_id"],
                            "base_salary": r["base_salary"],
                            "holiday_bonus": r["holiday_bonus"],
                            "rewards_total": r["rewards_total"],
                            "overtime_pay": r["overtime_pay"],
                            "advances_deduction": r["advances_deduction"],
                            "penalties_deduction": round_half_up_2(float(r["penalties_deduction"] or 0) + float(r["unpaid_leave_deduction"] or 0)),
                            "late_deduction": r["late_deduction"],
                            "net_salary": r["net_salary"],
                            "is_closed": True,
                            "closed_by": user_id,
                            "closed_at": datetime.utcnow().isoformat() + "Z",
                        },
                        on_conflict="payroll_month,employee_id",
                    )
                write_audit_log(
                    "payroll_runs",
                    "close_monthly_payroll",
                    "أرشفة",
                    f"حفظ وأرشفة مسير مرتبات شهر {pay_ym}",
                    by_name=current_user.get("name_ar", ""),
                    by_user_id=user_id,
                )
                st.success(f"✅ تم حفظ وأرشفة مرتبات شهر {pay_ym} بنجاح.")
                st.rerun()

        st.markdown('<div class="att-lbl-bold-center">أرشيف الشهور السابقة المحفوظة</div>', unsafe_allow_html=True)
        if payroll_runs:
            months_avail = sorted({str(p.get("payroll_month")) for p in payroll_runs if p.get("payroll_month")}, reverse=True)
            sel_arch_ym = st.selectbox("اختر شهراً من الأرشيف", months_avail, key="arch_ym_sel")
            arch_filtered = [p for p in payroll_runs if str(p.get("payroll_month")) == sel_arch_ym]
            arch_cols_rtl = [
                "الموظف",
                "الأساسي",
                "إجازات رسمية",
                "مكافآت",
                "إضافي الحضور والانصراف",
                "سلف",
                "جزاءات وإجازات بالخصم",
                "تأخيرات",
                "المرتب الفعلي",
            ]
            arch_rows = [
                {
                    "الموظف": emp_by_id.get(str(p.get("employee_id") or ""), {}).get("name_ar", p.get("employee_id")),
                    "الأساسي": p.get("base_salary"),
                    "إجازات رسمية": p.get("holiday_bonus"),
                    "مكافآت": p.get("rewards_total"),
                    "إضافي الحضور والانصراف": p.get("overtime_pay"),
                    "سلف": p.get("advances_deduction"),
                    "جزاءات وإجازات بالخصم": p.get("penalties_deduction"),
                    "تأخيرات": p.get("late_deduction"),
                    "المرتب الفعلي": p.get("net_salary"),
                }
                for p in arch_filtered
            ]
            _render_centered_html_table(arch_rows, arch_cols_rtl)
# =====================================================================
# 6. التقارير المستقلة
# =====================================================================
def _shape_arabic_text_safe(text_val: Any) -> str:
    """تشكيل الحروف العربية وعكس اتجاهها للعرض السليم داخل PDF حتى بدون مكتبات خارجية."""
    s = str(text_val if text_val is not None else "—")
    if not s.strip():
        return "—"
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(s))
    except Exception:
        pass

    forms = {
        "ء": ("\uFE80", "\uFE80", "\uFE80", "\uFE80"),
        "آ": ("\uFE81", "\uFE82", "\uFE81", "\uFE82"),
        "أ": ("\uFE83", "\uFE84", "\uFE83", "\uFE84"),
        "ؤ": ("\uFE85", "\uFE86", "\uFE85", "\uFE86"),
        "إ": ("\uFE87", "\uFE88", "\uFE87", "\uFE88"),
        "ئ": ("\uFE89", "\uFE8A", "\uFE8B", "\uFE8C"),
        "ا": ("\uFE8D", "\uFE8E", "\uFE8D", "\uFE8E"),
        "ب": ("\uFE8F", "\uFE90", "\uFE91", "\uFE92"),
        "ة": ("\uFE93", "\uFE94", "\uFE93", "\uFE94"),
        "ت": ("\uFE95", "\uFE96", "\uFE97", "\uFE98"),
        "ث": ("\uFE99", "\uFE9A", "\uFE9B", "\uFE9C"),
        "ج": ("\uFE9D", "\uFE9E", "\uFE9F", "\uFEA0"),
        "ح": ("\uFEA1", "\uFEA2", "\uFEA3", "\uFEA4"),
        "خ": ("\uFEA5", "\uFEA6", "\uFEA7", "\uFEA8"),
        "د": ("\uFEA9", "\uFEAA", "\uFEA9", "\uFEAA"),
        "ذ": ("\uFEAB", "\uFEAC", "\uFEAB", "\uFEAC"),
        "ر": ("\uFEAD", "\uFEAE", "\uFEAD", "\uFEAE"),
        "ز": ("\uFEAF", "\uFEB0", "\uFEAF", "\uFEB0"),
        "س": ("\uFEB1", "\uFEB2", "\uFEB3", "\uFEB4"),
        "ش": ("\uFEB5", "\uFEB6", "\uFEB7", "\uFEB8"),
        "ص": ("\uFEB9", "\uFEBA", "\uFEBB", "\uFEBC"),
        "ض": ("\uFEBD", "\uFEBE", "\uFEBF", "\uFEC0"),
        "ط": ("\uFEC1", "\uFEC2", "\uFEC3", "\uFEC4"),
        "ظ": ("\uFEC5", "\uFEC6", "\uFEC7", "\uFEC8"),
        "ع": ("\uFEC9", "\uFECA", "\uFECB", "\uFECC"),
        "غ": ("\uFECD", "\uFECE", "\uFECF", "\uFED0"),
        "ف": ("\uFED1", "\uFED2", "\uFED3", "\uFED4"),
        "ق": ("\uFED5", "\uFED6", "\uFED7", "\uFED8"),
        "ك": ("\uFED9", "\uFEDA", "\uFEDB", "\uFEDC"),
        "ل": ("\uFEDD", "\uFEDE", "\uFEDF", "\uFEE0"),
        "م": ("\uFEE1", "\uFEE2", "\uFEE3", "\uFEE4"),
        "ن": ("\uFEE5", "\uFEE6", "\uFEE7", "\uFEE8"),
        "ه": ("\uFEE9", "\uFEEA", "\uFEEB", "\uFEEC"),
        "و": ("\uFEED", "\uFEEE", "\uFEED", "\uFEEE"),
        "ى": ("\uFEEF", "\uFEF0", "\uFEEF", "\uFEF0"),
        "ي": ("\uFEF1", "\uFEF2", "\uFEF3", "\uFEF4"),
    }
    non_join_next = set("ءآأؤإادذرزوةى")
    la_ligatures = {
        "آ": ("\uFEF5", "\uFEF6"),
        "أ": ("\uFEF7", "\uFEF8"),
        "إ": ("\uFEF9", "\uFEFA"),
        "ا": ("\uFEFB", "\uFEFC"),
    }

    has_ar = any("\u0600" <= ch <= "\u06FF" for ch in s)
    if not has_ar:
        return s

    merged: List[str] = []
    i = 0
    while i < len(s):
        if s[i] == "ل" and i + 1 < len(s) and s[i + 1] in la_ligatures:
            merged.append("LA_" + s[i + 1])
            i += 2
        else:
            merged.append(s[i])
            i += 1

    shaped_chars: List[str] = []
    for idx, tok in enumerate(merged):
        prev_tok = merged[idx - 1] if idx > 0 else ""
        next_tok = merged[idx + 1] if idx + 1 < len(merged) else ""

        prev_connects = False
        if prev_tok:
            if prev_tok.startswith("LA_"):
                prev_connects = False
            elif prev_tok in forms and prev_tok not in non_join_next:
                prev_connects = True

        next_connects = False
        if next_tok:
            if next_tok.startswith("LA_") or next_tok in forms:
                next_connects = True

        if tok.startswith("LA_"):
            alef_ch = tok[3:]
            iso_f, fin_f = la_ligatures[alef_ch]
            shaped_chars.append(fin_f if prev_connects else iso_f)
        elif tok in forms:
            iso_f, fin_f, ini_f, med_f = forms[tok]
            can_next = next_connects and (tok not in non_join_next)
            if prev_connects and can_next:
                shaped_chars.append(med_f)
            elif prev_connects:
                shaped_chars.append(fin_f)
            elif can_next:
                shaped_chars.append(ini_f)
            else:
                shaped_chars.append(iso_f)
        else:
            shaped_chars.append(tok)

    shaped_str = "".join(shaped_chars)
    runs: List[Tuple[bool, str]] = []
    for ch in shaped_str:
        is_ltr = ("0" <= ch <= "9") or ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ch in "/.-:#"
        if runs and runs[-1][0] == is_ltr:
            runs[-1] = (is_ltr, runs[-1][1] + ch)
        else:
            runs.append((is_ltr, ch))

    visual_parts: List[str] = []
    for is_ltr, seg in reversed(runs):
        visual_parts.append(seg if is_ltr else seg[::-1])
    return "".join(visual_parts)


def _find_arabic_ttf_paths() -> Tuple[Optional[str], Optional[str]]:
    try:
        candidates = [
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf"),
            ("/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf"),
            ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
            ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
            ("C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/tahomabd.ttf"),
        ]
        for reg_p, bold_p in candidates:
            if reg_p and os.path.exists(reg_p):
                b_out = bold_p if (bold_p and os.path.exists(bold_p)) else reg_p
                return reg_p, b_out
        for root_dir in ("/usr/share/fonts", "/usr/local/share/fonts"):
            if root_dir and os.path.exists(root_dir):
                for dirpath, _, filenames in os.walk(root_dir):
                    for fn in filenames:
                        low_fn = str(fn or "").lower()
                        if low_fn.endswith(".ttf") and any(k in low_fn for k in ("dejavu", "noto", "arabic", "free", "amiri", "cairo")):
                            full_p = os.path.join(dirpath, fn)
                            if os.path.exists(full_p):
                                return full_p, full_p
    except Exception:
        pass
    return None, None


def _build_single_report_pdf_bytes(
    org_name: str,
    report_title: str,
    ym_str: str,
    cols_rtl: List[str],
    rows_list: List[Dict[str, Any]],
    empty_msg: str,
) -> Optional[bytes]:
    """توليد ملف PDF لتقرير شهري واحد بجدول منسق."""
    reg_font_path, bold_font_path = _find_arabic_ttf_paths()

    if reg_font_path:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

            pdfmetrics.registerFont(TTFont("ArFont", reg_font_path))
            pdfmetrics.registerFont(TTFont("ArFontBold", bold_font_path or reg_font_path))

            buf = io.BytesIO()
            doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=28, leftMargin=28, topMargin=28, bottomMargin=28)
            story: List[Any] = []

            title_style = ParagraphStyle("ArTitle", fontName="ArFontBold", fontSize=15, leading=21, alignment=1, textColor=colors.HexColor("#0f4c5c"))
            sub_style = ParagraphStyle("ArSub", fontName="ArFontBold", fontSize=12, leading=18, alignment=1, textColor=colors.HexColor("#0f172a"))
            empty_style = ParagraphStyle("ArEmpty", fontName="ArFont", fontSize=10.5, leading=15, alignment=1, textColor=colors.HexColor("#475569"))

            story.append(Paragraph(_shape_arabic_text_safe(org_name), title_style))
            story.append(Spacer(1, 6))
            story.append(Paragraph(_shape_arabic_text_safe(f"{report_title} — شهر {ym_str}"), sub_style))
            story.append(Spacer(1, 12))

            if not rows_list:
                story.append(Paragraph(_shape_arabic_text_safe(empty_msg), empty_style))
            else:
                cols_visual = list(reversed(cols_rtl))
                tbl_rows = [[_shape_arabic_text_safe(c) for c in cols_visual]]
                for r in rows_list:
                    tbl_rows.append([_shape_arabic_text_safe(r.get(c, "—")) for c in cols_visual])
                col_w = [535.0 / len(cols_visual)] * len(cols_visual)
                t = Table(tbl_rows, colWidths=col_w, repeatRows=1)
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dbeafe")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("FONTNAME", (0, 0), (-1, 0), "ArFontBold"),
                    ("FONTSIZE", (0, 0), (-1, 0), 10.5),
                    ("FONTNAME", (0, 1), (-1, -1), "ArFont"),
                    ("FONTSIZE", (0, 1), (-1, -1), 10),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("GRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#cbd5e1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]))
                story.append(t)

            doc.build(story)
            return buf.getvalue()
        except Exception:
            pass

    def _pdf_safe_str(val: Any) -> str:
        s = str(val if val is not None else "—").strip()
        if not s:
            return "--"
        replacements = {
            "إجازة بالخصم": "Deduction Leave",
            "عارضة": "Casual Leave",
            "اعتيادي": "Regular Leave",
            "سنوي": "Annual Leave",
            "مرضي": "Sick Leave",
            "خصم كامل في نفس الشهر": "Single Month",
            "تقسيط على عدد الشهور": "Installments",
            "من ": "From ",
            " إلى ": " to ",
            " يوم": " Days",
            " دقيقة": " min",
            " ج": " EGP",
            "—": "--",
        }
        out_s = s
        for k_ar, v_en in replacements.items():
            out_s = out_s.replace(k_ar, v_en)
        clean_ascii = "".join(ch if (32 <= ord(ch) <= 126) else "*" for ch in out_s)
        return clean_ascii.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    p_ops: List[str] = [
        "0.059 0.298 0.361 rg",
        "36 775 523 36 re f",
        f"BT /F2 12 Tf 1 1 1 rg 52 789 Td ({_pdf_safe_str(report_title)} - Month {_pdf_safe_str(ym_str)}) Tj ET",
    ]
    cur_y = 740
    if not rows_list:
        p_ops.append("0.973 0.980 0.988 rg 0.796 0.835 0.882 RG 0.7 w")
        p_ops.append(f"36 {cur_y - 6} 523 20 re B")
        p_ops.append(f"BT /F1 9 Tf 0.278 0.333 0.412 rg 46 {cur_y} Td ({_pdf_safe_str(empty_msg)}) Tj ET")
    else:
        n_c = max(1, len(cols_rtl))
        col_width = 523.0 / n_c
        p_ops.append("0.859 0.918 0.996 rg 0.796 0.835 0.882 RG 0.7 w")
        p_ops.append(f"36 {cur_y - 6} 523 22 re B")
        for idx_c, c_lbl in enumerate(cols_rtl):
            x_cell = 36 + idx_c * col_width + 5
            p_ops.append(f"BT /F2 9 Tf 0.059 0.090 0.165 rg {x_cell:.1f} {cur_y} Td ({_pdf_safe_str(c_lbl)}) Tj ET")
        cur_y -= 22
        for r_idx, r_map in enumerate(rows_list):
            if cur_y < 60:
                break
            p_ops.append("0.973 0.980 0.988 rg" if r_idx % 2 == 1 else "1 1 1 rg")
            p_ops.append("0.886 0.910 0.941 RG 0.6 w")
            p_ops.append(f"36 {cur_y - 6} 523 20 re B")
            for idx_c, c_lbl in enumerate(cols_rtl):
                x_cell = 36 + idx_c * col_width + 5
                p_ops.append(f"BT /F1 8.5 Tf 0.059 0.090 0.165 rg {x_cell:.1f} {cur_y} Td ({_pdf_safe_str(r_map.get(c_lbl, '--'))}) Tj ET")
            cur_y -= 20

    nl = chr(10)
    s_bytes = nl.join(p_ops).encode("latin-1", "replace")
    objs_map: Dict[int, bytes] = {
        1: ("1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj" + nl).encode("ascii"),
        2: ("2 0 obj << /Type /Pages /Kids [5 0 R] /Count 1 >> endobj" + nl).encode("ascii"),
        3: ("3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj" + nl).encode("ascii"),
        4: ("4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj" + nl).encode("ascii"),
        5: ("5 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 6 0 R >> endobj" + nl).encode("ascii"),
        6: ("6 0 obj << /Length " + str(len(s_bytes)) + " >> stream" + nl).encode("ascii") + s_bytes + (nl + "endstream endobj" + nl).encode("ascii"),
    }
    out_buf = io.BytesIO()
    out_buf.write(("%PDF-1.4" + nl).encode("ascii"))
    offsets: Dict[int, int] = {}
    for oid in range(1, 7):
        offsets[oid] = out_buf.tell()
        out_buf.write(objs_map[oid])
    xref_pos = out_buf.tell()
    out_buf.write(("xref" + nl + "0 7" + nl).encode("ascii"))
    out_buf.write(("0000000000 65535 f " + nl).encode("ascii"))
    for oid in range(1, 7):
        out_buf.write((f"{offsets[oid]:010d} 00000 n " + nl).encode("ascii"))
    out_buf.write(("trailer << /Size 7 /Root 1 0 R >>" + nl + "startxref" + nl + str(xref_pos) + nl + "%%EOF" + nl).encode("ascii"))
    return out_buf.getvalue()


def _build_comprehensive_report_pdf_bytes(
    org_name: str,
    ym_str: str,
    employee_blocks: List[Dict[str, Any]],
) -> Optional[bytes]:
    """توليد ملف PDF شامل لموظف واحد أو لكل الموظفين (مع فاصل صفحة واضح بين الموظفين)."""
    if not employee_blocks:
        return None
    reg_font_path, bold_font_path = _find_arabic_ttf_paths()

    if reg_font_path:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

            pdfmetrics.registerFont(TTFont("ArFont", reg_font_path))
            pdfmetrics.registerFont(TTFont("ArFontBold", bold_font_path or reg_font_path))

            buf = io.BytesIO()
            doc = SimpleDocTemplate(
                buf,
                pagesize=A4,
                rightMargin=28,
                leftMargin=28,
                topMargin=28,
                bottomMargin=28,
            )
            story: List[Any] = []

            title_style = ParagraphStyle(
                "ArTitle",
                fontName="ArFontBold",
                fontSize=15,
                leading=21,
                alignment=1,
                textColor=colors.HexColor("#0f4c5c"),
            )
            sub_style = ParagraphStyle(
                "ArSub",
                fontName="ArFontBold",
                fontSize=11.5,
                leading=17,
                alignment=1,
                textColor=colors.HexColor("#0f172a"),
            )
            sec_style = ParagraphStyle(
                "ArSec",
                fontName="ArFontBold",
                fontSize=12.5,
                leading=18,
                alignment=1,
                textColor=colors.HexColor("#0f4c5c"),
            )
            empty_style = ParagraphStyle(
                "ArEmpty",
                fontName="ArFont",
                fontSize=10,
                leading=14,
                alignment=1,
                textColor=colors.HexColor("#475569"),
            )

            def _add_rtl_table(sec_title: str, cols_rtl: List[str], rows_list: List[Dict[str, Any]], empty_msg: str) -> None:
                story.append(Paragraph(_shape_arabic_text_safe(sec_title), sec_style))
                story.append(Spacer(1, 5))
                if not rows_list:
                    story.append(Paragraph(_shape_arabic_text_safe(empty_msg), empty_style))
                    story.append(Spacer(1, 10))
                    return

                cols_visual = list(reversed(cols_rtl))
                tbl_rows = [[_shape_arabic_text_safe(c) for c in cols_visual]]
                for r in rows_list:
                    tbl_rows.append([_shape_arabic_text_safe(r.get(c, "—")) for c in cols_visual])

                col_w = [535.0 / len(cols_visual)] * len(cols_visual)
                t = Table(tbl_rows, colWidths=col_w, repeatRows=1)
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dbeafe")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("FONTNAME", (0, 0), (-1, 0), "ArFontBold"),
                    ("FONTSIZE", (0, 0), (-1, 0), 10),
                    ("FONTNAME", (0, 1), (-1, -1), "ArFont"),
                    ("FONTSIZE", (0, 1), (-1, -1), 9.5),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("GRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#cbd5e1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]))
                story.append(t)
                story.append(Spacer(1, 11))

            for idx_b, blk in enumerate(employee_blocks):
                if idx_b > 0:
                    story.append(PageBreak())

                emp_o = blk.get("emp_obj") or {}
                emp_name = str(emp_o.get("name_ar") or "—").strip()
                emp_no = str(emp_o.get("employee_no") or "—").strip()
                emp_job = str(emp_o.get("job_title") or emp_o.get("role") or "—").strip()

                story.append(Paragraph(_shape_arabic_text_safe(org_name), title_style))
                story.append(Spacer(1, 5))
                story.append(Paragraph(_shape_arabic_text_safe(f"التقرير الشامل للموظف — شهر {ym_str}"), sub_style))
                story.append(Spacer(1, 7))

                meta_data = [[
                    _shape_arabic_text_safe(f"الوظيفة: {emp_job}"),
                    _shape_arabic_text_safe(f"الرقم الوظيفي: {emp_no}"),
                    _shape_arabic_text_safe(f"الاسم: {emp_name}"),
                ]]
                meta_tbl = Table(meta_data, colWidths=[175, 165, 195])
                meta_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#0f4c5c")),
                    ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
                    ("FONTNAME", (0, 0), (-1, -1), "ArFontBold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 10),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ]))
                story.append(meta_tbl)
                story.append(Spacer(1, 12))

                _add_rtl_table("الجزاءات", ["التاريخ", "القيمة", "السبب"], blk.get("pen_rows") or [], "لا توجد جزاءات للموظف في هذا الشهر.")
                _add_rtl_table("المكافآت", ["التاريخ", "القيمة", "السبب"], blk.get("rew_rows") or [], "لا توجد مكافآت للموظف في هذا الشهر.")
                _add_rtl_table("الإجازات", ["نوع الإجازة", "التاريخ", "المدة", "السبب"], blk.get("lv_rows") or [], "لا توجد إجازات للموظف في هذا الشهر.")
                _add_rtl_table("التأخيرات", ["التاريخ", "تأخير دخول", "انصراف مبكر", "الإجمالي"], blk.get("late_rows") or [], "لا توجد تأخيرات للموظف في هذا الشهر.")
                _add_rtl_table("السلف", ["نظام السداد", "القسط الشهري", "المتبقي", "بداية الخصم"], blk.get("adv_rows") or [], "لا توجد سلف للموظف في هذا الشهر.")

            doc.build(story)
            return buf.getvalue()
        except Exception:
            pass

    def _pdf_safe_str(val: Any) -> str:
        s = str(val if val is not None else "—").strip()
        if not s:
            return "--"
        replacements = {
            "إجازة بالخصم": "Deduction Leave",
            "عارضة": "Casual Leave",
            "اعتيادي": "Regular Leave",
            "سنوي": "Annual Leave",
            "مرضي": "Sick Leave",
            "خصم كامل في نفس الشهر": "Single Month",
            "تقسيط على عدد الشهور": "Installments",
            "من ": "From ",
            " إلى ": " to ",
            " يوم": " Days",
            " دقيقة": " min",
            " ج": " EGP",
            "—": "--",
        }
        out_s = s
        for k_ar, v_en in replacements.items():
            out_s = out_s.replace(k_ar, v_en)
        clean_ascii = "".join(ch if (32 <= ord(ch) <= 126) else "*" for ch in out_s)
        return clean_ascii.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    pages_ops: List[List[str]] = []
    for blk in employee_blocks:
        emp_o = blk.get("emp_obj") or {}
        emp_no = str(emp_o.get("employee_no") or "—").strip()
        emp_job = str(emp_o.get("job_title") or emp_o.get("role") or "—").strip()

        p_ops: List[str] = [
            "0.059 0.298 0.361 rg",
            "36 775 523 36 re f",
            "BT /F2 12 Tf 1 1 1 rg 52 789 Td (Osama Lab - Comprehensive Employee Report) Tj ET",
            "0.937 0.965 0.996 rg 0.059 0.298 0.361 RG 1 w",
            "36 740 523 28 re B",
            f"BT /F2 9.5 Tf 0.059 0.298 0.361 rg 46 751 Td (Month: {_pdf_safe_str(ym_str)}   |   Emp No: {_pdf_safe_str(emp_no)}   |   Job: {_pdf_safe_str(emp_job)}) Tj ET",
        ]
        cur_y = 716

        def _draw_vec_sec(sec_lbl: str, cols_list: List[str], rows_data: List[Dict[str, Any]], empty_txt: str) -> None:
            nonlocal cur_y
            p_ops.append(f"BT /F2 10 Tf 0.059 0.298 0.361 rg 36 {cur_y} Td ({_pdf_safe_str(sec_lbl)}) Tj ET")
            cur_y -= 16

            if not rows_data:
                p_ops.append("0.973 0.980 0.988 rg 0.796 0.835 0.882 RG 0.7 w")
                p_ops.append(f"36 {cur_y - 6} 523 18 re B")
                p_ops.append(f"BT /F1 8.5 Tf 0.278 0.333 0.412 rg 46 {cur_y - 1} Td ({_pdf_safe_str(empty_txt)}) Tj ET")
                cur_y -= 26
                return

            n_c = max(1, len(cols_list))
            col_width = 523.0 / n_c

            p_ops.append("0.859 0.918 0.996 rg 0.796 0.835 0.882 RG 0.7 w")
            p_ops.append(f"36 {cur_y - 6} 523 20 re B")
            for idx_c, c_lbl in enumerate(cols_list):
                x_cell = 36 + idx_c * col_width + 5
                p_ops.append(f"BT /F2 8.5 Tf 0.059 0.090 0.165 rg {x_cell:.1f} {cur_y} Td ({_pdf_safe_str(c_lbl)}) Tj ET")
            cur_y -= 20

            for r_idx, r_map in enumerate(rows_data):
                p_ops.append("0.973 0.980 0.988 rg" if r_idx % 2 == 1 else "1 1 1 rg")
                p_ops.append("0.886 0.910 0.941 RG 0.6 w")
                p_ops.append(f"36 {cur_y - 6} 523 18 re B")
                for idx_c, c_lbl in enumerate(cols_list):
                    x_cell = 36 + idx_c * col_width + 5
                    p_ops.append(f"BT /F1 8.5 Tf 0.059 0.090 0.165 rg {x_cell:.1f} {cur_y - 1} Td ({_pdf_safe_str(r_map.get(c_lbl, '--'))}) Tj ET")
                cur_y -= 18

            cur_y -= 10

        _draw_vec_sec("Penalties", ["Date", "Value", "Reason"], blk.get("pen_rows") or [], "No penalties in this month.")
        _draw_vec_sec("Rewards", ["Date", "Value", "Reason"], blk.get("rew_rows") or [], "No rewards in this month.")
        _draw_vec_sec("Leaves", ["Leave Type", "Date", "Duration", "Reason"], blk.get("lv_rows") or [], "No leaves in this month.")
        _draw_vec_sec("Delays", ["Date", "Late In", "Early Out", "Total"], blk.get("late_rows") or [], "No delays in this month.")
        _draw_vec_sec("Advances", ["Mode", "Installment", "Remaining", "Start"], blk.get("adv_rows") or [], "No advances in this month.")

        pages_ops.append(p_ops)

    nl = chr(10)
    num_pages = len(pages_ops)
    page_ids = [5 + i * 2 for i in range(num_pages)]
    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)

    objs_map: Dict[int, bytes] = {
        1: ("1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj" + nl).encode("ascii"),
        2: ("2 0 obj << /Type /Pages /Kids [" + kids_str + "] /Count " + str(num_pages) + " >> endobj" + nl).encode("ascii"),
        3: ("3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj" + nl).encode("ascii"),
        4: ("4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj" + nl).encode("ascii"),
    }

    for i, p_ops in enumerate(pages_ops):
        pid = 5 + i * 2
        cid = 6 + i * 2
        s_bytes = nl.join(p_ops).encode("latin-1", "replace")
        objs_map[pid] = (
            f"{pid} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {cid} 0 R >> endobj" + nl
        ).encode("ascii")
        objs_map[cid] = (
            f"{cid} 0 obj << /Length {len(s_bytes)} >> stream" + nl
        ).encode("ascii") + s_bytes + (nl + "endstream endobj" + nl).encode("ascii")

    max_id = 4 + num_pages * 2
    out_buf = io.BytesIO()
    out_buf.write(("%PDF-1.4" + nl).encode("ascii"))
    offsets: Dict[int, int] = {}
    for oid in range(1, max_id + 1):
        offsets[oid] = out_buf.tell()
        out_buf.write(objs_map[oid])

    xref_pos = out_buf.tell()
    out_buf.write(("xref" + nl + "0 " + str(max_id + 1) + nl).encode("ascii"))
    out_buf.write(("0000000000 65535 f " + nl).encode("ascii"))
    for oid in range(1, max_id + 1):
        out_buf.write((f"{offsets[oid]:010d} 00000 n " + nl).encode("ascii"))
    out_buf.write(
        ("trailer << /Size " + str(max_id + 1) + " /Root 1 0 R >>" + nl + "startxref" + nl + str(xref_pos) + nl + "%%EOF" + nl).encode("ascii")
    )
    return out_buf.getvalue()


def render_reports_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    kpi_evaluations: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in _emp_identifiers(e):
            emp_by_any[k] = e

    st.markdown(
        """
        <style>
            .rep-lbl-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .rep-sec-title {
                font-size: 17px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 14px 0 8px 0 !important;
            }
            .rep-emp-divider-banner {
                background: linear-gradient(135deg, #0f4c5c 0%, #1c7285 100%);
                color: #ffffff !important;
                font-size: 17px !important;
                font-weight: 800 !important;
                text-align: center !important;
                padding: 10px 16px;
                border-radius: 10px;
                margin: 22px 0 12px 0;
            }
            .rep-filters-wrap input,
            .rep-filters-wrap [data-baseweb="select"] > div,
            .rep-filters-wrap [data-baseweb="select"] span {
                text-align: center !important;
                justify-content: center !important;
                font-weight: 700 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    rep_types_list = [
        "تقرير الجزاءات الشهري",
        "تقرير المكافآت الشهري",
        "تقرير الإجازات الشهري",
        "تقرير السلف الشهري",
        "تقرير التأخيرات الشهري",
        "تقرير الإضافي الشهري",
        "تقرير شامل لموظف محدد",
    ]

    st.markdown('<div class="rep-filters-wrap">', unsafe_allow_html=True)
    peek_rep_type = st.session_state.get("main_rep_type_sel") or rep_types_list[0]
    is_emp_comprehensive = peek_rep_type == "تقرير شامل لموظف محدد"

    if is_emp_comprehensive:
        c_t, c_m, c_e = st.columns(3)
        with c_t:
            st.markdown('<div class="rep-lbl-center">اختر نوع التقرير</div>', unsafe_allow_html=True)
            rep_type = st.selectbox("اختر نوع التقرير", rep_types_list, key="main_rep_type_sel", label_visibility="collapsed")
        with c_m:
            st.markdown('<div class="rep-lbl-center">الشهر</div>', unsafe_allow_html=True)
            rep_ym = st.text_input("الشهر", value=get_payroll_cycle_key_for_date(date.today()), key="main_rep_ym_inp", label_visibility="collapsed")
        with c_e:
            active_emp_list = [e for e in employees if (e.get("status") or "active") == "active"]
            if not active_emp_list:
                active_emp_list = list(employees)
            emp_map: Dict[str, Any] = {"الكل": None}
            for e in active_emp_list:
                emp_map[f"{e.get('name_ar')} (#{e.get('employee_no')})"] = e
            st.markdown('<div class="rep-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
            sel_e = st.selectbox("اسم الموظف", list(emp_map.keys()), key="main_rep_emp_sel", label_visibility="collapsed")
    else:
        c_t, c_m = st.columns(2)
        with c_t:
            st.markdown('<div class="rep-lbl-center">اختر نوع التقرير</div>', unsafe_allow_html=True)
            rep_type = st.selectbox("اختر نوع التقرير", rep_types_list, key="main_rep_type_sel", label_visibility="collapsed")
        with c_m:
            st.markdown('<div class="rep-lbl-center">الشهر</div>', unsafe_allow_html=True)
            rep_ym = st.text_input("الشهر", value=get_payroll_cycle_key_for_date(date.today()), key="main_rep_ym_inp", label_visibility="collapsed")
        sel_e = None
        emp_map = {}
        active_emp_list = []

    st.markdown("</div>", unsafe_allow_html=True)

    ym_prefix = str(rep_ym or "").strip()[:7]

    def _build_pr_rows_for_filter(entry_kind: str, only_emp_ids: Optional[set] = None) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p in penalties_rewards:
            if (p.get("entry_type") or "").lower() != entry_kind:
                continue
            if ym_prefix and str(p.get("payroll_month") or p.get("issue_date") or "")[:7] != ym_prefix:
                continue
            eid_raw = str(p.get("employee_id") or "").strip()
            emp_obj = emp_by_id.get(eid_raw) or emp_by_any.get(eid_raw) or {}
            if only_emp_ids is not None:
                p_ids = _emp_identifiers(emp_obj) | ({eid_raw} if eid_raw else set())
                if not (p_ids & only_emp_ids):
                    continue
            d_iss = parse_date_safe(p.get("issue_date"))
            dt_disp = d_iss.strftime("%d/%m/%Y") if d_iss else str(p.get("issue_date") or "")[:10]
            reason_disp = p.get("reason") or p.get("title") or "—"
            out.append({
                "الموظف": emp_obj.get("name_ar") or "—",
                "التاريخ": dt_disp or "—",
                "القيمة": f"{float(p.get('calculated_amount') or 0):,.2f} ج",
                "السبب": reason_disp,
            })
        out.sort(key=lambda x: str(x.get("الموظف") or ""))
        return out

    def _build_leave_rows_for_filter(only_emp_ids: Optional[set] = None) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for lr in leave_requests:
            st_val = str(lr.get("status") or "").strip().lower()
            if st_val.startswith("rejected") or st_val.startswith("cancelled"):
                continue
            eid_raw = str(lr.get("employee_id") or "").strip()
            uid_raw = str(lr.get("employee_user_id") or "").strip()
            emp_obj = emp_by_id.get(eid_raw) or emp_by_any.get(eid_raw) or emp_by_any.get(uid_raw) or {}
            if only_emp_ids is not None:
                l_ids = _emp_identifiers(emp_obj) | {x for x in [eid_raw, uid_raw] if x}
                if not (l_ids & only_emp_ids):
                    continue
            s_d = parse_date_safe(lr.get("start_date"))
            e_d = parse_date_safe(lr.get("end_date"))
            if ym_prefix:
                s_ym = s_d.strftime("%Y-%m") if s_d else str(lr.get("start_date") or "")[:7]
                e_ym = e_d.strftime("%Y-%m") if e_d else str(lr.get("end_date") or "")[:7]
                if s_ym != ym_prefix and e_ym != ym_prefix:
                    continue
            dt_rng = (
                f"من {s_d.strftime('%d/%m/%Y') if s_d else str(lr.get('start_date') or '')[:10]} "
                f"إلى {e_d.strftime('%d/%m/%Y') if e_d else str(lr.get('end_date') or '')[:10]}"
            )
            t_name_txt = str(lr.get("type_name") or lr.get("type_code") or "إجازة").strip()
            reason_disp = str(lr.get("reason") or "—").strip() or "—"
            days_num = float(lr.get("days") or 0)
            days_str = f"{int(days_num) if days_num.is_integer() else days_num:g} يوم"
            out.append({
                "الموظف": lr.get("employee_name") or emp_obj.get("name_ar") or "—",
                "نوع الإجازة": t_name_txt,
                "التاريخ": dt_rng,
                "المدة": days_str,
                "القيمة": days_str,
                "السبب": reason_disp,
            })
        out.sort(key=lambda x: str(x.get("الموظف") or ""))
        return out

    def _build_monthly_advances_rows() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for adv in advances:
            st_a = str(adv.get("status") or "").strip().lower()
            if st_a in ("rejected", "cancelled", "cancelled_by_employee"):
                continue
            start_m = str(adv.get("start_payroll_month") or "").strip()[:7]
            cnt_m = max(1, int(adv.get("installments_count") or 1))
            end_m = _add_months_ym(start_m, cnt_m - 1) if start_m else ""
            if ym_prefix and start_m and end_m:
                if not (start_m <= ym_prefix <= end_m):
                    continue
            eid_raw = str(adv.get("employee_id") or "").strip()
            emp_obj = emp_by_id.get(eid_raw) or emp_by_any.get(eid_raw) or {}
            mode_ar = "خصم كامل في نفس الشهر" if adv.get("repayment_mode") == "single_month" else "تقسيط على عدد الشهور"
            inst_val = float(adv.get("monthly_installment") or adv.get("total_amount") or 0)
            rem_val = float(adv.get("remaining_amount") or 0)
            out.append({
                "الموظف": emp_obj.get("name_ar") or "—",
                "التاريخ": start_m or "—",
                "القيمة": f"{inst_val:,.2f} ج",
                "السبب": f"{mode_ar} — المتبقي: {rem_val:,.2f} ج",
            })
        out.sort(key=lambda x: str(x.get("الموظف") or ""))
        return out

    def _build_monthly_delays_rows() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for att in attendance_logs:
            w_d = parse_date_safe(att.get("work_date"))
            w_ym = w_d.strftime("%Y-%m") if w_d else str(att.get("work_date") or "")[:7]
            if ym_prefix and w_ym != ym_prefix:
                continue
            eid_raw = str(att.get("employee_id") or "").strip()
            emp_obj = emp_by_id.get(eid_raw) or emp_by_any.get(eid_raw) or {}
            bd = _compute_attendance_breakdown(att, emp_obj, 15, 5)
            late_in_m = int(bd.get("late_in") or 0)
            early_out_m = int(bd.get("early_out") or 0)
            tot_m = late_in_m + early_out_m
            if tot_m > 0:
                dt_txt = w_d.strftime("%d/%m/%Y") if w_d else str(att.get("work_date") or "")[:10]
                out.append({
                    "الموظف": emp_obj.get("name_ar") or "—",
                    "التاريخ": dt_txt or "—",
                    "القيمة": f"{tot_m} دقيقة",
                    "السبب": f"تأخير دخول: {late_in_m} د / انصراف مبكر: {early_out_m} د",
                })
        out.sort(key=lambda x: str(x.get("الموظف") or ""))
        return out

    def _build_monthly_overtime_rows() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for att in attendance_logs:
            w_d = parse_date_safe(att.get("work_date"))
            w_ym = w_d.strftime("%Y-%m") if w_d else str(att.get("work_date") or "")[:7]
            if ym_prefix and w_ym != ym_prefix:
                continue
            eid_raw = str(att.get("employee_id") or "").strip()
            emp_obj = emp_by_id.get(eid_raw) or emp_by_any.get(eid_raw) or {}
            bd = _compute_attendance_breakdown(att, emp_obj, 15, 5)
            ot_m = int(bd.get("overtime_out") or att.get("overtime_minutes") or 0)
            if ot_m > 0:
                dt_txt = w_d.strftime("%d/%m/%Y") if w_d else str(att.get("work_date") or "")[:10]
                out.append({
                    "الموظف": emp_obj.get("name_ar") or "—",
                    "التاريخ": dt_txt or "—",
                    "القيمة": f"{ot_m} دقيقة",
                    "السبب": "إضافي الحضور والانصراف",
                })
        out.sort(key=lambda x: str(x.get("الموظف") or ""))
        return out

    def _build_late_rows_for_employee(e_obj: Dict[str, Any], target_ids: set) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for att in attendance_logs:
            aid = str(att.get("employee_id") or "").strip()
            if aid not in target_ids:
                continue
            w_d = parse_date_safe(att.get("work_date"))
            w_ym = w_d.strftime("%Y-%m") if w_d else str(att.get("work_date") or "")[:7]
            if ym_prefix and w_ym != ym_prefix:
                continue
            bd = _compute_attendance_breakdown(att, e_obj, 15, 5)
            late_in_m = int(bd.get("late_in") or 0)
            early_out_m = int(bd.get("early_out") or 0)
            tot_m = late_in_m + early_out_m
            if tot_m > 0:
                dt_txt = w_d.strftime("%d/%m/%Y") if w_d else str(att.get("work_date") or "")[:10]
                out.append({
                    "التاريخ": dt_txt or "—",
                    "تأخير دخول": f"{late_in_m} دقيقة",
                    "انصراف مبكر": f"{early_out_m} دقيقة",
                    "الإجمالي": f"{tot_m} دقيقة",
                })
        return out

    def _build_adv_rows_for_employee(target_ids: set) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for adv in advances:
            aid = str(adv.get("employee_id") or "").strip()
            if aid not in target_ids:
                continue
            st_a = str(adv.get("status") or "").strip().lower()
            if st_a in ("rejected", "cancelled", "cancelled_by_employee"):
                continue
            start_m = str(adv.get("start_payroll_month") or "").strip()[:7]
            cnt_m = max(1, int(adv.get("installments_count") or 1))
            end_m = _add_months_ym(start_m, cnt_m - 1) if start_m else ""
            if ym_prefix and start_m and end_m:
                if not (start_m <= ym_prefix <= end_m):
                    continue
            mode_ar = "خصم كامل في نفس الشهر" if adv.get("repayment_mode") == "single_month" else "تقسيط على عدد الشهور"
            inst_val = float(adv.get("monthly_installment") or adv.get("total_amount") or 0)
            rem_val = float(adv.get("remaining_amount") or 0)
            out.append({
                "نظام السداد": mode_ar,
                "القسط الشهري": f"{inst_val:,.2f} ج",
                "المتبقي": f"{rem_val:,.2f} ج",
                "بداية الخصم": start_m or "—",
            })
        return out

    monthly_cols = ["الموظف", "التاريخ", "القيمة", "السبب"]

    def _render_single_monthly_report(r_title: str, rows_data: List[Dict[str, Any]], empty_txt: str, file_slug: str) -> None:
        if rows_data:
            _render_centered_html_table(rows_data, monthly_cols)
        else:
            st.info(empty_txt)

        st.write("")
        single_pdf = _build_single_report_pdf_bytes(
            org_name="معامل ا.د أسامة عبد المتعال منصور",
            report_title=r_title,
            ym_str=ym_prefix or get_payroll_cycle_key_for_date(date.today()),
            cols_rtl=monthly_cols,
            rows_list=rows_data,
            empty_msg=empty_txt,
        )
        _, pdf_mid_col, _ = st.columns([1.4, 2.2, 1.4])
        with pdf_mid_col:
            if single_pdf:
                st.download_button(
                    f"📄 تصدير {r_title} (Export PDF)",
                    data=single_pdf,
                    file_name=f"{file_slug}_{ym_prefix}.pdf",
                    mime="application/pdf",
                    type="primary",
                    use_container_width=True,
                    key=f"export_single_rep_pdf_{file_slug}_{ym_prefix}",
                )

    if rep_type == "تقرير الجزاءات الشهري":
        _render_single_monthly_report("تقرير الجزاءات الشهري", _build_pr_rows_for_filter("penalty", only_emp_ids=None), "لا توجد سجلات جزاءات في الشهر المحدد.", "penalties_report")

    elif rep_type == "تقرير المكافآت الشهري":
        _render_single_monthly_report("تقرير المكافآت الشهري", _build_pr_rows_for_filter("reward", only_emp_ids=None), "لا توجد سجلات مكافآت في الشهر المحدد.", "rewards_report")

    elif rep_type == "تقرير الإجازات الشهري":
        _render_single_monthly_report("تقرير الإجازات الشهري", _build_leave_rows_for_filter(only_emp_ids=None), "لا توجد سجلات إجازات في الشهر المحدد.", "leaves_report")

    elif rep_type == "تقرير السلف الشهري":
        _render_single_monthly_report("تقرير السلف الشهري", _build_monthly_advances_rows(), "لا توجد سجلات سلف في الشهر المحدد.", "advances_report")

    elif rep_type == "تقرير التأخيرات الشهري":
        _render_single_monthly_report("تقرير التأخيرات الشهري", _build_monthly_delays_rows(), "لا توجد سجلات تأخيرات في الشهر المحدد.", "delays_report")

    elif rep_type == "تقرير الإضافي الشهري":
        _render_single_monthly_report("تقرير الإضافي الشهري", _build_monthly_overtime_rows(), "لا توجد سجلات وقت إضافي في الشهر المحدد.", "overtime_report")

    else:
        selected_emps_to_show: List[Dict[str, Any]] = []
        if sel_e == "الكل":
            selected_emps_to_show = list(active_emp_list)
        elif sel_e and sel_e in emp_map and emp_map[sel_e] is not None:
            selected_emps_to_show = [emp_map[sel_e]]

        comp_pr_cols = ["التاريخ", "القيمة", "السبب"]
        comp_lv_cols = ["نوع الإجازة", "التاريخ", "المدة", "السبب"]
        comp_late_cols = ["التاريخ", "تأخير دخول", "انصراف مبكر", "الإجمالي"]
        comp_adv_cols = ["نظام السداد", "القسط الشهري", "المتبقي", "بداية الخصم"]

        all_pdf_blocks: List[Dict[str, Any]] = []

        for idx_emp, e_obj in enumerate(selected_emps_to_show):
            target_ids = _emp_identifiers(e_obj)
            if sel_e == "الكل":
                e_hdr = f"{e_obj.get('name_ar') or '—'} (#{e_obj.get('employee_no') or '—'})"
                st.markdown(f'<div class="rep-emp-divider-banner">{e_hdr}</div>', unsafe_allow_html=True)

            st.markdown('<div class="rep-sec-title">الجزاءات</div>', unsafe_allow_html=True)
            emp_pen_rows = _build_pr_rows_for_filter("penalty", only_emp_ids=target_ids)
            if emp_pen_rows:
                _render_centered_html_table(emp_pen_rows, comp_pr_cols)
            else:
                st.info("لا توجد جزاءات للموظف في هذا الشهر.")

            st.markdown('<div class="rep-sec-title">المكافآت</div>', unsafe_allow_html=True)
            emp_rew_rows = _build_pr_rows_for_filter("reward", only_emp_ids=target_ids)
            if emp_rew_rows:
                _render_centered_html_table(emp_rew_rows, comp_pr_cols)
            else:
                st.info("لا توجد مكافآت للموظف في هذا الشهر.")

            st.markdown('<div class="rep-sec-title">الإجازات</div>', unsafe_allow_html=True)
            emp_lv_rows = _build_leave_rows_for_filter(only_emp_ids=target_ids)
            if emp_lv_rows:
                _render_centered_html_table(emp_lv_rows, comp_lv_cols)
            else:
                st.info("لا توجد إجازات للموظف في هذا الشهر.")

            st.markdown('<div class="rep-sec-title">التأخيرات</div>', unsafe_allow_html=True)
            emp_late_rows = _build_late_rows_for_employee(e_obj, target_ids)
            if emp_late_rows:
                _render_centered_html_table(emp_late_rows, comp_late_cols)
            else:
                st.info("لا توجد تأخيرات للموظف في هذا الشهر.")

            st.markdown('<div class="rep-sec-title">السلف</div>', unsafe_allow_html=True)
            emp_adv_rows = _build_adv_rows_for_employee(target_ids)
            if emp_adv_rows:
                _render_centered_html_table(emp_adv_rows, comp_adv_cols)
            else:
                st.info("لا توجد سلف للموظف في هذا الشهر.")

            all_pdf_blocks.append({
                "emp_obj": e_obj,
                "pen_rows": emp_pen_rows,
                "rew_rows": emp_rew_rows,
                "lv_rows": emp_lv_rows,
                "late_rows": emp_late_rows,
                "adv_rows": emp_adv_rows,
            })

            if sel_e == "الكل" and idx_emp < len(selected_emps_to_show) - 1:
                st.divider()

        if all_pdf_blocks:
            st.write("")
            pdf_bytes = _build_comprehensive_report_pdf_bytes(
                org_name="معامل ا.د أسامة عبد المتعال منصور",
                ym_str=ym_prefix or get_payroll_cycle_key_for_date(date.today()),
                employee_blocks=all_pdf_blocks,
            )
            _, pdf_btn_mid, _ = st.columns([1.4, 2.2, 1.4])
            with pdf_btn_mid:
                if pdf_bytes:
                    file_tag_part = "all_employees" if sel_e == "الكل" else str((all_pdf_blocks[0]["emp_obj"].get("employee_no") or "emp")).strip()
                    st.download_button(
                        "📄 تصدير التقرير الشامل (Export PDF)",
                        data=pdf_bytes,
                        file_name=f"comprehensive_report_{file_tag_part}_{ym_prefix}.pdf",
                        mime="application/pdf",
                        type="primary",
                        use_container_width=True,
                        key=f"export_comp_rep_pdf_{file_tag_part}_{ym_prefix}",
                    )
                else:
                    st.warning("تعذر إنشاء ملف PDF؛ يرجى التأكد من إضافة reportlab و arabic-reshaper و python-bidi في requirements.txt.")

# =====================================================================
# 7. شاشة الـ KPIs (مرتبطة بـ kpi_module.py)
# =====================================================================
def render_kpis_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    kpi_evaluations: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
) -> None:
    _render_kpis_from_module(
        current_user=current_user,
        employees=employees,
        leave_requests=leave_requests,
        attendance_logs=attendance_logs,
        penalties_rewards=penalties_rewards,
        advances=advances,
        kpi_evaluations=kpi_evaluations,
        org_settings=org_settings,
    )


# =====================================================================
# 8. الموظفون والفروع والصلاحيات والإعدادات
# =====================================================================
def render_admin_and_staff(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    departments: List[Dict[str, Any]],
    shifts: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
    official_holidays: Optional[List[Dict[str, Any]]] = None,
    leave_types: Optional[List[Dict[str, Any]]] = None,
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").lower()
    holidays_list = official_holidays or []
    eff_org = get_effective_org_state(org_settings)
    fa_types_list = _get_fixed_allowance_types(eff_org)

    if not (perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "hr")):
        st.warning("هذا القسم مخصص للإدارة والموارد البشرية.")
        return

    admin_tab_defs: List[Tuple[str, str]] = [
        ("emp", "👤 الموظفون"),
        ("org", "🏢 الفروع"),
        ("perms", "🔐 الصلاحيات"),
        ("kpi_cfg", "🎯 KPIs"),
    ]
    active_admin_tab = _render_button_tabs(admin_tab_defs, "admin_staff_active_btn")

    if active_admin_tab == "emp":
        st.markdown(
            """
            <style>
                .emp-admin-lbl-bold-center {
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 8px 0 4px 0 !important;
                }
                .emp-admin-sec-center {
                    font-size: 17px !important;
                    font-weight: 800 !important;
                    color: #0f4c5c !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 12px 0 8px 0 !important;
                }
                .emp-admin-form-wrap input,
                .emp-admin-form-wrap textarea,
                .emp-admin-form-wrap [data-baseweb="select"] > div,
                .emp-admin-form-wrap [data-baseweb="select"] span,
                .emp-admin-form-wrap [data-testid="stDateInput"] input,
                .emp-admin-form-wrap [data-testid="stTimeInput"] input {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 700 !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        role_ar_map: Dict[str, str] = {
            "employee": "موظف",
            "senior": "سينيور",
            "manager": "مدير مباشر",
            "hr": "موظف الموارد البشرية",
            "general_manager": "المدير العام",
            "chairman": "رئيس مجلس الإدارة",
            "vice_chairman": "نائب رئيس مجلس الإدارة",
        }
        role_code_keys = list(role_ar_map.keys())

        st.markdown('<div class="emp-admin-sec-center">إضافة موظف جديد</div>', unsafe_allow_html=True)
        st.markdown('<div class="emp-admin-form-wrap">', unsafe_allow_html=True)

        dept_choices = {d.get("name", ""): d["id"] for d in departments}
        emp_ref_choices: Dict[str, Any] = {"لا يوجد": None}
        for e in employees:
            r_code = str(e.get("role") or "employee").strip().lower()
            r_ar_disp = role_ar_map.get(r_code, r_code)
            emp_ref_choices[f"{e.get('name_ar')} ({r_ar_disp})"] = e.get("team_user_id") or e.get("id")

        t_col1, t_col2, t_col3 = st.columns(3)
        with t_col1:
            st.markdown('<div class="emp-admin-lbl-bold-center">من الساعة</div>', unsafe_allow_html=True)
            add_w_start = st.time_input("من الساعة", value=time(9, 0), key="add_emp_work_start", label_visibility="collapsed")
        with t_col2:
            st.markdown('<div class="emp-admin-lbl-bold-center">إلى الساعة</div>', unsafe_allow_html=True)
            add_w_end = st.time_input("إلى الساعة", value=time(17, 0), key="add_emp_work_end", label_visibility="collapsed")
        add_hours_val = _calculate_work_hours(add_w_start, add_w_end)
        add_hours_str = f"{add_hours_val:g} ساعات" if add_hours_val != 1.0 else "ساعة واحدة"
        with t_col3:
            st.markdown('<div class="emp-admin-lbl-bold-center">عدد ساعات العمل</div>', unsafe_allow_html=True)
            st.text_input("عدد ساعات العمل", value=add_hours_str, disabled=True, key=f"add_emp_hours_box_{add_hours_val}", label_visibility="collapsed")

        sal_fa_col1, sal_fa_col2 = st.columns([1.2, 2.8])
        with sal_fa_col1:
            st.markdown('<div class="emp-admin-lbl-bold-center">المرتب الأساسي (جنيه)</div>', unsafe_allow_html=True)
            base_sal = st.number_input("المرتب الأساسي (جنيه)", min_value=0.0, value=5000.0, step=250.0, key="add_emp_base_sal", label_visibility="collapsed")
        with sal_fa_col2:
            st.markdown('<div class="emp-admin-lbl-bold-center">مكافآت ثابتة (اختر بنداً أو أكثر)</div>', unsafe_allow_html=True)
            selected_add_fa_names = st.multiselect(
                "مكافآت ثابتة (اختر بنداً أو أكثر)",
                fa_types_list,
                default=[],
                key="add_emp_fa_multiselect",
                label_visibility="collapsed",
            )

        add_fa_values: Dict[str, float] = {}
        if selected_add_fa_names:
            st.caption("أدخل قيمة كل مكافأة ثابتة مختارة بالجنيه (تُضاف تلقائياً للمرتب طالما أكبر من صفر):")
            fa_cols = st.columns(min(4, len(selected_add_fa_names)))
            for idx_fa, fa_lbl in enumerate(selected_add_fa_names):
                with fa_cols[idx_fa % len(fa_cols)]:
                    st.markdown(f'<div class="emp-admin-lbl-bold-center">{fa_lbl} (ج)</div>', unsafe_allow_html=True)
                    add_fa_values[fa_lbl] = float(
                        st.number_input(
                            f"{fa_lbl} (ج)",
                            min_value=0.0,
                            value=0.0,
                            step=50.0,
                            key=f"add_emp_fa_val_{fa_lbl}",
                            label_visibility="collapsed",
                        )
                    )

        with st.form("create_emp_form", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                st.markdown('<div class="emp-admin-lbl-bold-center">الرقم الوظيفي</div>', unsafe_allow_html=True)
                eno = st.text_input("الرقم الوظيفي", placeholder="مثال: 101", label_visibility="collapsed")
                st.markdown('<div class="emp-admin-lbl-bold-center">اسم الموظف</div>', unsafe_allow_html=True)
                name_ar = st.text_input("اسم الموظف", placeholder="الاسم الرباعي", label_visibility="collapsed")
                st.markdown('<div class="emp-admin-lbl-bold-center">المسمى الوظيفي</div>', unsafe_allow_html=True)
                job_title = st.selectbox("المسمى الوظيفي", EMPLOYEE_JOB_TITLES, label_visibility="collapsed")
            with c2:
                st.markdown('<div class="emp-admin-lbl-bold-center">تاريخ التعيين</div>', unsafe_allow_html=True)
                hire_dt = st.date_input("تاريخ التعيين", value=date.today(), label_visibility="collapsed")
                st.markdown('<div class="emp-admin-lbl-bold-center">الدور الوظيفي</div>', unsafe_allow_html=True)
                role_val = st.selectbox(
                    "الدور الوظيفي",
                    role_code_keys,
                    format_func=lambda r_k: role_ar_map.get(r_k, r_k),
                    label_visibility="collapsed",
                )
                st.markdown('<div class="emp-admin-lbl-bold-center">الفرع / الوحدة</div>', unsafe_allow_html=True)
                dept_lbl = st.selectbox("الفرع / الوحدة", ["—"] + list(dept_choices.keys()), label_visibility="collapsed")
            with c3:
                st.markdown('<div class="emp-admin-lbl-bold-center">رمز الدخول (PIN)</div>', unsafe_allow_html=True)
                pin_val = st.text_input("رمز الدخول (PIN)", value="1234", label_visibility="collapsed")
                st.markdown('<div class="emp-admin-lbl-bold-center">اسم المستخدم</div>', unsafe_allow_html=True)
                uname_val = st.text_input("اسم المستخدم", placeholder="أدخل اسم المستخدم", label_visibility="collapsed")
                st.markdown('<div class="emp-admin-lbl-bold-center">السينيور</div>', unsafe_allow_html=True)
                sen_lbl = st.selectbox("السينيور", list(emp_ref_choices.keys()), label_visibility="collapsed")

            _, mid_mgr_col, _ = st.columns([1.0, 1.4, 1.0])
            with mid_mgr_col:
                st.markdown('<div class="emp-admin-lbl-bold-center">المدير المباشر / مدير الفرع</div>', unsafe_allow_html=True)
                mgr_lbl = st.selectbox("المدير المباشر / مدير الفرع", list(emp_ref_choices.keys()), label_visibility="collapsed")

            st.write("")
            _, mid_add_emp_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_add_emp_col:
                sub_add_emp = st.form_submit_button("إضافة الموظف", type="primary", use_container_width=True)

            if sub_add_emp:
                if eno.strip() and name_ar.strip():
                    clean_fa_payload = {
                        k: round_half_up_2(float(v or 0))
                        for k, v in add_fa_values.items()
                        if float(v or 0) > 0
                    }
                    new_emp_payload: Dict[str, Any] = {
                        "employee_no": eno.strip(),
                        "name_ar": name_ar.strip(),
                        "job_title": str(job_title).strip(),
                        "role": role_val,
                        "department_id": dept_choices.get(dept_lbl),
                        "work_start_time": add_w_start.strftime("%H:%M:%S"),
                        "work_end_time": add_w_end.strftime("%H:%M:%S"),
                        "work_hours": float(add_hours_val),
                        "senior_id": emp_ref_choices.get(sen_lbl),
                        "direct_manager_id": emp_ref_choices.get(mgr_lbl),
                        "hire_date": hire_dt.isoformat(),
                        "base_salary": float(base_sal),
                        "fixed_allowances": clean_fa_payload,
                        "pin_code": pin_val.strip(),
                        "status": "active",
                        "created_by": user_id,
                    }
                    if uname_val.strip():
                        new_emp_payload["username"] = uname_val.strip()
                    try:
                        insert_record("employees", new_emp_payload)
                    except Exception:
                        new_emp_payload.pop("username", None)
                        insert_record("employees", new_emp_payload)
                    write_audit_log(
                        "employees",
                        "create_employee",
                        "إضافة",
                        f"إضافة الموظف {name_ar.strip()} ({eno.strip()}) — الدور: {role_ar_map.get(role_val, role_val)} — المسمى: {job_title}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تمت إضافة الموظف بنجاح.")
                    st.rerun()

        st.markdown('<div class="emp-admin-sec-center">تعديل بيانات الموظفين</div>', unsafe_allow_html=True)
        if employees:
            edit_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in employees}
            st.markdown('<div class="emp-admin-lbl-bold-center">اختر موظفاً للتعديل</div>', unsafe_allow_html=True)
            sel_edit = st.selectbox("اختر موظفاً للتعديل", list(edit_map.keys()), key="edit_emp_picker", label_visibility="collapsed")
            target_e = edit_map[sel_edit]

            default_start_t = _parse_time_safe(target_e.get("work_start_time"), time(9, 0))
            default_end_t = _parse_time_safe(target_e.get("work_end_time"), time(17, 0))

            et_col1, et_col2, et_col3 = st.columns(3)
            with et_col1:
                st.markdown('<div class="emp-admin-lbl-bold-center">من الساعة</div>', unsafe_allow_html=True)
                upd_w_start = st.time_input("من الساعة (تعديل)", value=default_start_t, key=f"upd_w_start_{target_e['id']}", label_visibility="collapsed")
            with et_col2:
                st.markdown('<div class="emp-admin-lbl-bold-center">إلى الساعة</div>', unsafe_allow_html=True)
                upd_w_end = st.time_input("إلى الساعة (تعديل)", value=default_end_t, key=f"upd_w_end_{target_e['id']}", label_visibility="collapsed")
            upd_hours_val = _calculate_work_hours(upd_w_start, upd_w_end)
            with et_col3:
                st.markdown('<div class="emp-admin-lbl-bold-center">عدد ساعات العمل</div>', unsafe_allow_html=True)
                st.text_input("عدد ساعات العمل", value=f"{upd_hours_val:g} ساعات", disabled=True, key=f"upd_emp_hours_{target_e['id']}_{upd_hours_val}", label_visibility="collapsed")

            existing_fa_map = extract_active_fixed_allowances(target_e)
            all_fa_options_edit = list(dict.fromkeys(fa_types_list + list(existing_fa_map.keys())))

            upd_sal_col, upd_fa_sel_col = st.columns([1.2, 2.8])
            with upd_sal_col:
                st.markdown('<div class="emp-admin-lbl-bold-center">المرتب الأساسي (جنيه)</div>', unsafe_allow_html=True)
                new_sal = st.number_input(
                    "المرتب الأساسي",
                    min_value=0.0,
                    value=float(target_e.get("base_salary") or 0),
                    step=250.0,
                    key=f"upd_emp_sal_{target_e['id']}",
                    label_visibility="collapsed",
                )
            with upd_fa_sel_col:
                st.markdown('<div class="emp-admin-lbl-bold-center">مكافآت ثابتة للموظف</div>', unsafe_allow_html=True)
                picked_upd_fa = st.multiselect(
                    "مكافآت ثابتة للموظف",
                    all_fa_options_edit,
                    default=list(existing_fa_map.keys()),
                    key=f"upd_emp_fa_sel_{target_e['id']}",
                    label_visibility="collapsed",
                )

            upd_fa_values: Dict[str, float] = {}
            if picked_upd_fa:
                u_fa_cols = st.columns(min(4, len(picked_upd_fa)))
                for idx_u, fa_lbl_u in enumerate(picked_upd_fa):
                    with u_fa_cols[idx_u % len(u_fa_cols)]:
                        st.markdown(f'<div class="emp-admin-lbl-bold-center">{fa_lbl_u} (ج)</div>', unsafe_allow_html=True)
                        def_val_u = float(existing_fa_map.get(fa_lbl_u) or 0.0)
                        upd_fa_values[fa_lbl_u] = float(
                            st.number_input(
                                f"{fa_lbl_u} (ج)",
                                min_value=0.0,
                                value=def_val_u,
                                step=50.0,
                                key=f"upd_emp_fa_val_{target_e['id']}_{fa_lbl_u}",
                                label_visibility="collapsed",
                            )
                        )

            cur_jt = str(target_e.get("job_title") or "").strip()
            jt_options_edit = list(dict.fromkeys(EMPLOYEE_JOB_TITLES + ([cur_jt] if cur_jt else [])))
            def_jt_idx = jt_options_edit.index(cur_jt) if cur_jt in jt_options_edit else 0

            with st.form("edit_emp_form"):
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الاسم</div>', unsafe_allow_html=True)
                    new_name = st.text_input("الاسم", value=target_e.get("name_ar") or "", label_visibility="collapsed")
                with ec2:
                    st.markdown('<div class="emp-admin-lbl-bold-center">المسمى الوظيفي</div>', unsafe_allow_html=True)
                    new_title = st.selectbox("المسمى الوظيفي", jt_options_edit, index=def_jt_idx, label_visibility="collapsed")
                with ec3:
                    st.markdown('<div class="emp-admin-lbl-bold-center">تاريخ التعيين</div>', unsafe_allow_html=True)
                    new_hire = st.date_input("تاريخ التعيين", value=parse_date_safe(target_e.get("hire_date")) or date.today(), label_visibility="collapsed")

                _, mid_st_col, _ = st.columns([1.0, 1.4, 1.0])
                with mid_st_col:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الحالة</div>', unsafe_allow_html=True)
                    new_status = st.selectbox("الحالة", ["active", "inactive"], index=0 if (target_e.get("status") or "active") == "active" else 1, label_visibility="collapsed")

                st.write("")
                _, mid_upd_emp_col, _ = st.columns([1.4, 2.2, 1.4])
                with mid_upd_emp_col:
                    sub_upd_emp = st.form_submit_button("حفظ التعديلات", type="primary", use_container_width=True)

                if sub_upd_emp:
                    clean_upd_fa = {
                        k: round_half_up_2(float(v or 0))
                        for k, v in upd_fa_values.items()
                        if float(v or 0) > 0
                    }
                    upd_payload: Dict[str, Any] = {
                        "name_ar": new_name.strip(),
                        "job_title": str(new_title).strip(),
                        "hire_date": new_hire.isoformat(),
                        "base_salary": float(new_sal),
                        "fixed_allowances": clean_upd_fa,
                        "status": new_status,
                        "work_start_time": upd_w_start.strftime("%H:%M:%S"),
                        "work_end_time": upd_w_end.strftime("%H:%M:%S"),
                        "work_hours": float(upd_hours_val),
                    }
                    update_record("employees", target_e["id"], upd_payload)
                    write_audit_log(
                        "employees",
                        "update_employee",
                        "تعديل",
                        f"تعديل بيانات الموظف {new_name.strip()}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حفظ تعديلات الموظف.")
                    st.rerun()

        st.markdown("</div>", unsafe_allow_html=True)

        st.dataframe(
            [
                {
                    "الحالة": e.get("status"),
                    "مكافآت ثابتة": "، ".join(f"{k}: {v:g}" for k, v in extract_active_fixed_allowances(e).items()) or "—",
                    "المرتب الأساسي": e.get("base_salary"),
                    "ساعات العمل": e.get("work_hours") if e.get("work_hours") is not None else _calculate_work_hours(
                        _parse_time_safe(e.get("work_start_time"), time(9, 0)),
                        _parse_time_safe(e.get("work_end_time"), time(17, 0)),
                    ),
                    "إلى الساعة": str(e.get("work_end_time") or "17:00")[:5],
                    "من الساعة": str(e.get("work_start_time") or "09:00")[:5],
                    "الدور": role_ar_map.get(str(e.get("role") or "").strip().lower(), e.get("role")),
                    "المسمى الوظيفي": e.get("job_title"),
                    "رقم": e.get("employee_no"),
                    "الاسم": e.get("name_ar"),
                }
                for e in employees
            ],
            use_container_width=True,
            hide_index=True,
        )

    elif active_admin_tab == "org":
        st.markdown(
            """
            <style>
                .org-sec-hdr-center {
                    font-size: 17px !important;
                    font-weight: 800 !important;
                    color: #0f4c5c !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 12px 0 10px 0 !important;
                }
                .org-lbl-bold-center {
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 8px 0 4px 0 !important;
                }
                .org-form-box input,
                .org-form-box [data-baseweb="select"] > div,
                .org-form-box [data-baseweb="select"] span {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 700 !important;
                }
                .org-tbl-wrap {
                    width: 100% !important;
                    overflow-x: auto !important;
                    direction: rtl !important;
                    margin: 12px 0 16px 0 !important;
                }
                .org-tbl {
                    width: 100% !important;
                    border-collapse: collapse !important;
                    direction: rtl !important;
                    font-family: 'Cairo', sans-serif !important;
                    background: #ffffff !important;
                    border-radius: 10px !important;
                    overflow: hidden !important;
                }
                .org-tbl th {
                    background: #dbeafe !important;
                    color: #0f172a !important;
                    font-weight: 800 !important;
                    font-size: 15px !important;
                    padding: 11px 10px !important;
                    border: 1px solid #cbd5e1 !important;
                    text-align: center !important;
                    white-space: nowrap !important;
                }
                .org-tbl td {
                    padding: 10px 10px !important;
                    border: 1px solid #e2e8f0 !important;
                    font-size: 14.5px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    white-space: nowrap !important;
                }
                .org-tbl tbody tr:nth-child(even) td {
                    background: #f8fafc !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="org-sec-hdr-center">إضافة فرع أو وحدة</div>', unsafe_allow_html=True)
        st.markdown('<div class="org-form-box">', unsafe_allow_html=True)
        with st.form("add_dept_form", clear_on_submit=True):
            dc1, dc2 = st.columns(2)
            with dc1:
                st.markdown('<div class="org-lbl-bold-center">كود الفرع</div>', unsafe_allow_html=True)
                d_code = st.text_input("كود الفرع", placeholder="مثال: BR-01", label_visibility="collapsed")
            with dc2:
                st.markdown('<div class="org-lbl-bold-center">اسم الفرع</div>', unsafe_allow_html=True)
                d_name = st.text_input("اسم الفرع", placeholder="مثال: فرع إمبابة", label_visibility="collapsed")

            st.write("")
            _, mid_add_dept_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_add_dept_col:
                add_dept_btn = st.form_submit_button("➕ إضافة فرع", type="primary", use_container_width=True)

            if add_dept_btn:
                if d_code.strip() and d_name.strip():
                    insert_record("departments", {"code": d_code.strip(), "name": d_name.strip(), "active": True})
                    write_audit_log(
                        "departments",
                        "create_department",
                        "إضافة",
                        f"إضافة فرع/وحدة: {d_name.strip()} ({d_code.strip()})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تمت إضافة الفرع بنجاح.")
                    st.rerun()
                else:
                    st.error("❌ يرجى إدخال كود الفرع واسم الفرع.")

        if departments:
            tr_depts = "".join(
                f"<tr><td>{d.get('name') or '—'}</td><td>{d.get('code') or '—'}</td></tr>"
                for d in departments
            )
            st.markdown(
                f"<div class='org-tbl-wrap'><table class='org-tbl'>"
                f"<thead><tr><th>الاسم</th><th>الكود</th></tr></thead>"
                f"<tbody>{tr_depts}</tbody>"
                f"</table></div>",
                unsafe_allow_html=True,
            )

            st.divider()
            st.markdown('<div class="org-sec-hdr-center">تعديل بيانات الفرع أو الوحدة</div>', unsafe_allow_html=True)
            dept_edit_map = {
                f"{d.get('name') or '—'} ({d.get('code') or '—'})": d
                for d in departments
                if d.get("id")
            }
            if dept_edit_map:
                _, mid_sel_d, _ = st.columns([1.0, 2.2, 1.0])
                with mid_sel_d:
                    st.markdown('<div class="org-lbl-bold-center">اختر الفرع للتعديل</div>', unsafe_allow_html=True)
                    sel_dept_lbl = st.selectbox(
                        "اختر الفرع للتعديل",
                        list(dept_edit_map.keys()),
                        key="edit_dept_picker",
                        label_visibility="collapsed",
                    )
                picked_dept = dept_edit_map[sel_dept_lbl]

                with st.form(f"edit_dept_form_{picked_dept['id']}"):
                    edc1, edc2 = st.columns(2)
                    with edc1:
                        st.markdown('<div class="org-lbl-bold-center">كود الفرع</div>', unsafe_allow_html=True)
                        upd_d_code = st.text_input("كود الفرع", value=str(picked_dept.get("code") or ""), label_visibility="collapsed")
                    with edc2:
                        st.markdown('<div class="org-lbl-bold-center">اسم الفرع</div>', unsafe_allow_html=True)
                        upd_d_name = st.text_input("اسم الفرع", value=str(picked_dept.get("name") or ""), label_visibility="collapsed")

                    st.write("")
                    _, mid_upd_d_col, _ = st.columns([1.4, 2.2, 1.4])
                    with mid_upd_d_col:
                        sub_upd_dept = st.form_submit_button("💾 حفظ تعديل الفرع", type="primary", use_container_width=True)

                    if sub_upd_dept:
                        if not upd_d_code.strip() or not upd_d_name.strip():
                            st.error("❌ يرجى إدخال كود الفرع واسم الفرع.")
                        else:
                            update_record("departments", picked_dept["id"], {
                                "code": upd_d_code.strip(),
                                "name": upd_d_name.strip(),
                            })
                            write_audit_log(
                                "departments",
                                "update_department",
                                "تعديل",
                                f"تعديل فرع/وحدة: {upd_d_name.strip()} ({upd_d_code.strip()})",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.success("✅ تم حفظ تعديل الفرع بنجاح.")
                            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_admin_tab == "perms":
        st.markdown(
            """
            <style>
                [data-testid="stIconMaterial"],
                span[data-testid="stIconMaterial"] {
                    font-family: 'Material Symbols Rounded', 'Material Icons', sans-serif !important;
                    font-weight: normal !important;
                    font-style: normal !important;
                    direction: ltr !important;
                }
                .perm-user-picker-wrap {
                    max-width: 460px !important;
                    margin: 4px auto 14px auto !important;
                }
                .perm-user-picker-wrap [data-baseweb="select"] > div,
                .perm-user-picker-wrap [data-baseweb="select"] span {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 800 !important;
                    font-size: 15px !important;
                }
                .perm-tree-wrap [data-testid="stExpander"] summary {
                    display: flex !important;
                    flex-direction: row !important;
                    align-items: center !important;
                    justify-content: flex-start !important;
                    gap: 12px !important;
                    padding: 10px 14px !important;
                    background-color: #f8fafc !important;
                }
                .perm-tree-wrap [data-testid="stExpander"] summary [data-testid="stIconMaterial"] {
                    margin-left: 10px !important;
                    margin-right: 0 !important;
                    flex-shrink: 0 !important;
                }
                .perm-tree-wrap [data-testid="stExpander"] summary p,
                .perm-tree-wrap [data-testid="stExpander"] summary span:not([data-testid="stIconMaterial"]),
                .perm-tree-wrap [data-testid="stExpander"] summary strong {
                    font-weight: 800 !important;
                    font-size: 16px !important;
                    color: #0f4c5c !important;
                    padding-right: 8px !important;
                    margin: 0 !important;
                }
                .perm-tree-wrap [data-testid="stCheckbox"] label p,
                .perm-tree-wrap [data-testid="stCheckbox"] label strong {
                    font-weight: 800 !important;
                    font-size: 14.5px !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        role_ar_names: Dict[str, str] = {
            "employee": "موظف",
            "senior": "سينيور",
            "manager": "مدير مباشر",
            "hr": "موظف الموارد البشرية",
            "general_manager": "المدير العام",
            "chairman": "رئيس مجلس الإدارة",
            "vice_chairman": "نائب رئيس مجلس الإدارة",
        }

        if employees:
            pmap = {
                f"{e.get('name_ar')} ({role_ar_names.get(str(e.get('role') or '').strip().lower(), e.get('role'))})": e
                for e in employees
            }
            st.markdown('<div class="perm-user-picker-wrap">', unsafe_allow_html=True)
            sel_p = st.selectbox("المستخدم", list(pmap.keys()), key="perm_emp_sel", label_visibility="collapsed")
            st.markdown("</div>", unsafe_allow_html=True)

            p_emp = pmap[sel_p]
            p_emp_id_str = str(p_emp.get("id") or "")
            p_emp_role = str(p_emp.get("role") or "employee").strip().lower()
            is_gm_target = p_emp_role == "general_manager"
            eff = get_effective_permissions(p_emp)
            raw_p_dict = p_emp.get("permissions") if isinstance(p_emp.get("permissions"), dict) else {}

            screen_tree: List[Dict[str, Any]] = [
                {
                    "main_key": "screen_dashboard",
                    "main_label": "📊 الداش بورد",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_leaves",
                    "main_label": "🗓️ الإجازات والأرصدة",
                    "default_main": True,
                    "subs": [
                        ("sub_leaves_create", "➕ تقديم طلب إجازة", True),
                        ("sub_leaves_log", "📋 سجل الإجازات", True),
                        ("sub_leaves_bal", "⚖️ الرصيد", True),
                        ("sub_leaves_all_bal", "⚖️ أرصدة الإجازات", bool(raw_p_dict.get("sub_leaves_all_bal", False))),
                    ],
                },
                {
                    "main_key": "screen_pr_adv",
                    "main_label": "💰 الجزاءات والمكافآت والسلف",
                    "default_main": True,
                    "subs": [
                        ("sub_pr_add", "➕ إنشاء الجزاءات والمكافآت", is_gm_target or p_emp_role in ("manager", "senior")),
                        ("sub_adv_req", "💳 طلب سلفة", True),
                        ("sub_pr_track", "📊 تتبع الجزاءات والمكافآت", True),
                        ("sub_adv_track", "📌 تتبع السلف", True),
                        ("sub_adv_settle", "🏦 سداد السلف", is_gm_target or p_emp_role == "hr"),
                    ],
                },
                {
                    "main_key": "screen_att_pay",
                    "main_label": "⏱️ البصمة والـ Payroll",
                    "default_main": True,
                    "subs": [
                        ("sub_att_sheet", "📋 شيت البصمة", True),
                        ("sub_att_upload", "📥 رفع البصمة", is_gm_target or p_emp_role == "hr" or bool(eff.get("manage_payroll"))),
                        ("sub_att_ot", "🕒 سجل الوقت الإضافي", is_gm_target or p_emp_role == "hr" or bool(eff.get("manage_payroll"))),
                        ("sub_pay_my", "💵 شيت المرتب", True),
                        ("sub_pay_all", "📊 شيت المرتبات", is_gm_target or p_emp_role in ("hr", "chairman")),
                    ],
                },
                {
                    "main_key": "screen_approvals",
                    "main_label": "🔔 الموافقات",
                    "default_main": True,
                    "subs": [
                        ("approve_leaves", "اعتماد الإجازات", bool(eff.get("approve_leaves"))),
                        ("approve_rewards", "إضافة/اعتماد المكافآت", bool(eff.get("approve_rewards"))),
                        ("approve_penalties", "إضافة/اعتماد الجزاءات", bool(eff.get("approve_penalties"))),
                        ("approve_advances", "اعتماد السلف", bool(eff.get("approve_advances"))),
                        ("approve_overtime", "اعتماد الوقت الإضافي", bool(eff.get("approve_overtime"))),
                        ("manage_payroll", "إدارة المرتبات (Payroll)", bool(eff.get("manage_payroll"))),
                    ],
                },
                {
                    "main_key": "screen_reports",
                    "main_label": "📑 التقارير",
                    "default_main": True,
                    "subs": [
                        ("view_all_reports", "عرض كل التقارير / المتابعة", bool(eff.get("view_all_reports"))),
                    ],
                },
                {
                    "main_key": "screen_regulations",
                    "main_label": "📜 اللوائح",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_complaints",
                    "main_label": "📩 الشكاوى والاقتراحات",
                    "default_main": True,
                    "subs": [
                        ("create_complaints", "🏥 تسجيل شكوى مريض", is_gm_target or bool(raw_p_dict.get("create_complaints"))),
                        ("sub_cmp_reply", "✍️ الرد على شكوى المريض", True),
                        ("sub_cmp_decision", "⚖️ قرار الشكوى", is_gm_target or p_emp_role in ("senior", "manager", "chairman")),
                        ("sub_cmp_log", "📋 سجل شكاوى المرضى", True),
                        ("sub_cmp_int_create", "💡 الاقتراحات والشكاوى الداخلية", not is_gm_target and p_emp_role != "chairman"),
                        ("sub_cmp_int_reply", "💬 الرد على الاقتراحات والشكاوى الداخلية", is_gm_target or p_emp_role in ("chairman", "vice_chairman")),
                        ("sub_cmp_int_log", "🗂️ سجل الاقتراحات والشكاوى الداخلية", True),
                    ],
                },
                {
                    "main_key": "screen_kpis",
                    "main_label": "🎯 الـ KPIs",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_profile",
                    "main_label": "🪪 البيانات الأساسية للموظف",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_admin",
                    "main_label": "👥 الإعدادات والصلاحيات",
                    "default_main": is_gm_target or p_emp_role == "hr",
                    "subs": [
                        ("sub_admin_emp", "👤 الموظفون", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_org", "🏢 الفروع", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_perms", "🔐 الصلاحيات", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_kpi_cfg", "🎯 KPIs", is_gm_target or p_emp_role == "hr"),
                    ],
                },
            ]

            st.markdown('<div class="perm-tree-wrap">', unsafe_allow_html=True)
            with st.form(f"edit_perms_tree_form_{p_emp_id_str}"):
                collected_perms: Dict[str, bool] = {}

                for grp in screen_tree:
                    m_key = grp["main_key"]
                    m_lbl = grp["main_label"]
                    m_def = bool(raw_p_dict[m_key]) if m_key in raw_p_dict else bool(grp["default_main"])
                    sub_list = grp["subs"]

                    if not sub_list:
                        collected_perms[m_key] = st.checkbox(
                            f"**{m_lbl}**",
                            value=m_def,
                            key=f"chk_{p_emp_id_str}_{m_key}",
                        )
                    else:
                        with st.expander(f"**{m_lbl}**", expanded=True):
                            all_checked = st.checkbox(
                                f"**تفعيل الشاشة بالكامل ({m_lbl})**",
                                value=m_def,
                                key=f"chk_all_{p_emp_id_str}_{m_key}",
                            )
                            collected_perms[m_key] = all_checked

                            s_cols = st.columns(min(3, len(sub_list)))
                            for idx_s, (s_key, s_lbl, s_def_fallback) in enumerate(sub_list):
                                cur_s_val = bool(raw_p_dict[s_key]) if s_key in raw_p_dict else bool(s_def_fallback)
                                with s_cols[idx_s % len(s_cols)]:
                                    collected_perms[s_key] = st.checkbox(
                                        s_lbl,
                                        value=cur_s_val,
                                        key=f"chk_{p_emp_id_str}_{s_key}",
                                    )

                st.divider()
                p_mon = st.checkbox(
                    "**وضع المتابعة فقط (بدون موافقات)**",
                    value=bool(eff.get("is_monitor_only", False)),
                    key=f"chk_{p_emp_id_str}_is_monitor_only",
                )

                st.write("")
                _, mid_save_p_col, _ = st.columns([1.4, 2.2, 1.4])
                with mid_save_p_col:
                    sub_save_perms = st.form_submit_button("💾 حفظ الصلاحيات", type="primary", use_container_width=True)

                if sub_save_perms:
                    final_perm_payload: Dict[str, Any] = dict(raw_p_dict)
                    final_perm_payload.update(collected_perms)
                    final_perm_payload["manage_settings"] = bool(
                        collected_perms.get("screen_admin") or eff.get("manage_settings", False)
                    )
                    final_perm_payload["is_monitor_only"] = bool(p_mon)

                    update_record("employees", p_emp["id"], {"permissions": final_perm_payload})
                    p_emp["permissions"] = final_perm_payload
                    write_audit_log(
                        "employees",
                        "update_permissions",
                        "صلاحيات",
                        f"تحديث صلاحيات الشاشات والعمليات للموظف {p_emp.get('name_ar')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حفظ الصلاحيات بنجاح.")
                    st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown(
            """
            <style>
                .cfg-sec-hdr-center {
                    font-size: 17px !important;
                    font-weight: 800 !important;
                    color: #0f4c5c !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 14px 0 10px 0 !important;
                }
                .cfg-lbl-bold-center {
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin: 8px 0 4px 0 !important;
                }
                .cfg-form-box input,
                .cfg-form-box textarea,
                .cfg-form-box [data-baseweb="select"] > div,
                .cfg-form-box [data-baseweb="select"] span,
                .cfg-form-box [data-testid="stDateInput"] input {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 700 !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">🌴 إدارة الإجازات</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)

        deduct_mode_labels: Dict[str, str] = {
            "annual": "يُخصم من الرصيد الاعتيادي",
            "casual": "يُخصم من الرصيد العارضة",
            "none": "بدون خصم",
            "deduction": "بخصم",
        }
        deduct_mode_keys = list(deduct_mode_labels.keys())

        with st.form("add_leave_type_admin_form", clear_on_submit=True):
            lt_c1, lt_c2 = st.columns(2)
            with lt_c1:
                st.markdown('<div class="cfg-lbl-bold-center">اسم الإجازة</div>', unsafe_allow_html=True)
                new_lt_name = st.text_input("اسم الإجازة", placeholder="اكتب اسم الإجازة", label_visibility="collapsed")
            with lt_c2:
                st.markdown('<div class="cfg-lbl-bold-center">خصم من رصيد</div>', unsafe_allow_html=True)
                new_lt_bal_field = st.selectbox(
                    "خصم من رصيد",
                    deduct_mode_keys,
                    format_func=lambda b_k: deduct_mode_labels.get(b_k, b_k),
                    label_visibility="collapsed",
                )

            new_lt_att = st.checkbox("تتطلب إرفاق مستند / تقرير", value=False)

            _, mid_add_lt_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_add_lt_col:
                sub_add_lt = st.form_submit_button("➕ إضافة نوع الإجازة", type="primary", use_container_width=True)

            if sub_add_lt:
                clean_lt_name = new_lt_name.strip()
                if not clean_lt_name:
                    st.error("❌ يرجى إدخال اسم الإجازة.")
                else:
                    if new_lt_bal_field == "deduction":
                        auto_code = f"deduction_{datetime.utcnow().strftime('%H%M%S')}"
                        is_ded = False
                        b_field_db = None
                    elif new_lt_bal_field in ("annual", "casual"):
                        auto_code = f"{new_lt_bal_field}_{datetime.utcnow().strftime('%H%M%S')}"
                        is_ded = True
                        b_field_db = new_lt_bal_field
                    else:
                        auto_code = f"custom_{datetime.utcnow().strftime('%H%M%S')}"
                        is_ded = False
                        b_field_db = None

                    insert_record("leave_types", {
                        "code": auto_code,
                        "name_ar": clean_lt_name,
                        "deducts": bool(is_ded),
                        "balance_field": b_field_db,
                        "requires_attachment": bool(new_lt_att),
                        "active": True,
                    })
                    write_audit_log(
                        "leave_types",
                        "create_leave_type",
                        "إضافة",
                        f"إضافة نوع إجازة: {clean_lt_name} ({deduct_mode_labels.get(new_lt_bal_field, '')})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success(f"✅ تمت إضافة ({clean_lt_name}) وتفعيلها في شاشة الإجازات.")
                    st.rerun()

        # عرض أنواع الإجازات المضافة مع إمكانية التعديل عليها
        all_lt_list: List[Dict[str, Any]] = list(leave_types or [])
        if all_lt_list:
            st.markdown('<div class="cfg-lbl-bold-center">تعديل أنواع الإجازات المضافة</div>', unsafe_allow_html=True)
            lt_edit_map = {
                f"{lt.get('name_ar') or '—'}": lt
                for lt in all_lt_list
                if str(lt.get("name_ar") or "").strip()
            }
            if lt_edit_map:
                sel_lt_edit_lbl = st.selectbox(
                    "اختر نوع الإجازة للتعديل",
                    list(lt_edit_map.keys()),
                    key="edit_leave_type_picker",
                    label_visibility="collapsed",
                )
                picked_lt = lt_edit_map[sel_lt_edit_lbl]

                cur_code_low = str(picked_lt.get("code") or "").strip().lower()
                cur_bf_low = str(picked_lt.get("balance_field") or "").strip().lower()
                if cur_code_low.startswith("deduction") or cur_code_low in ("unpaid", "salary_deduction", "without_pay", "خصم") or "بالخصم" in str(picked_lt.get("name_ar") or ""):
                    cur_mode_k = "deduction"
                elif cur_bf_low == "annual":
                    cur_mode_k = "annual"
                elif cur_bf_low == "casual":
                    cur_mode_k = "casual"
                else:
                    cur_mode_k = "none"

                with st.form(f"edit_leave_type_form_{picked_lt.get('id')}"):
                    elt_c1, elt_c2 = st.columns(2)
                    with elt_c1:
                        st.markdown('<div class="cfg-lbl-bold-center">اسم الإجازة</div>', unsafe_allow_html=True)
                        upd_lt_name = st.text_input("اسم الإجازة", value=str(picked_lt.get("name_ar") or ""), label_visibility="collapsed")
                    with elt_c2:
                        st.markdown('<div class="cfg-lbl-bold-center">خصم من رصيد</div>', unsafe_allow_html=True)
                        upd_lt_mode = st.selectbox(
                            "خصم من رصيد",
                            deduct_mode_keys,
                            index=deduct_mode_keys.index(cur_mode_k),
                            format_func=lambda b_k: deduct_mode_labels.get(b_k, b_k),
                            label_visibility="collapsed",
                        )

                    elt_opt1, elt_opt2 = st.columns(2)
                    with elt_opt1:
                        upd_lt_att = st.checkbox("تتطلب إرفاق مستند / تقرير", value=bool(picked_lt.get("requires_attachment", False)))
                    with elt_opt2:
                        upd_lt_active = st.checkbox("مفعّلة في شاشة الإجازات", value=bool(picked_lt.get("active", True)))

                    _, mid_upd_lt_col, _ = st.columns([1.4, 2.2, 1.4])
                    with mid_upd_lt_col:
                        sub_upd_lt = st.form_submit_button("💾 حفظ تعديل نوع الإجازة", type="primary", use_container_width=True)

                    if sub_upd_lt:
                        clean_upd_lt_name = upd_lt_name.strip()
                        if not clean_upd_lt_name:
                            st.error("❌ يرجى إدخال اسم الإجازة.")
                        else:
                            upd_payload_lt: Dict[str, Any] = {
                                "name_ar": clean_upd_lt_name,
                                "requires_attachment": bool(upd_lt_att),
                                "active": bool(upd_lt_active),
                            }
                            if upd_lt_mode == "deduction":
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None
                                if not cur_code_low.startswith("deduction"):
                                    upd_payload_lt["code"] = f"deduction_{picked_lt.get('id')}"
                            elif upd_lt_mode in ("annual", "casual"):
                                upd_payload_lt["deducts"] = True
                                upd_payload_lt["balance_field"] = upd_lt_mode
                                if cur_code_low.startswith("deduction"):
                                    upd_payload_lt["code"] = f"{upd_lt_mode}_{picked_lt.get('id')}"
                            else:
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None
                                if cur_code_low.startswith("deduction"):
                                    upd_payload_lt["code"] = f"custom_{picked_lt.get('id')}"

                            update_record("leave_types", picked_lt["id"], upd_payload_lt)
                            write_audit_log(
                                "leave_types",
                                "update_leave_type",
                                "تعديل",
                                f"تعديل نوع الإجازة: {clean_upd_lt_name}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.success("✅ تم حفظ تعديل نوع الإجازة بنجاح.")
                            st.rerun()

        st.markdown("</div>", unsafe_allow_html=True)

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">💎 إدارة المكافآت الثابتة</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)
        st.caption("البنود الحالية المتاحة في خانة المكافآت الثابتة: " + " ، ".join(f"`{t}`" for t in fa_types_list))
        with st.form("add_fixed_allowance_type_form", clear_on_submit=True):
            _, mid_fa_inp, _ = st.columns([1.0, 2.2, 1.0])
            with mid_fa_inp:
                st.markdown('<div class="cfg-lbl-bold-center">اسم البند</div>', unsafe_allow_html=True)
                new_fa_name = st.text_input("اسم البند", placeholder="مثال: تشجيع أو استكمال دراسة", label_visibility="collapsed")

            _, mid_fa_btn, _ = st.columns([1.4, 2.2, 1.4])
            with mid_fa_btn:
                add_fa_type_btn = st.form_submit_button("➕ إضافة بند", type="primary", use_container_width=True)

            if add_fa_type_btn:
                clean_fa = new_fa_name.strip()
                if clean_fa and clean_fa not in fa_types_list:
                    updated_fa_types = fa_types_list + [clean_fa]
                    save_org_settings_patch({"fixed_allowance_types": updated_fa_types})
                    st.success(f"✅ تمت إضافة بند المكافأة الثابتة ({clean_fa}).")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">🎉 إدارة الإجازات الرسمية</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)
        if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "hr"):
            st.markdown('<div class="cfg-lbl-bold-center">الإجازات الرسمية</div>', unsafe_allow_html=True)
            picked_eg_holiday = st.selectbox(
                "الإجازات الرسمية",
                EGYPT_OFFICIAL_HOLIDAYS,
                key="eg_holiday_preset_sel",
                label_visibility="collapsed",
            )
            default_h_name = "" if picked_eg_holiday == "إجازة رسمية أخرى (مخصصة)" else picked_eg_holiday

            h_d1, h_d2, h_d3 = st.columns(3)
            with h_d1:
                st.markdown('<div class="cfg-lbl-bold-center">من تاريخ</div>', unsafe_allow_html=True)
                h_start = st.date_input("من تاريخ", value=date.today(), key="hol_from_dt_inp", label_visibility="collapsed")
            with h_d2:
                st.markdown('<div class="cfg-lbl-bold-center">إلى تاريخ</div>', unsafe_allow_html=True)
                h_end = st.date_input("إلى تاريخ", value=date.today(), key="hol_to_dt_inp", label_visibility="collapsed")
            hol_days_cnt = int((h_end - h_start).days + 1) if (h_start and h_end and h_end >= h_start) else 0
            with h_d3:
                st.markdown('<div class="cfg-lbl-bold-center">عدد الأيام</div>', unsafe_allow_html=True)
                st.text_input("عدد الأيام", value=str(hol_days_cnt), disabled=True, key=f"hol_days_calc_{hol_days_cnt}", label_visibility="collapsed")

            with st.form("add_holiday_form", clear_on_submit=True):
                c1, c2 = st.columns([2.5, 1.5])
                with c1:
                    st.markdown('<div class="cfg-lbl-bold-center">اسم الإجازة الرسمية</div>', unsafe_allow_html=True)
                    h_name = st.text_input("اسم الإجازة الرسمية", value=default_h_name, placeholder="اكتب اسم الإجازة", label_visibility="collapsed")
                with c2:
                    st.write("")
                    add_day = st.checkbox("تُضاف للمرتبات (+يوم لكل يوم)", value=False)

                _, mid_hol_btn, _ = st.columns([1.4, 2.2, 1.4])
                with mid_hol_btn:
                    sub_add_hol = st.form_submit_button("➕ إضافة إجازة رسمية", type="primary", use_container_width=True)

                if sub_add_hol:
                    final_h_name = h_name.strip() or ("" if picked_eg_holiday == "إجازة رسمية أخرى (مخصصة)" else picked_eg_holiday)
                    if not final_h_name:
                        st.error("يرجى إدخال اسم الإجازة الرسمية.")
                    elif hol_days_cnt <= 0:
                        st.error("تاريخ النهاية يجب أن يكون مساوياً أو بعد تاريخ البداية.")
                    else:
                        insert_record("official_holidays", {
                            "holiday_date": h_start.isoformat(),
                            "start_date": h_start.isoformat(),
                            "end_date": h_end.isoformat(),
                            "days_count": int(hol_days_cnt),
                            "holiday_year": str(h_start.year),
                            "name_ar": final_h_name,
                            "add_day_to_payroll": bool(add_day),
                            "active": True,
                        })
                        st.success(f"✅ تمت إضافة ({final_h_name}) لمدة {hol_days_cnt} يوم.")
                        st.rerun()

        if holidays_list:
            for hol in holidays_list:
                s_p, e_p, d_cnt = _get_holiday_period_bounds(hol)
                date_rng_txt = (
                    f"من `{s_p.isoformat()}` إلى `{e_p.isoformat()}` (**{d_cnt} يوم**)"
                    if (s_p and e_p and s_p != e_p)
                    else f"`{str(hol.get('holiday_date') or s_p or '')[:10]}` (**{d_cnt} يوم**)"
                )
                with st.container(border=True):
                    c1, c2, c3 = st.columns([3.5, 1.8, 1])
                    c1.write(f"**{hol.get('name_ar')}** — {date_rng_txt}")
                    flag_val = bool(hol.get("add_day_to_payroll", False))
                    if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "hr"):
                        new_flag = c2.checkbox("إضافة يوم للمرتبات", value=flag_val, key=f"hol_chk_{hol['id']}")
                        if new_flag != flag_val:
                            update_record("official_holidays", hol["id"], {"add_day_to_payroll": new_flag})
                            st.rerun()
                        if c3.button("حذف", key=f"hol_del_{hol['id']}"):
                            delete_record("official_holidays", hol["id"])
                            st.rerun()
                    else:
                        c2.write("تُضاف للمرتبات: نعم" if flag_val else "تُضاف للمرتبات: لا")
        st.markdown("</div>", unsafe_allow_html=True)

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">⚙️ إعدادات النظام العامة</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)
        with st.form("org_settings_form"):
            oc1, oc2, oc3 = st.columns(3)
            with oc1:
                st.markdown('<div class="cfg-lbl-bold-center">اسم المؤسسة</div>', unsafe_allow_html=True)
                org_n = st.text_input("اسم المؤسسة", value=eff_org.get("org_name") or "معامل ا.د أسامة عبد المتعال منصور", label_visibility="collapsed")
            with oc2:
                st.markdown('<div class="cfg-lbl-bold-center">السنة الإدارية</div>', unsafe_allow_html=True)
                adm_y = st.text_input("السنة الإدارية", value=str(eff_org.get("admin_year") or "2026"), label_visibility="collapsed")
            with oc3:
                st.markdown('<div class="cfg-lbl-bold-center">الرصيد السنوي/الاعتيادي الافتراضي</div>', unsafe_allow_html=True)
                def_a = st.number_input("الرصيد السنوي/الاعتيادي الافتراضي", min_value=1, max_value=90, value=int(eff_org.get("default_annual") or 15), label_visibility="collapsed")

            oc4, oc5, oc6 = st.columns(3)
            with oc4:
                st.markdown('<div class="cfg-lbl-bold-center">رصيد العارضة الافتراضي</div>', unsafe_allow_html=True)
                def_c = st.number_input("رصيد العارضة الافتراضي", min_value=0, max_value=30, value=int(eff_org.get("default_casual") or 6), label_visibility="collapsed")
            with oc5:
                st.markdown('<div class="cfg-lbl-bold-center">سماح الحضور (دقائق)</div>', unsafe_allow_html=True)
                g_late = st.number_input("سماح الحضور (دقائق)", min_value=0, max_value=60, value=int(eff_org.get("grace_late_minutes") or 15), label_visibility="collapsed")
            with oc6:
                st.markdown('<div class="cfg-lbl-bold-center">سماح الانصراف (دقائق)</div>', unsafe_allow_html=True)
                g_early = st.number_input("سماح الانصراف (دقائق)", min_value=0, max_value=60, value=int(eff_org.get("grace_early_minutes") or 5), label_visibility="collapsed")

            st.write("")
            _, mid_org_btn, _ = st.columns([1.4, 2.2, 1.4])
            with mid_org_btn:
                sub_org_cfg = st.form_submit_button("💾 حفظ الإعدادات", type="primary", use_container_width=True)

            if sub_org_cfg:
                save_org_settings_patch({
                    "org_name": org_n.strip(),
                    "admin_year": adm_y.strip(),
                    "default_annual": int(def_a),
                    "default_casual": int(def_c),
                    "grace_late_minutes": int(g_late),
                    "grace_early_minutes": int(g_early),
                })
                st.success("✅ تم حفظ إعدادات النظام.")
                st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_admin_tab == "kpi_cfg":
        render_kpi_settings_tab(eff_org)
