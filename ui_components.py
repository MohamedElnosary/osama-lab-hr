from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple
import io
import pandas as pd
import streamlit as st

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
    "senior",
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
    st.markdown("### 🔔 صندوق الموافقات الموحّد")
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").lower()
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

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("إجمالي المنتظر", total_pending)
    m2.metric("الإجازات", len(bundle["leaves"]))
    m3.metric("الجزاءات والمكافآت", len(bundle["pr"]))
    m4.metric("السلف", len(bundle["advances"]))
    m5.metric("الوقت الإضافي", len(bundle["overtime"]))

    if total_pending == 0:
        st.success("لا توجد أي طلبات موافقة معلقة لحسابك حالياً.")
        return

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    if bundle["leaves"]:
        st.markdown("#### 🗓️ موافقات الإجازات")
        for lr in bundle["leaves"]:
            st_val = (lr.get("status") or "").strip().lower()
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()

            with st.container(border=True):
                backup_txt = f" | البديل: **{lr.get('backup_employee_name')}**" if lr.get("backup_employee_name") else ""
                stage_badge = {
                    "pending_backup": "موافقة الموظف البديل",
                    "pending_senior": "في انتظار موافقة السينيور",
                    "pending_manager": "في انتظار موافقة المدير المباشر",
                    "pending_gm": "في انتظار اعتماد المدير العام",
                }.get(st_val, st_val)
                st.write(
                    f"**{lr.get('employee_name')}** — {lr.get('type_name')} | "
                    f"من `{str(lr.get('start_date'))[:10]}` إلى `{str(lr.get('end_date'))[:10]}` "
                    f"(**{lr.get('days')} يوم**){backup_txt} | المرحلة: `{stage_badge}`"
                )
                if lr.get("reason"):
                    st.caption(f"السبب: {lr.get('reason')}")
                if lr.get("attachment_url"):
                    st.markdown(f"[📎 عرض التقرير المرفق]({lr.get('attachment_url')})")

                note_inp = st.text_input("ملاحظة الاعتماد/الرفض", key=f"unif_note_lr_{lr['id']}")
                col_a, col_r, _ = st.columns([1.4, 1.2, 4])

                with col_a:
                    app_btn_lbl = "✅ موافقة كبديل" if st_val == "pending_backup" else "✅ موافقة"
                    if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_lr_{lr['id']}"):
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

    if bundle["pr"]:
        st.markdown("#### ⚖️ موافقات الجزاءات والمكافآت")
        for pr in bundle["pr"]:
            emp_o = emp_by_id.get(str(pr.get("employee_id") or ""), {})
            kind_ar = "🔴 جزاء" if pr.get("entry_type") == "penalty" else "🟢 مكافأة"
            with st.container(border=True):
                st.write(
                    f"**{kind_ar}** — **{emp_o.get('name_ar', '')}** | "
                    f"القيمة: `{pr.get('value')}` ({'أيام' if pr.get('calc_mode') == 'days' else 'جنيه'}) "
                    f"= **{pr.get('calculated_amount')} ج** | شهر: `{pr.get('payroll_month')}`"
                )
                if pr.get("title") or pr.get("reason"):
                    st.caption(f"{pr.get('title') or ''} — {pr.get('reason') or ''}")
                ca, cr, _ = st.columns([1.2, 1.2, 4])
                with ca:
                    if st.button("✅ اعتماد", key=f"unif_app_pr_{pr['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_pr_{pr['id']}"):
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

    if bundle["advances"]:
        st.markdown("#### 💳 موافقات السلف")
        for adv in bundle["advances"]:
            emp_o = emp_by_id.get(str(adv.get("employee_id") or ""), {})
            st_val = (adv.get("status") or "").strip().lower()
            with st.container(border=True):
                mode_ar = (
                    "خصم كامل في نفس الشهر"
                    if adv.get("repayment_mode") == "single_month"
                    else f"تقسيط على {adv.get('installments_count')} شهر"
                )
                stage_adv_ar = "في انتظار موافقة المدير المباشر" if st_val == "pending" and user_role == "manager" else "في انتظار اعتماد المدير العام"
                st.write(
                    f"**{emp_o.get('name_ar', '')}** — الإجمالي: `{adv.get('total_amount')} ج` | "
                    f"النظام: `{mode_ar}` (قسط `{adv.get('monthly_installment')} ج`) | "
                    f"بداية الخصم: `{adv.get('start_payroll_month')}` | المرحلة: `{stage_adv_ar}`"
                )
                if adv.get("reason"):
                    st.caption(f"السبب: {adv.get('reason')}")
                ca, cr, _ = st.columns([1.4, 1.2, 4.4])
                with ca:
                    if st_val == "pending" and user_role == "manager":
                        if st.button("✅ موافقة مدير مباشر", key=f"unif_mgr_adv_{adv['id']}", type="primary"):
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
                        if st.button("✅ اعتماد مدير عام", key=f"unif_gm_adv_{adv['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}"):
                        update_record("advances", adv["id"], {"status": "rejected"})
                        st.rerun()

    if bundle["overtime"]:
        st.markdown("#### 🕒 موافقات الوقت الإضافي (سينيور -> مدير مباشر -> مدير عام)")
        for rec in bundle["overtime"]:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            st_ot = (rec.get("overtime_status") or "").strip().lower()
            has_mgr = bool(str(emp_o.get("direct_manager_id") or "").strip())

            stage_label_ar = {
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_ot, st_ot)

            with st.container(border=True):
                st.write(
                    f"**{emp_o.get('name_ar', '')}** — التاريخ: `{str(rec.get('work_date'))[:10]}` | "
                    f"الانصراف: `{str(rec.get('check_out') or '')[:5]}` (نهاية الدوام: `{str(rec.get('scheduled_end') or '')[:5]}`) | "
                    f"الوقت الإضافي: **`{rec.get('overtime_minutes')} دقيقة`** | المرحلة: `{stage_label_ar}`"
                )
                ca, cr, _ = st.columns([1.6, 1.2, 4.2])
                with ca:
                    if st_ot == "pending_senior":
                        if st.button("✅ موافقة سينيور", key=f"unif_ot_sen_{rec['id']}", type="primary"):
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
                        if st.button("✅ موافقة مدير مباشر", key=f"unif_ot_mgr_{rec['id']}", type="primary"):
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
                        if st.button("✅ اعتماد مدير عام", key=f"unif_ot_gm_{rec['id']}", type="primary"):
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
                    if st.button("❌ رفض الإضافي", key=f"unif_ot_rej_{rec['id']}"):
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
    st.markdown("### 🗓️ نظام الإجازات والأرصدة")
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
        tab_defs.append(("all_bal", "⚖️ أرصدة جميع الموظفين والتجديد"))

    active_sub = _render_button_tabs(tab_defs, "leaves_active_sub_btn")

    if active_sub == "create":
        st.session_state["show_leave_create_modal"] = True

    if st.session_state.get("show_leave_create_modal"):
        active_types = [lt for lt in leave_types if lt.get("active", True)]
        with st.container(border=True):
            m_head1, m_head2 = st.columns([4.5, 1.2])
            m_head1.markdown("#### ✍️ نافذة تقديم طلب إجازة (تُغلق تلقائياً بعد الإرسال)")
            if m_head2.button("✖ إغلاق", key="close_leave_modal_btn"):
                st.session_state["show_leave_create_modal"] = False
                st.session_state["leaves_active_sub_btn"] = "log"
                st.rerun()

            if not active_types:
                st.warning("لا توجد أنواع إجازات مفعّلة حالياً.")
            else:
                type_labels = {f"{lt.get('name_ar')} ({lt.get('code')})": lt for lt in active_types}
                selected_label = st.selectbox("نوع الإجازة", list(type_labels.keys()), key="leave_type_select")
                chosen_type = type_labels[selected_label]

                st.caption(
                    f"القواعد: تنبيه مسبق {chosen_type.get('notice_days', 0)} يوم / {chosen_type.get('notice_hours', 0)} ساعة | "
                    f"حد أقصى للطلب: {chosen_type.get('max_days_per_request') or 'مفتوح'} | "
                    f"حد أقصى شهري: {chosen_type.get('max_days_per_month') or 'مفتوح'} | "
                    f"تفعيل الرصيد بعد: {chosen_type.get('min_tenure_days', 30)} يوم من التعيين"
                )

                if "lr_start_date_input" not in st.session_state:
                    st.session_state["lr_start_date_input"] = date.today()
                if "lr_end_date_input" not in st.session_state:
                    st.session_state["lr_end_date_input"] = date.today()
                if "calculated_leave_days" not in st.session_state:
                    _sync_leave_days_state()

                d_col1, d_col2, d_col3 = st.columns(3)
                with d_col1:
                    start_dt = st.date_input(
                        "تاريخ البداية",
                        key="lr_start_date_input",
                        on_change=_sync_leave_days_state,
                    )
                with d_col2:
                    end_dt = st.date_input(
                        "تاريخ النهاية",
                        key="lr_end_date_input",
                        on_change=_sync_leave_days_state,
                    )

                _sync_leave_days_state()
                days_int = int(st.session_state.get("calculated_leave_days", 0))

                with d_col3:
                    st.text_input(
                        "عدد أيام الإجازة",
                        value=str(days_int),
                        disabled=True,
                        key=f"lr_days_box_{days_int}",
                    )

                backup_choices: Dict[str, Any] = {"بدون بديل (اختياري)": None}
                for e in employees:
                    if str(e.get("id")) == user_id:
                        continue
                    if (e.get("status") or "active") != "active":
                        continue
                    b_lbl = f"{e.get('name_ar')} (#{e.get('employee_no')})"
                    backup_choices[b_lbl] = e

                with st.form("submit_leave_form", clear_on_submit=False):
                    backup_lbl = st.selectbox("البديل", list(backup_choices.keys()), key="lr_backup_emp_box")
                    reason_val = st.text_area("السبب / ملاحظات", placeholder="اكتب السبب (مطلوب للإجازة المرضية أو التوضيح)")
                    uploaded_file = st.file_uploader(
                        "إرفاق تقرير / مستند (مطلوب للتقرير المرضي)",
                        type=["pdf", "jpg", "jpeg", "png"],
                    )

                    submitted = st.form_submit_button("إرسال طلب الإجازة", type="primary")
                    if submitted:
                        _sync_leave_days_state()
                        final_days = float(st.session_state.get("calculated_leave_days", 0))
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
                            st.success("✅ تم إرسال طلب الإجازة بنجاح وإغلاق نافذة الإدخال.")
                            st.rerun()

    if active_sub == "log":
        visible_requests = _filter_visible_leave_requests(current_user, employees, leave_requests)
        if visible_requests:
            enriched_rows = []
            for lr in visible_requests:
                branch_label = dept_names.get(str(lr.get("department_id") or ""), "بدون فرع")
                emp_label = lr.get("employee_name") or "غير محدد"
                type_label = lr.get("type_name") or lr.get("type_code") or "غير محدد"
                status_label = lr.get("status") or "—"
                s_p = parse_date_safe(lr.get("start_date"))
                e_p = parse_date_safe(lr.get("end_date"))
                enriched_rows.append({
                    "السبب": lr.get("reason") or "—",
                    "الحالة": status_label,
                    "الأيام": lr.get("days"),
                    "إلى": e_p.strftime("%d/%m/%Y") if e_p else str(lr.get("end_date") or "")[:10],
                    "من": s_p.strftime("%d/%m/%Y") if s_p else str(lr.get("start_date") or "")[:10],
                    "نوع الإجازة": type_label,
                    "البديل": lr.get("backup_employee_name") or "—",
                    "الفرع": branch_label,
                    "الموظف": emp_label,
                })

            f1, f2, f3, f4 = st.columns(4)
            emp_filter_opts = ["الكل"] + sorted({r["الموظف"] for r in enriched_rows})
            branch_filter_opts = ["الكل"] + sorted({r["الفرع"] for r in enriched_rows})
            type_filter_opts = ["الكل"] + sorted({r["نوع الإجازة"] for r in enriched_rows})
            status_filter_opts = ["الكل"] + sorted({r["الحالة"] for r in enriched_rows})

            sel_emp_f = f1.selectbox("فلتر باسم الموظف", emp_filter_opts, key="lf_emp")
            sel_branch_f = f2.selectbox("فلتر باسم الفرع", branch_filter_opts, key="lf_branch")
            sel_type_f = f3.selectbox("فلتر بنوع الإجازة", type_filter_opts, key="lf_type")
            sel_status_f = f4.selectbox("فلتر بالحالة", status_filter_opts, key="lf_status")

            filtered_table = [
                r for r in enriched_rows
                if (sel_emp_f == "الكل" or r["الموظف"] == sel_emp_f)
                and (sel_branch_f == "الكل" or r["الفرع"] == sel_branch_f)
                and (sel_type_f == "الكل" or r["نوع الإجازة"] == sel_type_f)
                and (sel_status_f == "الكل" or r["الحالة"] == sel_status_f)
            ]

            st.caption(f"عدد السجلات المعروضة: {len(filtered_table)} من {len(enriched_rows)}")
            if filtered_table:
                st.dataframe(filtered_table, use_container_width=True, hide_index=True)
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
        st.markdown("#### رصيد إجازاتي الحالي")
        h_dt_obj = parse_date_safe(current_user.get("hire_date"))
        st.caption(f"تاريخ التعيين: `{h_dt_obj.strftime('%d/%m/%Y') if h_dt_obj else 'غير محدد'}`")
        r1, r2, r3 = st.columns(3)
        r1.metric("الاعتيادي / السنوي المستحق", int(round(ann_total)))
        r2.metric("المستخدم من الاعتيادي / السنوي", int(round(ann_used)))
        r3.metric("المتبقي من الاعتيادي / السنوي", int(round(annual_rem)))

        c_r1, c_r2, c_r3 = st.columns(3)
        c_r1.metric("العارضة المستحق", int(round(cas_total)))
        c_r2.metric("المستخدم من العارضة", int(round(cas_used)))
        c_r3.metric("المتبقي من العارضة", int(round(casual_rem)))

    elif active_sub == "all_bal" and can_manage_all_balances:
        st.markdown("#### أرصدة جميع الموظفين، الاحتساب النسبي، وتجديد بداية السنة")
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        c_r1, c_r2 = st.columns([2, 2])
        with c_r1:
            is_reset_mode = st.checkbox("تفعيل وضع (تصفير/تجديد بداية السنة للجميع بالتساوي)", value=False)
        with c_r2:
            if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث/توليد أرصدة جميع الموظفين", type="primary"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=def_ann,
                            casual_base=def_cas,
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
                                "used_annual": 0 if is_reset_mode else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0 if is_reset_mode else float(existing_b.get("used_casual") or 0),
                            }
                            upsert_record("leave_balances", payload_b, on_conflict="id")
                        else:
                            insert_record("leave_balances", {
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0,
                                "used_casual": 0,
                            })
                    write_audit_log(
                        "leave_balances",
                        "sync_leave_balances",
                        "تحديث",
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} (وضع التجديد السنوي: {is_reset_mode})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث أرصدة الموظفين بنجاح.")
                    st.rerun()

        bal_rows = []
        for emp in employees:
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = int(round(float(b.get("annual") or 0)))
            ann_u = int(round(float(b.get("used_annual") or 0)))
            cas_t = int(round(float(b.get("casual") or 0)))
            cas_u = int(round(float(b.get("used_casual") or 0)))
            h_d = parse_date_safe(emp.get("hire_date"))
            bal_rows.append({
                "متبقي عارضة": cas_t - cas_u,
                "مستخدم عارضة": cas_u,
                "عارضة مستحق": cas_t,
                "متبقي": ann_t - ann_u,
                "مستخدم": ann_u,
                "اعتيادي/سنوي مستحق": ann_t,
                "تاريخ التعيين": h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "")[:10],
                "الرقم الوظيفي": emp.get("employee_no"),
                "الاسم": emp.get("name_ar"),
            })
        st.dataframe(bal_rows, use_container_width=True, hide_index=True)
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple
import io
import pandas as pd
import streamlit as st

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
    "senior",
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
    st.markdown("### 🔔 صندوق الموافقات الموحّد")
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").lower()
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

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("إجمالي المنتظر", total_pending)
    m2.metric("الإجازات", len(bundle["leaves"]))
    m3.metric("الجزاءات والمكافآت", len(bundle["pr"]))
    m4.metric("السلف", len(bundle["advances"]))
    m5.metric("الوقت الإضافي", len(bundle["overtime"]))

    if total_pending == 0:
        st.success("لا توجد أي طلبات موافقة معلقة لحسابك حالياً.")
        return

    bal_by_emp: Dict[str, Dict[str, Any]] = {}
    for b in leave_balances:
        if b.get("employee_id"):
            bal_by_emp[str(b["employee_id"])] = b
        if b.get("team_user_id"):
            bal_by_emp[str(b["team_user_id"])] = b

    if bundle["leaves"]:
        st.markdown("#### 🗓️ موافقات الإجازات")
        for lr in bundle["leaves"]:
            st_val = (lr.get("status") or "").strip().lower()
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            eff_mgr_id = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()

            with st.container(border=True):
                backup_txt = f" | البديل: **{lr.get('backup_employee_name')}**" if lr.get("backup_employee_name") else ""
                stage_badge = {
                    "pending_backup": "موافقة الموظف البديل",
                    "pending_senior": "في انتظار موافقة السينيور",
                    "pending_manager": "في انتظار موافقة المدير المباشر",
                    "pending_gm": "في انتظار اعتماد المدير العام",
                }.get(st_val, st_val)
                st.write(
                    f"**{lr.get('employee_name')}** — {lr.get('type_name')} | "
                    f"من `{str(lr.get('start_date'))[:10]}` إلى `{str(lr.get('end_date'))[:10]}` "
                    f"(**{lr.get('days')} يوم**){backup_txt} | المرحلة: `{stage_badge}`"
                )
                if lr.get("reason"):
                    st.caption(f"السبب: {lr.get('reason')}")
                if lr.get("attachment_url"):
                    st.markdown(f"[📎 عرض التقرير المرفق]({lr.get('attachment_url')})")

                note_inp = st.text_input("ملاحظة الاعتماد/الرفض", key=f"unif_note_lr_{lr['id']}")
                col_a, col_r, _ = st.columns([1.4, 1.2, 4])

                with col_a:
                    app_btn_lbl = "✅ موافقة كبديل" if st_val == "pending_backup" else "✅ موافقة"
                    if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_lr_{lr['id']}"):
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

    if bundle["pr"]:
        st.markdown("#### ⚖️ موافقات الجزاءات والمكافآت")
        for pr in bundle["pr"]:
            emp_o = emp_by_id.get(str(pr.get("employee_id") or ""), {})
            kind_ar = "🔴 جزاء" if pr.get("entry_type") == "penalty" else "🟢 مكافأة"
            with st.container(border=True):
                st.write(
                    f"**{kind_ar}** — **{emp_o.get('name_ar', '')}** | "
                    f"القيمة: `{pr.get('value')}` ({'أيام' if pr.get('calc_mode') == 'days' else 'جنيه'}) "
                    f"= **{pr.get('calculated_amount')} ج** | شهر: `{pr.get('payroll_month')}`"
                )
                if pr.get("title") or pr.get("reason"):
                    st.caption(f"{pr.get('title') or ''} — {pr.get('reason') or ''}")
                ca, cr, _ = st.columns([1.2, 1.2, 4])
                with ca:
                    if st.button("✅ اعتماد", key=f"unif_app_pr_{pr['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_pr_{pr['id']}"):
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

    if bundle["advances"]:
        st.markdown("#### 💳 موافقات السلف")
        for adv in bundle["advances"]:
            emp_o = emp_by_id.get(str(adv.get("employee_id") or ""), {})
            st_val = (adv.get("status") or "").strip().lower()
            with st.container(border=True):
                mode_ar = (
                    "خصم كامل في نفس الشهر"
                    if adv.get("repayment_mode") == "single_month"
                    else f"تقسيط على {adv.get('installments_count')} شهر"
                )
                stage_adv_ar = "في انتظار موافقة المدير المباشر" if st_val == "pending" and user_role == "manager" else "في انتظار اعتماد المدير العام"
                st.write(
                    f"**{emp_o.get('name_ar', '')}** — الإجمالي: `{adv.get('total_amount')} ج` | "
                    f"النظام: `{mode_ar}` (قسط `{adv.get('monthly_installment')} ج`) | "
                    f"بداية الخصم: `{adv.get('start_payroll_month')}` | المرحلة: `{stage_adv_ar}`"
                )
                if adv.get("reason"):
                    st.caption(f"السبب: {adv.get('reason')}")
                ca, cr, _ = st.columns([1.4, 1.2, 4.4])
                with ca:
                    if st_val == "pending" and user_role == "manager":
                        if st.button("✅ موافقة مدير مباشر", key=f"unif_mgr_adv_{adv['id']}", type="primary"):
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
                        if st.button("✅ اعتماد مدير عام", key=f"unif_gm_adv_{adv['id']}", type="primary"):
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
                    if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}"):
                        update_record("advances", adv["id"], {"status": "rejected"})
                        st.rerun()

    if bundle["overtime"]:
        st.markdown("#### 🕒 موافقات الوقت الإضافي (سينيور -> مدير مباشر -> مدير عام)")
        for rec in bundle["overtime"]:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            st_ot = (rec.get("overtime_status") or "").strip().lower()
            has_mgr = bool(str(emp_o.get("direct_manager_id") or "").strip())

            stage_label_ar = {
                "pending_senior": "في انتظار موافقة السينيور",
                "pending_manager": "في انتظار موافقة المدير المباشر",
                "pending_gm": "في انتظار اعتماد المدير العام",
            }.get(st_ot, st_ot)

            with st.container(border=True):
                st.write(
                    f"**{emp_o.get('name_ar', '')}** — التاريخ: `{str(rec.get('work_date'))[:10]}` | "
                    f"الانصراف: `{str(rec.get('check_out') or '')[:5]}` (نهاية الدوام: `{str(rec.get('scheduled_end') or '')[:5]}`) | "
                    f"الوقت الإضافي: **`{rec.get('overtime_minutes')} دقيقة`** | المرحلة: `{stage_label_ar}`"
                )
                ca, cr, _ = st.columns([1.6, 1.2, 4.2])
                with ca:
                    if st_ot == "pending_senior":
                        if st.button("✅ موافقة سينيور", key=f"unif_ot_sen_{rec['id']}", type="primary"):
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
                        if st.button("✅ موافقة مدير مباشر", key=f"unif_ot_mgr_{rec['id']}", type="primary"):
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
                        if st.button("✅ اعتماد مدير عام", key=f"unif_ot_gm_{rec['id']}", type="primary"):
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
                    if st.button("❌ رفض الإضافي", key=f"unif_ot_rej_{rec['id']}"):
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
    st.markdown("### 🗓️ نظام الإجازات والأرصدة")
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
        tab_defs.append(("all_bal", "⚖️ أرصدة جميع الموظفين والتجديد"))

    active_sub = _render_button_tabs(tab_defs, "leaves_active_sub_btn")

    if active_sub == "create":
        st.session_state["show_leave_create_modal"] = True

    if st.session_state.get("show_leave_create_modal"):
        active_types = [lt for lt in leave_types if lt.get("active", True)]
        with st.container(border=True):
            m_head1, m_head2 = st.columns([4.5, 1.2])
            m_head1.markdown("#### ✍️ نافذة تقديم طلب إجازة (تُغلق تلقائياً بعد الإرسال)")
            if m_head2.button("✖ إغلاق", key="close_leave_modal_btn"):
                st.session_state["show_leave_create_modal"] = False
                st.session_state["leaves_active_sub_btn"] = "log"
                st.rerun()

            if not active_types:
                st.warning("لا توجد أنواع إجازات مفعّلة حالياً.")
            else:
                type_labels = {f"{lt.get('name_ar')} ({lt.get('code')})": lt for lt in active_types}
                selected_label = st.selectbox("نوع الإجازة", list(type_labels.keys()), key="leave_type_select")
                chosen_type = type_labels[selected_label]

                st.caption(
                    f"القواعد: تنبيه مسبق {chosen_type.get('notice_days', 0)} يوم / {chosen_type.get('notice_hours', 0)} ساعة | "
                    f"حد أقصى للطلب: {chosen_type.get('max_days_per_request') or 'مفتوح'} | "
                    f"حد أقصى شهري: {chosen_type.get('max_days_per_month') or 'مفتوح'} | "
                    f"تفعيل الرصيد بعد: {chosen_type.get('min_tenure_days', 30)} يوم من التعيين"
                )

                if "lr_start_date_input" not in st.session_state:
                    st.session_state["lr_start_date_input"] = date.today()
                if "lr_end_date_input" not in st.session_state:
                    st.session_state["lr_end_date_input"] = date.today()
                if "calculated_leave_days" not in st.session_state:
                    _sync_leave_days_state()

                d_col1, d_col2, d_col3 = st.columns(3)
                with d_col1:
                    start_dt = st.date_input(
                        "تاريخ البداية",
                        key="lr_start_date_input",
                        on_change=_sync_leave_days_state,
                    )
                with d_col2:
                    end_dt = st.date_input(
                        "تاريخ النهاية",
                        key="lr_end_date_input",
                        on_change=_sync_leave_days_state,
                    )

                _sync_leave_days_state()
                days_int = int(st.session_state.get("calculated_leave_days", 0))

                with d_col3:
                    st.text_input(
                        "عدد أيام الإجازة",
                        value=str(days_int),
                        disabled=True,
                        key=f"lr_days_box_{days_int}",
                    )

                backup_choices: Dict[str, Any] = {"بدون بديل (اختياري)": None}
                for e in employees:
                    if str(e.get("id")) == user_id:
                        continue
                    if (e.get("status") or "active") != "active":
                        continue
                    b_lbl = f"{e.get('name_ar')} (#{e.get('employee_no')})"
                    backup_choices[b_lbl] = e

                with st.form("submit_leave_form", clear_on_submit=False):
                    backup_lbl = st.selectbox("البديل", list(backup_choices.keys()), key="lr_backup_emp_box")
                    reason_val = st.text_area("السبب / ملاحظات", placeholder="اكتب السبب (مطلوب للإجازة المرضية أو التوضيح)")
                    uploaded_file = st.file_uploader(
                        "إرفاق تقرير / مستند (مطلوب للتقرير المرضي)",
                        type=["pdf", "jpg", "jpeg", "png"],
                    )

                    submitted = st.form_submit_button("إرسال طلب الإجازة", type="primary")
                    if submitted:
                        _sync_leave_days_state()
                        final_days = float(st.session_state.get("calculated_leave_days", 0))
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
                            st.success("✅ تم إرسال طلب الإجازة بنجاح وإغلاق نافذة الإدخال.")
                            st.rerun()

    if active_sub == "log":
        visible_requests = _filter_visible_leave_requests(current_user, employees, leave_requests)
        if visible_requests:
            enriched_rows = []
            for lr in visible_requests:
                branch_label = dept_names.get(str(lr.get("department_id") or ""), "بدون فرع")
                emp_label = lr.get("employee_name") or "غير محدد"
                type_label = lr.get("type_name") or lr.get("type_code") or "غير محدد"
                status_label = lr.get("status") or "—"
                s_p = parse_date_safe(lr.get("start_date"))
                e_p = parse_date_safe(lr.get("end_date"))
                enriched_rows.append({
                    "السبب": lr.get("reason") or "—",
                    "الحالة": status_label,
                    "الأيام": lr.get("days"),
                    "إلى": e_p.strftime("%d/%m/%Y") if e_p else str(lr.get("end_date") or "")[:10],
                    "من": s_p.strftime("%d/%m/%Y") if s_p else str(lr.get("start_date") or "")[:10],
                    "نوع الإجازة": type_label,
                    "البديل": lr.get("backup_employee_name") or "—",
                    "الفرع": branch_label,
                    "الموظف": emp_label,
                })

            f1, f2, f3, f4 = st.columns(4)
            emp_filter_opts = ["الكل"] + sorted({r["الموظف"] for r in enriched_rows})
            branch_filter_opts = ["الكل"] + sorted({r["الفرع"] for r in enriched_rows})
            type_filter_opts = ["الكل"] + sorted({r["نوع الإجازة"] for r in enriched_rows})
            status_filter_opts = ["الكل"] + sorted({r["الحالة"] for r in enriched_rows})

            sel_emp_f = f1.selectbox("فلتر باسم الموظف", emp_filter_opts, key="lf_emp")
            sel_branch_f = f2.selectbox("فلتر باسم الفرع", branch_filter_opts, key="lf_branch")
            sel_type_f = f3.selectbox("فلتر بنوع الإجازة", type_filter_opts, key="lf_type")
            sel_status_f = f4.selectbox("فلتر بالحالة", status_filter_opts, key="lf_status")

            filtered_table = [
                r for r in enriched_rows
                if (sel_emp_f == "الكل" or r["الموظف"] == sel_emp_f)
                and (sel_branch_f == "الكل" or r["الفرع"] == sel_branch_f)
                and (sel_type_f == "الكل" or r["نوع الإجازة"] == sel_type_f)
                and (sel_status_f == "الكل" or r["الحالة"] == sel_status_f)
            ]

            st.caption(f"عدد السجلات المعروضة: {len(filtered_table)} من {len(enriched_rows)}")
            if filtered_table:
                st.dataframe(filtered_table, use_container_width=True, hide_index=True)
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
        st.markdown("#### رصيد إجازاتي الحالي")
        h_dt_obj = parse_date_safe(current_user.get("hire_date"))
        st.caption(f"تاريخ التعيين: `{h_dt_obj.strftime('%d/%m/%Y') if h_dt_obj else 'غير محدد'}`")
        r1, r2, r3 = st.columns(3)
        r1.metric("الاعتيادي / السنوي المستحق", int(round(ann_total)))
        r2.metric("المستخدم من الاعتيادي / السنوي", int(round(ann_used)))
        r3.metric("المتبقي من الاعتيادي / السنوي", int(round(annual_rem)))

        c_r1, c_r2, c_r3 = st.columns(3)
        c_r1.metric("العارضة المستحق", int(round(cas_total)))
        c_r2.metric("المستخدم من العارضة", int(round(cas_used)))
        c_r3.metric("المتبقي من العارضة", int(round(casual_rem)))

    elif active_sub == "all_bal" and can_manage_all_balances:
        st.markdown("#### أرصدة جميع الموظفين، الاحتساب النسبي، وتجديد بداية السنة")
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        c_r1, c_r2 = st.columns([2, 2])
        with c_r1:
            is_reset_mode = st.checkbox("تفعيل وضع (تصفير/تجديد بداية السنة للجميع بالتساوي)", value=False)
        with c_r2:
            if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث/توليد أرصدة جميع الموظفين", type="primary"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=def_ann,
                            casual_base=def_cas,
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
                                "used_annual": 0 if is_reset_mode else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0 if is_reset_mode else float(existing_b.get("used_casual") or 0),
                            }
                            upsert_record("leave_balances", payload_b, on_conflict="id")
                        else:
                            insert_record("leave_balances", {
                                "employee_id": emp["id"],
                                "team_user_id": emp.get("team_user_id"),
                                "admin_year": admin_yr,
                                "annual": ann_ent,
                                "casual": cas_ent,
                                "used_annual": 0,
                                "used_casual": 0,
                            })
                    write_audit_log(
                        "leave_balances",
                        "sync_leave_balances",
                        "تحديث",
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} (وضع التجديد السنوي: {is_reset_mode})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث أرصدة الموظفين بنجاح.")
                    st.rerun()

        bal_rows = []
        for emp in employees:
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = int(round(float(b.get("annual") or 0)))
            ann_u = int(round(float(b.get("used_annual") or 0)))
            cas_t = int(round(float(b.get("casual") or 0)))
            cas_u = int(round(float(b.get("used_casual") or 0)))
            h_d = parse_date_safe(emp.get("hire_date"))
            bal_rows.append({
                "متبقي عارضة": cas_t - cas_u,
                "مستخدم عارضة": cas_u,
                "عارضة مستحق": cas_t,
                "متبقي": ann_t - ann_u,
                "مستخدم": ann_u,
                "اعتيادي/سنوي مستحق": ann_t,
                "تاريخ التعيين": h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "")[:10],
                "الرقم الوظيفي": emp.get("employee_no"),
                "الاسم": emp.get("name_ar"),
            })
        st.dataframe(bal_rows, use_container_width=True, hide_index=True)
# =====================================================================
# 6. التقارير المستقلة
# =====================================================================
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
    st.markdown("### 📑 التقارير التفصيلية")
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    rep_type = st.selectbox(
        "اختر نوع التقرير",
        ["تقرير الجزاءات الشهري", "تقرير المكافآت الشهري", "تقرير الإجازات الشهري", "تقرير شامل لموظف محدد"],
        key="main_rep_type_sel",
    )
    rep_ym = st.text_input("الشهر (YYYY-MM)", value=get_payroll_cycle_key_for_date(date.today()), key="main_rep_ym_inp")

    if rep_type == "تقرير الجزاءات الشهري":
        rows = [
            {
                "الحالة": p.get("status"),
                "السبب": p.get("reason"),
                "العنوان": p.get("title"),
                "القيمة": p.get("calculated_amount"),
                "التاريخ": str(p.get("issue_date") or "")[:10],
                "الموظف": emp_by_id.get(str(p.get("employee_id") or ""), {}).get("name_ar", ""),
            }
            for p in penalties_rewards
            if p.get("entry_type") == "penalty" and str(p.get("payroll_month") or "")[:7] == rep_ym[:7]
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)

    elif rep_type == "تقرير المكافآت الشهري":
        rows = [
            {
                "الحالة": p.get("status"),
                "السبب": p.get("reason"),
                "العنوان": p.get("title"),
                "القيمة": p.get("calculated_amount"),
                "التاريخ": str(p.get("issue_date") or "")[:10],
                "الموظف": emp_by_id.get(str(p.get("employee_id") or ""), {}).get("name_ar", ""),
            }
            for p in penalties_rewards
            if p.get("entry_type") == "reward" and str(p.get("payroll_month") or "")[:7] == rep_ym[:7]
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)

    elif rep_type == "تقرير الإجازات الشهري":
        rows = [
            {
                "الحالة": lr.get("status"),
                "الأيام": lr.get("days"),
                "إلى": str(lr.get("end_date"))[:10],
                "من": str(lr.get("start_date"))[:10],
                "النوع": lr.get("type_name"),
                "الموظف": lr.get("employee_name"),
            }
            for lr in leave_requests
            if str(lr.get("start_date") or "")[:7] == rep_ym[:7]
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)

    else:
        emp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in employees}
        if emp_map:
            sel_e = st.selectbox("اختر الموظف", list(emp_map.keys()), key="main_rep_emp_sel")
            e_obj = emp_map[sel_e]
            eid_str = str(e_obj["id"])
            st.write("#### الإجازات")
            st.dataframe([lr for lr in leave_requests if str(lr.get("employee_id")) == eid_str], use_container_width=True, hide_index=True)
            st.write("#### الجزاءات والمكافآت")
            st.dataframe([pr for pr in penalties_rewards if str(pr.get("employee_id")) == eid_str], use_container_width=True, hide_index=True)
            st.write("#### السلف")
            st.dataframe([adv for adv in advances if str(adv.get("employee_id")) == eid_str], use_container_width=True, hide_index=True)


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
) -> None:
    apply_full_rtl_styles()
    st.markdown("### 👥 إدارة الموظفين والفروع والصلاحيات والإعدادات")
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
        ("emp", "👤 الموظفون وتعديل البيانات"),
        ("org", "🏢 الفروع"),
        ("perms", "🔐 الصلاحيات والإعدادات"),
        ("kpi_cfg", "🎯 KPIs"),
    ]
    active_admin_tab = _render_button_tabs(admin_tab_defs, "admin_staff_active_btn")

    if active_admin_tab == "emp":
        st.markdown("#### إضافة موظف جديد")
        dept_choices = {d.get("name", ""): d["id"] for d in departments}
        emp_ref_choices = {"لا يوجد": None}
        for e in employees:
            emp_ref_choices[f"{e.get('name_ar')} ({e.get('role')})"] = e.get("team_user_id") or e.get("id")

        t_col1, t_col2, t_col3 = st.columns(3)
        with t_col1:
            add_w_start = st.time_input("من الساعة", value=time(9, 0), key="add_emp_work_start")
        with t_col2:
            add_w_end = st.time_input("إلى الساعة", value=time(17, 0), key="add_emp_work_end")
        add_hours_val = _calculate_work_hours(add_w_start, add_w_end)
        add_hours_str = f"{add_hours_val:g} ساعات" if add_hours_val != 1.0 else "ساعة واحدة"
        with t_col3:
            st.text_input("عدد ساعات العمل", value=add_hours_str, disabled=True, key=f"add_emp_hours_box_{add_hours_val}")

        sal_fa_col1, sal_fa_col2 = st.columns([1.2, 2.8])
        with sal_fa_col1:
            base_sal = st.number_input("المرتب الأساسي (جنيه)", min_value=0.0, value=5000.0, step=250.0, key="add_emp_base_sal")
        with sal_fa_col2:
            selected_add_fa_names = st.multiselect(
                "مكافآت ثابتة (اختر بنداً أو أكثر)",
                fa_types_list,
                default=[],
                key="add_emp_fa_multiselect",
            )

        add_fa_values: Dict[str, float] = {}
        if selected_add_fa_names:
            st.caption("أدخل قيمة كل مكافأة ثابتة مختارة بالجنيه (تُضاف تلقائياً للمرتب طالما أكبر من صفر):")
            fa_cols = st.columns(min(4, len(selected_add_fa_names)))
            for idx_fa, fa_lbl in enumerate(selected_add_fa_names):
                with fa_cols[idx_fa % len(fa_cols)]:
                    add_fa_values[fa_lbl] = float(
                        st.number_input(
                            f"{fa_lbl} (ج)",
                            min_value=0.0,
                            value=0.0,
                            step=50.0,
                            key=f"add_emp_fa_val_{fa_lbl}",
                        )
                    )

        with st.form("create_emp_form", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                eno = st.text_input("الرقم الوظيفي", placeholder="مثال: 101")
                name_ar = st.text_input("اسم الموظف", placeholder="الاسم الرباعي")
                job_title = st.selectbox("المسمى الوظيفي", EMPLOYEE_JOB_TITLES)
            with c2:
                hire_dt = st.date_input("تاريخ التعيين", value=date.today())
                role_val = st.selectbox(
                    "الدور الوظيفي",
                    ["employee", "senior", "manager", "hr", "general_manager", "chairman", "vice_chairman"],
                )
                dept_lbl = st.selectbox("الفرع / القسم", ["—"] + list(dept_choices.keys()))
            with c3:
                pin_val = st.text_input("رمز الدخول (PIN)", value="1234")
                sen_lbl = st.selectbox("الـ Senior المسؤول عن الإجازات (إن وُجد)", list(emp_ref_choices.keys()))
                mgr_lbl = st.selectbox("المدير المباشر / مدير الفرع", list(emp_ref_choices.keys()))

            if st.form_submit_button("إضافة الموظف", type="primary"):
                if eno.strip() and name_ar.strip():
                    clean_fa_payload = {
                        k: round_half_up_2(float(v or 0))
                        for k, v in add_fa_values.items()
                        if float(v or 0) > 0
                    }
                    insert_record("employees", {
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
                    })
                    write_audit_log(
                        "employees",
                        "create_employee",
                        "إضافة",
                        f"إضافة الموظف {name_ar.strip()} ({eno.strip()}) — المسمى: {job_title}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تمت إضافة الموظف بنجاح.")
                    st.rerun()

        st.markdown("#### تعديل بيانات الموظفين (الاسم، المسمى الوظيفي، تاريخ التعيين، المرتب، المكافآت الثابتة، ومواعيد العمل)")
        if employees:
            edit_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in employees}
            sel_edit = st.selectbox("اختر موظفاً للتعديل", list(edit_map.keys()), key="edit_emp_picker")
            target_e = edit_map[sel_edit]

            default_start_t = _parse_time_safe(target_e.get("work_start_time"), time(9, 0))
            default_end_t = _parse_time_safe(target_e.get("work_end_time"), time(17, 0))

            et_col1, et_col2, et_col3 = st.columns(3)
            with et_col1:
                upd_w_start = st.time_input("من الساعة (تعديل)", value=default_start_t, key=f"upd_w_start_{target_e['id']}")
            with et_col2:
                upd_w_end = st.time_input("إلى الساعة (تعديل)", value=default_end_t, key=f"upd_w_end_{target_e['id']}")
            upd_hours_val = _calculate_work_hours(upd_w_start, upd_w_end)
            with et_col3:
                st.text_input("عدد ساعات العمل", value=f"{upd_hours_val:g} ساعات", disabled=True, key=f"upd_emp_hours_{target_e['id']}_{upd_hours_val}")

            existing_fa_map = extract_active_fixed_allowances(target_e)
            all_fa_options_edit = list(dict.fromkeys(fa_types_list + list(existing_fa_map.keys())))

            upd_sal_col, upd_fa_sel_col = st.columns([1.2, 2.8])
            with upd_sal_col:
                new_sal = st.number_input(
                    "المرتب الأساسي",
                    min_value=0.0,
                    value=float(target_e.get("base_salary") or 0),
                    step=250.0,
                    key=f"upd_emp_sal_{target_e['id']}",
                )
            with upd_fa_sel_col:
                picked_upd_fa = st.multiselect(
                    "مكافآت ثابتة للموظف",
                    all_fa_options_edit,
                    default=list(existing_fa_map.keys()),
                    key=f"upd_emp_fa_sel_{target_e['id']}",
                )

            upd_fa_values: Dict[str, float] = {}
            if picked_upd_fa:
                u_fa_cols = st.columns(min(4, len(picked_upd_fa)))
                for idx_u, fa_lbl_u in enumerate(picked_upd_fa):
                    with u_fa_cols[idx_u % len(u_fa_cols)]:
                        def_val_u = float(existing_fa_map.get(fa_lbl_u) or 0.0)
                        upd_fa_values[fa_lbl_u] = float(
                            st.number_input(
                                f"{fa_lbl_u} (ج)",
                                min_value=0.0,
                                value=def_val_u,
                                step=50.0,
                                key=f"upd_emp_fa_val_{target_e['id']}_{fa_lbl_u}",
                            )
                        )

            cur_jt = str(target_e.get("job_title") or "").strip()
            jt_options_edit = list(dict.fromkeys(EMPLOYEE_JOB_TITLES + ([cur_jt] if cur_jt else [])))
            def_jt_idx = jt_options_edit.index(cur_jt) if cur_jt in jt_options_edit else 0

            with st.form("edit_emp_form"):
                ec1, ec2, ec3 = st.columns(3)
                new_name = ec1.text_input("الاسم", value=target_e.get("name_ar") or "")
                new_title = ec2.selectbox("المسمى الوظيفي", jt_options_edit, index=def_jt_idx)
                new_hire = ec3.date_input("تاريخ التعيين", value=parse_date_safe(target_e.get("hire_date")) or date.today())

                new_status = st.selectbox("الحالة", ["active", "inactive"], index=0 if (target_e.get("status") or "active") == "active" else 1)

                if st.form_submit_button("حفظ التعديلات", type="primary"):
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
                    "الدور": e.get("role"),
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
        st.markdown("#### إضافة فرع / قسم")
        with st.form("add_dept_form", clear_on_submit=True):
            dc1, dc2, dc3 = st.columns([1.5, 2.5, 1])
            with dc1:
                d_code = st.text_input("كود الفرع", placeholder="مثال: BR-01")
            with dc2:
                d_name = st.text_input("اسم الفرع / القسم", placeholder="مثال: فرع إمبابة")
            with dc3:
                st.write("")
                st.write("")
                add_dept_btn = st.form_submit_button("إضافة فرع", type="primary")

            if add_dept_btn:
                if d_code.strip() and d_name.strip():
                    insert_record("departments", {"code": d_code.strip(), "name": d_name.strip(), "active": True})
                    st.success("✅ تمت إضافة الفرع.")
                    st.rerun()

        st.dataframe(
            [{"الاسم": d.get("name"), "الكود": d.get("code")} for d in departments],
            use_container_width=True,
            hide_index=True,
        )

    elif active_admin_tab == "perms":
        st.markdown("#### تخصيص صلاحيات مستخدم محدد (بما في ذلك منح المكافآت للـ Senior وشكاوى المرضى)")
        if employees:
            pmap = {f"{e.get('name_ar')} ({e.get('role')})": e for e in employees}
            sel_p = st.selectbox("اختر المستخدم", list(pmap.keys()), key="perm_emp_sel")
            p_emp = pmap[sel_p]
            eff = get_effective_permissions(p_emp)
            raw_p_dict = p_emp.get("permissions") if isinstance(p_emp.get("permissions"), dict) else {}
            p_create_cmp_val = bool(raw_p_dict.get("create_complaints", False))

            with st.form("edit_perms_form"):
                pc1, pc2, pc3 = st.columns(3)
                p_leaves = pc1.checkbox("اعتماد الإجازات", value=eff["approve_leaves"])
                p_rewards = pc2.checkbox("إضافة/اعتماد المكافآت", value=eff["approve_rewards"])
                p_penalties = pc3.checkbox("إضافة/اعتماد الجزاءات", value=eff["approve_penalties"])

                pc4, pc5, pc6 = st.columns(3)
                p_adv = pc4.checkbox("اعتماد السلف", value=eff["approve_advances"])
                p_ot = pc5.checkbox("اعتماد الوقت الإضافي", value=eff["approve_overtime"])
                p_pay = pc6.checkbox("إدارة المرتبات (Payroll)", value=eff["manage_payroll"])

                pc7, pc8, pc9 = st.columns(3)
                p_rep = pc7.checkbox("عرض كل التقارير / المتابعة", value=eff["view_all_reports"])
                p_mon = pc8.checkbox("وضع المتابعة فقط (بدون موافقات)", value=eff["is_monitor_only"])
                p_cmp = pc9.checkbox("إضافة شكاوى المرضى", value=p_create_cmp_val)

                if st.form_submit_button("حفظ الصلاحيات", type="primary"):
                    update_record("employees", p_emp["id"], {
                        "permissions": {
                            "approve_leaves": p_leaves,
                            "approve_rewards": p_rewards,
                            "approve_penalties": p_penalties,
                            "approve_advances": p_adv,
                            "approve_overtime": p_ot,
                            "manage_payroll": p_pay,
                            "view_all_reports": p_rep,
                            "manage_settings": eff.get("manage_settings", False),
                            "is_monitor_only": p_mon,
                            "create_complaints": p_cmp,
                        }
                    })
                    write_audit_log(
                        "employees",
                        "update_permissions",
                        "صلاحيات",
                        f"تحديث صلاحيات {p_emp.get('name_ar')}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث الصلاحيات بنجاح.")
                    st.rerun()

        st.divider()
        st.markdown("#### 💎 إدارة أنواع المكافآت الثابتة (إضافة بنود جديدة للمكافآت الثابتة)")
        st.caption("البنود الحالية المتاحة في خانة المكافآت الثابتة: " + " ، ".join(f"`{t}`" for t in fa_types_list))
        with st.form("add_fixed_allowance_type_form", clear_on_submit=True):
            fa_c1, fa_c2 = st.columns([3, 1.2])
            with fa_c1:
                new_fa_name = st.text_input("اسم بند مكافأة ثابتة جديد", placeholder="مثال: تشجيع أو استكمال دراسة")
            with fa_c2:
                st.write("")
                st.write("")
                add_fa_type_btn = st.form_submit_button("➕ إضافة بند", type="primary")

            if add_fa_type_btn:
                clean_fa = new_fa_name.strip()
                if clean_fa and clean_fa not in fa_types_list:
                    updated_fa_types = fa_types_list + [clean_fa]
                    save_org_settings_patch({"fixed_allowance_types": updated_fa_types})
                    st.success(f"✅ تمت إضافة بند المكافأة الثابتة ({clean_fa}).")
                    st.rerun()

        st.divider()
        st.markdown("#### 🎉 الإجازات الرسمية المصرية والمرتبات (من تاريخ إلى تاريخ)")
        if perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "hr"):
            picked_eg_holiday = st.selectbox(
                "اختر إجازة رسمية من إجازات مصر (أو إجازة مخصصة)",
                EGYPT_OFFICIAL_HOLIDAYS,
                key="eg_holiday_preset_sel",
            )
            default_h_name = "" if picked_eg_holiday == "إجازة رسمية أخرى (مخصصة)" else picked_eg_holiday

            h_d1, h_d2, h_d3 = st.columns(3)
            with h_d1:
                h_start = st.date_input("من تاريخ", value=date.today(), key="hol_from_dt_inp")
            with h_d2:
                h_end = st.date_input("إلى تاريخ", value=date.today(), key="hol_to_dt_inp")
            hol_days_cnt = int((h_end - h_start).days + 1) if (h_start and h_end and h_end >= h_start) else 0
            with h_d3:
                st.text_input("عدد الأيام", value=str(hol_days_cnt), disabled=True, key=f"hol_days_calc_{hol_days_cnt}")

            with st.form("add_holiday_form", clear_on_submit=True):
                c1, c2 = st.columns([2.5, 1.5])
                with c1:
                    h_name = st.text_input("اسم الإجازة الرسمية", value=default_h_name, placeholder="اكتب اسم الإجازة")
                with c2:
                    add_day = st.checkbox("تُضاف للمرتبات (+يوم لكل يوم)", value=False)

                if st.form_submit_button("إضافة إجازة رسمية", type="primary"):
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

        st.divider()
        st.markdown("#### إعدادات النظام العامة")
        with st.form("org_settings_form"):
            oc1, oc2, oc3 = st.columns(3)
            org_n = oc1.text_input("اسم المؤسسة", value=eff_org.get("org_name") or "معامل ا.د أسامة عبد المتعال منصور")
            adm_y = oc2.text_input("السنة الإدارية", value=str(eff_org.get("admin_year") or "2026"))
            def_a = oc3.number_input("الرصيد السنوي/الاعتيادي الافتراضي", min_value=1, max_value=90, value=int(eff_org.get("default_annual") or 15))

            oc4, oc5, oc6 = st.columns(3)
            def_c = oc4.number_input("رصيد العارضة الافتراضي", min_value=0, max_value=30, value=int(eff_org.get("default_casual") or 6))
            g_late = oc5.number_input("سماح الحضور (دقائق)", min_value=0, max_value=60, value=int(eff_org.get("grace_late_minutes") or 15))
            g_early = oc6.number_input("سماح الانصراف (دقائق)", min_value=0, max_value=60, value=int(eff_org.get("grace_early_minutes") or 5))

            if st.form_submit_button("حفظ الإعدادات", type="primary"):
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

    elif active_admin_tab == "kpi_cfg":
        render_kpi_settings_tab(eff_org)
