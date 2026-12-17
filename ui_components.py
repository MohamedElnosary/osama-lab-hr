from decimal import Decimal, ROUND_HALF_UP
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
    save_lab_logo_bytes,
    save_org_settings_patch,
)
import inspect as _ui_inspect
from payroll_engine import (
    calculate_advance_schedule,
    calculate_penalty_or_reward_amount,
    compute_employee_monthly_payroll as _raw_compute_employee_monthly_payroll,
    evaluate_attendance_record as _raw_evaluate_attendance_record,
    extract_active_fixed_allowances,
    get_advance_effective_schedule,
    get_employee_monthly_advances_summary,
)


def evaluate_attendance_record(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    sig = _ui_inspect.signature(_raw_evaluate_attendance_record)
    if "overtime_requires_approval" not in sig.parameters:
        kwargs.pop("overtime_requires_approval", None)
    return _raw_evaluate_attendance_record(*args, **kwargs)


def compute_employee_monthly_payroll(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    sig = _ui_inspect.signature(_raw_compute_employee_monthly_payroll)
    if "overtime_requires_approval" not in sig.parameters:
        kwargs.pop("overtime_requires_approval", None)
    return _raw_compute_employee_monthly_payroll(*args, **kwargs)
from rules_engine import (
    calculate_prorated_leave_entitlement,
    get_resolved_leave_policy,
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
    "خدمات",
    "سائق",
    "الدعاية والتسويق",
    "تكنولوجيا المعلومات (IT)",
    "الموارد البشرية",
]


def _render_button_tabs(tab_defs: List[Tuple[str, str]], state_key: str) -> str:
    """عرض التبويبات الفرعية كأزرار متناسقة وواضحة داخل حاوية متقاربة وإرجاع المفتاح النشط."""
    if not tab_defs:
        return ""
    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get(state_key) not in valid_keys:
        st.session_state[state_key] = valid_keys[0]

    with st.container(key=f"subtabs_pill_{state_key}"):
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
    t_ym_clean = str(target_ym or "")[:7]

    for adv in advances:
        if str(adv.get("employee_id") or "") != str(emp_id):
            continue
        st_val = (adv.get("status") or "").strip().lower()
        if st_val not in ("gm_approved", "approved"):
            continue

        rem = round_half_up_2(float(adv.get("remaining_amount") or 0))
        if rem <= 0:
            continue

        total_remaining_all = round_half_up_2(total_remaining_all + rem)
        eff_slots = get_advance_effective_schedule(adv, fallback_ym=t_ym_clean)
        for sl in eff_slots:
            ym_s = str(sl.get("ym") or "")[:7]
            if not ym_s:
                continue
            if t_ym_clean and ym_s < t_ym_clean:
                continue
            amt_s = round_half_up_2(float(sl.get("amount") or 0))
            if amt_s > 0:
                monthly_totals[ym_s] = round_half_up_2(monthly_totals.get(ym_s, 0.0) + amt_s)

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




def _hydrate_advances_from_audit_log(advances: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """دمج بيانات السداد الشهري (paid_by_month) والترحيلات (deferrals) من audit_log لضمان عدم ضياعها حتى لو لم تكن الأعمدة موجودة في جدول advances."""
    if not advances:
        return advances
    import json as _h_json

    paid_extra: Dict[str, Dict[str, float]] = {}
    defer_extra: Dict[str, List[Dict[str, str]]] = {}

    try:
        rows = _fetch_table_notif("audit_log", order_by="created_at", desc=False, limit=1500)
        for row in rows:
            if not isinstance(row, dict):
                continue
            act = str(row.get("action") or "").strip()
            det = str(row.get("details") or "").strip()
            if "META::" not in det:
                continue
            meta_str = det.split("META::", 1)[1].strip()
            try:
                meta = _h_json.loads(meta_str)
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            adv_id = str(meta.get("advance_id") or "").strip()
            if not adv_id:
                continue
            if act == "pay_advance_month_cash":
                ym_k = str(meta.get("ym") or "")[:7]
                amt_v = round_half_up_2(float(meta.get("amount") or 0))
                if ym_k and amt_v > 0:
                    paid_extra.setdefault(adv_id, {})
                    paid_extra[adv_id][ym_k] = round_half_up_2(paid_extra[adv_id].get(ym_k, 0.0) + amt_v)
            elif act == "defer_advance_month":
                f_ym = str(meta.get("from") or "")[:7]
                t_ym = str(meta.get("to") or "")[:7]
                if f_ym and t_ym:
                    defer_extra.setdefault(adv_id, [])
                    defer_extra[adv_id] = [p for p in defer_extra[adv_id] if str(p.get("from") or "")[:7] != f_ym]
                    defer_extra[adv_id].append({"from": f_ym, "to": t_ym})
    except Exception:
        return advances

    out_advs: List[Dict[str, Any]] = []
    for adv in advances:
        aid = str(adv.get("id") or "").strip()
        if aid not in paid_extra and aid not in defer_extra:
            out_advs.append(adv)
            continue
        a_copy = dict(adv)
        if aid in paid_extra:
            raw_pm = a_copy.get("paid_by_month")
            cur_pm: Dict[str, float] = {}
            if isinstance(raw_pm, dict):
                cur_pm = {str(k)[:7]: round_half_up_2(float(v or 0)) for k, v in raw_pm.items()}
            elif isinstance(raw_pm, str) and raw_pm.strip():
                try:
                    p_d = _h_json.loads(raw_pm)
                    if isinstance(p_d, dict):
                        cur_pm = {str(k)[:7]: round_half_up_2(float(v or 0)) for k, v in p_d.items()}
                except Exception:
                    pass
            # نستخدم الأعلى بين الجدول و audit_log لكل شهر حتى لا يتضاعف المبلغ
            for ym_k, amt_v in paid_extra[aid].items():
                cur_pm[ym_k] = max(round_half_up_2(float(cur_pm.get(ym_k) or 0)), round_half_up_2(amt_v))
            a_copy["paid_by_month"] = cur_pm
        if aid in defer_extra:
            raw_df = a_copy.get("deferrals")
            cur_df: List[Dict[str, str]] = []
            if isinstance(raw_df, list):
                cur_df = [dict(x) for x in raw_df if isinstance(x, dict)]
            elif isinstance(raw_df, str) and raw_df.strip():
                try:
                    p_l = _h_json.loads(raw_df)
                    if isinstance(p_l, list):
                        cur_df = [dict(x) for x in p_l if isinstance(x, dict)]
                except Exception:
                    pass
            for dp in defer_extra[aid]:
                f_k = str(dp.get("from") or "")[:7]
                cur_df = [p for p in cur_df if str(p.get("from") or "")[:7] != f_k]
                cur_df.append(dp)
            a_copy["deferrals"] = cur_df
            dm_set = {str(p.get("from") or "")[:7] for p in cur_df if str(p.get("from") or "").strip()}
            raw_dm = a_copy.get("deferred_months")
            if isinstance(raw_dm, list):
                dm_set.update(str(x)[:7] for x in raw_dm if str(x).strip())
            a_copy["deferred_months"] = sorted(dm_set)
        out_advs.append(a_copy)
    return out_advs


def _get_subordinate_employees(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    my_dept = str(current_user.get("department_id") or "")

    if user_role in ("general_manager", "vice_chairman"):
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
    return [current_user] if current_user.get("id") else []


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
    org_settings: Optional[Dict[str, Any]] = None,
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

    gm_ids = set()
    for e in all_emps:
        if str(e.get("role") or "").strip().lower() == "general_manager":
            gm_ids.update(_emp_identifiers(e))
    if user_role == "general_manager":
        gm_ids.update(user_ids)

    pending_leaves: List[Dict[str, Any]] = []
    for lr in leave_requests:
        st_val = (lr.get("status") or "").strip().lower()
        backup_id = str(lr.get("backup_employee_id") or "").strip()

        req_emp_obj = emp_by_any_id.get(str(lr.get("employee_id") or "").strip()) or emp_by_any_id.get(
            str(lr.get("employee_user_id") or "").strip()
        ) or {}
        req_role_l = str(req_emp_obj.get("role") or "employee").strip().lower()
        eff_senior_id = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip() if req_role_l == "employee" else ""
        raw_mgr_l = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
        eff_mgr_id = "" if (raw_mgr_l and raw_mgr_l in gm_ids) else raw_mgr_l

        backup_emp_obj = emp_by_any_id.get(backup_id, {}) if backup_id else {}
        backup_all_ids = _emp_identifiers(backup_emp_obj) | ({backup_id} if backup_id else set())
        is_my_backup_task = (st_val == "pending_backup") and bool(backup_all_ids & user_ids)

        if is_my_backup_task:
            pending_leaves.append(lr)
        elif user_role == "general_manager":
            if st_val in ("pending_gm", "pending"):
                pending_leaves.append(lr)
            elif st_val == "pending_manager" and not eff_mgr_id:
                pending_leaves.append(lr)
        elif st_val == "pending_senior":
            if eff_senior_id and eff_senior_id in user_ids:
                pending_leaves.append(lr)
        elif st_val == "pending_manager":
            if eff_mgr_id and eff_mgr_id in user_ids:
                pending_leaves.append(lr)
        elif st_val in ("pending_gm", "pending"):
            if not eff_mgr_id and (user_ids & gm_ids):
                pending_leaves.append(lr)

    pending_pr: List[Dict[str, Any]] = []
    if user_role == "general_manager" or perms.get("approve_penalties") or perms.get("approve_rewards"):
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
    if user_role == "vice_chairman":
        for adv in advances:
            st_val = (adv.get("status") or "").strip().lower()
            if st_val in ("rejected", "cancelled", "cancelled_by_employee", "settled", "gm_approved"):
                continue
            if st_val in ("pending", "manager_approved"):
                pending_adv.append(adv)

    eff_org_bundle = get_effective_org_state(org_settings or {})
    ot_approval_enabled = bool(eff_org_bundle.get("overtime_requires_approval", True))

    pending_ot: List[Dict[str, Any]] = []
    for att in (attendance_logs if ot_approval_enabled else []):
        if int(att.get("overtime_minutes") or 0) <= 0:
            continue
        st_ot = (att.get("overtime_status") or "").strip().lower()
        if st_ot in ("approved", "rejected", "none", ""):
            continue

        req_emp_id = str(att.get("employee_id") or "")
        req_emp_obj = emp_by_any_id.get(req_emp_id, {})
        req_role_ot = str(req_emp_obj.get("role") or "employee").strip().lower()
        req_senior_id = str(req_emp_obj.get("senior_id") or "").strip() if req_role_ot == "employee" else ""
        raw_mgr_ot = str(req_emp_obj.get("direct_manager_id") or "").strip()
        req_mgr_id = "" if (raw_mgr_ot and raw_mgr_ot in gm_ids) else raw_mgr_ot

        eff_st_ot = st_ot
        if st_ot == "pending_senior" and not req_senior_id:
            eff_st_ot = "pending_manager" if req_mgr_id else "pending_gm"
        elif st_ot == "pending_manager" and not req_mgr_id:
            eff_st_ot = "pending_gm"

        if eff_st_ot == "pending_senior":
            if req_senior_id and req_senior_id in user_ids:
                pending_ot.append(att)
        elif eff_st_ot == "pending_manager":
            if req_mgr_id and req_mgr_id in user_ids:
                pending_ot.append(att)
        elif eff_st_ot == "pending_gm":
            if user_role == "general_manager":
                pending_ot.append(att)

    return {
        "leaves": pending_leaves,
        "pr": pending_pr,
        "advances": pending_adv,
        "overtime": pending_ot,
    }


import json as _notif_json
from db import fetch_table as _fetch_table_notif

_NOTIF_SEEN_PATH = "/tmp/osama_lab_seen_pr_adv_notifs.json"


def build_default_permissions_for_role(role_str: str) -> Dict[str, Any]:
    r_l = str(role_str or "employee").strip().lower()
    is_gm = r_l == "general_manager"
    is_exec = r_l in ("general_manager", "chairman", "vice_chairman")
    eff_base = get_effective_permissions({"role": r_l})
    perms_out: Dict[str, Any] = {
        "screen_dashboard": True,
        "screen_leaves": True,
        "sub_leaves_create": True,
        "sub_leaves_log": True,
        "sub_leaves_bal": True,
        "sub_leaves_notif": True,
        "sub_leaves_all_bal": is_gm or r_l in ("chairman", "vice_chairman", "hr"),
        "screen_pr": True,
        "sub_pr_add": is_gm or r_l in ("manager", "senior"),
        "sub_pr_track": True,
        "screen_adv": True,
        "sub_adv_req": True,
        "sub_adv_track": True,
        "sub_adv_notif": True,
        "sub_adv_carryover": is_gm,
        "sub_adv_manage": is_gm,
        "screen_pr_adv": True,
        "screen_att_pay": True,
        "sub_att_sheet": True,
        "sub_att_upload": is_gm or r_l in ("hr", "manager"),
        "sub_att_ot": is_gm,
        "sub_pay_my": True,
        "sub_pay_all": is_gm or r_l in ("hr", "chairman"),
        "screen_approvals": True,
        "approve_leaves": bool(eff_base.get("approve_leaves")),
        "approve_rewards": bool(eff_base.get("approve_rewards")),
        "approve_penalties": bool(eff_base.get("approve_penalties")),
        "approve_advances": r_l == "vice_chairman",
        "approve_overtime": bool(eff_base.get("approve_overtime")),
        "manage_payroll": bool(eff_base.get("manage_payroll")),
        "screen_reports": is_exec,
        "view_all_reports": is_exec,
        "screen_regulations": True,
        "screen_complaints": True,
        "create_complaints": is_gm,
        "sub_cmp_reply": True,
        "sub_cmp_decision": is_gm or r_l in ("senior", "manager", "chairman"),
        "sub_cmp_log": True,
        "sub_cmp_int_create": (not is_gm) and r_l != "chairman",
        "sub_cmp_int_reply": is_gm or r_l in ("chairman", "vice_chairman"),
        "sub_cmp_int_log": True,
        "screen_kpis": True,
        "screen_profile": True,
        "screen_admin": is_gm or r_l == "hr",
        "sub_admin_emp": is_gm or r_l == "hr",
        "sub_admin_org": is_gm or r_l == "hr",
        "sub_admin_perms": is_gm or r_l == "hr",
        "sub_admin_kpi_cfg": is_gm or r_l == "hr",
        "manage_settings": is_gm or r_l == "hr",
        "is_monitor_only": r_l == "chairman",
    }
    return perms_out


def _parse_raw_permissions(emp_obj: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(emp_obj, dict):
        return {}
    raw = emp_obj.get("permissions")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = _notif_json.loads(raw)
            if isinstance(parsed, dict):
                return dict(parsed)
        except Exception:
            pass
    return {}


def _perm_bool(p_dict: Dict[str, Any], key: str, default_val: bool) -> bool:
    if key not in p_dict or p_dict[key] is None:
        return bool(default_val)
    val = p_dict[key]
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return bool(val)



def _normalize_adv_notif_status(raw_st: Any) -> str:
    st_low = str(raw_st or "").strip().lower()
    if st_low in ("gm_approved", "approved"):
        return "approved"
    if st_low == "rejected":
        return "rejected"
    return st_low


def _hydrate_db_seen_notifs_for_user(uid: str) -> set:
    if not uid:
        return set()
    db_cache_key = f"_db_seen_notifs_loaded_{uid}"
    if db_cache_key in st.session_state and isinstance(st.session_state[db_cache_key], set):
        return set(st.session_state[db_cache_key])
    loaded_from_db: set = set()
    try:
        rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=1500)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("action") or "").strip() != "mark_notif_seen":
                continue
            row_uid = str(row.get("by_user_id") or "").strip()
            det = str(row.get("details") or "").strip()
            if ":::" in det:
                u_part, keys_json = det.split(":::", 1)
                if u_part.strip() != uid and row_uid != uid:
                    continue
                try:
                    arr = _notif_json.loads(keys_json)
                    if isinstance(arr, list):
                        loaded_from_db.update(str(x).strip() for x in arr if str(x).strip())
                except Exception:
                    pass
            elif row_uid == uid and det:
                loaded_from_db.add(det)
    except Exception:
        pass
    st.session_state[db_cache_key] = set(loaded_from_db)
    return loaded_from_db


def _load_persisted_seen_notifs(uid: str) -> set:
    if not uid:
        return set()
    out = set(st.session_state.get(f"seen_pr_adv_notif_ids_{uid}") or [])
    out.update(_hydrate_db_seen_notifs_for_user(uid))
    try:
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                raw_m = _notif_json.load(f)
            if isinstance(raw_m, dict) and isinstance(raw_m.get(uid), list):
                out.update(str(x) for x in raw_m[uid])
    except Exception:
        pass
    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(out)
    return out


def _save_persisted_seen_notifs(uid: str, seen_set: set) -> None:
    if not uid:
        return
    clean_seen = {str(x).strip() for x in seen_set if str(x).strip()}
    prev_db = _hydrate_db_seen_notifs_for_user(uid)
    newly_seen = sorted(clean_seen - prev_db)

    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(clean_seen)
    st.session_state[f"_db_seen_notifs_loaded_{uid}"] = set(clean_seen)

    try:
        raw_m: Dict[str, Any] = {}
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                loaded = _notif_json.load(f)
            if isinstance(loaded, dict):
                raw_m = loaded
        raw_m[uid] = list(clean_seen)
        with open(_NOTIF_SEEN_PATH, "w", encoding="utf-8") as f:
            _notif_json.dump(raw_m, f, ensure_ascii=False)
    except Exception:
        pass

    if newly_seen:
        try:
            # Save in chunks so details text stays compact and always persists in Supabase audit_log
            for i in range(0, len(newly_seen), 40):
                chunk = newly_seen[i : i + 40]
                write_audit_log(
                    "notifications",
                    "mark_notif_seen",
                    "اطلاع",
                    f"{uid}:::{_notif_json.dumps(chunk, ensure_ascii=False)}",
                    by_name="",
                    by_user_id=uid,
                )
        except Exception:
            pass


def _build_pr_notif_key(pr: Dict[str, Any]) -> str:
    st_norm = str(pr.get("status") or "").strip().lower()
    return (
        f"pr_{str(pr.get('id') or '').strip()}_"
        f"{str(pr.get('entry_type') or '').strip().lower()}_"
        f"{st_norm}"
    )


def _build_adv_notif_key(adv: Dict[str, Any]) -> str:
    st_norm = _normalize_adv_notif_status(adv.get("status"))
    return f"adv_{str(adv.get('id') or '').strip()}_{st_norm}"


def _collect_employee_pr_only_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    seen_local = set()
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p in ("approved", "rejected"):
            k = _build_pr_notif_key(pr)
            if k not in seen_local:
                seen_local.add(k)
                keys_out.append(k)
    return keys_out


def _get_direct_subordinate_ids_for_adv_notif(
    current_user: Dict[str, Any],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> set:
    my_ids = _emp_identifiers(current_user)
    if not my_ids or not employees:
        return set()
    sub_ids = set()
    for e in employees:
        e_ids = _emp_identifiers(e)
        if not e_ids or (e_ids & my_ids):
            continue
        dm_id = str(e.get("direct_manager_id") or "").strip()
        if dm_id and dm_id in my_ids:
            sub_ids.update(e_ids)
    return sub_ids


def _collect_employee_adv_only_notif_items(
    current_user: Dict[str, Any],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    user_role = str(current_user.get("role") or "employee").strip().lower()
    is_gm = user_role == "general_manager"
    sub_ids = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)
    keys_out: List[str] = []
    seen_local = set()
    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if st_a not in ("gm_approved", "approved", "rejected"):
            continue
        base_k = _build_adv_notif_key(adv)
        if base_k in seen_local:
            continue
        if aid_emp in my_ids:
            seen_local.add(base_k)
            keys_out.append(base_k)
        elif sub_ids and aid_emp in sub_ids and st_a in ("gm_approved", "approved"):
            seen_local.add(base_k)
            keys_out.append(base_k)
        elif is_gm:
            seen_local.add(base_k)
            keys_out.append(base_k)
    return keys_out


def _collect_employee_pr_adv_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    return (
        _collect_employee_pr_only_notif_items(current_user, penalties_rewards)
        + _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
    )


def mark_employee_pr_adv_notifications_seen(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> None:
    uid = str(current_user.get("id") or "")
    if not uid:
        return
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances, employees=employees)
    seen_set = _load_persisted_seen_notifs(uid)
    seen_set.update(all_keys)
    _save_persisted_seen_notifs(uid, seen_set)
    st.session_state[f"pr_adv_notif_acked_len_{uid}"] = len(all_keys)


def get_employee_pr_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت فقط."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    pr_keys = _collect_employee_pr_only_notif_items(current_user, penalties_rewards)
    acked_len = st.session_state.get(f"pr_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(pr_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in pr_keys if k not in seen_ids)


def get_employee_adv_notifications_count(
    current_user: Dict[str, Any],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """حساب عدد الإشعارات الجديدة الخاصة بالسلف المعتمدة (للموظف وللمدير المباشر)."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    adv_keys = _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
    acked_len = st.session_state.get(f"adv_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(adv_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in adv_keys if k not in seen_ids)


def get_employee_pr_adv_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت والسلف التي أنشأها أو اعتمدها المدير/السينيور."""
    return (
        get_employee_pr_notifications_count(current_user, penalties_rewards)
        + get_employee_adv_notifications_count(current_user, advances)
    )

def _build_leave_notif_key(lr: Dict[str, Any]) -> str:
    st_norm = str(lr.get("status") or "").strip().lower()
    return f"leave_{str(lr.get('id') or '').strip()}_{st_norm}"


def _collect_employee_leave_notif_items(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    seen_local = set()
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "").strip()
        req_user = str(lr.get("employee_user_id") or "").strip()
        if req_emp not in my_ids and (not req_user or req_user not in my_ids):
            continue
        st_l = str(lr.get("status") or "").strip().lower()
        if st_l == "approved" or st_l.startswith("rejected"):
            k = _build_leave_notif_key(lr)
            if k not in seen_local:
                seen_local.add(k)
                keys_out.append(k)
    return keys_out


def get_employee_leave_notifications_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
) -> int:
    """حساب عدد إشعارات الإجازات الجديدة للموظف (أي رفض من البديل أو السينيور أو المدير المباشر أو المدير العام، أو الاعتماد)."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    lv_keys = _collect_employee_leave_notif_items(current_user, leave_requests)
    acked_len = st.session_state.get(f"leave_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(lv_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in lv_keys if k not in seen_ids)





def get_pending_approvals_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
    org_settings: Optional[Dict[str, Any]] = None,
) -> int:
    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees, org_settings=org_settings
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
    hrs_clean = f"{float(w_hrs_val):g}"
    hrs_text = f"{hrs_clean} ساعة" if float(w_hrs_val) in (1.0, 2.0) or float(w_hrs_val) > 10 else f"{hrs_clean} ساعات"
    base_sal_val = float(current_user.get("base_salary") or 0)
    emp_name_disp = str(current_user.get("name_ar") or "—").strip()
    job_title_disp = str(current_user.get("job_title") or current_user.get("role") or "—").strip()

    st.markdown(
        """
        <style>
            .emp-prof-tbl-wrap {
                width: 100%;
                overflow-x: auto;
                direction: rtl;
                margin: 10px 0 18px 0;
            }
            .emp-prof-tbl {
                width: 100%;
                border-collapse: collapse;
                direction: rtl;
                font-family: 'Cairo', sans-serif;
                background: #ffffff;
                border-radius: 10px;
                overflow: hidden;
                box-shadow: 0 2px 8px rgba(15, 76, 92, 0.06);
            }
            .emp-prof-tbl th {
                background: #dbeafe;
                color: #0f172a;
                font-weight: 800 !important;
                font-size: 16.5px !important;
                padding: 12px 14px;
                border: 1px solid #cbd5e1;
                text-align: center !important;
                width: 22%;
                white-space: nowrap;
            }
            .emp-prof-tbl td {
                background: #ffffff;
                color: #0f172a;
                font-weight: 700 !important;
                font-size: 16.5px !important;
                padding: 12px 14px;
                border: 1px solid #cbd5e1;
                text-align: center !important;
                width: 28%;
            }
            .emp-prof-tbl td.emp-name-big {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
            }
            .pwd-sec-heading {
                font-size: 17px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 6px 0 12px 0 !important;
            }
            .pwd-compact-wrap {
                max-width: 460px !important;
                margin: 0 auto !important;
            }
            .pwd-lbl-center {
                font-size: 14.5px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .pwd-compact-wrap [data-testid="stTextInput"] {
                max-width: 340px !important;
                margin: 0 auto 6px auto !important;
            }
            .pwd-compact-wrap input {
                text-align: center !important;
                font-weight: 700 !important;
                font-size: 15px !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    profile_table_html = (
        "<div class='emp-prof-tbl-wrap'>"
        "<table class='emp-prof-tbl'>"
        "<tbody>"
        "<tr>"
        "<th>اسم الموظف</th>"
        f"<td class='emp-name-big'>{emp_name_disp}</td>"
        "<th>الدرجة الوظيفية</th>"
        f"<td>{job_title_disp}</td>"
        "</tr>"
        "<tr>"
        "<th>السينيور</th>"
        f"<td>{senior_name}</td>"
        "<th>المدير المباشر</th>"
        f"<td>{manager_name}</td>"
        "</tr>"
        "<tr>"
        "<th>وقت العمل</th>"
        f"<td>من {w_start_disp} إلى {w_end_disp}</td>"
        "<th>عدد ساعات العمل</th>"
        f"<td>{hrs_text}</td>"
        "</tr>"
        "<tr>"
        "<th>المرتب الأساسي</th>"
        f"<td colspan='3'>{base_sal_val:,.2f} جنيه</td>"
        "</tr>"
        "</tbody>"
        "</table>"
        "</div>"
    )
    st.markdown(profile_table_html, unsafe_allow_html=True)

    st.divider()
    st.markdown('<div class="pwd-sec-heading">🔑 تغيير الباسورد</div>', unsafe_allow_html=True)
    st.markdown('<div class="pwd-compact-wrap">', unsafe_allow_html=True)
    with st.form("profile_pwd_update_form", clear_on_submit=True):
        st.markdown('<div class="pwd-lbl-center">الباسورد الحالي</div>', unsafe_allow_html=True)
        old_p = st.text_input("الباسورد الحالي", type="password", label_visibility="collapsed")

        st.markdown('<div class="pwd-lbl-center">الباسورد الجديد</div>', unsafe_allow_html=True)
        new_p = st.text_input("الباسورد الجديد", type="password", label_visibility="collapsed")

        st.markdown('<div class="pwd-lbl-center">تأكيد الباسورد الجديد</div>', unsafe_allow_html=True)
        conf_p = st.text_input("تأكيد الباسورد الجديد", type="password", label_visibility="collapsed")

        st.write("")
        b_save, b_ref = st.columns(2)
        with b_save:
            do_save_pwd_btn = st.form_submit_button("💾 تغيير الباسورد", type="primary", use_container_width=True)
        with b_ref:
            do_refresh_btn = st.form_submit_button("🔄 تحديث البيانات", use_container_width=True)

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
    st.markdown("</div>", unsafe_allow_html=True)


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
        st.info("حساب رئيس مجلس الإدارة مخصص للمتابعة والاطلاع فقط بدون صلاحية موافقات.")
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
        e_ids_lr = {str(lr.get("employee_id") or "").strip(), str(lr.get("employee_user_id") or "").strip(), str(lr.get("backup_employee_id") or "").strip()} - {""}
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (e_ids_lr & allowed_filter_emp_ids) or (str(lr.get("backup_employee_id") or "").strip() in _emp_identifiers(current_user)):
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

    def _matches_emp_filter(emp_name_str: str, emp_id_str: str, emp_user_str: str = "", backup_id_str: str = "") -> bool:
        ids_set = {x for x in [str(emp_id_str or "").strip(), str(emp_user_str or "").strip()] if x}
        if user_role not in ("general_manager", "chairman", "vice_chairman", "hr"):
            is_backup_for_me = bool(backup_id_str and str(backup_id_str).strip() in _emp_identifiers(current_user))
            if not is_backup_for_me and ids_set and not (ids_set & allowed_filter_emp_ids):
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
            str(lr.get("backup_employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الإجازات") and filtered_leaves:
        st.markdown('<div class="app-inbox-sec-center">موافقات الإجازات</div>', unsafe_allow_html=True)
        _gm_ids_inbox = {
            str(x).strip()
            for e in employees
            if str(e.get("role") or "").strip().lower() == "general_manager"
            for x in (e.get("id"), e.get("team_user_id"))
            if x
        }
        for lr in filtered_leaves:
            st_val = (lr.get("status") or "").strip().lower()
            _b_id_loop = str(lr.get("backup_employee_id") or "").strip()
            _b_emp_loop = emp_by_id.get(_b_id_loop) or next((e for e in employees if _b_id_loop and _b_id_loop in _emp_identifiers(e)), {})
            _b_ids_loop = _emp_identifiers(_b_emp_loop) | ({_b_id_loop} if _b_id_loop else set())
            _is_acting_as_backup = (st_val == "pending_backup") and bool(_b_ids_loop & _emp_identifiers(current_user))
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            req_role_box = str(req_emp_obj.get("role") or "employee").strip().lower()
            eff_senior_id_box = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip() if req_role_box == "employee" else ""
            raw_mgr_box = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
            eff_mgr_id = "" if (raw_mgr_box and raw_mgr_box in _gm_ids_inbox) else raw_mgr_box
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
                app_btn_lbl = "✅ موافقة كبديل" if (st_val == "pending_backup" or _is_acting_as_backup) else "✅ موافقة"
                if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    if st_val == "pending_backup":
                        stage = "backup"
                        if eff_senior_id_box:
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
        emp_by_any_inbox: Dict[str, Dict[str, Any]] = {}
        for _ei in employees:
            for _ki in _emp_identifiers(_ei):
                emp_by_any_inbox[_ki] = _ei

        for adv in filtered_adv:
            emp_id_adv = str(adv.get("employee_id") or "").strip()
            emp_o = emp_by_id.get(emp_id_adv) or emp_by_any_inbox.get(emp_id_adv) or {}
            emp_all_ids_adv = _emp_identifiers(emp_o) | ({emp_id_adv} if emp_id_adv else set())

            base_sal_v = round_half_up_2(float(emp_o.get("base_salary") or 0))
            fixed_allow_v = round_half_up_2(sum(extract_active_fixed_allowances(emp_o).values()))
            emp_salary_total_v = round_half_up_2(base_sal_v + fixed_allow_v)

            # السلف المتبقية على الموظف (المعتمدة وغير المسددة بالكامل قبل هذه السلفة)
            emp_approved_advs = [
                a_item for a_item in advances
                if str(a_item.get("employee_id") or "").strip() in emp_all_ids_adv
                and str(a_item.get("id") or "") != str(adv.get("id") or "")
                and str(a_item.get("status") or "").strip().lower() in ("gm_approved", "approved")
                and float(a_item.get("remaining_amount") or 0) > 0
            ]
            prev_remaining_total = round_half_up_2(
                sum(float(a_item.get("remaining_amount") or 0) for a_item in emp_approved_advs)
            )

            # الشهر الإداري لبداية خصم السلفة المقدّمة
            target_admin_ym = str(adv.get("start_payroll_month") or "").strip()[:7]
            if len(target_admin_ym) != 7 or "-" not in target_admin_ym:
                req_dt_p = parse_date_safe(adv.get("request_date")) or date.today()
                target_admin_ym = get_payroll_cycle_key_for_date(req_dt_p)

            # حساب آخر شهر لسداد السلفة (من السلف السابقة + السلفة الحالية)
            end_months_candidates: List[str] = []
            for a_prev in emp_approved_advs:
                rem_p = round_half_up_2(float(a_prev.get("remaining_amount") or 0))
                if rem_p <= 0:
                    continue
                cnt_p = max(1, int(a_prev.get("installments_count") or 1))
                m_inst_p = round_half_up_2(float(a_prev.get("monthly_installment") or rem_p))
                l_inst_p = round_half_up_2(float(a_prev.get("last_installment_amount") or m_inst_p))
                s_m_p = str(a_prev.get("start_payroll_month") or target_admin_ym)[:7]
                rem_left_p = rem_p
                last_slot_p = s_m_p
                for idx_p in range(cnt_p):
                    if rem_left_p <= 0:
                        break
                    inst_a_p = l_inst_p if (idx_p == cnt_p - 1 and l_inst_p > 0) else m_inst_p
                    inst_a_p = min(inst_a_p, rem_left_p)
                    last_slot_p = _add_months_ym(s_m_p, idx_p)
                    rem_left_p = round_half_up_2(rem_left_p - inst_a_p)
                if last_slot_p:
                    end_months_candidates.append(last_slot_p)

            cur_cnt_adv = max(1, int(adv.get("installments_count") or 1))
            cur_last_ym = _add_months_ym(target_admin_ym, cur_cnt_adv - 1)
            end_months_candidates.append(cur_last_ym)
            final_last_repayment_ym = max(end_months_candidates) if end_months_candidates else cur_last_ym

            # مقدار الخصم المجمع في الشهر الإداري لبداية السلفة (أقساط السلف السابقة المستحقة في هذا الشهر + قسط السلفة الجديدة)
            existing_due_in_target_ym = 0.0
            for cid_a in emp_all_ids_adv:
                s_info = get_employee_monthly_advances_summary(cid_a, target_admin_ym, emp_approved_advs)
                existing_due_in_target_ym = round_half_up_2(existing_due_in_target_ym + float(s_info.get("total_due") or 0))
            new_adv_first_inst = round_half_up_2(
                float(adv.get("monthly_installment") or adv.get("total_amount") or 0)
            )
            combined_month_deduction = round_half_up_2(existing_due_in_target_ym + new_adv_first_inst)

            mode_ar = (
                "خصم كامل في نفس الشهر"
                if adv.get("repayment_mode") == "single_month"
                else f"تقسيط على {cur_cnt_adv} شهر"
            )
            stage_adv_ar = "في انتظار اعتماد نائب رئيس مجلس الإدارة"
            th_adv = "".join(
                f"<th>{c}</th>"
                for c in [
                    "اسم الموظف",
                    "المرتب (ج)",
                    "السلف المتبقية (ج)",
                    "إجمالي السلفة المطلوبة (ج)",
                    "نظام السداد",
                    "القسط الشهري",
                    "بداية الخصم",
                    "آخر شهر للسداد",
                    f"إجمالي خصم شهر ({target_admin_ym})",
                    "الحالة",
                ]
            )
            td_adv = "".join(
                f"<td>{v}</td>"
                for v in [
                    emp_o.get("name_ar") or "—",
                    f"{emp_salary_total_v:,.2f} ج",
                    f"{prev_remaining_total:,.2f} ج",
                    f"{float(adv.get('total_amount') or 0):,.2f} ج",
                    mode_ar,
                    f"{new_adv_first_inst:,.2f} ج",
                    target_admin_ym,
                    final_last_repayment_ym,
                    f"{combined_month_deduction:,.2f} ج",
                    stage_adv_ar,
                ]
            )
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_adv}</tr></thead><tbody><tr>{td_adv}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if adv.get("reason"):
                st.caption(f"السبب: {adv.get('reason')}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if user_role == "vice_chairman":
                    if st.button("✅ موافقة", key=f"unif_vc_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "vc_approved_advance",
                            "اعتماد",
                            f"اعتماد نائب رئيس مجلس الإدارة لسلفة {emp_o.get('name_ar', '')} (إشعار للموظف بالاعتماد)",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if user_role == "vice_chairman":
                    if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}", use_container_width=True):
                        update_record("advances", adv["id"], {"status": "rejected"})
                        write_audit_log(
                            "advances",
                            "vc_rejected_advance",
                            "رفض",
                            f"رفض نائب رئيس مجلس الإدارة لسلفة {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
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
        _gm_ids_ot = {
            str(x).strip()
            for e in employees
            if str(e.get("role") or "").strip().lower() == "general_manager"
            for x in (e.get("id"), e.get("team_user_id"))
            if x
        }
        for rec in filtered_ot:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            emp_o_role = str(emp_o.get("role") or "employee").strip().lower()
            has_sen_ot = bool(str(emp_o.get("senior_id") or "").strip()) if emp_o_role == "employee" else False
            raw_mgr_o = str(emp_o.get("direct_manager_id") or "").strip()
            has_mgr = bool(raw_mgr_o and raw_mgr_o not in _gm_ids_ot)
            raw_st_ot = (rec.get("overtime_status") or "").strip().lower()
            st_ot = raw_st_ot
            if raw_st_ot == "pending_senior" and not has_sen_ot:
                st_ot = "pending_manager" if has_mgr else "pending_gm"
            elif raw_st_ot == "pending_manager" and not has_mgr:
                st_ot = "pending_gm"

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
                if st_ot == "pending_gm" and user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_gm_one_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "approved",
                            "overtime_manager_by": user_id,
                            "overtime_gm_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_gm_approved",
                            "اعتماد",
                            f"اعتماد المدير العام لوقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_senior":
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
    ann_total = float(Decimal(str(my_bal.get("annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    ann_used = float(Decimal(str(my_bal.get("used_annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    annual_rem = float(Decimal(str(ann_total - ann_used)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    cas_total = float(Decimal(str(my_bal.get("casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    cas_used = float(Decimal(str(my_bal.get("used_casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    casual_rem = float(Decimal(str(cas_total - cas_used)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    raw_p_lv = _parse_raw_permissions(current_user)
    if user_role == "general_manager":
        can_manage_all_balances = True
        show_lv_create = True
        show_lv_log = True
        show_lv_bal = True
        show_lv_notif = _perm_bool(raw_p_lv, "sub_leaves_notif", True)
    else:
        can_manage_all_balances = _perm_bool(
            raw_p_lv,
            "sub_leaves_all_bal",
            user_role in ("chairman", "vice_chairman", "hr"),
        )
        show_lv_create = _perm_bool(raw_p_lv, "sub_leaves_create", True)
        show_lv_log = _perm_bool(raw_p_lv, "sub_leaves_log", True)
        show_lv_bal = _perm_bool(raw_p_lv, "sub_leaves_bal", True)
        show_lv_notif = _perm_bool(raw_p_lv, "sub_leaves_notif", True)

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
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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

    with st.container(key="subtabs_pill_leaves"):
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
                        _chosen_type_with_org = {**chosen_type, "_org_settings": get_effective_org_state(org_settings)}
                        pol_sub = get_resolved_leave_policy(_chosen_type_with_org, org_settings=get_effective_org_state(org_settings))
                        ok, msg = validate_leave_request(
                            employee=current_user,
                            leave_type=_chosen_type_with_org,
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
                                "deducts": bool(pol_sub["deduct_mode"] in ("annual", "casual")),
                                "balance_field": pol_sub["deduct_mode"] if pol_sub["deduct_mode"] in ("annual", "casual") else None,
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
                            st.session_state["leave_req_success_flash"] = "✅ تم إرسال طلب الإجازة بنجاح."
                            st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

    if st.session_state.get("leave_req_success_flash"):
        st.success(st.session_state.pop("leave_req_success_flash"))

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
                _lv_st_ar_map = {
                    "pending": "قيد المراجعة",
                    "pending_backup": "بانتظار موافقة البديل",
                    "pending_senior": "بانتظار موافقة السينيور",
                    "pending_manager": "بانتظار موافقة المدير المباشر",
                    "pending_gm": "بانتظار اعتماد المدير العام",
                    "approved": "✅ معتمدة",
                    "rejected_backup": "❌ مرفوضة من البديل",
                    "rejected_senior": "❌ مرفوضة من السينيور",
                    "rejected_manager": "❌ مرفوضة من المدير المباشر",
                    "rejected_gm": "❌ مرفوضة من المدير العام",
                    "rejected": "❌ مرفوضة",
                    "cancelled_by_employee": "ملغاة من الموظف",
                    "cancelled": "ملغاة",
                }
                _raw_lv_st = str(lr.get("status") or "").strip().lower()
                status_label = _lv_st_ar_map.get(_raw_lv_st, lr.get("status") or "—")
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

    elif active_sub == "notif_leaves":
        if my_ids:
            _seen_lv = _load_persisted_seen_notifs(user_id)
            _lv_keys_now = _collect_employee_leave_notif_items(current_user, leave_requests)
            _seen_lv.update(_lv_keys_now)
            _save_persisted_seen_notifs(user_id, _seen_lv)
            st.session_state[f"leave_only_notif_acked_len_{user_id}"] = len(_lv_keys_now)

        my_decided_leaves = [
            lr for lr in leave_requests
            if (
                str(lr.get("employee_id") or "").strip() in my_ids
                or str(lr.get("employee_user_id") or "").strip() in my_ids
            )
            and (
                str(lr.get("status") or "").strip().lower() == "approved"
                or str(lr.get("status") or "").strip().lower().startswith("rejected")
            )
        ]

        st.markdown('<div class="lv-center-heading">🔔 إشعارات قرارات طلبات الإجازة الخاصة بك</div>', unsafe_allow_html=True)
        if not my_decided_leaves:
            st.info("لا توجد إشعارات موافقة أو رفض على طلبات الإجازة الخاصة بك حالياً.")
        else:
            stage_reject_ar = {
                "rejected_backup": "الموظف البديل",
                "rejected_senior": "السينيور",
                "rejected_manager": "المدير المباشر",
                "rejected_gm": "المدير العام",
                "rejected": "الإدارة",
            }
            for lr_item in my_decided_leaves:
                st_low = str(lr_item.get("status") or "").strip().lower()
                t_name_disp = str(lr_item.get("type_name") or lr_item.get("type_code") or "إجازة").strip()
                s_p = parse_date_safe(lr_item.get("start_date"))
                e_p = parse_date_safe(lr_item.get("end_date"))
                period_str = (
                    f"من {s_p.strftime('%d/%m/%Y') if s_p else str(lr_item.get('start_date') or '')[:10]} "
                    f"إلى {e_p.strftime('%d/%m/%Y') if e_p else str(lr_item.get('end_date') or '')[:10]}"
                )
                days_v = lr_item.get("days") or 0
                approvals_list = lr_item.get("approvals") if isinstance(lr_item.get("approvals"), list) else []
                last_dec = approvals_list[-1] if approvals_list else {}
                actor_name = str(last_dec.get("name") or "").strip()
                dec_notes = str(last_dec.get("notes") or "").strip()

                if st_low == "approved":
                    by_txt = f" ({actor_name})" if actor_name else ""
                    note_html = f"<br/><strong>ملاحظة:</strong> {dec_notes}" if dec_notes else ""
                    st.markdown(
                        f"""
                        <div style="background:#f0fdf4;border:1.5px solid #86efac;border-right:6px solid #16a34a;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                            <div style="font-size:15.5px;font-weight:800;color:#14532d;margin-bottom:4px;">✅ تمت الموافقة النهائية على طلب الإجازة ({t_name_disp})</div>
                            <div style="font-size:14.5px;font-weight:700;color:#1e293b;line-height:1.6;">
                                تم اعتماد إجازتك <strong>{period_str}</strong> لمدة <strong>{days_v} يوم</strong> بواسطة <strong>المدير العام{by_txt}</strong>.
                                {note_html}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                else:
                    rejector_role_ar = stage_reject_ar.get(st_low, "المسؤول")
                    by_txt = f" ({actor_name})" if actor_name else ""
                    note_html = f"<br/><strong>سبب / ملاحظة الرفض:</strong> {dec_notes}" if dec_notes else ""
                    st.markdown(
                        f"""
                        <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                            <div style="font-size:15.5px;font-weight:800;color:#991b1b;margin-bottom:4px;">❌ تم رفض طلب الإجازة ({t_name_disp})</div>
                            <div style="font-size:14.5px;font-weight:700;color:#7f1d1d;line-height:1.6;">
                                تم رفض طلب إجازتك <strong>{period_str}</strong> لمدة <strong>{days_v} يوم</strong> من قِبل <strong>{rejector_role_ar}{by_txt}</strong>.
                                {note_html}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

    elif active_sub == "all_bal" and can_manage_all_balances:
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        st.markdown(
            """
            <style>
                .bal-admin-bar {
                    background: #f8fafc;
                    border: 1.5px solid #cbd5e1;
                    border-radius: 12px;
                    padding: 12px 16px;
                    margin: 6px 0 14px 0;
                    text-align: center;
                }
                .bal-edit-card {
                    background: #ffffff;
                    border: 2px solid #0f4c5c;
                    border-radius: 14px;
                    padding: 16px 18px;
                    margin: 10px 0 16px 0;
                    box-shadow: 0 4px 14px rgba(15, 76, 92, 0.10);
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        # شريط التحديث الجماعي المبسط (يسحب مباشرة من إعدادات النظام ويحافظ على المستخدم)
        st.markdown('<div class="bal-admin-bar">', unsafe_allow_html=True)
        b_chk_c, b_btn_c = st.columns([2.4, 1.8])
        with b_chk_c:
            is_new_year_reset = st.checkbox(
                "تجديد بداية سنة جديدة (تصفير المستخدم للجميع)",
                value=False,
                key="bulk_bal_new_year_reset_chk",
            )
        with b_btn_c:
            if can_manage_all_balances or perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث أرصدة الإجازات", type="primary", use_container_width=True, key="bulk_sync_all_bals_btn"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=def_ann,
                            casual_base=def_cas,
                            is_annual_reset=is_new_year_reset,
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
                                "used_annual": 0.0 if is_new_year_reset else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0.0 if is_new_year_reset else float(existing_b.get("used_casual") or 0),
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
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} من إعدادات النظام (اعتيادي: {def_ann:g}، عارضة: {def_cas:g}، تصفير المستخدم: {is_new_year_reset})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث أرصدة الإجازات من إعدادات النظام مع الحفاظ على رصيد المستخدم.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        # نافذة تعديل رصيد موظف محدد عند الضغط على زر (تعديل) بجانب اسمه
        editing_emp_id = str(st.session_state.get("editing_single_bal_emp_id") or "").strip()
        if editing_emp_id:
            target_edit_emp = next((e for e in employees if str(e.get("id") or "") == editing_emp_id), None)
            if target_edit_emp:
                ex_b_s = bal_by_emp.get(str(target_edit_emp["id"])) or bal_by_emp.get(str(target_edit_emp.get("team_user_id") or "")) or {}
                cur_ann_s = round_half_up_2(float(ex_b_s.get("annual") or 0.0))
                cur_cas_s = round_half_up_2(float(ex_b_s.get("casual") or 0.0))
                cur_u_ann_s = round_half_up_2(float(ex_b_s.get("used_annual") or 0.0))
                cur_u_cas_s = round_half_up_2(float(ex_b_s.get("used_casual") or 0.0))

                pro_ann_s, pro_cas_s, pro_note_s = calculate_prorated_leave_entitlement(
                    target_edit_emp.get("hire_date"),
                    admin_year=admin_yr,
                    annual_base=def_ann,
                    casual_base=def_cas,
                    is_annual_reset=False,
                )

                st.markdown('<div class="bal-edit-card">', unsafe_allow_html=True)
                st.markdown(
                    f'<div class="lv-center-heading">✏️ تعديل رصيد الموظف: {target_edit_emp.get("name_ar")} (#{target_edit_emp.get("employee_no")})</div>',
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"تاريخ التعيين: `{str(target_edit_emp.get('hire_date') or '—')[:10]}` | "
                    f"الاستحقاق النسبي المقترح حسب تاريخ التعيين: اعتيادي `{pro_ann_s:g}` يوم ، عارضة `{pro_cas_s:g}` يوم ({pro_note_s})"
                )

                with st.form(f"edit_single_emp_bal_form_{editing_emp_id}"):
                    ec1, ec2, ec3, ec4 = st.columns(4)
                    with ec1:
                        st.markdown('<div class="lv-field-label-center">الاعتيادي / السنوي المستحق</div>', unsafe_allow_html=True)
                        inp_ann_s = st.number_input(
                            "الاعتيادي / السنوي المستحق",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(cur_ann_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec2:
                        st.markdown('<div class="lv-field-label-center">المستخدم من الاعتيادي</div>', unsafe_allow_html=True)
                        inp_u_ann_s = st.number_input(
                            "المستخدم من الاعتيادي",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(cur_u_ann_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec3:
                        st.markdown('<div class="lv-field-label-center">العارضة المستحق</div>', unsafe_allow_html=True)
                        inp_cas_s = st.number_input(
                            "العارضة المستحق",
                            min_value=0.0,
                            max_value=30.0,
                            value=float(cur_cas_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec4:
                        st.markdown('<div class="lv-field-label-center">المستخدم من العارضة</div>', unsafe_allow_html=True)
                        inp_u_cas_s = st.number_input(
                            "المستخدم من العارضة",
                            min_value=0.0,
                            max_value=30.0,
                            value=float(cur_u_cas_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )

                    btn_c1, btn_c2, btn_c3 = st.columns([1.4, 1.4, 1.0])
                    with btn_c1:
                        save_one_btn = st.form_submit_button("💾 حفظ رصيد الموظف", type="primary", use_container_width=True)
                    with btn_c2:
                        apply_pro_btn = st.form_submit_button("📐 تطبيق النسبي حسب التعيين", use_container_width=True)
                    with btn_c3:
                        cancel_one_btn = st.form_submit_button("✖️ إلغاء", use_container_width=True)

                    if cancel_one_btn:
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.rerun()

                    if apply_pro_btn:
                        final_a = round_half_up_2(pro_ann_s)
                        final_c = round_half_up_2(pro_cas_s)
                        final_ua = round_half_up_2(float(inp_u_ann_s))
                        final_uc = round_half_up_2(float(inp_u_cas_s))
                        if ex_b_s and ex_b_s.get("id"):
                            upsert_record(
                                "leave_balances",
                                {
                                    "id": ex_b_s["id"],
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                                on_conflict="id",
                            )
                        else:
                            insert_record(
                                "leave_balances",
                                {
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                            )
                        write_audit_log(
                            "leave_balances",
                            "prorate_single_employee_balance",
                            "تعديل",
                            f"تطبيق الاستحقاق النسبي للموظف {target_edit_emp.get('name_ar')} -> اعتيادي: {final_a:g}، عارضة: {final_c:g}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.success(f"✅ تم ضبط الرصيد النسبي للموظف ({target_edit_emp.get('name_ar')}).")
                        st.rerun()

                    if save_one_btn:
                        final_a = round_half_up_2(float(inp_ann_s))
                        final_c = round_half_up_2(float(inp_cas_s))
                        final_ua = round_half_up_2(float(inp_u_ann_s))
                        final_uc = round_half_up_2(float(inp_u_cas_s))
                        if ex_b_s and ex_b_s.get("id"):
                            upsert_record(
                                "leave_balances",
                                {
                                    "id": ex_b_s["id"],
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                                on_conflict="id",
                            )
                        else:
                            insert_record(
                                "leave_balances",
                                {
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                            )
                        write_audit_log(
                            "leave_balances",
                            "update_single_employee_balance",
                            "تعديل",
                            f"تعديل رصيد الموظف {target_edit_emp.get('name_ar')} -> اعتيادي: {final_a:g} (مستخدم {final_ua:g})، عارضة: {final_c:g} (مستخدم {final_uc:g})",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.success(f"✅ تم حفظ رصيد الموظف ({target_edit_emp.get('name_ar')}) بنجاح.")
                        st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

        # جدول أرصدة الموظفين مع زر (✏️ تعديل) بجانب كل موظف
        st.markdown(
            """
            <style>
                .bal-grid-hdr {
                    background: #dbeafe;
                    color: #0f172a;
                    font-weight: 800;
                    font-size: 13.5px;
                    padding: 9px 4px;
                    border: 1px solid #cbd5e1;
                    border-radius: 6px;
                    text-align: center;
                }
                .bal-grid-cell {
                    background: #ffffff;
                    color: #0f172a;
                    font-weight: 700;
                    font-size: 13.5px;
                    padding: 8px 4px;
                    border-bottom: 1px solid #e2e8f0;
                    text-align: center;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        hdr_cols = st.columns([2.2, 0.9, 1.2, 1.1, 0.9, 0.9, 1.0, 1.0, 1.0, 1.1])
        hdr_titles = [
            "الاسم",
            "الرقم",
            "التعيين",
            "اعتيادي مستحق",
            "مستخدم",
            "متبقي",
            "عارضة مستحق",
            "مستخدم عارضة",
            "متبقي عارضة",
            "تعديل",
        ]
        for hc, htitle in zip(hdr_cols, hdr_titles):
            hc.markdown(f"<div class='bal-grid-hdr'>{htitle}</div>", unsafe_allow_html=True)

        for idx_emp_b, emp in enumerate(employees):
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = float(Decimal(str(b.get("annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            ann_u = float(Decimal(str(b.get("used_annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            cas_t = float(Decimal(str(b.get("casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            cas_u = float(Decimal(str(b.get("used_casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            h_d = parse_date_safe(emp.get("hire_date"))
            h_disp = h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "—")[:10]

            r_cols = st.columns([2.2, 0.9, 1.2, 1.1, 0.9, 0.9, 1.0, 1.0, 1.0, 1.1])
            vals_row = [
                str(emp.get("name_ar") or "—"),
                str(emp.get("employee_no") or "—"),
                h_disp,
                f"{ann_t:g}",
                f"{ann_u:g}",
                f"{float(Decimal(str(ann_t - ann_u)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)):g}",
                f"{cas_t:g}",
                f"{cas_u:g}",
                f"{float(Decimal(str(cas_t - cas_u)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)):g}",
            ]
            for rc, v_txt in zip(r_cols[:-1], vals_row):
                rc.markdown(f"<div class='bal-grid-cell'>{v_txt}</div>", unsafe_allow_html=True)
            with r_cols[-1]:
                if emp.get("id") and st.button("✏️ تعديل", key=f"edit_bal_row_btn_{emp['id']}_{idx_emp_b}", use_container_width=True):
                    st.session_state["editing_single_bal_emp_id"] = str(emp["id"])
                    st.rerun()

# =====================================================================
# 4. الجزاءات والمكافآت والسلف
# =====================================================================
def render_penalties_rewards_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    _uid_mark = str(current_user.get("id") or "")
    _my_ids_mark = _emp_identifiers(current_user)
    if _my_ids_mark:
        _seen_all = _load_persisted_seen_notifs(_uid_mark)
        _pr_keys_now = []
        for _pr_m in penalties_rewards:
            if str(_pr_m.get("employee_id") or "").strip() in _my_ids_mark:
                _cr_m = str(_pr_m.get("created_by") or "").strip()
                _st_m = str(_pr_m.get("status") or "").strip().lower()
                if (_cr_m and _cr_m not in _my_ids_mark) or _st_m == "approved":
                    _pk_m = _build_pr_notif_key(_pr_m)
                    _seen_all.add(_pk_m)
                    _pr_keys_now.append(_pk_m)
        _save_persisted_seen_notifs(_uid_mark, _seen_all)
        st.session_state[f"pr_only_notif_acked_len_{_uid_mark}"] = len(_pr_keys_now)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    raw_p_pr = _parse_raw_permissions(current_user)
    if user_role in ("general_manager", "vice_chairman"):
        can_create_pr = True
        show_pr_track = True
    else:
        default_can_pr = (
            user_role in ("manager", "senior")
            or bool(perms.get("approve_penalties"))
            or bool(perms.get("approve_rewards"))
        )
        can_create_pr = _perm_bool(raw_p_pr, "sub_pr_add", default_can_pr) and not bool(perms.get("is_monitor_only"))
        show_pr_track = _perm_bool(raw_p_pr, "sub_pr_track", True)

    tab_defs: List[Tuple[str, str]] = []
    if can_create_pr:
        tab_defs.append(("add_pr", "➕ إنشاء الجزاءات والمكافآت"))
    if show_pr_track:
        tab_defs.append(("track_pr", "📊 تتبع الجزاءات والمكافآت"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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
    if st.session_state.get("pr_only_active_sub_btn") not in valid_pr_keys:
        st.session_state["pr_only_active_sub_btn"] = valid_pr_keys[0]

    with st.container(key="subtabs_pill_pr_only"):
        pr_cols = st.columns(len(tab_defs))
        for idx_pt, (t_key, t_lbl) in enumerate(tab_defs):
            is_sel = st.session_state["pr_only_active_sub_btn"] == t_key
            with pr_cols[idx_pt]:
                if st.button(
                    t_lbl,
                    key=f"pr_only_active_sub_btn_{t_key}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["pr_only_active_sub_btn"] = t_key
                    st.session_state["show_pr_create_modal"] = (t_key == "add_pr")
                    st.rerun()

    active_sub = str(st.session_state.get("pr_only_active_sub_btn") or valid_pr_keys[0])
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
                        clean_reason = str(reason_inp or "").strip()
                        if not clean_reason:
                            st.error("❌ يرجى كتابة السبب؛ حقل السبب إجباري ولا يمكن حفظ الجزاء أو المكافأة بدونه.")
                        else:
                            target_emp = emp_options[sel_emp_lbl]
                            calc_amt = calculate_penalty_or_reward_amount(
                                float(target_emp.get("base_salary") or 0),
                                calc_mode,
                                float(val_inp),
                            )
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
                            st.session_state["pr_only_active_sub_btn"] = "track_pr"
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
                    "السبب": pr.get("reason") or pr.get("title") or "—",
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

    

def render_advances_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    advances = _hydrate_advances_from_audit_log(advances)
    _uid_mark = str(current_user.get("id") or "")
    _my_ids_mark = _emp_identifiers(current_user)
    _sub_ids_mark = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    emp_by_any_id: Dict[str, Dict[str, Any]] = {}
    for _e_it in employees:
        for _k_id in _emp_identifiers(_e_it):
            emp_by_any_id[_k_id] = _e_it

    raw_p_pr = _parse_raw_permissions(current_user)
    if user_role == "general_manager":
        show_adv_req = _perm_bool(raw_p_pr, "sub_adv_req", True)
        show_adv_track = _perm_bool(raw_p_pr, "sub_adv_track", True)
        show_adv_notif = _perm_bool(raw_p_pr, "sub_adv_notif", True)
        show_adv_carryover = _perm_bool(raw_p_pr, "sub_adv_carryover", True)
        show_adv_manage = _perm_bool(raw_p_pr, "sub_adv_manage", True)
    else:
        show_adv_req = _perm_bool(raw_p_pr, "sub_adv_req", True)
        show_adv_track = _perm_bool(raw_p_pr, "sub_adv_track", True)
        show_adv_notif = _perm_bool(raw_p_pr, "sub_adv_notif", True)
        show_adv_carryover = False
        show_adv_manage = False

    tab_defs: List[Tuple[str, str]] = []
    if show_adv_req:
        tab_defs.append(("req_adv", "💳 طلب سلفة"))
    if show_adv_track:
        tab_defs.append(("track_adv", "📌 تتبع السلف"))
    if show_adv_carryover and user_role == "general_manager":
        tab_defs.append(("carry_adv", "➕ إنشاء سلفة"))
    if show_adv_manage and user_role == "general_manager":
        tab_defs.append(("manage_adv", "🛠️ إدارة السلف"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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
            .adv-notif-card {
                background: #f0fdf4;
                border: 1.5px solid #86efac;
                border-right: 6px solid #16a34a;
                border-radius: 12px;
                padding: 14px 18px;
                margin-bottom: 12px;
                direction: rtl;
                text-align: right;
            }
            .adv-notif-card-mgr {
                background: #eff6ff;
                border: 1.5px solid #93c5fd;
                border-right: 6px solid #2563eb;
                border-radius: 12px;
                padding: 14px 18px;
                margin-bottom: 12px;
                direction: rtl;
                text-align: right;
            }
            .adv-notif-title {
                font-size: 15.5px;
                font-weight: 800;
                color: #0f172a;
                margin-bottom: 4px;
            }
            .adv-notif-body {
                font-size: 14.5px;
                font-weight: 700;
                color: #1e293b;
                line-height: 1.6;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_adv_keys = [k for k, _ in tab_defs]
    if st.session_state.get("adv_only_active_sub_btn") not in valid_adv_keys:
        st.session_state["adv_only_active_sub_btn"] = valid_adv_keys[0]

    with st.container(key="subtabs_pill_adv_only"):
        adv_cols = st.columns(len(tab_defs))
        for idx_pt, (t_key, t_lbl) in enumerate(tab_defs):
            is_sel = st.session_state["adv_only_active_sub_btn"] == t_key
            with adv_cols[idx_pt]:
                if st.button(
                    t_lbl,
                    key=f"adv_only_active_sub_btn_{t_key}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["adv_only_active_sub_btn"] = t_key
                    st.rerun()

    active_sub = str(st.session_state.get("adv_only_active_sub_btn") or valid_adv_keys[0])
    cur_cycle_ym = get_payroll_cycle_key_for_date(date.today())

    if active_sub == "req_adv":
        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
        chosen_adv_emp = current_user

        _, mid_rep_col, _ = st.columns([1.0, 1.8, 1.0])
        with mid_rep_col:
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
                    st.session_state["adv_only_active_sub_btn"] = "track_adv"
                    st.session_state["show_pr_create_modal"] = False
                    st.success("✅ تم إرسال طلب السلفة.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_sub == "track_adv":
        # تتبع السلف شخصي بالكامل للموظف الحالي فقط
        st.markdown('<div class="pr-adv-lbl-center">الشهر المستهدف</div>', unsafe_allow_html=True)
        st.markdown('<div class="pr-adv-box-narrow">', unsafe_allow_html=True)
        track_ym = st.text_input("الشهر المستهدف", value=cur_cycle_ym, key="adv_track_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        my_personal_advances = [
            adv for adv in advances
            if str(adv.get("employee_id") or "").strip() in my_ids
        ]

        month_summ = get_employee_monthly_advances_summary(user_id, track_ym, my_personal_advances)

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
            st.info(f"لا توجد سلف مستحقة لك في شهر {track_ym}.")

        rem_info = _build_remaining_schedule_for_employee(user_id, track_ym, my_personal_advances)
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
            st.success("لا توجد أقساط سلف متبقية عليك.")

        my_cancellable_advs = [
            a for a in my_personal_advances
            if str(a.get("status") or "").strip().lower() == "pending"
        ]
        if my_cancellable_advs:
            st.divider()
            st.markdown('<div class="pr-adv-sec-bold">إلغاء طلبات السلفة المعلقة (قبل موافقة نائب رئيس مجلس الإدارة)</div>', unsafe_allow_html=True)
            for idx_ca, a_can in enumerate(my_cancellable_advs):
                ac1, ac2 = st.columns([4.0, 1.5])
                ac1.write(
                    f"سلفة بقيمة **`{a_can.get('total_amount')} ج`** | بداية الخصم: `{a_can.get('start_payroll_month')}` | الحالة: `قيد المراجعة`"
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
        st.markdown('<div class="pr-adv-sec-bold">سجل سلفي وحالاتها</div>', unsafe_allow_html=True)
        if my_personal_advances:
            _status_ar_map = {
                "pending": "بانتظار موافقة نائب رئيس مجلس الإدارة",
                "manager_approved": "بانتظار موافقة نائب رئيس مجلس الإدارة",
                "gm_approved": "معتمدة",
                "approved": "معتمدة",
                "rejected": "مرفوضة",
                "settled": "مسددة بالكامل",
                "cancelled_by_employee": "ملغاة",
                "cancelled": "ملغاة",
            }
            _render_centered_html_table(
                [
                    {
                        "الإجمالي (ج)": adv.get("total_amount"),
                        "المتبقي (ج)": adv.get("remaining_amount"),
                        "نظام السداد": "خصم كامل في نفس الشهر" if adv.get("repayment_mode") == "single_month" else "تقسيط على عدد الشهور",
                        "عدد الشهور": adv.get("installments_count"),
                        "القسط الشهري": adv.get("monthly_installment"),
                        "بداية الخصم": adv.get("start_payroll_month"),
                        "الحالة": _status_ar_map.get(str(adv.get("status") or "").strip().lower(), adv.get("status")),
                    }
                    for adv in my_personal_advances
                ],
                ["الإجمالي (ج)", "المتبقي (ج)", "نظام السداد", "عدد الشهور", "القسط الشهري", "بداية الخصم", "الحالة"],
            )
        else:
            st.info("لا توجد طلبات سلف مسجلة لك حالياً.")

    elif active_sub == "notif_adv":
        # تعليم إشعارات قرارات السلف كمقروءة عند فتح التبويب
        if _my_ids_mark:
            _seen_all = _load_persisted_seen_notifs(_uid_mark)
            _adv_keys_now = _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
            _seen_all.update(_adv_keys_now)
            _save_persisted_seen_notifs(_uid_mark, _seen_all)
            st.session_state[f"adv_only_notif_acked_len_{_uid_mark}"] = len(_adv_keys_now)

        # 1) إشعارات للموظف نفسه بالسلف الخاصة به (سواء بالموافقة أو بالرفض)
        my_decided_advs = [
            a for a in advances
            if str(a.get("employee_id") or "").strip() in my_ids
            and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved", "rejected")
        ]

        # 2) إشعارات للمدير المباشر بالسلف المعتمدة فقط للموظفين التابعين له مباشرة (لا يذهب له إشعار في حالة الرفض)
        sub_approved_advs = [
            a for a in advances
            if str(a.get("employee_id") or "").strip() in _sub_ids_mark
            and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved")
        ]

        # 3) إشعارات للمدير العام بجميع قرارات السلف (الموافقة والرفض) لجميع الموظفين
        gm_all_decided_advs = (
            [
                a for a in advances
                if str(a.get("employee_id") or "").strip() not in my_ids
                and str(a.get("employee_id") or "").strip() not in _sub_ids_mark
                and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved", "rejected")
            ]
            if user_role == "general_manager"
            else []
        )

        if not my_decided_advs and not sub_approved_advs and not gm_all_decided_advs:
            st.info("لا توجد إشعارات موافقة أو رفض على السلف حالياً.")
        else:
            if my_decided_advs:
                st.markdown('<div class="pr-adv-title-center">🔔 إشعارات السلف الخاصة بك</div>', unsafe_allow_html=True)
                for a_item in my_decided_advs:
                    st_low = str(a_item.get("status") or "").strip().lower()
                    tot_v = float(a_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if a_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {a_item.get('installments_count')} شهر (قسط {float(a_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(a_item.get("start_payroll_month") or "—")
                    if st_low in ("gm_approved", "approved"):
                        st.markdown(
                            f"""
                            <div class="adv-notif-card">
                                <div class="adv-notif-title">✅ تمت الموافقة على طلب السلفة الخاص بك</div>
                                <div class="adv-notif-body">
                                    وافق <strong>نائب رئيس مجلس الإدارة</strong> على طلب السلفة الخاص بك بقيمة
                                    <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                    <br/>يمكنك التوجه لاستلام السلفة الآن.
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f"""
                            <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                                <div class="adv-notif-title" style="color:#991b1b;">❌ تم رفض طلب السلفة الخاص بك</div>
                                <div class="adv-notif-body" style="color:#7f1d1d;">
                                    رفض <strong>نائب رئيس مجلس الإدارة</strong> طلب السلفة الخاص بك بقيمة
                                    <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — شهر البداية المطلوب: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

            if sub_approved_advs:
                if my_decided_advs:
                    st.divider()
                st.markdown('<div class="pr-adv-title-center">📤 إشعارات صرف السلف للموظفين التابعين لك</div>', unsafe_allow_html=True)
                for s_item in sub_approved_advs:
                    sub_emp_obj = emp_by_any_id.get(str(s_item.get("employee_id") or "").strip(), {})
                    sub_emp_name = sub_emp_obj.get("name_ar") or "موظف"
                    sub_emp_no = sub_emp_obj.get("employee_no") or "—"
                    tot_v = float(s_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if s_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {s_item.get('installments_count')} شهر (قسط {float(s_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(s_item.get("start_payroll_month") or "—")
                    st.markdown(
                        f"""
                        <div class="adv-notif-card-mgr">
                            <div class="adv-notif-title">💳 اعتماد سلفة للموظف: {sub_emp_name} (#{sub_emp_no})</div>
                            <div class="adv-notif-body">
                                حصل الموظف <strong>{sub_emp_name}</strong> على موافقة <strong>نائب رئيس مجلس الإدارة</strong>
                                على سلفة بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                <br/>يرجى إخراج وصرف قيمة السلفة للموظف.
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

            if gm_all_decided_advs:
                if my_decided_advs or sub_approved_advs:
                    st.divider()
                st.markdown('<div class="pr-adv-title-center">🏛️ إشعارات المدير العام لقرارات السلف (موافقة / رفض)</div>', unsafe_allow_html=True)
                for g_item in gm_all_decided_advs:
                    g_st = str(g_item.get("status") or "").strip().lower()
                    g_emp_obj = emp_by_any_id.get(str(g_item.get("employee_id") or "").strip(), {})
                    g_emp_name = g_emp_obj.get("name_ar") or "موظف"
                    g_emp_no = g_emp_obj.get("employee_no") or "—"
                    tot_v = float(g_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if g_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {g_item.get('installments_count')} شهر (قسط {float(g_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(g_item.get("start_payroll_month") or "—")
                    if g_st in ("gm_approved", "approved"):
                        st.markdown(
                            f"""
                            <div class="adv-notif-card">
                                <div class="adv-notif-title">✅ موافقة على سلفة الموظف: {g_emp_name} (#{g_emp_no})</div>
                                <div class="adv-notif-body">
                                    وافق <strong>نائب رئيس مجلس الإدارة</strong> على طلب سلفة الموظف <strong>{g_emp_name}</strong>
                                    بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f"""
                            <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                                <div class="adv-notif-title" style="color:#991b1b;">❌ رفض سلفة الموظف: {g_emp_name} (#{g_emp_no})</div>
                                <div class="adv-notif-body" style="color:#7f1d1d;">
                                    رفض <strong>نائب رئيس مجلس الإدارة</strong> طلب سلفة الموظف <strong>{g_emp_name}</strong>
                                    بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — شهر البداية المطلوب: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )


    elif active_sub == "carry_adv" and user_role == "general_manager" and show_adv_carryover:
        carry_sample_rows: List[Dict[str, Any]] = []
        _seen_emp_tmpl = set()
        active_emps_for_tmpl = [
            e for e in employees
            if (e.get("status") or "active") == "active"
        ] or list(employees)
        for _emp_t in active_emps_for_tmpl:
            _eid_t = str(_emp_t.get("id") or "").strip()
            _eno_t = str(_emp_t.get("employee_no") or "").strip()
            if _eno_t.endswith(".0"):
                _eno_t = _eno_t[:-2]
            _ename_t = str(_emp_t.get("name_ar") or "").strip()
            uniq_k_t = _eid_t or f"{_eno_t}_{_ename_t}"
            if not uniq_k_t or uniq_k_t in _seen_emp_tmpl:
                continue
            _seen_emp_tmpl.add(uniq_k_t)
            carry_sample_rows.append({
                "الرقم الوظيفي": _eno_t,
                "اسم الموظف": _ename_t,
                "إجمالي السلفة": 0.0,
                "عدد الشهور": 1,
                "القسط الشهري": 0.0,
                "شهر بداية الخصم": cur_cycle_ym,
                "السبب": "",
            })
        if not carry_sample_rows:
            carry_sample_rows = [
                {
                    "الرقم الوظيفي": "1",
                    "اسم الموظف": "موظف",
                    "إجمالي السلفة": 0.0,
                    "عدد الشهور": 1,
                    "القسط الشهري": 0.0,
                    "شهر بداية الخصم": cur_cycle_ym,
                    "السبب": "",
                }
            ]
        carry_sample_df = pd.DataFrame(
            carry_sample_rows,
            columns=["الرقم الوظيفي", "اسم الموظف", "إجمالي السلفة", "عدد الشهور", "القسط الشهري", "شهر بداية الخصم", "السبب"],
        )
        carry_xl_buf = io.BytesIO()
        with pd.ExcelWriter(carry_xl_buf, engine="openpyxl") as writer:
            carry_sample_df.to_excel(writer, index=False, sheet_name="Advances")

        # شريط زرارين منسقين في المنتصف (نموذج Excel + رفع السلف) بدون تكرار عنوان إنشاء سلفة
        with st.container(key="subtabs_pill_carry_adv"):
            c_btn_tmpl, c_btn_up = st.columns(2)
            with c_btn_tmpl:
                st.download_button(
                    "📄 نموذج (Excel)",
                    data=carry_xl_buf.getvalue(),
                    file_name="advances_template.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_adv_carryover_tmpl_btn",
                )
            with c_btn_up:
                if st.button(
                    "📤 رفع السلف",
                    type="primary" if st.session_state.get("show_adv_carry_uploader_box", False) else "secondary",
                    key="toggle_adv_carry_uploader_btn",
                ):
                    st.session_state["show_adv_carry_uploader_box"] = not bool(
                        st.session_state.get("show_adv_carry_uploader_box", False)
                    )
                    st.rerun()

        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)

        if st.session_state.get("show_adv_carry_uploader_box", False):
            st.markdown('<div class="pr-adv-lbl-center">رفع ملف السلف (Excel / CSV)</div>', unsafe_allow_html=True)
            carry_file = st.file_uploader(
                "رفع ملف السلف (Excel / CSV)",
                type=["xlsx", "xls", "csv"],
                key="adv_carryover_excel_uploader",
                label_visibility="collapsed",
            )
        else:
            carry_file = None

        if carry_file is not None:
            try:
                if carry_file.name.lower().endswith(".csv"):
                    df_carry = pd.read_csv(carry_file)
                else:
                    df_carry = pd.read_excel(carry_file)
            except Exception as exc_c:
                st.error(f"❌ تعذر قراءة الملف المرفوع: {exc_c}")
                df_carry = None

            if df_carry is not None and not df_carry.empty:
                col_map_c = {str(c).strip(): c for c in df_carry.columns}
                eno_col = col_map_c.get("الرقم الوظيفي") or col_map_c.get("رقم") or col_map_c.get("employee_no")
                name_col = col_map_c.get("اسم الموظف") or col_map_c.get("الاسم") or col_map_c.get("name_ar")
                rem_col = (
                    col_map_c.get("إجمالي السلفة")
                    or col_map_c.get("المتبقي")
                    or col_map_c.get("remaining_amount")
                    or col_map_c.get("total_amount")
                    or col_map_c.get("الإجمالي")
                )
                cnt_col = (
                    col_map_c.get("عدد الشهور")
                    or col_map_c.get("installments_count")
                    or col_map_c.get("الأقساط")
                )
                inst_col = (
                    col_map_c.get("القسط الشهري")
                    or col_map_c.get("monthly_installment")
                    or col_map_c.get("القسط")
                )
                start_col = (
                    col_map_c.get("شهر بداية الخصم")
                    or col_map_c.get("start_payroll_month")
                    or col_map_c.get("الشهر")
                )
                reason_col = (
                    col_map_c.get("السبب")
                    or col_map_c.get("reason")
                    or col_map_c.get("ملاحظات")
                )

                if (not eno_col and not name_col) or not rem_col:
                    st.error("❌ يجب أن يحتوي الملف على عمود (الرقم الوظيفي أو اسم الموظف) وعمود (إجمالي السلفة).")
                else:
                    emp_by_eno_c: Dict[str, Dict[str, Any]] = {}
                    emp_by_name_c: Dict[str, Dict[str, Any]] = {}
                    for _ec in employees:
                        _en_txt = str(_ec.get("employee_no") or "").strip()
                        if _en_txt.endswith(".0"):
                            _en_txt = _en_txt[:-2]
                        if _en_txt:
                            emp_by_eno_c[_en_txt] = _ec
                            emp_by_eno_c[_en_txt.lstrip("0") or "0"] = _ec
                        _nm_txt = " ".join(str(_ec.get("name_ar") or "").strip().split())
                        if _nm_txt:
                            emp_by_name_c[_nm_txt] = _ec

                    preview_carry_rows: List[Dict[str, Any]] = []
                    ready_carry_payloads: List[Dict[str, Any]] = []
                    carry_errors: List[str] = []

                    for idx_row_c, r_c in df_carry.iterrows():
                        raw_eno_c = str(r_c.get(eno_col) or "").strip() if eno_col else ""
                        if raw_eno_c.endswith(".0"):
                            raw_eno_c = raw_eno_c[:-2]
                        if raw_eno_c.lower() in ("nan", "none"):
                            raw_eno_c = ""
                        raw_name_c = " ".join(str(r_c.get(name_col) or "").strip().split()) if name_col else ""
                        if raw_name_c.lower() in ("nan", "none"):
                            raw_name_c = ""
                        raw_rem_c = r_c.get(rem_col)

                        if not raw_eno_c and not raw_name_c and (raw_rem_c is None or str(raw_rem_c).strip() == ""):
                            continue

                        # تخطي الموظفين الذين لم يُدخل لهم سلفة (0 أو فارغ)
                        if raw_rem_c is None or pd.isna(raw_rem_c) or str(raw_rem_c).strip() == "":
                            continue
                        try:
                            rem_val_c = round_half_up_2(float(raw_rem_c))
                        except Exception:
                            carry_errors.append(f"سطر {idx_row_c + 2}: قيمة سلفة غير صالحة ({raw_rem_c})")
                            continue
                        if rem_val_c <= 0:
                            continue

                        matched_emp_c = None
                        if raw_eno_c:
                            matched_emp_c = emp_by_eno_c.get(raw_eno_c) or emp_by_eno_c.get(raw_eno_c.lstrip("0") or "0")
                        if not matched_emp_c and raw_name_c:
                            matched_emp_c = emp_by_name_c.get(raw_name_c)
                        if not matched_emp_c:
                            carry_errors.append(f"سطر {idx_row_c + 2}: موظف غير موجود ({raw_name_c or raw_eno_c})")
                            continue

                        try:
                            cnt_val_c = max(1, int(float(r_c.get(cnt_col)))) if (cnt_col and r_c.get(cnt_col) is not None and not pd.isna(r_c.get(cnt_col)) and str(r_c.get(cnt_col)).strip() != "") else 1
                        except Exception:
                            cnt_val_c = 1

                        man_inst_val = 0.0
                        if inst_col and r_c.get(inst_col) is not None and not pd.isna(r_c.get(inst_col)) and str(r_c.get(inst_col)).strip() != "":
                            try:
                                man_inst_val = round_half_up_2(float(r_c.get(inst_col)))
                            except Exception:
                                man_inst_val = 0.0

                        if man_inst_val > 0 and cnt_val_c == 1 and man_inst_val < rem_val_c:
                            sched_c = calculate_advance_schedule(rem_val_c, "manual_installment", 1, man_inst_val)
                        elif man_inst_val > 0 and cnt_val_c > 1:
                            last_c = round_half_up_2(max(0.0, rem_val_c - (man_inst_val * (cnt_val_c - 1))))
                            if last_c <= 0:
                                last_c = man_inst_val
                            sched_c = {
                                "installments_count": cnt_val_c,
                                "monthly_installment": man_inst_val,
                                "last_installment_amount": last_c,
                            }
                        else:
                            mode_c = "single_month" if cnt_val_c <= 1 else "installments_count"
                            sched_c = calculate_advance_schedule(rem_val_c, mode_c, cnt_val_c, 0.0)

                        start_m_c = str(r_c.get(start_col) or cur_cycle_ym).strip()[:7] if start_col else cur_cycle_ym
                        if len(start_m_c) != 7 or "-" not in start_m_c or start_m_c.lower() in ("nan", "none"):
                            start_m_c = cur_cycle_ym

                        reason_c = str(r_c.get(reason_col) or "").strip() if reason_col else ""
                        if reason_c.lower() in ("nan", "none", ""):
                            reason_c = "إنشاء سلفة معتمدة"

                        final_cnt_c = max(1, int(sched_c["installments_count"]))
                        rep_mode_c = "single_month" if final_cnt_c <= 1 else "installments_count"

                        preview_carry_rows.append({
                            "الموظف": matched_emp_c.get("name_ar") or "—",
                            "إجمالي السلفة (ج)": f"{rem_val_c:,.2f}",
                            "عدد الشهور": final_cnt_c,
                            "القسط الشهري": f"{float(sched_c['monthly_installment']):,.2f} ج",
                            "بداية الخصم": start_m_c,
                            "السبب": reason_c,
                        })
                        ready_carry_payloads.append({
                            "employee_id": matched_emp_c["id"],
                            "request_date": date.today().isoformat(),
                            "total_amount": float(rem_val_c),
                            "repayment_mode": rep_mode_c,
                            "installments_count": final_cnt_c,
                            "monthly_installment": float(sched_c["monthly_installment"]),
                            "last_installment_amount": float(sched_c["last_installment_amount"]),
                            "remaining_amount": float(rem_val_c),
                            "start_payroll_month": start_m_c,
                            "reason": reason_c,
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                            "created_by": user_id,
                        })

                    if carry_errors:
                        st.error("❌ توجد ملاحظات في الملف: " + " | ".join(carry_errors))

                    if preview_carry_rows:
                        st.markdown('<div class="pr-adv-sec-bold">معاينة السلف قبل الحفظ والاعتماد</div>', unsafe_allow_html=True)
                        _render_centered_html_table(
                            preview_carry_rows,
                            ["الموظف", "إجمالي السلفة (ج)", "عدد الشهور", "القسط الشهري", "بداية الخصم", "السبب"],
                        )
                    elif not carry_errors:
                        st.info("لم يتم إدخال أي مبالغ سلف أكبر من صفر في الملف المرفوع.")

                    if ready_carry_payloads:
                        _, mid_commit_carry_col, _ = st.columns([1.3, 2.4, 1.3])
                        with mid_commit_carry_col:
                            if st.button(
                                "✅ حفظ واعتماد السلف",
                                type="primary",
                                key="commit_adv_carryover_btn",
                                use_container_width=True,
                            ):
                                for p_item in ready_carry_payloads:
                                    insert_record("advances", p_item)
                                write_audit_log(
                                    "advances",
                                    "carryover_advances_gm",
                                    "إضافة",
                                    f"إنشاء وحفظ {len(ready_carry_payloads)} سلفة معتمدة بواسطة المدير العام",
                                    by_name=current_user.get("name_ar", ""),
                                    by_user_id=user_id,
                                )
                                st.session_state["adv_only_active_sub_btn"] = "track_adv"
                                st.success(f"✅ تم إنشاء وحفظ ({len(ready_carry_payloads)}) سلفة معتمدة بنجاح.")
                                st.rerun()

        st.divider()
        man_adv_emps = {
            f"{e.get('name_ar')} (#{e.get('employee_no')})": e
            for e in active_emps_for_tmpl
        }
        if not man_adv_emps:
            st.info("لا يوجد موظفون نشطون حالياً.")
        else:
            st.markdown(
                """
                <style>
                    .gm-man-adv-compact-row [data-testid="stHorizontalBlock"] {
                        gap: 8px !important;
                        align-items: flex-end !important;
                    }
                    .gm-man-adv-btn-compact {
                        display: flex !important;
                        justify-content: center !important;
                        margin-top: 10px !important;
                    }
                    .gm-man-adv-btn-compact .stButton {
                        width: auto !important;
                        margin: 0 auto !important;
                    }
                    .gm-man-adv-btn-compact .stButton > button {
                        width: auto !important;
                        min-width: 140px !important;
                        min-height: 36px !important;
                        padding: 0.3rem 1.0rem !important;
                        font-size: 14px !important;
                        font-weight: 800 !important;
                        border-radius: 9px !important;
                        white-space: nowrap !important;
                    }
                </style>
                """,
                unsafe_allow_html=True,
            )

            st.markdown('<div class="gm-man-adv-compact-row">', unsafe_allow_html=True)
            mc_e, mc_t, mc_c, mc_s, mc_inst_col, mc_rsn_col = st.columns([1.8, 1.1, 0.9, 1.0, 1.0, 1.6])
            with mc_e:
                st.markdown('<div class="pr-adv-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
                sel_man_adv_emp_lbl = st.selectbox(
                    "اسم الموظف",
                    list(man_adv_emps.keys()),
                    key="gm_man_adv_emp_sel",
                    label_visibility="collapsed",
                )
            with mc_t:
                st.markdown('<div class="pr-adv-lbl-center">إجمالي السلفة (ج)</div>', unsafe_allow_html=True)
                man_tot_amt = st.number_input(
                    "إجمالي السلفة (ج)",
                    min_value=50.0,
                    value=1000.0,
                    step=50.0,
                    key="gm_man_adv_tot_amt",
                    label_visibility="collapsed",
                )
            with mc_c:
                st.markdown('<div class="pr-adv-lbl-center">عدد الشهور</div>', unsafe_allow_html=True)
                man_inst_cnt = st.number_input(
                    "عدد الشهور",
                    min_value=1,
                    max_value=36,
                    value=1,
                    step=1,
                    key="gm_man_adv_inst_cnt",
                    label_visibility="collapsed",
                )
            with mc_s:
                st.markdown('<div class="pr-adv-lbl-center">شهر بداية الخصم</div>', unsafe_allow_html=True)
                man_start_ym = st.text_input(
                    "شهر بداية الخصم",
                    value=cur_cycle_ym,
                    key="gm_man_adv_start_ym",
                    label_visibility="collapsed",
                )

            man_mode = "single_month" if int(man_inst_cnt) <= 1 else "installments_count"
            man_sched = calculate_advance_schedule(float(man_tot_amt), man_mode, int(man_inst_cnt), 0.0)

            with mc_inst_col:
                st.markdown('<div class="pr-adv-lbl-center">القسط الشهري</div>', unsafe_allow_html=True)
                st.text_input(
                    "القسط الشهري",
                    value=f"{float(man_sched['monthly_installment']):,.2f} ج",
                    disabled=True,
                    key=f"gm_man_adv_inst_prev_{man_sched['monthly_installment']}_{man_inst_cnt}",
                    label_visibility="collapsed",
                )
            with mc_rsn_col:
                st.markdown('<div class="pr-adv-lbl-center">السبب</div>', unsafe_allow_html=True)
                man_adv_reason = st.text_input(
                    "السبب",
                    placeholder="اكتب السبب (اختياري)",
                    key="gm_man_adv_reason_inp",
                    label_visibility="collapsed",
                )
            st.markdown("</div>", unsafe_allow_html=True)

            st.markdown('<div class="gm-man-adv-btn-compact">', unsafe_allow_html=True)
            _, mid_man_save_col, _ = st.columns([2.0, 1.2, 2.0])
            with mid_man_save_col:
                if st.button(
                    "➕ إنشاء سلفة",
                    type="primary",
                    key="gm_man_adv_save_btn",
                ):
                    chosen_man_emp = man_adv_emps[sel_man_adv_emp_lbl]
                    clean_m_ym = str(man_start_ym or cur_cycle_ym).strip()[:7]
                    if len(clean_m_ym) != 7 or "-" not in clean_m_ym:
                        st.error("❌ يرجى إدخال شهر بداية الخصم بصيغة صحيحة (YYYY-MM).")
                    else:
                        final_man_cnt = max(1, int(man_sched["installments_count"]))
                        insert_record("advances", {
                            "employee_id": chosen_man_emp["id"],
                            "request_date": date.today().isoformat(),
                            "total_amount": float(man_tot_amt),
                            "repayment_mode": "single_month" if final_man_cnt <= 1 else "installments_count",
                            "installments_count": final_man_cnt,
                            "monthly_installment": float(man_sched["monthly_installment"]),
                            "last_installment_amount": float(man_sched["last_installment_amount"]),
                            "remaining_amount": float(man_tot_amt),
                            "start_payroll_month": clean_m_ym,
                            "reason": (man_adv_reason or "").strip() or "إنشاء سلفة معتمدة",
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                            "created_by": user_id,
                        })
                        write_audit_log(
                            "advances",
                            "manual_create_advance_gm",
                            "إضافة",
                            f"إنشاء سلفة معتمدة يدوياً بقيمة {man_tot_amt} ج ({final_man_cnt} شهر) للموظف {chosen_man_emp.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم إنشاء واعتماد سلفة الموظف ({chosen_man_emp.get('name_ar')}) بنجاح.")
                        st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown("</div>", unsafe_allow_html=True)


    elif active_sub == "manage_adv" and user_role == "general_manager" and show_adv_manage:
        import json as _madv_json

        st.markdown(
            """
            <style>
                .madv-row-hdr {
                    background: #dbeafe;
                    color: #0f172a;
                    font-weight: 800;
                    font-size: 14px;
                    padding: 8px 6px;
                    border: 1px solid #cbd5e1;
                    border-radius: 6px;
                    text-align: center !important;
                    display: flex !important;
                    align-items: center !important;
                    justify-content: center !important;
                    width: 100% !important;
                    min-height: 38px !important;
                }
                .madv-row-cell {
                    background: #ffffff;
                    color: #0f172a;
                    font-weight: 700;
                    font-size: 14px;
                    padding: 8px 6px;
                    border-bottom: 1px solid #e2e8f0;
                    text-align: center;
                    min-height: 38px;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                }
                .madv-tot-bar {
                    background: #f8fafc;
                    border: 1.5px solid #cbd5e1;
                    border-radius: 10px;
                    padding: 10px 14px;
                    margin-top: 10px;
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    font-weight: 800;
                    color: #0f172a;
                }
                .madv-compact-btns .stButton > button {
                    font-weight: 800 !important;
                    font-size: 13px !important;
                    min-height: 34px !important;
                    padding: 0.25rem 0.65rem !important;
                    border-radius: 8px !important;
                    white-space: nowrap !important;
                }
                .madv-defer-panel {
                    background: #ffffff;
                    border: 1.5px solid #0f4c5c;
                    border-radius: 12px;
                    padding: 14px 16px;
                    margin: 12px 0;
                    box-shadow: 0 2px 10px rgba(15, 76, 92, 0.08);
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        active_emps_madv = [
            e for e in employees
            if (e.get("status") or "active") == "active"
        ] or list(employees)

        if not active_emps_madv:
            st.info("لا يوجد موظفون نشطون حالياً.")
        else:
            madv_emp_map = {
                f"{e.get('name_ar')} (#{e.get('employee_no')})": e
                for e in active_emps_madv
            }

            _, mid_madv_emp_c, _ = st.columns([1.0, 2.6, 1.0])
            with mid_madv_emp_c:
                st.markdown('<div class="pr-adv-lbl-center">اختر الموظف</div>', unsafe_allow_html=True)
                sel_madv_emp_lbl = st.selectbox(
                    "اختر الموظف",
                    list(madv_emp_map.keys()),
                    key="gm_madv_emp_picker",
                    label_visibility="collapsed",
                )

            madv_emp = madv_emp_map[sel_madv_emp_lbl]
            madv_emp_ids = _emp_identifiers(madv_emp)

            emp_madv_list = [
                a for a in advances
                if str(a.get("employee_id") or "").strip() in madv_emp_ids
                and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved")
                and round_half_up_2(float(a.get("remaining_amount") or 0)) > 0
            ]

            def _load_pm_dict_local(adv_obj: Dict[str, Any]) -> Dict[str, float]:
                raw_pm_l = adv_obj.get("paid_by_month")
                out_pm: Dict[str, float] = {}
                if isinstance(raw_pm_l, dict):
                    for k_p, v_p in raw_pm_l.items():
                        try:
                            out_pm[str(k_p)[:7]] = round_half_up_2(float(v_p or 0))
                        except Exception:
                            pass
                elif isinstance(raw_pm_l, str) and raw_pm_l.strip():
                    try:
                        parsed_p = _madv_json.loads(raw_pm_l)
                        if isinstance(parsed_p, dict):
                            for k_p, v_p in parsed_p.items():
                                out_pm[str(k_p)[:7]] = round_half_up_2(float(v_p or 0))
                    except Exception:
                        pass
                return out_pm

            def _load_def_list_local(adv_obj: Dict[str, Any]) -> List[str]:
                raw_dl = adv_obj.get("deferred_months")
                if isinstance(raw_dl, list):
                    return [str(x)[:7] for x in raw_dl if str(x).strip()]
                if isinstance(raw_dl, str) and raw_dl.strip():
                    try:
                        parsed_dl = _madv_json.loads(raw_dl)
                        if isinstance(parsed_dl, list):
                            return [str(x)[:7] for x in parsed_dl if str(x).strip()]
                    except Exception:
                        return [p.strip()[:7] for p in raw_dl.split(",") if p.strip()]
                return []

            def _load_def_pairs_local(adv_obj: Dict[str, Any]) -> List[Dict[str, str]]:
                raw_pr = adv_obj.get("deferrals")
                if isinstance(raw_pr, list):
                    return [dict(x) for x in raw_pr if isinstance(x, dict)]
                if isinstance(raw_pr, str) and raw_pr.strip():
                    try:
                        parsed_pr = _madv_json.loads(raw_pr)
                        if isinstance(parsed_pr, list):
                            return [dict(x) for x in parsed_pr if isinstance(x, dict)]
                    except Exception:
                        pass
                return []

            if not emp_madv_list:
                st.info(f"لا توجد سلف نشطة متبقية للموظف ({madv_emp.get('name_ar')}).")
            else:
                # بناء قائمة السلف المتبقية شهر بشهره بنفس منطق "تتبع السلف"
                monthly_slots_agg: Dict[str, Dict[str, Any]] = {}
                total_rem_all_madv = 0.0

                for a_item in emp_madv_list:
                    rem_a_item = round_half_up_2(float(a_item.get("remaining_amount") or 0))
                    if rem_a_item <= 0:
                        continue
                    total_rem_all_madv = round_half_up_2(total_rem_all_madv + rem_a_item)
                    eff_sl_item = get_advance_effective_schedule(a_item, fallback_ym=cur_cycle_ym)
                    for sl in eff_sl_item:
                        ym_s = str(sl.get("ym") or "")[:7]
                        amt_s = round_half_up_2(float(sl.get("amount") or 0))
                        if not ym_s or amt_s <= 0:
                            continue
                        if ym_s not in monthly_slots_agg:
                            monthly_slots_agg[ym_s] = {"ym": ym_s, "total": 0.0, "entries": []}
                        monthly_slots_agg[ym_s]["total"] = round_half_up_2(monthly_slots_agg[ym_s]["total"] + amt_s)
                        monthly_slots_agg[ym_s]["entries"].append({
                            "adv": a_item,
                            "amount": amt_s,
                        })

                sorted_ym_keys = sorted(monthly_slots_agg.keys())

                if not sorted_ym_keys:
                    st.success("لا توجد أقساط سلف متبقية على هذا الموظف.")
                else:
                    # رؤوس الجدول: الشهر | قيمة القسط / السلفة (ج) | الإجراءات
                    hc1, hc2, hc3, hc4 = st.columns([1.4, 1.8, 1.1, 1.1])
                    hc1.markdown("<div class='madv-row-hdr'>الشهر</div>", unsafe_allow_html=True)
                    hc2.markdown("<div class='madv-row-hdr'>قيمة القسط / السلفة (ج)</div>", unsafe_allow_html=True)
                    hc3.markdown("<div class='madv-row-hdr'>سداد السلفة</div>", unsafe_allow_html=True)
                    hc4.markdown("<div class='madv-row-hdr'>ترحيل</div>", unsafe_allow_html=True)

                    st.markdown('<div class="madv-compact-btns">', unsafe_allow_html=True)
                    for ym_row in sorted_ym_keys:
                        slot_data = monthly_slots_agg[ym_row]
                        slot_amt = round_half_up_2(float(slot_data["total"]))
                        rc1, rc2, rc3, rc4 = st.columns([1.4, 1.8, 1.1, 1.1])
                        rc1.markdown(f"<div class='madv-row-cell'>{ym_row}</div>", unsafe_allow_html=True)
                        rc2.markdown(f"<div class='madv-row-cell'>{slot_amt:,.2f}</div>", unsafe_allow_html=True)
                        with rc3:
                            if st.button("💵 سداد السلفة", key=f"madv_pay_month_{madv_emp.get('id')}_{ym_row}", use_container_width=True):
                                for ent in slot_data["entries"]:
                                    a_o = ent["adv"]
                                    pay_v = round_half_up_2(float(ent["amount"]))
                                    cur_rem_o = round_half_up_2(float(a_o.get("remaining_amount") or 0))
                                    new_rem_o = round_half_up_2(max(0.0, cur_rem_o - pay_v))
                                    pm_o = _load_pm_dict_local(a_o)
                                    pm_o[ym_row] = round_half_up_2(float(pm_o.get(ym_row) or 0) + pay_v)
                                    upd_p: Dict[str, Any] = {
                                        "remaining_amount": float(new_rem_o),
                                        "paid_by_month": pm_o,
                                    }
                                    if new_rem_o <= 0:
                                        upd_p["status"] = "settled"
                                        upd_p["monthly_installment"] = 0.0
                                        upd_p["last_installment_amount"] = 0.0
                                    try:
                                        update_record("advances", a_o["id"], upd_p)
                                    except Exception:
                                        upd_p.pop("paid_by_month", None)
                                        update_record("advances", a_o["id"], upd_p)
                                    write_audit_log(
                                        "advances",
                                        "pay_advance_month_cash",
                                        "سداد",
                                        f"سداد قسط شهر {ym_row} بقيمة {pay_v:,.2f} ج للموظف {madv_emp.get('name_ar')} | META::{_madv_json.dumps({'advance_id': str(a_o['id']), 'ym': ym_row, 'amount': float(pay_v)}, ensure_ascii=False)}",
                                        by_name=current_user.get("name_ar", ""),
                                        by_user_id=user_id,
                                    )
                                st.success(f"✅ تم سداد سلفة شهر ({ym_row}) بقيمة {slot_amt:,.2f} ج وإزالتها من الشاشة وتتبع السلف والمرتب.")
                                st.rerun()
                        with rc4:
                            if st.button("⏭️ ترحيل", key=f"madv_defer_month_{madv_emp.get('id')}_{ym_row}", use_container_width=True):
                                st.session_state["gm_madv_defer_open_ym"] = ym_row
                                st.rerun()
                    st.markdown("</div>", unsafe_allow_html=True)

                    # شريط إجمالي السلف المتبقية + زر واحد "سداد السلف بالكامل" مصغر وفي منتصف عمودَي السداد والترحيل
                    st.markdown(
                        """
                        <style>
                            .madv-settle-all-wrap {
                                display: flex !important;
                                align-items: center !important;
                                justify-content: center !important;
                                width: 100% !important;
                                min-height: 38px !important;
                            }
                            .madv-settle-all-wrap .stButton {
                                width: auto !important;
                                margin: 0 auto !important;
                            }
                            .madv-settle-all-wrap .stButton > button {
                                font-size: 13px !important;
                                font-weight: 800 !important;
                                padding: 0.28rem 1.1rem !important;
                                min-height: 36px !important;
                                height: 36px !important;
                                border-radius: 8px !important;
                                white-space: nowrap !important;
                                margin: 0 auto !important;
                            }
                        </style>
                        """,
                        unsafe_allow_html=True,
                    )
                    tc1, tc2, tc3 = st.columns([1.4, 1.8, 2.2])
                    tc1.markdown("<div class='madv-row-hdr'>إجمالي السلف المتبقية</div>", unsafe_allow_html=True)
                    tc2.markdown(f"<div class='madv-row-hdr'>{total_rem_all_madv:,.2f}</div>", unsafe_allow_html=True)
                    with tc3:
                        st.markdown('<div class="madv-settle-all-wrap">', unsafe_allow_html=True)
                        if st.button("💰 سداد السلف بالكامل", type="primary", key=f"madv_settle_all_{madv_emp.get('id')}", use_container_width=False):
                            for a_all in emp_madv_list:
                                rem_all_i = round_half_up_2(float(a_all.get("remaining_amount") or 0))
                                pm_all = _load_pm_dict_local(a_all)
                                pm_all[cur_cycle_ym] = round_half_up_2(float(pm_all.get(cur_cycle_ym) or 0) + rem_all_i)
                                upd_all: Dict[str, Any] = {
                                    "remaining_amount": 0.0,
                                    "monthly_installment": 0.0,
                                    "last_installment_amount": 0.0,
                                    "status": "settled",
                                    "paid_by_month": pm_all,
                                }
                                try:
                                    update_record("advances", a_all["id"], upd_all)
                                except Exception:
                                    upd_all.pop("paid_by_month", None)
                                    update_record("advances", a_all["id"], upd_all)
                            write_audit_log(
                                "advances",
                                "settle_all_advances_cash",
                                "سداد",
                                f"سداد كامل السلف المتبقية ({total_rem_all_madv:,.2f} ج) للموظف {madv_emp.get('name_ar')}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.session_state.pop("gm_madv_defer_open_ym", None)
                            st.success(f"✅ تم سداد كامل السلف المتبقية ({total_rem_all_madv:,.2f} ج) وإزالتها من الشاشة وتتبع السلف والمرتب.")
                            st.rerun()
                        st.markdown("</div>", unsafe_allow_html=True)

                    # لوحة "ترحيل السلفة" عند الضغط على زر ترحيل قصاد أي شهر
                    defer_open_ym = str(st.session_state.get("gm_madv_defer_open_ym") or "").strip()[:7]
                    if defer_open_ym and defer_open_ym in monthly_slots_agg:
                        last_m_now = sorted_ym_keys[-1]
                        default_dest_m = _add_months_ym(last_m_now, 1)
                        st.markdown('<div class="madv-defer-panel">', unsafe_allow_html=True)
                        st.markdown(f'<div class="pr-adv-sec-bold">⏭️ ترحيل سلفة شهر ({defer_open_ym})</div>', unsafe_allow_html=True)
                        d_c1, d_c2, d_c3 = st.columns([2.0, 1.2, 1.0])
                        with d_c1:
                            st.markdown('<div class="pr-adv-lbl-center">الشهر المرحّل إليه</div>', unsafe_allow_html=True)
                            dest_ym_inp = st.text_input(
                                "الشهر المرحّل إليه",
                                value=default_dest_m,
                                key=f"gm_madv_defer_dest_{madv_emp.get('id')}_{defer_open_ym}",
                                label_visibility="collapsed",
                            )
                        with d_c2:
                            st.write("")
                            st.write("")
                            if st.button("✅ تأكيد الترحيل", type="primary", key="gm_madv_confirm_defer_row_btn", use_container_width=True):
                                dst_clean = str(dest_ym_inp or default_dest_m).strip()[:7]
                                if len(dst_clean) != 7 or "-" not in dst_clean:
                                    st.error("❌ يرجى إدخال الشهر المرحّل إليه بصيغة صحيحة (YYYY-MM).")
                                else:
                                    for ent in monthly_slots_agg[defer_open_ym]["entries"]:
                                        a_o = ent["adv"]
                                        def_list = _load_def_list_local(a_o)
                                        if defer_open_ym not in def_list:
                                            def_list.append(defer_open_ym)
                                        def_pairs = _load_def_pairs_local(a_o)
                                        def_pairs = [p for p in def_pairs if str(p.get("from") or "")[:7] != defer_open_ym]
                                        def_pairs.append({"from": defer_open_ym, "to": dst_clean})
                                        upd_d: Dict[str, Any] = {
                                            "deferred_months": def_list,
                                            "deferrals": def_pairs,
                                        }
                                        cur_start_o = str(a_o.get("start_payroll_month") or "")[:7]
                                        cur_cnt_o = max(1, int(a_o.get("installments_count") or 1))
                                        if cur_start_o == defer_open_ym and cur_cnt_o == 1:
                                            upd_d["start_payroll_month"] = dst_clean
                                        try:
                                            update_record("advances", a_o["id"], upd_d)
                                        except Exception:
                                            upd_d.pop("deferrals", None)
                                            update_record("advances", a_o["id"], upd_d)
                                        write_audit_log(
                                            "advances",
                                            "defer_advance_month",
                                            "ترحيل",
                                            f"ترحيل سلفة شهر {defer_open_ym} إلى شهر {dst_clean} للموظف {madv_emp.get('name_ar')} | META::{_madv_json.dumps({'advance_id': str(a_o['id']), 'from': defer_open_ym, 'to': dst_clean}, ensure_ascii=False)}",
                                            by_name=current_user.get("name_ar", ""),
                                            by_user_id=user_id,
                                        )
                                    st.session_state.pop("gm_madv_defer_open_ym", None)
                                    st.success(f"✅ تم ترحيل سلفة شهر ({defer_open_ym}) إلى شهر ({dst_clean}) بنجاح.")
                                    st.rerun()
                        with d_c3:
                            st.write("")
                            st.write("")
                            if st.button("✖️ إلغاء", key="gm_madv_cancel_defer_row_btn", use_container_width=True):
                                st.session_state.pop("gm_madv_defer_open_ym", None)
                                st.rerun()
                        st.markdown("</div>", unsafe_allow_html=True)


def render_penalties_rewards_advances(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    render_penalties_rewards_module(current_user, employees, penalties_rewards)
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
    advances = _hydrate_advances_from_audit_log(advances)
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    all_leaves = leave_requests or []
    non_pay_holiday_map = _get_non_payroll_holiday_map(official_holidays)

    emp_by_no = {str(e.get("employee_no") or "").strip(): e for e in employees if e.get("employee_no")}
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    eff_org_att = get_effective_org_state(org_settings)
    grace_late = int(eff_org_att.get("grace_late_minutes") if eff_org_att.get("grace_late_minutes") is not None else 15)
    grace_early = int(eff_org_att.get("grace_early_minutes") if eff_org_att.get("grace_early_minutes") is not None else 5)
    ot_requires_approval = bool(eff_org_att.get("overtime_requires_approval", True))

    raw_p_att = _parse_raw_permissions(current_user)
    if user_role in ("general_manager", "vice_chairman"):
        show_att_sheet = _perm_bool(raw_p_att, "sub_att_sheet", True)
        can_upload_att = _perm_bool(raw_p_att, "sub_att_upload", True)
        can_view_ot_log = (user_role == "general_manager") and _perm_bool(raw_p_att, "sub_att_ot", False)
        show_pay_my = _perm_bool(raw_p_att, "sub_pay_my", True)
        can_view_all_payroll_sheet = _perm_bool(raw_p_att, "sub_pay_all", user_role == "general_manager")
    else:
        show_att_sheet = _perm_bool(raw_p_att, "sub_att_sheet", True)
        can_upload_att = _perm_bool(raw_p_att, "sub_att_upload", user_role in ("hr", "manager") or bool(perms.get("manage_payroll")))
        can_view_ot_log = False
        show_pay_my = _perm_bool(raw_p_att, "sub_pay_my", True)
        can_view_all_payroll_sheet = _perm_bool(raw_p_att, "sub_pay_all", user_role in ("hr", "chairman"))

    import json as _att_json_m
    _man_review_draft_file = "/tmp/osama_lab_man_att_review_draft.json"
    _review_draft_map: Dict[str, Dict[str, Any]] = {}
    try:
        if os.path.exists(_man_review_draft_file):
            with open(_man_review_draft_file, "r", encoding="utf-8") as _fn_r:
                _loaded_n = _att_json_m.load(_fn_r)
                if isinstance(_loaded_n, dict):
                    _review_draft_map = _loaded_n
    except Exception:
        _review_draft_map = {}

    if not isinstance(st.session_state.get("man_att_review_draft"), dict):
        st.session_state["man_att_review_draft"] = dict(_review_draft_map)
    else:
        for _ck_s, _cv_s in _review_draft_map.items():
            if isinstance(_cv_s, dict) and _ck_s not in st.session_state["man_att_review_draft"]:
                st.session_state["man_att_review_draft"][_ck_s] = dict(_cv_s)

    _live_review_map: Dict[str, Dict[str, Any]] = st.session_state["man_att_review_draft"]

    # Official attendance_logs map (only contains records that were finalized via "حفظ بصمات الشهر اليدوية")
    att_by_emp_date: Dict[tuple, Dict[str, Any]] = {}
    for rec in attendance_logs:
        eid_k = str(rec.get("employee_id") or "")
        dt_k = str(rec.get("work_date") or "")[:10]
        if eid_k and dt_k:
            att_by_emp_date[(eid_k, dt_k)] = dict(rec)

    tab_defs: List[Tuple[str, str]] = []
    if show_att_sheet:
        tab_defs.append(("sheet", "📋 شيت البصمة"))
    if can_upload_att:
        tab_defs.append(("upload", "📥 رفع البصمة"))
    if can_view_ot_log:
        tab_defs.append(("ot", "🕒 سجل الوقت الإضافي"))
    if show_pay_my:
        tab_defs.append(("my_pay", "💵 شيت المرتب"))
    if can_view_all_payroll_sheet:
        tab_defs.append(("all_pay", "📊 شيت المرتبات"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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

    with st.container(key="subtabs_pill_att_pay"):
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
            "الملاحظات",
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
            note_disp = str(rec.get("notes") or rec.get("note") or "").strip() or "—"

            row_vals = [
                d_disp,
                day_state,
                cin_disp,
                cout_disp,
                str(bd["late_in"]),
                str(bd["early_in"]),
                str(bd["early_out"]),
                str(bd["overtime_out"]),
                note_disp,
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

        if user_role == "manager":
            upload_scope_emps = _get_subordinate_employees(current_user, employees)
        else:
            upload_scope_emps = [e for e in employees if (e.get("status") or "active") == "active"]
        upload_scope_emp_ids = set()
        for _ue in upload_scope_emps:
            upload_scope_emp_ids.update(_emp_identifiers(_ue))

        st.markdown(
            """
            <style>
                [class*="st-key-att_mode_pill_"] {
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 6px auto 16px auto !important;
                    padding: 5px 10px !important;
                    background-color: #f8fafc !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 12px !important;
                    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05) !important;
                }
                [class*="st-key-att_mode_pill_"] [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    flex-wrap: wrap !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    width: fit-content !important;
                    margin: 0 auto !important;
                }
                [class*="st-key-att_mode_pill_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                [class*="st-key-att_mode_pill_"] .stButton {
                    width: auto !important;
                    margin: 0 !important;
                }
                [class*="st-key-att_mode_pill_"] .stButton > button {
                    width: auto !important;
                    min-height: 36px !important;
                    padding: 0.3rem 0.9rem !important;
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                    margin: 0 !important;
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

        if st.session_state.get("att_sub_mode_btn") not in ("upload_excel", "review_att"):
            st.session_state["att_sub_mode_btn"] = "upload_excel"

        with st.container(key="att_mode_pill_box"):
            m_col1, m_col2 = st.columns(2)
            with m_col1:
                if st.button(
                    "📥 رفع البصمة",
                    key="att_mode_btn_upload_excel",
                    type="primary" if st.session_state["att_sub_mode_btn"] == "upload_excel" else "secondary",
                ):
                    st.session_state["att_sub_mode_btn"] = "upload_excel"
                    st.rerun()
            with m_col2:
                if st.button(
                    "📝 مراجعة البصمة",
                    key="att_mode_btn_review_att",
                    type="primary" if st.session_state["att_sub_mode_btn"] == "review_att" else "secondary",
                ):
                    st.session_state["att_sub_mode_btn"] = "review_att"
                    st.rerun()

        att_mode = st.session_state["att_sub_mode_btn"]

        if st.session_state.get("att_upload_flash_msg"):
            st.success(st.session_state.pop("att_upload_flash_msg"))

        if att_mode == "upload_excel":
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

                st.write("")
                _, mid_up_btn_col, _ = st.columns([1.6, 1.8, 1.6])
                with mid_up_btn_col:
                    do_stage_upload = st.button("📥 رفع البصمة", type="primary", key="save_uploaded_att_btn", use_container_width=True)

                if do_stage_upload:
                    def _clean_emp_no_key(raw_eno_val: Any) -> str:
                        txt_e = str(raw_eno_val or "").strip()
                        if txt_e.endswith(".0"):
                            txt_e = txt_e[:-2]
                        return txt_e.strip()

                    emp_lookup_clean: Dict[str, Dict[str, Any]] = {}
                    for _e_it in upload_scope_emps:
                        _raw_n = _clean_emp_no_key(_e_it.get("employee_no"))
                        if _raw_n:
                            emp_lookup_clean[_raw_n] = _e_it
                            emp_lookup_clean[_raw_n.lstrip("0") or "0"] = _e_it

                    blocked_upload_dates: List[str] = []
                    unauthorized_emp_nos: List[str] = []
                    staged_entries: List[Dict[str, Any]] = []
                    first_emp_label_detected: Optional[str] = None
                    first_ym_detected: Optional[str] = None

                    for _, r in df_att.iterrows():
                        eno_c = _clean_emp_no_key(r.get("employee_no"))
                        emp = emp_lookup_clean.get(eno_c) or emp_lookup_clean.get(eno_c.lstrip("0") or "0")
                        w_dt = parse_date_safe(r.get("work_date"))
                        if not w_dt:
                            continue
                        if not emp:
                            if eno_c and user_role == "manager":
                                unauthorized_emp_nos.append(eno_c)
                            continue

                        emp_lv_map = _get_leave_map_for_employee(emp, all_leaves)
                        if w_dt.weekday() == 4 or w_dt.isoformat() in emp_lv_map or w_dt.isoformat() in non_pay_holiday_map:
                            blocked_upload_dates.append(f"{eno_c} ({w_dt.strftime('%d/%m/%Y')})")
                            continue

                        s_start = str(emp.get("work_start_time") or "09:00:00")
                        s_end = str(emp.get("work_end_time") or "17:00:00")
                        cin_norm = _normalize_time_text(r.get("check_in"))
                        cout_norm = _normalize_time_text(r.get("check_out"))
                        note_from_xl = str(r.get("notes") or r.get("note") or r.get("ملاحظات") or "").strip()
                        if note_from_xl.lower() in ("nan", "none"):
                            note_from_xl = ""

                        eval_res = evaluate_attendance_record(
                            cin_norm or "",
                            cout_norm or "",
                            s_start,
                            s_end,
                            grace_late_minutes=grace_late,
                            grace_early_minutes=grace_early,
                            is_leave_day=False,
                            employee=emp,
                            overtime_requires_approval=ot_requires_approval,
                        )
                        staged_entries.append({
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
                            "notes": note_from_xl,
                        })
                        if first_emp_label_detected is None and (emp.get("status") or "active") == "active":
                            first_emp_label_detected = f"{emp.get('name_ar')} (#{emp.get('employee_no')})"
                        if first_ym_detected is None:
                            first_ym_detected = get_payroll_cycle_key_for_date(w_dt)

                    if unauthorized_emp_nos:
                        uniq_unauth = sorted(set(unauthorized_emp_nos))
                        st.error(
                            f"🚫 غير مسموح برفع بصمة لموظفين خارج فريقك؛ الأرقام التالية لا تتبعك: {', '.join(uniq_unauth)}."
                        )
                    elif blocked_upload_dates:
                        st.error(
                            f"🚫 ممنوع تسجيل بصمة في أيام الجمعة أو الإجازات؛ تم إيقاف الرفع لوجود: {', '.join(blocked_upload_dates)}. يرجى حذف هذه الأيام من الملف ثم إعادة المحاولة."
                        )
                    elif not staged_entries:
                        st.warning("لم يتم العثور على سجلات صالحة مطابقة لأرقام الموظفين التابعين لك في الملف.")
                    else:
                        _draft_store_xl = st.session_state.setdefault("man_att_review_draft", {})
                        _f_xl = {}
                        try:
                            if os.path.exists(_man_review_draft_file):
                                with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_xl:
                                    _f_xl = _att_json_m.load(_fr_xl) or {}
                        except Exception:
                            _f_xl = {}

                        for st_rec in staged_entries:
                            _k_xl = f"{st_rec['employee_id']}_{st_rec['work_date']}"
                            _prev_existing = _draft_store_xl.get(_k_xl) or _f_xl.get(_k_xl) or {}
                            if not st_rec.get("notes") and str(_prev_existing.get("notes") or "").strip():
                                st_rec["notes"] = str(_prev_existing.get("notes") or "").strip()
                            _draft_store_xl[_k_xl] = dict(st_rec)
                            _f_xl[_k_xl] = dict(st_rec)

                        try:
                            with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_xl:
                                _att_json_m.dump(_f_xl, _fw_xl, ensure_ascii=False)
                        except Exception:
                            pass

                        # Clear any old widget values for man_cin_/man_cout_/man_note_ so review screen loads fresh staged values
                        for _old_wk in [k for k in list(st.session_state.keys()) if str(k).startswith(("man_cin_", "man_cout_", "man_note_"))]:
                            st.session_state.pop(_old_wk, None)

                        if first_ym_detected:
                            st.session_state["man_att_ym"] = first_ym_detected
                        if first_emp_label_detected:
                            st.session_state["man_att_emp_sel"] = first_emp_label_detected

                        st.session_state["att_sub_mode_btn"] = "review_att"
                        st.session_state["att_upload_flash_msg"] = (
                            f"✅ تم رفع {len(staged_entries)} سجل بصمة بنجاح إلى شاشة «مراجعة البصمة» للمراجعة والتعديل قبل الحفظ للموظفين."
                        )
                        st.rerun()

        else:
            mc1, mc2 = st.columns(2)
            with mc1:
                st.markdown('<div class="att-lbl-bold-center">الشهر</div>', unsafe_allow_html=True)
                man_ym = st.text_input("الشهر", value=cur_cycle_ym, key="man_att_ym", label_visibility="collapsed")
            with mc2:
                st.markdown('<div class="att-lbl-bold-center">اسم الموظف</div>', unsafe_allow_html=True)
                active_emp_list = list(upload_scope_emps)
                if not active_emp_list:
                    st.info("لا يوجد موظفون تابعون لك حالياً لمراجعة بصمتهم.")
                    st.stop()
                man_emp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in active_emp_list}
                sel_man_emp_lbl = st.selectbox("اسم الموظف", list(man_emp_map.keys()), key="man_att_emp_sel", label_visibility="collapsed")

            man_emp = man_emp_map[sel_man_emp_lbl]
            man_emp_id = str(man_emp["id"])
            man_emp_all_ids = _emp_identifiers(man_emp)
            man_days = _get_cycle_dates_for_month(man_ym)
            man_leave_map = _get_leave_map_for_employee(man_emp, all_leaves)

            s_start = str(man_emp.get("work_start_time") or "09:00:00")
            s_end = str(man_emp.get("work_end_time") or "17:00:00")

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

                _draft_key = f"{man_emp_id}_{d_iso}"
                _draft_rec = _live_review_map.get(_draft_key)

                existing_rec: Dict[str, Any] = {}
                for cid in man_emp_all_ids:
                    if (cid, d_iso) in att_by_emp_date:
                        existing_rec = att_by_emp_date[(cid, d_iso)]
                        break

                if isinstance(_draft_rec, dict):
                    has_rec = bool(_draft_rec.get("check_in") or _draft_rec.get("check_out"))
                    bd = _compute_attendance_breakdown(_draft_rec, man_emp, grace_late, grace_early) if has_rec else {
                        "late_in": 0,
                        "early_in": 0,
                        "early_out": 0,
                        "overtime_out": 0,
                    }
                    cin_clean = "" if d_disp in blocked_reason_by_disp else str(_draft_rec.get("check_in") or "")[:5]
                    cout_clean = "" if d_disp in blocked_reason_by_disp else str(_draft_rec.get("check_out") or "")[:5]
                    note_clean = str(_draft_rec.get("notes") or "").strip()
                else:
                    has_rec = bool(existing_rec.get("check_in") or existing_rec.get("check_out"))
                    bd = _compute_attendance_breakdown(existing_rec, man_emp, grace_late, grace_early) if has_rec else {
                        "late_in": 0,
                        "early_in": 0,
                        "early_out": 0,
                        "overtime_out": 0,
                    }
                    cin_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_in") or "")[:5]
                    cout_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_out") or "")[:5]
                    note_clean = str(existing_rec.get("notes") or existing_rec.get("note") or "").strip()

                if is_fri:
                    status_col = "جمعة"
                elif non_pay_hol_txt:
                    status_col = non_pay_hol_txt
                elif lv_label:
                    status_col = lv_label
                else:
                    status_col = "—"

                if status_col == "جمعة" or status_col.startswith("إجازة رسمية"):
                    bg_c = "#fee2e2"
                    fg_c = "#991b1b"
                elif status_col.startswith("إجازة"):
                    bg_c = "#fef9c3"
                    fg_c = "#854d0e"
                else:
                    bg_c = "#ffffff"
                    fg_c = "#0f172a"

                man_rows_payload.append({
                    "date_disp": d_disp,
                    "status": status_col,
                    "cin": cin_clean,
                    "cout": cout_clean,
                    "late": int(bd["late_in"]),
                    "ein": int(bd["early_in"]),
                    "eout": int(bd["early_out"]),
                    "ot": int(bd["overtime_out"]),
                    "notes": note_clean,
                    "blocked": d_disp in blocked_reason_by_disp,
                    "bg": bg_c,
                    "fg": fg_c,
                })

            st.markdown(
                """
                <style>
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell),
                    [data-testid="stHorizontalBlock"]:has(.man-grid-hdr) {
                        display: flex !important;
                        align-items: center !important;
                        gap: 6px !important;
                        margin-bottom: 6px !important;
                    }
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"],
                    [data-testid="stHorizontalBlock"]:has(.man-grid-hdr) > div[data-testid="stColumn"] {
                        display: flex !important;
                        align-items: center !important;
                        justify-content: center !important;
                        padding: 0 !important;
                        margin: 0 !important;
                    }
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"] > div,
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"] > div > div {
                        width: 100% !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-hdr {
                        background: #dbeafe;
                        color: #0f172a;
                        font-weight: 800;
                        font-size: 13px;
                        padding: 0 4px;
                        border: 1px solid #cbd5e1;
                        border-radius: 6px;
                        text-align: center !important;
                        justify-content: center !important;
                        display: flex !important;
                        align-items: center !important;
                        height: 36px !important;
                        min-height: 36px !important;
                        width: 100% !important;
                        white-space: nowrap;
                    }
                    .man-grid-cell {
                        padding: 0 4px;
                        border-bottom: 1px solid #e2e8f0;
                        border-radius: 6px;
                        font-size: 13px;
                        font-weight: 800;
                        text-align: center !important;
                        justify-content: center !important;
                        display: flex !important;
                        align-items: center !important;
                        height: 34px !important;
                        min-height: 34px !important;
                        width: 100% !important;
                        white-space: nowrap;
                    }
                    .man-grid-time-wrap {
                        width: 100% !important;
                        display: flex !important;
                        align-items: center !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-time-wrap [data-testid="stTextInput"] {
                        width: 100% !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-time-wrap [data-testid="stTextInput"] > div,
                    .man-grid-time-wrap [data-baseweb="input"] {
                        min-height: 34px !important;
                        height: 34px !important;
                        margin: 0 !important;
                    }
                    .man-grid-time-wrap input {
                        padding: 0 0.35rem !important;
                        min-height: 34px !important;
                        height: 34px !important;
                        line-height: 34px !important;
                        font-size: 13px !important;
                        font-weight: 800 !important;
                        text-align: center !important;
                    }
                </style>
                """,
                unsafe_allow_html=True,
            )

            # In RTL layout, index 0 is rightmost and index 8 is leftmost (next to إضافي الحضور والانصراف)
            man_col_weights = [1.2, 1.4, 1.15, 1.15, 0.85, 0.85, 0.85, 1.25, 1.7]
            man_hdr_cols = st.columns(man_col_weights)
            man_hdr_titles = [
                "التاريخ",
                "الحالة / الإجازة",
                "دخول",
                "انصراف",
                "تأخير دخول",
                "إضافي دخول",
                "انصراف مبكر",
                "إضافي الحضور والانصراف",
                "ملاحظات",
            ]
            for mhc, mhtitle in zip(man_hdr_cols, man_hdr_titles):
                mhc.markdown(f"<div class='man-grid-hdr'>{mhtitle}</div>", unsafe_allow_html=True)

            if isinstance(st.session_state.get("pending_man_att_push"), dict):
                for _wk, _wv in st.session_state.pop("pending_man_att_push").items():
                    st.session_state[_wk] = _wv

            def _persist_man_review_row(_idx: int, _d_iso: str, _d_disp: str) -> None:
                _c_now = str(st.session_state.get(f"man_cin_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _o_now = str(st.session_state.get(f"man_cout_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _n_now = str(st.session_state.get(f"man_note_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _draft_store = st.session_state.setdefault("man_att_review_draft", {})
                _key_full = f"{man_emp_id}_{_d_iso}"
                _c_norm = _normalize_time_text(_c_now) if _c_now else None
                _o_norm = _normalize_time_text(_o_now) if _o_now else None
                _ev_now = evaluate_attendance_record(
                    _c_norm or "",
                    _o_norm or "",
                    s_start,
                    s_end,
                    grace_late_minutes=grace_late,
                    grace_early_minutes=grace_early,
                    is_leave_day=False,
                    employee=man_emp,
                    overtime_requires_approval=ot_requires_approval,
                )
                _entry_draft = {
                    "employee_id": man_emp["id"],
                    "work_date": _d_iso,
                    "check_in": _c_norm or _c_now,
                    "check_out": _o_norm or _o_now,
                    "scheduled_start": s_start,
                    "scheduled_end": s_end,
                    "late_minutes": _ev_now["late_minutes"],
                    "early_leave_minutes": _ev_now["early_leave_minutes"],
                    "overtime_minutes": _ev_now["overtime_minutes"],
                    "overtime_status": _ev_now["overtime_status"],
                    "notes": _n_now,
                }
                _draft_store[_key_full] = _entry_draft
                try:
                    _f_all = {}
                    if os.path.exists(_man_review_draft_file):
                        with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_e:
                            _f_all = _att_json_m.load(_fr_e) or {}
                    _f_all[_key_full] = _entry_draft
                    with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_e:
                        _att_json_m.dump(_f_all, _fw_e, ensure_ascii=False)
                except Exception:
                    pass

            edited_inputs_by_disp: Dict[str, Tuple[str, str, str]] = {}
            for idx_mr, r_p in enumerate(man_rows_payload):
                d_disp_k = r_p["date_disp"]
                d_iso_k = disp_to_date_obj[d_disp_k].isoformat()
                row_style_str = f"background-color:{r_p['bg']}; color:{r_p['fg']}; text-align:center !important;"
                r_cols_ui = st.columns(man_col_weights)

                r_cols_ui[0].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{d_disp_k}</div>", unsafe_allow_html=True)
                r_cols_ui[1].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{r_p['status']}</div>", unsafe_allow_html=True)

                cin_widget_key = f"man_cin_{man_emp_id}_{man_ym}_{idx_mr}"
                cout_widget_key = f"man_cout_{man_emp_id}_{man_ym}_{idx_mr}"
                note_widget_key = f"man_note_{man_emp_id}_{man_ym}_{idx_mr}"

                if r_p["blocked"]:
                    r_cols_ui[2].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>—</div>", unsafe_allow_html=True)
                    r_cols_ui[3].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>—</div>", unsafe_allow_html=True)
                    cur_late_disp = r_p["late"]
                    cur_ein_disp = r_p["ein"]
                    cur_eout_disp = r_p["eout"]
                    cur_ot_disp = r_p["ot"]
                    c_txt_now = ""
                    o_txt_now = ""
                else:
                    with r_cols_ui[2]:
                        st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                        v_cin = st.text_input(
                            f"دخول {d_disp_k}",
                            value=r_p["cin"],
                            placeholder="09:00",
                            key=cin_widget_key,
                            on_change=_persist_man_review_row,
                            kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                            label_visibility="collapsed",
                        )
                        st.markdown("</div>", unsafe_allow_html=True)
                    with r_cols_ui[3]:
                        st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                        v_cout = st.text_input(
                            f"انصراف {d_disp_k}",
                            value=r_p["cout"],
                            placeholder="17:00",
                            key=cout_widget_key,
                            on_change=_persist_man_review_row,
                            kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                            label_visibility="collapsed",
                        )
                        st.markdown("</div>", unsafe_allow_html=True)
                    c_txt_now = str(v_cin or "").strip()
                    o_txt_now = str(v_cout or "").strip()

                    c_norm_prev = _normalize_time_text(c_txt_now) if c_txt_now else None
                    o_norm_prev = _normalize_time_text(o_txt_now) if o_txt_now else None
                    if c_norm_prev or o_norm_prev:
                        bd_prev = _compute_attendance_breakdown(
                            {"check_in": c_norm_prev, "check_out": o_norm_prev, "scheduled_start": s_start, "scheduled_end": s_end},
                            man_emp,
                            grace_late,
                            grace_early,
                        )
                        cur_late_disp = int(bd_prev["late_in"])
                        cur_ein_disp = int(bd_prev["early_in"])
                        cur_eout_disp = int(bd_prev["early_out"])
                        cur_ot_disp = int(bd_prev["overtime_out"])
                    else:
                        cur_late_disp = 0
                        cur_ein_disp = 0
                        cur_eout_disp = 0
                        cur_ot_disp = 0

                r_cols_ui[4].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_late_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[5].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_ein_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[6].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_eout_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[7].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_ot_disp}</div>", unsafe_allow_html=True)

                with r_cols_ui[8]:
                    st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                    v_note = st.text_input(
                        f"ملاحظات {d_disp_k}",
                        value=r_p["notes"],
                        placeholder="ملاحظات...",
                        key=note_widget_key,
                        on_change=_persist_man_review_row,
                        kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                        label_visibility="collapsed",
                    )
                    st.markdown("</div>", unsafe_allow_html=True)
                n_txt_now = str(v_note or "").strip()
                edited_inputs_by_disp[d_disp_k] = (c_txt_now, o_txt_now, n_txt_now)

            components.html(
                """
                <script>
                (function() {
                    const doc = window.parent.document;
                    function applyRedHighlightsAndCenter() {
                        const manCells = doc.querySelectorAll('.man-grid-cell');
                        manCells.forEach(mc => {
                            mc.style.setProperty('text-align', 'center', 'important');
                            mc.style.setProperty('justify-content', 'center', 'important');
                            const txt = (mc.innerText || '').trim();
                            if (txt === 'جمعة' || txt.startsWith('إجازة')) {
                                mc.style.setProperty('background-color', '#fecaca', 'important');
                                mc.style.setProperty('color', '#991b1b', 'important');
                            }
                        });
                    }
                    applyRedHighlightsAndCenter();
                    setTimeout(applyRedHighlightsAndCenter, 120);
                    setTimeout(applyRedHighlightsAndCenter, 400);
                })();
                </script>
                """,
                height=0,
            )

            st.write("")
            _, mid_save_man_col, _ = st.columns([1.5, 2.0, 1.5])
            with mid_save_man_col:
                save_man_clicked = st.button("💾 حفظ البصمات للموظفين", type="primary", key="save_manual_att_btn", use_container_width=True)

            if save_man_clicked:
                rows_to_process = []
                for r_p in man_rows_payload:
                    d_k = r_p["date_disp"]
                    c_val, o_val, n_val = edited_inputs_by_disp.get(d_k, (r_p["cin"], r_p["cout"], r_p["notes"]))
                    rows_to_process.append({
                        "date_disp": d_k,
                        "cin": c_val,
                        "cout": o_val,
                        "notes": n_val,
                        "blocked": r_p["blocked"],
                        "status": r_p["status"],
                    })

                blocked_hits: List[str] = []
                invalid_hits: List[str] = []
                valid_to_save: List[Dict[str, Any]] = []

                for row_item in rows_to_process:
                    d_disp = str(row_item.get("date_disp") or "").strip()
                    raw_cin = str(row_item.get("cin") or "").strip()
                    raw_cout = str(row_item.get("cout") or "").strip()
                    raw_note = str(row_item.get("notes") or "").strip()
                    if not raw_cin and not raw_cout and not raw_note:
                        continue

                    if d_disp in blocked_reason_by_disp and (raw_cin or raw_cout):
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
                        overtime_requires_approval=ot_requires_approval,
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
                        "notes": raw_note,
                    })

                if blocked_hits:
                    st.error(
                        f"🚫 ممنوع تسجيل بصمة في الأيام التالية وتم إيقاف الحفظ بالكامل ولم يسمع شيء في الشيتات: "
                        f"{' | '.join(blocked_hits)} — "
                        f"يرجى مسح القيم المدخلة/الملصوقة في هذه الأيام ثم الضغط على حفظ البصمات للموظفين."
                    )
                elif invalid_hits:
                    st.error(
                        f"⚠️ صيغة وقت غير صحيحة وتم إيقاف الحفظ في التواريخ: {', '.join(invalid_hits)} — يرجى الكتابة بصيغة HH:MM مثل 09:00 و 17:00."
                    )
                else:
                    _draft_store_after = st.session_state.setdefault("man_att_review_draft", {})
                    _f_after = {}
                    try:
                        if os.path.exists(_man_review_draft_file):
                            with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_s:
                                _f_after = _att_json_m.load(_fr_s) or {}
                    except Exception:
                        _f_after = {}

                    # Also commit any other staged draft rows across all employees so "حفظ البصمات للموظفين" publishes everything reviewed
                    other_draft_payloads: List[Dict[str, Any]] = []
                    current_emp_saved_keys = {f"{p['employee_id']}_{p['work_date']}" for p in valid_to_save}
                    combined_draft_all = {**_f_after, **_draft_store_after}
                    for _dk_all, _dv_all in combined_draft_all.items():
                        if _dk_all in current_emp_saved_keys or not isinstance(_dv_all, dict):
                            continue
                        if user_role == "manager" and str(_dv_all.get("employee_id") or "") not in upload_scope_emp_ids:
                            continue
                        _c_o = _normalize_time_text(_dv_all.get("check_in"))
                        _o_o = _normalize_time_text(_dv_all.get("check_out"))
                        _n_o = str(_dv_all.get("notes") or "").strip()
                        if not _c_o and not _o_o and not _n_o:
                            continue
                        _emp_o_id = _dv_all.get("employee_id")
                        _wd_o = str(_dv_all.get("work_date") or "")[:10]
                        if _emp_o_id and _wd_o:
                            other_draft_payloads.append({
                                "employee_id": _emp_o_id,
                                "work_date": _wd_o,
                                "check_in": _c_o,
                                "check_out": _o_o,
                                "scheduled_start": _dv_all.get("scheduled_start") or "09:00:00",
                                "scheduled_end": _dv_all.get("scheduled_end") or "17:00:00",
                                "late_minutes": int(_dv_all.get("late_minutes") or 0),
                                "early_leave_minutes": int(_dv_all.get("early_leave_minutes") or 0),
                                "overtime_minutes": int(_dv_all.get("overtime_minutes") or 0),
                                "overtime_status": _dv_all.get("overtime_status") or "none",
                                "notes": _n_o,
                            })

                    all_final_payloads = valid_to_save + other_draft_payloads
                    for rec_payload in all_final_payloads:
                        _k_sv = f"{rec_payload['employee_id']}_{rec_payload['work_date']}"
                        upsert_record(
                            "attendance_logs",
                            rec_payload,
                            on_conflict="employee_id,work_date",
                        )
                        _draft_store_after.pop(_k_sv, None)
                        _f_after.pop(_k_sv, None)
                    try:
                        with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_s:
                            _att_json_m.dump(_f_after, _fw_s, ensure_ascii=False)
                    except Exception:
                        pass

                    if all_final_payloads:
                        write_audit_log(
                            "attendance_logs",
                            "manual_attendance",
                            "تعديل",
                            f"اعتماد وحفظ {len(all_final_payloads)} سجل بصمة للموظفين لشهر {man_ym}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم حفظ واعتماد {len(all_final_payloads)} سجل بصمة للموظفين بنجاح وتحديث شيت البصمة.")
                        st.rerun()
                    else:
                        st.info("لم يتم إدخال مواعيد جديدة لحفظها.")

    elif active_sub == "ot" and user_role == "general_manager" and can_view_ot_log:
        st.markdown('<div class="att-lbl-bold-center">🕒 سجل الوقت الإضافي التفصيلي (للمدير العام فقط)</div>', unsafe_allow_html=True)

        emp_by_any_ot: Dict[str, Dict[str, Any]] = {}
        for _eo in employees:
            for _kid in _emp_identifiers(_eo):
                emp_by_any_ot[_kid] = _eo

        ot_fc1, ot_fc2 = st.columns(2)
        with ot_fc1:
            st.markdown('<div class="att-lbl-bold-center">فلتر بالشهر الإداري</div>', unsafe_allow_html=True)
            ot_filter_ym = st.text_input("فلتر بالشهر الإداري", value=cur_cycle_ym, key="ot_f_ym", label_visibility="collapsed")
        with ot_fc2:
            st.markdown('<div class="att-lbl-bold-center">فلتر باسم الموظف</div>', unsafe_allow_html=True)
            ot_emp_opts = ["الكل"] + [
                f"{e.get('name_ar')} (#{e.get('employee_no')})"
                for e in employees
                if (e.get("status") or "active") == "active"
            ]
            sel_ot_emp = st.selectbox("فلتر باسم الموظف", ot_emp_opts, key="ot_f_emp", label_visibility="collapsed")

        ot_rows: List[Dict[str, Any]] = []
        ym_clean = ot_filter_ym.strip()[:7]
        total_ot_mins_all = 0
        total_ot_val_all = 0.0

        def _format_ot_hours_ar(mins_int: int) -> str:
            hrs_dec = round_half_up_2(mins_int / 60.0)
            h_part = mins_int // 60
            m_part = mins_int % 60
            if m_part == 0:
                return f"{hrs_dec:g} ساعة ({mins_int} د)"
            return f"{hrs_dec:g} ساعة ({h_part} س و {m_part} د)"

        sorted_att_logs = sorted(
            attendance_logs,
            key=lambda x: str(x.get("work_date") or ""),
        )

        for rec in sorted_att_logs:
            eid_ot_r = str(rec.get("employee_id") or "").strip()
            emp_o = emp_by_id.get(eid_ot_r) or emp_by_any_ot.get(eid_ot_r) or {}

            bd_ot = _compute_attendance_breakdown(rec, emp_o, grace_late, grace_early)
            ot_mins_val = int(bd_ot.get("overtime_out") or 0)
            if ot_mins_val <= 0:
                ot_mins_val = int(rec.get("overtime_minutes") or 0)
            if ot_mins_val <= 0:
                continue

            st_ot_r = str(rec.get("overtime_status") or "").strip().lower()
            if st_ot_r == "rejected":
                continue

            w_d = parse_date_safe(rec.get("work_date"))
            rec_cycle_ym = get_payroll_cycle_key_for_date(w_d) if w_d else str(rec.get("work_date") or "")[:7]
            if ym_clean and ym_clean.lower() not in ("الكل", "all") and rec_cycle_ym != ym_clean:
                continue

            emp_lbl = f"{emp_o.get('name_ar', '')} (#{emp_o.get('employee_no', '')})"
            if sel_ot_emp != "الكل" and emp_lbl != sel_ot_emp:
                continue

            base_sal_o = float(emp_o.get("base_salary") or 0)
            work_hrs_o = float(emp_o.get("work_hours") or 8.0)
            if work_hrs_o <= 0:
                work_hrs_o = 8.0
            day_rate_o = base_sal_o / 30.0 if base_sal_o > 0 else 0.0
            hour_rate_o = day_rate_o / work_hrs_o if day_rate_o > 0 else 0.0
            ot_money_val = round_half_up_2((ot_mins_val / 60.0) * hour_rate_o)

            total_ot_mins_all += ot_mins_val
            total_ot_val_all = round_half_up_2(total_ot_val_all + ot_money_val)

            sched_end_disp = str(rec.get("scheduled_end") or emp_o.get("work_end_time") or "")[:5] or "—"
            cout_disp = str(rec.get("check_out") or "")[:5] or "—"

            ot_rows.append({
                "الموظف": emp_o.get("name_ar") or "—",
                "الشهر": rec_cycle_ym,
                "التاريخ": w_d.strftime("%d/%m/%Y") if w_d else str(rec.get("work_date") or "")[:10],
                "من الساعة": sched_end_disp,
                "إلى الساعة": cout_disp,
                "عدد الساعات": _format_ot_hours_ar(ot_mins_val),
                "قيمة الإضافي (ج)": f"{ot_money_val:,.2f} ج",
            })

        if ot_rows:
            tot_hrs_summary = _format_ot_hours_ar(total_ot_mins_all)
            ot_rows.append({
                "الموظف": "الإجمالي",
                "الشهر": ym_clean if ym_clean else "—",
                "التاريخ": f"{len(ot_rows)} يوم",
                "من الساعة": "—",
                "إلى الساعة": "—",
                "عدد الساعات": tot_hrs_summary,
                "قيمة الإضافي (ج)": f"{total_ot_val_all:,.2f} ج",
            })
            _render_centered_html_table(
                ot_rows,
                ["الموظف", "الشهر", "التاريخ", "من الساعة", "إلى الساعة", "عدد الساعات", "قيمة الإضافي (ج)"],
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
            overtime_requires_approval=ot_requires_approval,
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
                overtime_requires_approval=ot_requires_approval,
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
            if st_a not in ("gm_approved", "approved"):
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
            if st_a not in ("gm_approved", "approved"):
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

    raw_p_adm = _parse_raw_permissions(current_user)
    if user_role not in ("general_manager", "chairman", "vice_chairman"):
        st.warning("هذا القسم مخصص للإدارة العليا فقط (المدير العام، رئيس مجلس الإدارة، نائب رئيس مجلس الإدارة).")
        return

    admin_tab_defs: List[Tuple[str, str]] = []
    if user_role in ("general_manager", "vice_chairman") or _perm_bool(raw_p_adm, "sub_admin_emp", True):
        admin_tab_defs.append(("emp", "👤 الموظفون"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_org", True):
        admin_tab_defs.append(("org", "🏢 الفروع"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_perms", True):
        admin_tab_defs.append(("perms", "🔐 الصلاحيات"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_kpi_cfg", True):
        admin_tab_defs.append(("kpi_cfg", "🎯 KPIs"))
    if not admin_tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return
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
                hire_dt = st.date_input("تاريخ التعيين", value=date.today(), min_value=date(1980, 1, 1), max_value=date(2035, 12, 31), label_visibility="collapsed")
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
                        "permissions": build_default_permissions_for_role(role_val),
                        "status": "active",
                        "created_by": user_id,
                    }
                    clean_uname = "".join(str(uname_val or "").strip().lower().split())
                    if clean_uname:
                        new_emp_payload["permissions"]["_emp_username"] = clean_uname
                        new_emp_payload["username"] = clean_uname
                    try:
                        created_emp_res = insert_record("employees", new_emp_payload)
                    except Exception:
                        new_emp_payload.pop("username", None)
                        created_emp_res = insert_record("employees", new_emp_payload)
                    if clean_uname:
                        import json as _u_json
                        _u_map_path = "/tmp/osama_lab_usernames_map.json"
                        _u_map = {}
                        try:
                            if os.path.exists(_u_map_path):
                                with open(_u_map_path, "r", encoding="utf-8") as _fu:
                                    _u_map = _u_json.load(_fu) or {}
                        except Exception:
                            _u_map = {}
                        _created_id_str = str((created_emp_res or {}).get("id") or "").strip()
                        _eno_clean_s = eno.strip()
                        if _created_id_str:
                            _u_map[_created_id_str] = clean_uname
                        _u_map[f"eno_{_eno_clean_s}"] = clean_uname
                        try:
                            with open(_u_map_path, "w", encoding="utf-8") as _fw:
                                _u_json.dump(_u_map, _fw, ensure_ascii=False)
                        except Exception:
                            pass
                        try:
                            write_audit_log(
                                "employees",
                                "save_emp_username",
                                "حفظ_اسم_مستخدم",
                                f"eno_{_eno_clean_s}::{clean_uname}",
                                by_name=name_ar.strip(),
                                by_user_id=_created_id_str or user_id,
                            )
                            if _created_id_str:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"{_created_id_str}::{clean_uname}",
                                    by_name=name_ar.strip(),
                                    by_user_id=_created_id_str,
                                )
                        except Exception:
                            pass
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

            cur_role_code = str(target_e.get("role") or "employee").strip().lower()
            if cur_role_code not in role_code_keys:
                cur_role_code = "employee"
            def_role_idx = role_code_keys.index(cur_role_code)

            _raw_p_target = _parse_raw_permissions(target_e)
            locked_username_disp = (
                str(target_e.get("username") or "").strip()
                or str(_raw_p_target.get("_emp_username") or "").strip()
            )
            if not locked_username_disp:
                try:
                    import json as _u_json_ed
                    _u_map_p2 = "/tmp/osama_lab_usernames_map.json"
                    if os.path.exists(_u_map_p2):
                        with open(_u_map_p2, "r", encoding="utf-8") as _fe:
                            _um2 = _u_json_ed.load(_fe) or {}
                        locked_username_disp = str(
                            _um2.get(str(target_e.get("id") or ""))
                            or _um2.get(f"eno_{str(target_e.get('employee_no') or '').strip()}")
                            or ""
                        ).strip()
                except Exception:
                    pass
            if not locked_username_disp:
                try:
                    _al_ed_rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=1500)
                    _t_id_s = str(target_e.get("id") or "").strip()
                    _t_eno_s = str(target_e.get("employee_no") or "").strip()
                    for _al_ed in _al_ed_rows:
                        if isinstance(_al_ed, dict) and str(_al_ed.get("action") or "") == "save_emp_username":
                            _det_ed = str(_al_ed.get("details") or "")
                            if "::" in _det_ed:
                                _k_ed, _v_ed = _det_ed.split("::", 1)
                                if _k_ed.strip() in (_t_id_s, f"eno_{_t_eno_s}") and _v_ed.strip():
                                    locked_username_disp = _v_ed.strip()
                                    break
                except Exception:
                    pass
            if not locked_username_disp and str(target_e.get("employee_no") or "").strip().lstrip("0") == "1":
                locked_username_disp = "m.elnosary"

            dept_lbl_by_id = {str(v): k for k, v in dept_choices.items() if v is not None}
            dept_edit_opts = ["—"] + list(dept_choices.keys())
            cur_dept_lbl = dept_lbl_by_id.get(str(target_e.get("department_id") or ""), "—")
            def_dept_idx = dept_edit_opts.index(cur_dept_lbl) if cur_dept_lbl in dept_edit_opts else 0

            ref_lbl_by_id: Dict[str, str] = {"": "لا يوجد"}
            for r_lbl, r_id in emp_ref_choices.items():
                if r_id is not None:
                    ref_lbl_by_id[str(r_id)] = r_lbl
            ref_edit_opts = list(emp_ref_choices.keys())

            cur_sen_lbl = ref_lbl_by_id.get(str(target_e.get("senior_id") or "").strip(), "لا يوجد")
            def_sen_idx = ref_edit_opts.index(cur_sen_lbl) if cur_sen_lbl in ref_edit_opts else 0

            cur_mgr_lbl = ref_lbl_by_id.get(str(target_e.get("direct_manager_id") or "").strip(), "لا يوجد")
            def_mgr_idx = ref_edit_opts.index(cur_mgr_lbl) if cur_mgr_lbl in ref_edit_opts else 0

            with st.form(f"edit_emp_form_{target_e['id']}"):
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الاسم</div>', unsafe_allow_html=True)
                    new_name = st.text_input("الاسم", value=target_e.get("name_ar") or "", label_visibility="collapsed")
                with ec2:
                    st.markdown('<div class="emp-admin-lbl-bold-center">المسمى الوظيفي</div>', unsafe_allow_html=True)
                    new_title = st.selectbox("المسمى الوظيفي", jt_options_edit, index=def_jt_idx, label_visibility="collapsed")
                with ec3:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الدور الوظيفي</div>', unsafe_allow_html=True)
                    new_role = st.selectbox(
                        "الدور الوظيفي",
                        role_code_keys,
                        index=def_role_idx,
                        format_func=lambda r_k: role_ar_map.get(r_k, r_k),
                        label_visibility="collapsed",
                    )

                ec4, ec5, ec6 = st.columns(3)
                with ec4:
                    st.markdown('<div class="emp-admin-lbl-bold-center">تاريخ التعيين</div>', unsafe_allow_html=True)
                    new_hire = st.date_input("تاريخ التعيين", value=parse_date_safe(target_e.get("hire_date")) or date.today(), min_value=date(1980, 1, 1), max_value=date(2035, 12, 31), label_visibility="collapsed")
                with ec5:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الحالة</div>', unsafe_allow_html=True)
                    new_status = st.selectbox("الحالة", ["active", "inactive"], index=0 if (target_e.get("status") or "active") == "active" else 1, label_visibility="collapsed")
                with ec6:
                    st.markdown('<div class="emp-admin-lbl-bold-center">كلمة المرور / رمز الدخول</div>', unsafe_allow_html=True)
                    new_pin = st.text_input("كلمة المرور / رمز الدخول", value=str(target_e.get("pin_code") or ""), label_visibility="collapsed")

                ec7, ec8, ec9 = st.columns(3)
                with ec7:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الفرع / الوحدة</div>', unsafe_allow_html=True)
                    new_dept_lbl = st.selectbox("الفرع / الوحدة", dept_edit_opts, index=def_dept_idx, label_visibility="collapsed")
                with ec8:
                    st.markdown('<div class="emp-admin-lbl-bold-center">السينيور</div>', unsafe_allow_html=True)
                    new_sen_lbl = st.selectbox("السينيور", ref_edit_opts, index=def_sen_idx, label_visibility="collapsed")
                with ec9:
                    st.markdown('<div class="emp-admin-lbl-bold-center">المدير المباشر / مدير الفرع</div>', unsafe_allow_html=True)
                    new_mgr_lbl = st.selectbox("المدير المباشر / مدير الفرع", ref_edit_opts, index=def_mgr_idx, label_visibility="collapsed")

                _, mid_un_col, _ = st.columns([1.2, 2.0, 1.2])
                with mid_un_col:
                    st.markdown('<div class="emp-admin-lbl-bold-center">اسم المستخدم (ثابت في قاعدة البيانات)</div>', unsafe_allow_html=True)
                    upd_uname_inp = st.text_input(
                        "اسم المستخدم (ثابت في قاعدة البيانات)",
                        value=locked_username_disp,
                        placeholder="أدخل اسم المستخدم",
                        key=f"edit_emp_username_{target_e['id']}",
                        label_visibility="collapsed",
                    )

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
                        "role": str(new_role).strip(),
                        "department_id": dept_choices.get(new_dept_lbl),
                        "senior_id": emp_ref_choices.get(new_sen_lbl),
                        "direct_manager_id": emp_ref_choices.get(new_mgr_lbl),
                        "hire_date": new_hire.isoformat(),
                        "base_salary": float(new_sal),
                        "fixed_allowances": clean_upd_fa,
                        "status": new_status,
                        "work_start_time": upd_w_start.strftime("%H:%M:%S"),
                        "work_end_time": upd_w_end.strftime("%H:%M:%S"),
                        "work_hours": float(upd_hours_val),
                    }
                    if str(new_pin or "").strip():
                        upd_payload["pin_code"] = str(new_pin).strip()
                    old_role_str = str(target_e.get("role") or "employee").strip().lower()
                    new_role_str = str(new_role or "employee").strip().lower()
                    existing_p_raw = _parse_raw_permissions(target_e)
                    if old_role_str != new_role_str or not existing_p_raw:
                        upd_payload["permissions"] = build_default_permissions_for_role(new_role_str)
                    else:
                        defaults_for_cur = build_default_permissions_for_role(new_role_str)
                        merged_p = {**defaults_for_cur, **existing_p_raw}
                        upd_payload["permissions"] = merged_p
                    clean_upd_uname = "".join(str(upd_uname_inp or "").strip().lower().split())
                    if clean_upd_uname and clean_upd_uname != "—":
                        upd_payload["permissions"]["_emp_username"] = clean_upd_uname
                        upd_payload["username"] = clean_upd_uname
                    try:
                        update_record("employees", target_e["id"], upd_payload)
                    except Exception:
                        upd_payload.pop("username", None)
                        update_record("employees", target_e["id"], upd_payload)
                    if clean_upd_uname and clean_upd_uname != "—":
                        import json as _u_json_sv
                        _u_map_sv_path = "/tmp/osama_lab_usernames_map.json"
                        _u_map_sv = {}
                        try:
                            if os.path.exists(_u_map_sv_path):
                                with open(_u_map_sv_path, "r", encoding="utf-8") as _fsv:
                                    _u_map_sv = _u_json_sv.load(_fsv) or {}
                        except Exception:
                            _u_map_sv = {}
                        _tid_sv = str(target_e.get("id") or "").strip()
                        _teno_sv = str(target_e.get("employee_no") or "").strip()
                        if _tid_sv:
                            _u_map_sv[_tid_sv] = clean_upd_uname
                        if _teno_sv:
                            _u_map_sv[f"eno_{_teno_sv}"] = clean_upd_uname
                        try:
                            with open(_u_map_sv_path, "w", encoding="utf-8") as _fwsv:
                                _u_json_sv.dump(_u_map_sv, _fwsv, ensure_ascii=False)
                        except Exception:
                            pass
                        try:
                            if _teno_sv:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"eno_{_teno_sv}::{clean_upd_uname}",
                                    by_name=new_name.strip(),
                                    by_user_id=_tid_sv or user_id,
                                )
                            if _tid_sv:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"{_tid_sv}::{clean_upd_uname}",
                                    by_name=new_name.strip(),
                                    by_user_id=_tid_sv,
                                )
                        except Exception:
                            pass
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

        emp_tbl_cols_rtl = [
            "الاسم",
            "رقم",
            "اسم المستخدم",
            "المسمى الوظيفي",
            "الدور",
            "من الساعة",
            "إلى الساعة",
            "ساعات العمل",
            "المرتب الأساسي",
            "مكافآت ثابتة",
            "الحالة",
        ]
        emp_tbl_rows = [
            {
                "الاسم": e.get("name_ar") or "—",
                "رقم": e.get("employee_no") if e.get("employee_no") not in (None, "") else "—",
                "اسم المستخدم": str(e.get("username") or _parse_raw_permissions(e).get("_emp_username") or "—").strip() or "—",
                "المسمى الوظيفي": e.get("job_title") or "—",
                "الدور": role_ar_map.get(str(e.get("role") or "").strip().lower(), e.get("role")) or "—",
                "من الساعة": str(e.get("work_start_time") or "09:00")[:5],
                "إلى الساعة": str(e.get("work_end_time") or "17:00")[:5],
                "ساعات العمل": (
                    e.get("work_hours")
                    if e.get("work_hours") is not None
                    else _calculate_work_hours(
                        _parse_time_safe(e.get("work_start_time"), time(9, 0)),
                        _parse_time_safe(e.get("work_end_time"), time(17, 0)),
                    )
                ),
                "المرتب الأساسي": (
                    f"{float(e.get('base_salary') or 0):,.2f}"
                    if e.get("base_salary") is not None
                    else "—"
                ),
                "مكافآت ثابتة": "، ".join(f"{k}: {v:g}" for k, v in extract_active_fixed_allowances(e).items()) or "—",
                "الحالة": e.get("status") or "—",
            }
            for e in employees
        ]
        _emp_th_html = "".join(f"<th>{c}</th>" for c in emp_tbl_cols_rtl)
        _emp_tr_html = "".join(
            "<tr>" + "".join(f"<td>{r_item.get(c) if r_item.get(c) not in (None, '') else '—'}</td>" for c in emp_tbl_cols_rtl) + "</tr>"
            for r_item in emp_tbl_rows
        )
        st.markdown(
            "<style>"
            ".emp-list-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:10px 0 16px 0;}"
            ".emp-list-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:10px;overflow:hidden;box-shadow:0 2px 8px rgba(15,76,92,0.06);}"
            ".emp-list-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14.5px !important;padding:11px 10px !important;border:1px solid #cbd5e1 !important;text-align:center !important;white-space:nowrap !important;}"
            ".emp-list-tbl td{padding:10px 10px !important;border:1px solid #e2e8f0 !important;font-size:14.5px !important;font-weight:800 !important;color:#0f172a !important;text-align:center !important;white-space:nowrap !important;}"
            ".emp-list-tbl tbody tr:nth-child(even) td{background:#f8fafc !important;}"
            "</style>"
            f"<div class='emp-list-tbl-wrap'><table class='emp-list-tbl'><thead><tr>{_emp_th_html}</tr></thead><tbody>{_emp_tr_html}</tbody></table></div>",
            unsafe_allow_html=True,
        )

        st.divider()

        def _compute_tenure_years_at_download(hire_val: Any, ref_d: Optional[date] = None) -> float:
            h_d = parse_date_safe(hire_val)
            if not h_d:
                return 0.0
            end_d = ref_d or date.today()
            if end_d <= h_d:
                return 0.0
            yrs = (end_d - h_d).days / 365.25
            return round_half_up_2(yrs)

        def _build_annual_raise_sheet_excel_bytes() -> bytes:
            dl_today = date.today()
            admin_yr_txt = str(eff_org.get("admin_year") or dl_today.year).strip()[:4] or str(dl_today.year)
            sal_col_name = f"مرتب {admin_yr_txt}"
            rows_raise: List[Dict[str, Any]] = []
            for emp_r in employees:
                w_st_t = _parse_time_safe(emp_r.get("work_start_time"), time(9, 0))
                w_en_t = _parse_time_safe(emp_r.get("work_end_time"), time(17, 0))
                w_hrs_v = (
                    float(emp_r.get("work_hours"))
                    if emp_r.get("work_hours") is not None and float(emp_r.get("work_hours") or 0) > 0
                    else _calculate_work_hours(w_st_t, w_en_t)
                )
                if w_hrs_v <= 0:
                    w_hrs_v = 8.0
                sal_v = round_half_up_2(float(emp_r.get("base_salary") or 0.0))
                day_rate_v = round_half_up_2(sal_v / 30.0) if sal_v > 0 else 0.0
                hour_rate_v = round_half_up_2(day_rate_v / w_hrs_v) if day_rate_v > 0 else 0.0
                exp_yrs_v = _compute_tenure_years_at_download(emp_r.get("hire_date"), dl_today)
                rows_raise.append({
                    "الرقم الوظيفي": str(emp_r.get("employee_no") or "").strip(),
                    "اسم الموظف": str(emp_r.get("name_ar") or "").strip(),
                    sal_col_name: sal_v,
                    "قيمة اليوم": day_rate_v,
                    "قيمة الساعة": hour_rate_v,
                    "من الساعة": w_st_t.strftime("%H:%M"),
                    "إلى الساعة": w_en_t.strftime("%H:%M"),
                    "عدد ساعات العمل": w_hrs_v,
                    "سنوات الخبرة": exp_yrs_v,
                })
            cols_order = [
                "الرقم الوظيفي",
                "اسم الموظف",
                sal_col_name,
                "قيمة اليوم",
                "قيمة الساعة",
                "من الساعة",
                "إلى الساعة",
                "عدد ساعات العمل",
                "سنوات الخبرة",
            ]
            df_raise = pd.DataFrame(rows_raise, columns=cols_order)
            buf_r = io.BytesIO()
            with pd.ExcelWriter(buf_r, engine="openpyxl") as writer:
                df_raise.to_excel(writer, index=False, sheet_name="الزيادة السنوية")
            return buf_r.getvalue()

        sal_tmpl_rows = [
            {
                "رقم": str(e.get("employee_no") or "").strip(),
                "الاسم": str(e.get("name_ar") or "").strip(),
                "المرتب الأساسي": round_half_up_2(float(e.get("base_salary") or 0)),
            }
            for e in employees
        ]
        sal_tmpl_df = pd.DataFrame(sal_tmpl_rows, columns=["رقم", "الاسم", "المرتب الأساسي"])
        sal_tmpl_buf = io.BytesIO()
        with pd.ExcelWriter(sal_tmpl_buf, engine="openpyxl") as writer:
            sal_tmpl_df.to_excel(writer, index=False, sheet_name="Salaries")

        st.markdown(
            """
            <style>
                .sal-annual-compact-btn .stDownloadButton > button {
                    max-width: 210px !important;
                    min-height: 36px !important;
                    padding: 0.3rem 0.75rem !important;
                    font-size: 13.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    margin: 0 auto !important;
                    display: flex !important;
                    justify-content: center !important;
                }
                .sal-three-btns-row [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 10px !important;
                    flex-wrap: wrap !important;
                    margin: 6px auto 12px auto !important;
                }
                .sal-three-btns-row [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                .sal-three-btns-row .stDownloadButton > button,
                .sal-three-btns-row .stButton > button {
                    min-height: 36px !important;
                    padding: 0.3rem 0.85rem !important;
                    font-size: 13.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="emp-admin-sec-center">تحديث المرتبات</div>', unsafe_allow_html=True)

        # شريط 3 أزرار متناسقة في المنتصف بنفس شكل التبويبات العلوية (subtabs_pill_*)
        with st.container(key="subtabs_pill_salary_update"):
            sal_tab_c1, sal_tab_c2, sal_tab_c3 = st.columns(3)
            with sal_tab_c1:
                st.download_button(
                    "📈 الزيادة السنوية",
                    data=_build_annual_raise_sheet_excel_bytes(),
                    file_name=f"annual_raise_{str(eff_org.get('admin_year') or date.today().year)[:4]}_{date.today().isoformat()}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_annual_raise_sheet_btn",
                )
            with sal_tab_c2:
                st.download_button(
                    "📄 نموذج تحديث المرتبات",
                    data=sal_tmpl_buf.getvalue(),
                    file_name="base_salaries_template.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_bulk_salary_template_btn",
                )
            with sal_tab_c3:
                if st.button(
                    "📤 رفع المرتبات",
                    type="primary" if st.session_state.get("show_bulk_salary_uploader_box", False) else "secondary",
                    key="toggle_bulk_salary_uploader_btn",
                ):
                    st.session_state["show_bulk_salary_uploader_box"] = not bool(
                        st.session_state.get("show_bulk_salary_uploader_box", False)
                    )
                    st.rerun()

        st.markdown('<div class="emp-admin-form-wrap">', unsafe_allow_html=True)

        if st.session_state.get("show_bulk_salary_uploader_box", False):
            st.markdown('<div class="emp-admin-lbl-bold-center">رفع ملف المرتبات الأساسي (Excel / CSV)</div>', unsafe_allow_html=True)
            sal_up_file = st.file_uploader(
                "رفع ملف المرتبات الأساسي (Excel / CSV)",
                type=["xlsx", "xls", "csv"],
                key="bulk_salary_excel_uploader",
                label_visibility="collapsed",
            )
        else:
            sal_up_file = None

        if sal_up_file is not None:
            try:
                if sal_up_file.name.lower().endswith(".csv"):
                    df_sal_up = pd.read_csv(sal_up_file)
                else:
                    df_sal_up = pd.read_excel(sal_up_file)
            except Exception as exc_rd:
                st.error(f"❌ تعذر قراءة الملف المرفوع: {exc_rd}")
                df_sal_up = None

            if df_sal_up is not None and not df_sal_up.empty:
                col_lookup = {str(c).strip(): c for c in df_sal_up.columns}
                col_no_key = col_lookup.get("رقم") or col_lookup.get("employee_no") or col_lookup.get("الكود")
                col_name_key = col_lookup.get("الاسم") or col_lookup.get("name_ar")
                col_sal_key = (
                    col_lookup.get("المرتب الأساسي")
                    or col_lookup.get("المرتب")
                    or col_lookup.get("base_salary")
                    or col_lookup.get("المرتب الأساسي الجديد")
                )

                if not col_no_key or not col_sal_key:
                    st.error("❌ يجب أن يحتوي الملف على عمودي (رقم) و(المرتب الأساسي).")
                else:
                    emp_by_no_sal = {
                        str(e.get("employee_no") or "").strip(): e
                        for e in employees
                        if str(e.get("employee_no") or "").strip()
                    }
                    preview_sal_rows = []
                    valid_sal_updates = []
                    invalid_sal_items = []

                    for _, r_s in df_sal_up.iterrows():
                        raw_eno = str(r_s.get(col_no_key) or "").strip()
                        if raw_eno.endswith(".0"):
                            raw_eno = raw_eno[:-2]
                        raw_nm = str(r_s.get(col_name_key) or "").strip() if col_name_key else ""
                        raw_sal_val = r_s.get(col_sal_key)

                        if not raw_eno and (raw_sal_val is None or str(raw_sal_val).strip() == ""):
                            continue

                        matched_emp = emp_by_no_sal.get(raw_eno)
                        if not matched_emp:
                            invalid_sal_items.append(f"رقم غير موجود: {raw_eno or '—'}")
                            continue

                        try:
                            new_sal_num = round_half_up_2(float(raw_sal_val))
                            if new_sal_num < 0:
                                raise ValueError("negative")
                        except Exception:
                            invalid_sal_items.append(f"مرتب غير صالح للموظف ({matched_emp.get('name_ar')})")
                            continue

                        old_sal_num = round_half_up_2(float(matched_emp.get("base_salary") or 0))
                        diff_num = round_half_up_2(new_sal_num - old_sal_num)
                        preview_sal_rows.append({
                            "الاسم": raw_nm or matched_emp.get("name_ar") or "—",
                            "رقم": raw_eno,
                            "المرتب الحالي": f"{old_sal_num:,.2f}",
                            "المرتب الجديد": f"{new_sal_num:,.2f}",
                            "الفرق": f"{diff_num:+,.2f}",
                        })
                        valid_sal_updates.append({
                            "emp": matched_emp,
                            "new_salary": float(new_sal_num),
                        })

                    if preview_sal_rows:
                        _render_centered_html_table(
                            preview_sal_rows,
                            ["الاسم", "رقم", "المرتب الحالي", "المرتب الجديد", "الفرق"],
                        )

                    if invalid_sal_items:
                        st.warning("⚠️ ملاحظات في الملف: " + " | ".join(invalid_sal_items))

                    if valid_sal_updates:
                        _, mid_apply_sal_col, _ = st.columns([1.4, 2.2, 1.4])
                        with mid_apply_sal_col:
                            if st.button(
                                "💾 تطبيق وتحديث المرتبات الأساسي",
                                type="primary",
                                key="apply_bulk_salary_btn",
                                use_container_width=True,
                            ):
                                updated_sal_cnt = 0
                                for item_u in valid_sal_updates:
                                    emp_target = item_u["emp"]
                                    val_new = item_u["new_salary"]
                                    update_record("employees", emp_target["id"], {"base_salary": val_new})
                                    updated_sal_cnt += 1

                                write_audit_log(
                                    "employees",
                                    "bulk_update_base_salary",
                                    "تعديل",
                                    f"تحديث المرتب الأساسي لعدد {updated_sal_cnt} موظف عبر ملف {sal_up_file.name}",
                                    by_name=current_user.get("name_ar", ""),
                                    by_user_id=user_id,
                                )
                                st.success(f"✅ تم تحديث المرتب الأساسي لعدد ({updated_sal_cnt}) موظف بنجاح.")
                                st.rerun()

                st.markdown("</div>", unsafe_allow_html=True)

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
                    max-width: 480px !important;
                    margin: 6px auto 16px auto !important;
                }
                .perm-user-picker-wrap [data-baseweb="select"] > div,
                .perm-user-picker-wrap [data-baseweb="select"] span {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] {
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 6px auto 16px auto !important;
                    padding: 8px 14px !important;
                    background-color: #f8fafc !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 12px !important;
                    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05) !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    flex-wrap: wrap !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 4px auto !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    max-width: none !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] .stButton {
                    width: auto !important;
                    margin: 0 !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] .stButton > button {
                    width: auto !important;
                    min-width: fit-content !important;
                    min-height: 38px !important;
                    padding: 0.36rem 0.9rem !important;
                    font-size: 14.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                    margin: 0 !important;
                }
                .perm-card-shell {
                    background: #ffffff !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 14px !important;
                    padding: 16px 18px !important;
                    margin: 8px 0 14px 0 !important;
                    box-shadow: 0 3px 10px rgba(15, 76, 92, 0.06) !important;
                }
                .perm-card-title {
                    font-size: 18px !important;
                    font-weight: 800 !important;
                    color: #0d4b58 !important;
                    text-align: center !important;
                    padding-bottom: 10px !important;
                    margin-bottom: 12px !important;
                    border-bottom: 1.5px solid #e2e8f0 !important;
                }
                .perm-sub-item-card {
                    background: #f8fafc !important;
                    border: 1.5px solid #e2e8f0 !important;
                    border-radius: 10px !important;
                    padding: 8px 12px !important;
                    margin-bottom: 8px !important;
                }
                .perm-card-shell [data-testid="stCheckbox"] label p,
                .perm-card-shell [data-testid="stCheckbox"] label span,
                .perm-card-shell [data-testid="stCheckbox"] label strong {
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                    color: #0f172a !important;
                }
                .perm-monitor-card {
                    background: #fffbeb !important;
                    border: 1.5px solid #fcd34d !important;
                    border-radius: 12px !important;
                    padding: 12px 16px !important;
                    margin: 12px 0 14px 0 !important;
                }
                .perm-monitor-card [data-testid="stCheckbox"] label p,
                .perm-monitor-card [data-testid="stCheckbox"] label strong {
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                    color: #78350f !important;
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
            raw_p_dict = _parse_raw_permissions(p_emp)

            screen_tree: List[Dict[str, Any]] = [
                {
                    "main_key": "screen_dashboard",
                    "main_label": "📊 الداش بورد",
                    "short_btn": "📊 الداش بورد",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_leaves",
                    "main_label": "🗓️ الإجازات والأرصدة",
                    "short_btn": "🗓️ الإجازات والأرصدة",
                    "default_main": True,
                    "subs": [
                        ("sub_leaves_create", "➕ تقديم طلب إجازة", True),
                        ("sub_leaves_log", "📋 سجل الإجازات", True),
                        ("sub_leaves_bal", "⚖️ الرصيد", True),
                        ("sub_leaves_all_bal", "⚖️ أرصدة الإجازات", bool(raw_p_dict.get("sub_leaves_all_bal", False))),
                    ],
                },
                {
                    "main_key": "screen_pr",
                    "main_label": "💰 الجزاءات والمكافآت",
                    "short_btn": "💰 الجزاءات والمكافآت",
                    "default_main": _perm_bool(raw_p_dict, "screen_pr_adv", True),
                    "subs": [
                        ("sub_pr_add", "➕ إنشاء الجزاءات والمكافآت", is_gm_target or p_emp_role in ("manager", "senior")),
                        ("sub_pr_track", "📊 تتبع الجزاءات والمكافآت", True),
                    ],
                },
                {
                    "main_key": "screen_adv",
                    "main_label": "💳 السلف",
                    "short_btn": "💳 السلف",
                    "default_main": _perm_bool(raw_p_dict, "screen_pr_adv", True),
                    "subs": [
                        ("sub_adv_req", "💳 طلب سلفة", True),
                        ("sub_adv_track", "📌 تتبع السلف", True),
                        ("sub_adv_carryover", "➕ إنشاء سلفة (المدير العام فقط)", is_gm_target),
                        ("sub_adv_manage", "🛠️ إدارة السلف (المدير العام فقط)", is_gm_target),
                    ],
                },
                {
                    "main_key": "screen_att_pay",
                    "main_label": "⏱️ البصمة والمرتبات",
                    "short_btn": "⏱️ البصمة والمرتبات",
                    "default_main": True,
                    "subs": [
                        ("sub_att_sheet", "📋 شيت البصمة", True),
                        ("sub_att_upload", "📥 رفع البصمة", is_gm_target or p_emp_role in ("hr", "manager") or bool(eff.get("manage_payroll"))),
                        ("sub_att_ot", "🕒 سجل الوقت الإضافي (المدير العام فقط)", is_gm_target),
                        ("sub_pay_my", "💵 شيت المرتب", True),
                        ("sub_pay_all", "📊 شيت المرتبات", is_gm_target or p_emp_role in ("hr", "chairman")),
                    ],
                },
                {
                    "main_key": "screen_approvals",
                    "main_label": "🔔 الموافقات",
                    "short_btn": "🔔 الموافقات",
                    "default_main": True,
                    "subs": [
                        ("approve_leaves", "اعتماد الإجازات", bool(eff.get("approve_leaves"))),
                        ("approve_rewards", "إضافة/اعتماد المكافآت", bool(eff.get("approve_rewards"))),
                        ("approve_penalties", "إضافة/اعتماد الجزاءات", bool(eff.get("approve_penalties"))),
                        ("approve_advances", "اعتماد السلف (نائب رئيس مجلس الإدارة فقط)", p_emp_role == "vice_chairman"),
                        ("approve_overtime", "اعتماد الوقت الإضافي", bool(eff.get("approve_overtime"))),
                        ("manage_payroll", "إدارة المرتبات (Payroll)", bool(eff.get("manage_payroll"))),
                    ],
                },
                {
                    "main_key": "screen_reports",
                    "main_label": "📑 التقارير",
                    "short_btn": "📑 التقارير",
                    "default_main": p_emp_role in ("general_manager", "chairman", "vice_chairman"),
                    "subs": [
                        ("view_all_reports", "عرض كل التقارير / المتابعة", p_emp_role in ("general_manager", "chairman", "vice_chairman")),
                    ],
                },
                {
                    "main_key": "screen_regulations",
                    "main_label": "📜 اللوائح",
                    "short_btn": "📜 اللوائح",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_complaints",
                    "main_label": "📩 الشكاوى والاقتراحات",
                    "short_btn": "📩 الشكاوى",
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
                    "main_label": "🎯 تقييم الأداء",
                    "short_btn": "🎯 تقييم الأداء",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_profile",
                    "main_label": "🪪 البيانات الأساسية للموظف",
                    "short_btn": "🪪 البيانات الأساسية",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_admin",
                    "main_label": "👥 الإعدادات والصلاحيات",
                    "short_btn": "👥 الإعدادات والصلاحيات",
                    "default_main": is_gm_target or p_emp_role == "hr",
                    "subs": [
                        ("sub_admin_emp", "👤 الموظفون", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_org", "🏢 الفروع", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_perms", "🔐 الصلاحيات", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_kpi_cfg", "🎯 تقييم الأداء", is_gm_target or p_emp_role == "hr"),
                    ],
                },
            ]

            all_m_keys = [g["main_key"] for g in screen_tree]
            if st.session_state.get("perm_active_screen_key") not in all_m_keys:
                st.session_state["perm_active_screen_key"] = all_m_keys[0]

            # تهيئة قيم الصلاحيات المؤقتة للموظف المختار في session_state
            perm_state_cache_key = f"perm_draft_map_{p_emp_id_str}"
            if perm_state_cache_key not in st.session_state:
                init_map: Dict[str, bool] = {}
                for grp in screen_tree:
                    m_k = grp["main_key"]
                    init_map[m_k] = _perm_bool(raw_p_dict, m_k, bool(grp["default_main"]))
                    for s_k, _, s_def_fb in grp["subs"]:
                        init_map[s_k] = _perm_bool(raw_p_dict, s_k, bool(s_def_fb))
                init_map["is_monitor_only"] = bool(eff.get("is_monitor_only", False))
                st.session_state[perm_state_cache_key] = init_map

            draft_perms: Dict[str, bool] = st.session_state[perm_state_cache_key]

            # شريط أزرار اختيار الشاشة بنفس ستايل شريط التبويبات العلوي دون أي قص للنص
            with st.container(key=f"subtabs_pill_perm_screens_{p_emp_id_str}"):
                for row_start in range(0, len(screen_tree), 6):
                    row_grps = screen_tree[row_start : row_start + 6]
                    s_btn_cols = st.columns(len(row_grps))
                    for idx_g, grp in enumerate(row_grps):
                        gk = grp["main_key"]
                        is_act_g = st.session_state["perm_active_screen_key"] == gk
                        with s_btn_cols[idx_g]:
                            if st.button(
                                grp["main_label"],
                                key=f"perm_pick_scr_{p_emp_id_str}_{gk}",
                                type="primary" if is_act_g else "secondary",
                            ):
                                st.session_state["perm_active_screen_key"] = gk
                                st.rerun()

            active_grp = next(
                (g for g in screen_tree if g["main_key"] == st.session_state["perm_active_screen_key"]),
                screen_tree[0],
            )
            m_key = active_grp["main_key"]
            m_lbl = active_grp["main_label"]
            sub_list = active_grp["subs"]

            st.markdown('<div class="perm-card-shell">', unsafe_allow_html=True)
            st.markdown(f'<div class="perm-card-title">{m_lbl}</div>', unsafe_allow_html=True)

            # أزرار تحديد الكل / إلغاء الكل للشاشة المختارة
            qa1, qa2, qa3 = st.columns([1.3, 1.3, 2.4])
            with qa1:
                if st.button("☑️ تحديد الكل", key=f"perm_sel_all_{p_emp_id_str}_{m_key}", use_container_width=True):
                    draft_perms[m_key] = True
                    st.session_state[f"chk_main_{p_emp_id_str}_{m_key}"] = True
                    for s_k, _, _ in sub_list:
                        draft_perms[s_k] = True
                        st.session_state[f"chk_sub_{p_emp_id_str}_{s_k}"] = True
                    st.rerun()
            with qa2:
                if st.button("⬜ إلغاء الكل", key=f"perm_clr_all_{p_emp_id_str}_{m_key}", use_container_width=True):
                    draft_perms[m_key] = False
                    st.session_state[f"chk_main_{p_emp_id_str}_{m_key}"] = False
                    for s_k, _, _ in sub_list:
                        draft_perms[s_k] = False
                        st.session_state[f"chk_sub_{p_emp_id_str}_{s_k}"] = False
                    st.rerun()

            main_chk_key = f"chk_main_{p_emp_id_str}_{m_key}"
            if main_chk_key not in st.session_state:
                st.session_state[main_chk_key] = bool(draft_perms.get(m_key, True))

            st.markdown('<div class="perm-sub-item-card">', unsafe_allow_html=True)
            m_checked_now = st.checkbox(
                f"تفعيل شاشة ({m_lbl})",
                key=main_chk_key,
            )
            draft_perms[m_key] = bool(m_checked_now)
            st.markdown("</div>", unsafe_allow_html=True)

            # عرض الصلاحيات الفرعية في كارتين في الصف بوضوح
            if sub_list:
                for row_s_i in range(0, len(sub_list), 2):
                    pair_subs = sub_list[row_s_i : row_s_i + 2]
                    sc_cols = st.columns(2)
                    for col_s_i, (s_key, s_lbl, _) in enumerate(pair_subs):
                        s_chk_key = f"chk_sub_{p_emp_id_str}_{s_key}"
                        if s_chk_key not in st.session_state:
                            st.session_state[s_chk_key] = bool(draft_perms.get(s_key, True))
                        with sc_cols[col_s_i]:
                            st.markdown('<div class="perm-sub-item-card">', unsafe_allow_html=True)
                            s_val_now = st.checkbox(s_lbl, key=s_chk_key)
                            draft_perms[s_key] = bool(s_val_now)
                            st.markdown("</div>", unsafe_allow_html=True)

            st.markdown("</div>", unsafe_allow_html=True)

            # كارت مستقل لوضع المتابعة فقط وزر حفظ الصلاحيات
            mon_chk_key = f"chk_mon_{p_emp_id_str}_is_monitor_only"
            if mon_chk_key not in st.session_state:
                st.session_state[mon_chk_key] = bool(draft_perms.get("is_monitor_only", False))

            st.markdown('<div class="perm-monitor-card">', unsafe_allow_html=True)
            p_mon_val = st.checkbox(
                "وضع المتابعة فقط (بدون موافقات)",
                key=mon_chk_key,
            )
            draft_perms["is_monitor_only"] = bool(p_mon_val)
            st.markdown("</div>", unsafe_allow_html=True)

            _, mid_save_p_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_save_p_col:
                if st.button("💾 حفظ الصلاحيات", type="primary", key=f"save_perms_btn_{p_emp_id_str}", use_container_width=True):
                    final_perm_payload: Dict[str, Any] = dict(raw_p_dict)
                    for grp in screen_tree:
                        gk = grp["main_key"]
                        final_perm_payload[gk] = bool(draft_perms.get(gk, False))
                        for sk, _, _ in grp["subs"]:
                            final_perm_payload[sk] = bool(draft_perms.get(sk, False))
                    final_perm_payload["screen_pr_adv"] = bool(
                        final_perm_payload.get("screen_pr") or final_perm_payload.get("screen_adv")
                    )
                    final_perm_payload["manage_settings"] = bool(
                        final_perm_payload.get("screen_admin") or eff.get("manage_settings", False)
                    )
                    final_perm_payload["is_monitor_only"] = bool(draft_perms.get("is_monitor_only", False))
                    _preserved_un = str(p_emp.get("username") or raw_p_dict.get("_emp_username") or "").strip()
                    if _preserved_un:
                        final_perm_payload["_emp_username"] = _preserved_un

                    update_record("employees", p_emp["id"], {"permissions": final_perm_payload})
                    p_emp["permissions"] = final_perm_payload
                    if str(current_user.get("id") or "") == str(p_emp.get("id") or ""):
                        st.session_state["current_user"] = {**current_user, "permissions": final_perm_payload}
                    try:
                        st.cache_data.clear()
                    except Exception:
                        pass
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

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">🌴 إدارة الإجازات وصلاحياتها</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)

        deduct_mode_labels: Dict[str, str] = {
            "annual": "يُخصم من الرصيد الاعتيادي",
            "casual": "يُخصم من الرصيد العارضة",
            "none": "بدون خصم من الرصيد",
            "deduction": "إجازة بالخصم (تصاعدي من المرتب)",
        }
        deduct_mode_keys = list(deduct_mode_labels.keys())

        deadline_mode_labels: Dict[str, str] = {
            "days_before": "قبل تاريخ البداية بعدد أيام محددة",
            "same_day_only": "آخر موعد في نفس اليوم نفسه فقط",
            "any_time": "متاحة في أي وقت",
        }
        deadline_mode_keys = list(deadline_mode_labels.keys())

        repeat_mode_labels: Dict[str, str] = {
            "once_per_year": "مرة واحدة فقط في السنة تحت أي ظرف",
            "multiple_per_year": "مسموح تكرارها أكثر من مرة في السنة",
        }
        repeat_mode_keys = list(repeat_mode_labels.keys())

        days_rule_labels: Dict[str, str] = {
            "open": "مفتوحة (بدون حد أقصى أو اتصال إجباري)",
            "max_2_per_month": "بحد أقصى يومين في الشهر",
            "max_6_continuous": "بحد أقصى 6 أيام متصلة (لا تُقبل زيادة عنها)",
            "exact_10_continuous": "10 أيام متصلة على بعضها",
            "exact_15_continuous": "15 يوماً متصلة على بعضها",
            "custom": "تخصيص يدوي (حد أدنى / حد أقصى / متصلة)",
        }
        days_rule_keys = list(days_rule_labels.keys())

        def _build_policy_dict_from_ui(
            d_mode: str,
            dl_mode: str,
            days_before_v: int,
            rep_mode: str,
            d_rule: str,
            min_d_v: float,
            max_d_v: float,
            cont_v: bool,
        ) -> Dict[str, Any]:
            p_out: Dict[str, Any] = {
                "deduct_mode": d_mode,
                "same_day_only": dl_mode == "same_day_only",
                "any_time_allowed": dl_mode == "any_time",
                "notice_days_before": int(days_before_v) if dl_mode == "days_before" else 0,
                "once_per_year": rep_mode == "once_per_year",
                "max_per_month": 2.0 if d_rule == "max_2_per_month" else None,
                "min_days_per_request": None,
                "max_days_per_request": None,
                "continuous_only": False,
            }
            if d_rule == "max_6_continuous":
                p_out["max_days_per_request"] = 6.0
                p_out["continuous_only"] = True
            elif d_rule == "exact_10_continuous":
                p_out["min_days_per_request"] = 10.0
                p_out["max_days_per_request"] = 10.0
                p_out["continuous_only"] = True
            elif d_rule == "exact_15_continuous":
                p_out["min_days_per_request"] = 15.0
                p_out["max_days_per_request"] = 15.0
                p_out["continuous_only"] = True
            elif d_rule == "custom":
                p_out["min_days_per_request"] = float(min_d_v) if float(min_d_v or 0) > 0 else None
                p_out["max_days_per_request"] = float(max_d_v) if float(max_d_v or 0) > 0 else None
                p_out["continuous_only"] = bool(cont_v)
            return p_out

        # صلاحيات وضوابط أنواع الإجازات (إضافة نوع إجازة بصلاحياته الكاملة)
        lt_top1, lt_top2 = st.columns(2)
        with lt_top1:
            st.markdown('<div class="cfg-lbl-bold-center">آخر موعد للتقديم</div>', unsafe_allow_html=True)
            add_lt_dl_mode = st.selectbox(
                "آخر موعد للتقديم",
                deadline_mode_keys,
                format_func=lambda k: deadline_mode_labels.get(k, k),
                key="add_lt_deadline_mode_sel",
                label_visibility="collapsed",
            )
        with lt_top2:
            if add_lt_dl_mode == "days_before":
                st.markdown('<div class="cfg-lbl-bold-center">التقديم قبل البداية بكم يوم؟</div>', unsafe_allow_html=True)
                add_lt_days_before = st.number_input(
                    "التقديم قبل البداية بكم يوم؟",
                    min_value=1,
                    max_value=60,
                    value=1,
                    step=1,
                    key="add_lt_days_before_inp",
                    label_visibility="collapsed",
                )
            else:
                add_lt_days_before = 0

        lt_mid1, lt_mid2 = st.columns(2)
        with lt_mid1:
            st.markdown('<div class="cfg-lbl-bold-center">التكرار في السنة</div>', unsafe_allow_html=True)
            add_lt_rep_mode = st.selectbox(
                "التكرار في السنة",
                repeat_mode_keys,
                format_func=lambda k: repeat_mode_labels.get(k, k),
                key="add_lt_repeat_mode_sel",
                label_visibility="collapsed",
            )
        with lt_mid2:
            st.markdown('<div class="cfg-lbl-bold-center">ضوابط عدد الأيام والاتصال</div>', unsafe_allow_html=True)
            add_lt_days_rule = st.selectbox(
                "ضوابط عدد الأيام والاتصال",
                days_rule_keys,
                format_func=lambda k: days_rule_labels.get(k, k),
                key="add_lt_days_rule_sel",
                label_visibility="collapsed",
            )

        add_lt_min_d = 0.0
        add_lt_max_d = 0.0
        add_lt_cont_flag = False
        if add_lt_days_rule == "custom":
            cd1, cd2, cd3 = st.columns(3)
            with cd1:
                st.markdown('<div class="cfg-lbl-bold-center">حد أدنى أيام</div>', unsafe_allow_html=True)
                add_lt_min_d = float(st.number_input("حد أدنى أيام", min_value=0.0, max_value=90.0, value=0.0, step=1.0, key="add_lt_min_d_inp", label_visibility="collapsed"))
            with cd2:
                st.markdown('<div class="cfg-lbl-bold-center">حد أقصى أيام</div>', unsafe_allow_html=True)
                add_lt_max_d = float(st.number_input("حد أقصى أيام", min_value=0.0, max_value=90.0, value=0.0, step=1.0, key="add_lt_max_d_inp", label_visibility="collapsed"))
            with cd3:
                st.write("")
                add_lt_cont_flag = st.checkbox("أيام متصلة على بعضها", value=False, key="add_lt_cont_chk")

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
                    pol_built = _build_policy_dict_from_ui(
                        d_mode=new_lt_bal_field,
                        dl_mode=add_lt_dl_mode,
                        days_before_v=int(add_lt_days_before),
                        rep_mode=add_lt_rep_mode,
                        d_rule=add_lt_days_rule,
                        min_d_v=add_lt_min_d,
                        max_d_v=add_lt_max_d,
                        cont_v=add_lt_cont_flag,
                    )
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

                    try:
                        insert_record("leave_types", {
                            "id": f"lt_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}",
                            "code": auto_code,
                            "name_ar": clean_lt_name,
                            "deducts": bool(is_ded),
                            "balance_field": b_field_db,
                            "requires_attachment": bool(new_lt_att),
                            "notice_days": int(pol_built["notice_days_before"]),
                            "max_days_per_request": pol_built["max_days_per_request"],
                            "max_days_per_month": pol_built["max_per_month"],
                            "policy_rules": pol_built,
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
                    except Exception as exc_lt:
                        st.error(f"❌ تعذر إضافة نوع الإجازة في قاعدة البيانات: {exc_lt}")

        # تعديل صلاحيات وضوابط أي نوع إجازة قائم أو مضاف
        all_lt_list: List[Dict[str, Any]] = list(leave_types or [])
        if all_lt_list:
            st.markdown('<div class="cfg-lbl-bold-center">تعديل صلاحيات وضوابط أنواع الإجازات</div>', unsafe_allow_html=True)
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
                picked_lt = lt_edit_map[sel_lt_edit_lbl] if isinstance(lt_edit_map.get(sel_lt_edit_lbl), dict) else {}
                try:
                    res_pol = get_resolved_leave_policy(picked_lt, org_settings=get_effective_org_state(org_settings))
                except Exception:
                    res_pol = {
                        "deduct_mode": "none",
                        "notice_days_before": 0,
                        "same_day_only": False,
                        "any_time_allowed": False,
                        "min_days_per_request": None,
                        "max_days_per_request": None,
                        "max_per_month": None,
                        "once_per_year": False,
                        "continuous_only": False,
                    }
                cur_mode_k = res_pol["deduct_mode"]

                cur_dl_k = "any_time" if res_pol["any_time_allowed"] else ("same_day_only" if res_pol["same_day_only"] else "days_before")
                cur_rep_k = "once_per_year" if res_pol["once_per_year"] else "multiple_per_year"

                min_d_cur = res_pol["min_days_per_request"]
                max_d_cur = res_pol["max_days_per_request"]
                max_m_cur = res_pol["max_per_month"]
                cont_cur = bool(res_pol["continuous_only"])

                if max_m_cur is not None and abs(float(max_m_cur) - 2.0) < 1e-6 and max_d_cur is None:
                    cur_dr_k = "max_2_per_month"
                elif max_d_cur is not None and abs(float(max_d_cur) - 6.0) < 1e-6 and min_d_cur is None and cont_cur:
                    cur_dr_k = "max_6_continuous"
                elif min_d_cur is not None and max_d_cur is not None and abs(float(min_d_cur) - 10.0) < 1e-6 and abs(float(max_d_cur) - 10.0) < 1e-6 and cont_cur:
                    cur_dr_k = "exact_10_continuous"
                elif min_d_cur is not None and max_d_cur is not None and abs(float(min_d_cur) - 15.0) < 1e-6 and abs(float(max_d_cur) - 15.0) < 1e-6 and cont_cur:
                    cur_dr_k = "exact_15_continuous"
                elif min_d_cur is not None or max_d_cur is not None or cont_cur:
                    cur_dr_k = "custom"
                else:
                    cur_dr_k = "open"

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

                    ep1, ep2, ep3 = st.columns(3)
                    with ep1:
                        st.markdown('<div class="cfg-lbl-bold-center">آخر موعد للتقديم</div>', unsafe_allow_html=True)
                        upd_dl_mode = st.selectbox(
                            "آخر موعد للتقديم",
                            deadline_mode_keys,
                            index=deadline_mode_keys.index(cur_dl_k),
                            format_func=lambda k: deadline_mode_labels.get(k, k),
                            label_visibility="collapsed",
                        )
                    with ep2:
                        st.markdown('<div class="cfg-lbl-bold-center">التقديم قبلها بكم يوم</div>', unsafe_allow_html=True)
                        upd_days_before = int(st.number_input(
                            "التقديم قبلها بكم يوم",
                            min_value=0,
                            max_value=60,
                            value=int(res_pol["notice_days_before"] or 0),
                            step=1,
                            label_visibility="collapsed",
                        ))
                    with ep3:
                        st.markdown('<div class="cfg-lbl-bold-center">التكرار في السنة</div>', unsafe_allow_html=True)
                        upd_rep_mode = st.selectbox(
                            "التكرار في السنة",
                            repeat_mode_keys,
                            index=repeat_mode_keys.index(cur_rep_k),
                            format_func=lambda k: repeat_mode_labels.get(k, k),
                            label_visibility="collapsed",
                        )

                    ep4, ep5, ep6 = st.columns(3)
                    with ep4:
                        st.markdown('<div class="cfg-lbl-bold-center">ضوابط عدد الأيام</div>', unsafe_allow_html=True)
                        upd_days_rule = st.selectbox(
                            "ضوابط عدد الأيام",
                            days_rule_keys,
                            index=days_rule_keys.index(cur_dr_k),
                            format_func=lambda k: days_rule_labels.get(k, k),
                            label_visibility="collapsed",
                        )
                    with ep5:
                        st.markdown('<div class="cfg-lbl-bold-center">حد أقصى أيام (للتخصيص)</div>', unsafe_allow_html=True)
                        upd_max_d = float(st.number_input(
                            "حد أقصى أيام (للتخصيص)",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(max_d_cur or 0.0),
                            step=1.0,
                            label_visibility="collapsed",
                        ))
                    with ep6:
                        st.write("")
                        upd_cont_flag = st.checkbox("متصلة على بعضها", value=cont_cur)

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
                            pol_upd = _build_policy_dict_from_ui(
                                d_mode=upd_lt_mode,
                                dl_mode=upd_dl_mode,
                                days_before_v=upd_days_before,
                                rep_mode=upd_rep_mode,
                                d_rule=upd_days_rule,
                                min_d_v=float(min_d_cur or 0.0),
                                max_d_v=upd_max_d,
                                cont_v=upd_cont_flag,
                            )
                            upd_payload_lt: Dict[str, Any] = {
                                "name_ar": clean_upd_lt_name,
                                "requires_attachment": bool(upd_lt_att),
                                "active": bool(upd_lt_active),
                                "notice_days": int(pol_upd["notice_days_before"]),
                                "max_days_per_request": pol_upd["max_days_per_request"],
                                "max_days_per_month": pol_upd["max_per_month"],
                                "policy_rules": pol_upd,
                            }
                            if upd_lt_mode == "deduction":
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None
                            elif upd_lt_mode in ("annual", "casual"):
                                upd_payload_lt["deducts"] = True
                                upd_payload_lt["balance_field"] = upd_lt_mode
                            else:
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None

                            try:
                                update_record("leave_types", picked_lt["id"], upd_payload_lt)
                            except Exception:
                                try:
                                    upsert_record("leave_types", {"id": picked_lt["id"], **upd_payload_lt}, on_conflict="id")
                                except Exception:
                                    pass
                            try:
                                import json as _json_lt_sv
                                _eff_pol_org = get_effective_org_state(org_settings)
                                _pol_map_cur = dict(_eff_pol_org.get("leave_type_policies_map") or {})
                                _aud_map_cur = dict(_eff_pol_org.get("_audit_leave_policies_map") or {})
                                for _k_id in (str(picked_lt.get("id") or "").strip(), str(picked_lt.get("code") or "").strip(), clean_upd_lt_name):
                                    if _k_id:
                                        _pol_map_cur[_k_id] = pol_upd
                                        _aud_map_cur[_k_id] = pol_upd
                                        try:
                                            write_audit_log(
                                                "leave_types",
                                                "save_leave_type_policy_json",
                                                "سياسة_إجازة",
                                                f"{_k_id}:::{_json_lt_sv.dumps(pol_upd, ensure_ascii=False)}",
                                                by_name=current_user.get("name_ar", ""),
                                                by_user_id=user_id,
                                            )
                                        except Exception:
                                            pass
                                save_org_settings_patch({
                                    "leave_type_policies_map": _pol_map_cur,
                                    "_audit_leave_policies_map": _aud_map_cur,
                                })
                            except Exception:
                                pass
                            write_audit_log(
                                "leave_types",
                                "update_leave_type",
                                "تعديل",
                                f"تعديل نوع الإجازة وصلاحياتها: {clean_upd_lt_name}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.success("✅ تم حفظ تعديل نوع الإجازة وصلاحياتها بنجاح.")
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
            _, mid_ot_mode_col, _ = st.columns([1.0, 2.4, 1.0])
            with mid_ot_mode_col:
                st.markdown('<div class="cfg-lbl-bold-center">⏱️ نظام احتساب الوقت الإضافي</div>', unsafe_allow_html=True)
                cur_ot_req_app = bool(eff_org.get("overtime_requires_approval", True))
                ot_mode_options = [
                    "بالموافقات (سينيور ← مدير مباشر ← مدير عام)",
                    "بدون موافقات (يُحسب ويُضاف للمرتب تلقائياً)",
                ]
                ot_sel_key = f"org_ot_mode_sel_{0 if cur_ot_req_app else 1}"
                picked_ot_mode_lbl = st.selectbox(
                    "نظام احتساب الوقت الإضافي",
                    ot_mode_options,
                    index=0 if cur_ot_req_app else 1,
                    key=ot_sel_key,
                    label_visibility="collapsed",
                )
                ot_req_app_flag = picked_ot_mode_lbl == ot_mode_options[0]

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
                    "overtime_requires_approval": bool(ot_req_app_flag),
                })
                st.success("✅ تم حفظ إعدادات النظام.")
                st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        st.divider()
        st.markdown('<div class="org-sec-hdr-center">🖼️ لوجو المعمل (يظهر في واجهة الدخول والشريط العلوي)</div>', unsafe_allow_html=True)
        st.markdown('<div class="org-form-box">', unsafe_allow_html=True)
        up_logo_file = st.file_uploader(
            "اختر لوجو المعمل الجديد (PNG / JPG / WEBP)",
            type=["png", "jpg", "jpeg", "webp"],
            key="org_lab_logo_uploader",
            label_visibility="collapsed",
        )
        if up_logo_file is not None:
            st.image(up_logo_file, width=140, caption="معاينة اللوجو الجديد")
            _, mid_save_logo_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_save_logo_col:
                if st.button("💾 حفظ وتطبيق اللوجو الجديد", type="primary", key="save_new_lab_logo_btn", use_container_width=True):
                    save_lab_logo_bytes(up_logo_file.getvalue())
                    write_audit_log(
                        "org_settings",
                        "update_lab_logo",
                        "تعديل",
                        f"تحديث لوجو المعمل من الملف {up_logo_file.name}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حفظ وتحديث لوجو المعمل في النظام.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_admin_tab == "kpi_cfg":
        render_kpi_settings_tab(eff_org)


def _parse_complaint_audit_details(raw_det: str) -> Tuple[Optional[str], str, str, bool]:
    """تحليل سطر audit_log الخاص بالشكاوى واستخراج (معرف_الشكوى، نص_نظيف_للمستخدم، العنوان، هل_داخلي)."""
    txt = str(raw_det or "").strip()
    if not txt:
        return None, "تحديث جديد في الشكاوى والمقترحات", "تحديث في الشكاوى", False

    # استخراج كائن JSON إن وجد داخل تفاصيل السجل (مثل save_complaint_json::: {...})
    json_payload: Optional[Dict[str, Any]] = None
    if ":::" in txt:
        _, right_part = txt.split(":::", 1)
        right_s = right_part.strip()
        if right_s.startswith("{"):
            try:
                parsed = _notif_json.loads(right_s)
                if isinstance(parsed, dict):
                    json_payload = parsed
            except Exception:
                json_payload = None
    elif txt.startswith("{"):
        try:
            parsed = _notif_json.loads(txt)
            if isinstance(parsed, dict):
                json_payload = parsed
        except Exception:
            json_payload = None

    if isinstance(json_payload, dict):
        cmp_uid = str(json_payload.get("cmp_uid") or json_payload.get("id") or "").strip() or None
        scope = str(json_payload.get("complaint_scope") or "").strip()
        is_internal = (scope == "internal") or ("داخلي" in scope) or ("اقتراح" in scope)
        title_ar = str(json_payload.get("title_ar") or json_payload.get("complaint_type_") or "").strip()
        branch_n = str(json_payload.get("branch_name") or "").strip()
        target_emp = str(json_payload.get("target_employee_name") or "").strip()
        visit_no = str(json_payload.get("visit_no") or "").strip()
        status_ar = str(json_payload.get("status") or "").strip()
        wf_stage = str(json_payload.get("workflow_stage") or "").strip().lower()
        final_dec = str(json_payload.get("final_decision_summary") or "").strip()

        parts_clean: List[str] = []
        if title_ar:
            parts_clean.append(title_ar)
        if branch_n:
            parts_clean.append(f"الفرع: {branch_n}")
        if target_emp:
            parts_clean.append(f"الموظف: {target_emp}")
        if visit_no:
            parts_clean.append(f"زيارة #{visit_no}")
        if final_dec and final_dec != "—":
            parts_clean.append(f"القرار: {final_dec}")
        elif status_ar:
            parts_clean.append(f"الحالة: {status_ar}")

        clean_msg = " | ".join(parts_clean) if parts_clean else "تحديث في سجل الشكاوى والمقترحات"

        if wf_stage == "completed" or (final_dec and final_dec != "—"):
            hdr = "قرار نهائي في شكوى" if not is_internal else "قرار في اقتراح / شكوى داخلية"
        elif "gm" in wf_stage or "decision" in wf_stage or "قرار" in status_ar:
            hdr = "شكوى بانتظار القرار" if not is_internal else "رد / متابعة اقتراح داخلي"
        elif json_payload.get("employee_reply") or json_payload.get("gm_reply") or json_payload.get("senior_reply") or json_payload.get("manager_reply"):
            hdr = "رد جديد على شكوى" if not is_internal else "رد جديد على اقتراح / شكوى داخلية"
        else:
            hdr = "شكوى مريض جديدة" if not is_internal else "اقتراح / شكوى داخلية جديدة"

        return cmp_uid, clean_msg, hdr, is_internal

    # نصوص عادية بدون JSON
    is_internal = ("داخلي" in txt) or ("اقتراح" in txt)
    clean_plain = txt.split(":::", 1)[-1].strip() if ":::" in txt else txt
    if len(clean_plain) > 180:
        clean_plain = clean_plain[:177] + "..."
    return None, clean_plain, ("اقتراح / شكوى داخلية" if is_internal else "تحديث في شكوى مريض"), is_internal


def _build_complaint_notif_keys_and_items(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """تجميع إشعارات الشكاوى والمقترحات بصورة نظيفة ومرتبة بدون تكرار أو نصوص JSON خام."""
    items: List[Dict[str, Any]] = []
    uid = str(current_user.get("id") or "").strip()
    user_role = str(current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    is_exec_or_mgr = user_role in ("general_manager", "chairman", "vice_chairman", "manager", "senior", "hr")
    seen_cmp_uids = set()
    try:
        al_rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=250)
        for row in al_rows:
            if not isinstance(row, dict):
                continue
            mod_name = str(row.get("module") or row.get("table_name") or "").strip().lower()
            act_name = str(row.get("action") or "").strip().lower()
            det_txt = str(row.get("details") or "").strip()
            by_uid = str(row.get("by_user_id") or "").strip()
            if act_name == "mark_notif_seen":
                continue
            is_cmp = (
                "complaint" in mod_name
                or "شكو" in act_name
                or "شكو" in det_txt
                or "اقتراح" in det_txt
            )
            if not is_cmp:
                continue
            if not is_exec_or_mgr and by_uid and by_uid not in my_ids and uid not in det_txt:
                continue

            cmp_uid, clean_msg, parsed_hdr, is_internal = _parse_complaint_audit_details(det_txt)
            # تجميع التحديثات المتكررة لنفس الشكوى في أحدث حالة فقط حتى لا تتكرر
            if cmp_uid:
                if cmp_uid in seen_cmp_uids:
                    continue
                seen_cmp_uids.add(cmp_uid)

            r_id = str(row.get("id") or "").strip() or f"{cmp_uid or act_name}_{abs(hash(clean_msg))}"
            n_key = f"cmp_{r_id}"
            sub_k = "cmp_active_tab"
            sub_v = "internal" if is_internal else "patient"

            if "رد" in act_name or "reply" in act_name:
                lbl_t = parsed_hdr if "رد" in parsed_hdr else "رد على شكوى / اقتراح"
            elif "قرار" in act_name or "decision" in act_name:
                lbl_t = parsed_hdr if "قرار" in parsed_hdr else "قرار في شكوى"
            else:
                lbl_t = parsed_hdr

            items.append({
                "key": n_key,
                "badge": "الشكاوى والمقترحات",
                "title": lbl_t,
                "message": clean_msg,
                "target_page": "الشكاوى",
                "target_sub_key": sub_k,
                "target_sub_val": sub_v,
            })
    except Exception:
        pass
    return items[:25]


def collect_unified_notifications(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    org_settings: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """تجميع كل الإشعارات غير المقروءة للمستخدم الحالي مع مسار الانتقال المباشر لكل إشعار."""
    if not current_user or not current_user.get("id"):
        return []
    uid = str(current_user.get("id") or "").strip()
    seen_set = _load_persisted_seen_notifs(uid)
    user_role = str(current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in _emp_identifiers(e):
            emp_by_any[k] = e

    raw_list: List[Dict[str, Any]] = []

    # 1) عناصر الموافقات المعلقة (إجازات، جزاءات/مكافآت، سلف، وقت إضافي)
    bundle = get_pending_items_bundle(
        current_user,
        leave_requests,
        penalties_rewards,
        advances,
        attendance_logs,
        employees=employees,
        org_settings=org_settings,
    )
    for lr in bundle.get("leaves") or []:
        n_key = f"pend_lr_{str(lr.get('id') or '').strip()}_{str(lr.get('status') or '').strip().lower()}"
        emp_n = lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        t_n = lr.get("type_name") or "إجازة"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"طلب {t_n} بانتظار موافقتك — {emp_n}",
            "message": f"من {str(lr.get('start_date') or '')[:10]} إلى {str(lr.get('end_date') or '')[:10]} ({lr.get('days') or 0} يوم)",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الإجازات",
        })

    for pr in bundle.get("pr") or []:
        n_key = f"pend_pr_{str(pr.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(pr.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        kind_n = "جزاء" if str(pr.get("entry_type") or "").lower() == "penalty" else "مكافأة"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"اعتماد {kind_n} — {emp_n}",
            "message": f"القيمة: {pr.get('calculated_amount') or pr.get('value') or 0} ج | {pr.get('reason') or pr.get('title') or ''}",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الجزاءات والمكافآت",
        })

    for adv in bundle.get("advances") or []:
        n_key = f"pend_adv_{str(adv.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(adv.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"طلب سلفة بانتظار الاعتماد — {emp_n}",
            "message": f"الإجمالي: {adv.get('total_amount') or 0} ج | بداية الخصم: {adv.get('start_payroll_month') or '—'}",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "السلف",
        })

    for rec in bundle.get("overtime") or []:
        n_key = f"pend_ot_{str(rec.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(rec.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"وقت إضافي بانتظار الاعتماد — {emp_n}",
            "message": f"التاريخ: {str(rec.get('work_date') or '')[:10]} | المدة: {rec.get('overtime_minutes') or 0} دقيقة",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الوقت الإضافي",
        })

    # 2) قرارات الإجازات الخاصة بالموظف (موافقة أو رفض من أي مرحلة)
    stage_rej_lbl = {
        "rejected_backup": "رفض البديل",
        "rejected_senior": "رفض السينيور",
        "rejected_manager": "رفض المدير المباشر",
        "rejected_gm": "رفض المدير العام",
        "rejected": "رفض",
    }
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "").strip()
        req_usr = str(lr.get("employee_user_id") or "").strip()
        if req_emp not in my_ids and (not req_usr or req_usr not in my_ids):
            continue
        st_l = str(lr.get("status") or "").strip().lower()
        if st_l == "approved" or st_l.startswith("rejected"):
            n_key = _build_leave_notif_key(lr)
            t_n = lr.get("type_name") or "إجازة"
            dec_lbl = "تمت الموافقة على" if st_l == "approved" else f"تم {stage_rej_lbl.get(st_l, 'رفض')}"
            raw_list.append({
                "key": n_key,
                "badge": "الإجازات",
                "title": f"{dec_lbl} طلب {t_n}",
                "message": f"من {str(lr.get('start_date') or '')[:10]} إلى {str(lr.get('end_date') or '')[:10]} ({lr.get('days') or 0} يوم)",
                "target_page": "الإجازات والأرصدة",
                "target_sub_key": "leaves_active_sub_btn",
                "target_sub_val": "log",
            })

    # 3) إشعارات الجزاءات والمكافآت للموظف
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p in ("approved", "rejected"):
            n_key = _build_pr_notif_key(pr)
            kind_n = "جزاء" if str(pr.get("entry_type") or "").lower() == "penalty" else "مكافأة"
            st_ar = "معتمد" if st_p == "approved" else ("مرفوض" if st_p == "rejected" else "مسجل")
            raw_list.append({
                "key": n_key,
                "badge": "الجزاءات والمكافآت",
                "title": f"{kind_n} ({st_ar}) بقيمة {pr.get('calculated_amount') or pr.get('value') or 0} ج",
                "message": str(pr.get("reason") or pr.get("title") or "تم تسجيل بند على حسابك"),
                "target_page": "الجزاءات والمكافآت",
                "target_sub_key": "pr_only_active_sub_btn",
                "target_sub_val": "track_pr",
            })

    # 4) إشعارات السلف (للموظف، والمدير المباشر، والمدير العام)
    sub_ids_adv = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)
    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if st_a not in ("gm_approved", "approved", "rejected"):
            continue
        base_k = _build_adv_notif_key(adv)
        tot_v = float(adv.get("total_amount") or 0)
        if aid_emp in my_ids:
            is_app = st_a in ("gm_approved", "approved")
            raw_list.append({
                "key": f"{base_k}_self",
                "badge": "السلف",
                "title": f"{'تمت الموافقة على' if is_app else 'تم رفض'} طلب السلفة ({tot_v:,.2f} ج)",
                "message": f"بداية الخصم: {adv.get('start_payroll_month') or '—'} | القسط: {float(adv.get('monthly_installment') or 0):,.2f} ج",
                "target_page": "السلف",
                "target_sub_key": "adv_only_active_sub_btn",
                "target_sub_val": "track_adv",
            })
        elif (sub_ids_adv and aid_emp in sub_ids_adv and st_a in ("gm_approved", "approved")) or (user_role == "general_manager"):
            e_inf = emp_by_any.get(aid_emp, {})
            e_nm = e_inf.get("name_ar") or "موظف"
            is_app = st_a in ("gm_approved", "approved")
            raw_list.append({
                "key": f"{base_k}_mgr_{uid}",
                "badge": "السلف",
                "title": f"{'اعتماد' if is_app else 'رفض'} سلفة {e_nm} ({tot_v:,.2f} ج)",
                "message": f"بداية الخصم: {adv.get('start_payroll_month') or '—'}",
                "target_page": "السلف",
                "target_sub_key": "adv_only_active_sub_btn",
                "target_sub_val": "track_adv",
            })

    # 5) إشعارات الشكاوى والمقترحات (تسجيل جديد، رد، أو قرار)
    raw_list.extend(_build_complaint_notif_keys_and_items(current_user, employees))

    session_just_read = set(st.session_state.get(f"_session_read_notifs_{uid}") or [])
    effective_seen = seen_set | session_just_read

    unread_items: List[Dict[str, Any]] = []
    seen_keys_loop = set()
    seen_sigs_loop = set()
    for it in raw_list:
        k_str = str(it.get("key") or "").strip()
        sig = (
            str(it.get("badge") or "").strip(),
            str(it.get("title") or "").strip(),
            str(it.get("message") or "").strip(),
            str(it.get("target_page") or "").strip(),
            str(it.get("target_sub_key") or "").strip(),
            str(it.get("target_sub_val") or "").strip(),
        )
        if not k_str or k_str in seen_keys_loop or k_str in effective_seen or sig in seen_sigs_loop:
            continue
        seen_keys_loop.add(k_str)
        seen_sigs_loop.add(sig)
        unread_items.append(it)
    return unread_items


def mark_unified_notification_read(user_id: str, notif_key: str) -> None:
    uid_c = str(user_id or "").strip()
    k_c = str(notif_key or "").strip()
    if not uid_c or not k_c:
        return
    sess_k = f"_session_read_notifs_{uid_c}"
    s_set = set(st.session_state.get(sess_k) or [])
    s_set.add(k_c)
    st.session_state[sess_k] = list(s_set)
    seen_set = _load_persisted_seen_notifs(uid_c)
    seen_set.add(k_c)
    _save_persisted_seen_notifs(uid_c, seen_set)


def mark_all_unified_notifications_read(user_id: str, notif_keys: List[str]) -> None:
    uid_c = str(user_id or "").strip()
    if not uid_c or not notif_keys:
        return
    clean_ks = [str(k).strip() for k in notif_keys if str(k or "").strip()]
    sess_k = f"_session_read_notifs_{uid_c}"
    s_set = set(st.session_state.get(sess_k) or [])
    s_set.update(clean_ks)
    st.session_state[sess_k] = list(s_set)
    seen_set = _load_persisted_seen_notifs(uid_c)
    seen_set.update(clean_ks)
    _save_persisted_seen_notifs(uid_c, seen_set)
from decimal import Decimal, ROUND_HALF_UP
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
    save_lab_logo_bytes,
    save_org_settings_patch,
)
import inspect as _ui_inspect
from payroll_engine import (
    calculate_advance_schedule,
    calculate_penalty_or_reward_amount,
    compute_employee_monthly_payroll as _raw_compute_employee_monthly_payroll,
    evaluate_attendance_record as _raw_evaluate_attendance_record,
    extract_active_fixed_allowances,
    get_advance_effective_schedule,
    get_employee_monthly_advances_summary,
)


def evaluate_attendance_record(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    sig = _ui_inspect.signature(_raw_evaluate_attendance_record)
    if "overtime_requires_approval" not in sig.parameters:
        kwargs.pop("overtime_requires_approval", None)
    return _raw_evaluate_attendance_record(*args, **kwargs)


def compute_employee_monthly_payroll(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    sig = _ui_inspect.signature(_raw_compute_employee_monthly_payroll)
    if "overtime_requires_approval" not in sig.parameters:
        kwargs.pop("overtime_requires_approval", None)
    return _raw_compute_employee_monthly_payroll(*args, **kwargs)
from rules_engine import (
    calculate_prorated_leave_entitlement,
    get_resolved_leave_policy,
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
    "خدمات",
    "سائق",
]


def _render_button_tabs(tab_defs: List[Tuple[str, str]], state_key: str) -> str:
    """عرض التبويبات الفرعية كأزرار متناسقة وواضحة داخل حاوية متقاربة وإرجاع المفتاح النشط."""
    if not tab_defs:
        return ""
    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get(state_key) not in valid_keys:
        st.session_state[state_key] = valid_keys[0]

    with st.container(key=f"subtabs_pill_{state_key}"):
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
    t_ym_clean = str(target_ym or "")[:7]

    for adv in advances:
        if str(adv.get("employee_id") or "") != str(emp_id):
            continue
        st_val = (adv.get("status") or "").strip().lower()
        if st_val not in ("gm_approved", "approved"):
            continue

        rem = round_half_up_2(float(adv.get("remaining_amount") or 0))
        if rem <= 0:
            continue

        total_remaining_all = round_half_up_2(total_remaining_all + rem)
        eff_slots = get_advance_effective_schedule(adv, fallback_ym=t_ym_clean)
        for sl in eff_slots:
            ym_s = str(sl.get("ym") or "")[:7]
            if not ym_s:
                continue
            if t_ym_clean and ym_s < t_ym_clean:
                continue
            amt_s = round_half_up_2(float(sl.get("amount") or 0))
            if amt_s > 0:
                monthly_totals[ym_s] = round_half_up_2(monthly_totals.get(ym_s, 0.0) + amt_s)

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




def _hydrate_advances_from_audit_log(advances: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """دمج بيانات السداد الشهري (paid_by_month) والترحيلات (deferrals) من audit_log لضمان عدم ضياعها حتى لو لم تكن الأعمدة موجودة في جدول advances."""
    if not advances:
        return advances
    import json as _h_json

    paid_extra: Dict[str, Dict[str, float]] = {}
    defer_extra: Dict[str, List[Dict[str, str]]] = {}

    try:
        rows = _fetch_table_notif("audit_log", order_by="created_at", desc=False, limit=1500)
        for row in rows:
            if not isinstance(row, dict):
                continue
            act = str(row.get("action") or "").strip()
            det = str(row.get("details") or "").strip()
            if "META::" not in det:
                continue
            meta_str = det.split("META::", 1)[1].strip()
            try:
                meta = _h_json.loads(meta_str)
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            adv_id = str(meta.get("advance_id") or "").strip()
            if not adv_id:
                continue
            if act == "pay_advance_month_cash":
                ym_k = str(meta.get("ym") or "")[:7]
                amt_v = round_half_up_2(float(meta.get("amount") or 0))
                if ym_k and amt_v > 0:
                    paid_extra.setdefault(adv_id, {})
                    paid_extra[adv_id][ym_k] = round_half_up_2(paid_extra[adv_id].get(ym_k, 0.0) + amt_v)
            elif act == "defer_advance_month":
                f_ym = str(meta.get("from") or "")[:7]
                t_ym = str(meta.get("to") or "")[:7]
                if f_ym and t_ym:
                    defer_extra.setdefault(adv_id, [])
                    defer_extra[adv_id] = [p for p in defer_extra[adv_id] if str(p.get("from") or "")[:7] != f_ym]
                    defer_extra[adv_id].append({"from": f_ym, "to": t_ym})
    except Exception:
        return advances

    out_advs: List[Dict[str, Any]] = []
    for adv in advances:
        aid = str(adv.get("id") or "").strip()
        if aid not in paid_extra and aid not in defer_extra:
            out_advs.append(adv)
            continue
        a_copy = dict(adv)
        if aid in paid_extra:
            raw_pm = a_copy.get("paid_by_month")
            cur_pm: Dict[str, float] = {}
            if isinstance(raw_pm, dict):
                cur_pm = {str(k)[:7]: round_half_up_2(float(v or 0)) for k, v in raw_pm.items()}
            elif isinstance(raw_pm, str) and raw_pm.strip():
                try:
                    p_d = _h_json.loads(raw_pm)
                    if isinstance(p_d, dict):
                        cur_pm = {str(k)[:7]: round_half_up_2(float(v or 0)) for k, v in p_d.items()}
                except Exception:
                    pass
            # نستخدم الأعلى بين الجدول و audit_log لكل شهر حتى لا يتضاعف المبلغ
            for ym_k, amt_v in paid_extra[aid].items():
                cur_pm[ym_k] = max(round_half_up_2(float(cur_pm.get(ym_k) or 0)), round_half_up_2(amt_v))
            a_copy["paid_by_month"] = cur_pm
        if aid in defer_extra:
            raw_df = a_copy.get("deferrals")
            cur_df: List[Dict[str, str]] = []
            if isinstance(raw_df, list):
                cur_df = [dict(x) for x in raw_df if isinstance(x, dict)]
            elif isinstance(raw_df, str) and raw_df.strip():
                try:
                    p_l = _h_json.loads(raw_df)
                    if isinstance(p_l, list):
                        cur_df = [dict(x) for x in p_l if isinstance(x, dict)]
                except Exception:
                    pass
            for dp in defer_extra[aid]:
                f_k = str(dp.get("from") or "")[:7]
                cur_df = [p for p in cur_df if str(p.get("from") or "")[:7] != f_k]
                cur_df.append(dp)
            a_copy["deferrals"] = cur_df
            dm_set = {str(p.get("from") or "")[:7] for p in cur_df if str(p.get("from") or "").strip()}
            raw_dm = a_copy.get("deferred_months")
            if isinstance(raw_dm, list):
                dm_set.update(str(x)[:7] for x in raw_dm if str(x).strip())
            a_copy["deferred_months"] = sorted(dm_set)
        out_advs.append(a_copy)
    return out_advs


def _get_subordinate_employees(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = (current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    my_dept = str(current_user.get("department_id") or "")

    if user_role in ("general_manager", "vice_chairman"):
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
    return [current_user] if current_user.get("id") else []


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
    org_settings: Optional[Dict[str, Any]] = None,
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

    gm_ids = set()
    for e in all_emps:
        if str(e.get("role") or "").strip().lower() == "general_manager":
            gm_ids.update(_emp_identifiers(e))
    if user_role == "general_manager":
        gm_ids.update(user_ids)

    pending_leaves: List[Dict[str, Any]] = []
    for lr in leave_requests:
        st_val = (lr.get("status") or "").strip().lower()
        backup_id = str(lr.get("backup_employee_id") or "").strip()

        req_emp_obj = emp_by_any_id.get(str(lr.get("employee_id") or "").strip()) or emp_by_any_id.get(
            str(lr.get("employee_user_id") or "").strip()
        ) or {}
        req_role_l = str(req_emp_obj.get("role") or "employee").strip().lower()
        eff_senior_id = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip() if req_role_l == "employee" else ""
        raw_mgr_l = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
        eff_mgr_id = "" if (raw_mgr_l and raw_mgr_l in gm_ids) else raw_mgr_l

        backup_emp_obj = emp_by_any_id.get(backup_id, {}) if backup_id else {}
        backup_all_ids = _emp_identifiers(backup_emp_obj) | ({backup_id} if backup_id else set())
        is_my_backup_task = (st_val == "pending_backup") and bool(backup_all_ids & user_ids)

        if is_my_backup_task:
            pending_leaves.append(lr)
        elif user_role == "general_manager":
            if st_val in ("pending_gm", "pending"):
                pending_leaves.append(lr)
            elif st_val == "pending_manager" and not eff_mgr_id:
                pending_leaves.append(lr)
        elif st_val == "pending_senior":
            if eff_senior_id and eff_senior_id in user_ids:
                pending_leaves.append(lr)
        elif st_val == "pending_manager":
            if eff_mgr_id and eff_mgr_id in user_ids:
                pending_leaves.append(lr)
        elif st_val in ("pending_gm", "pending"):
            if not eff_mgr_id and (user_ids & gm_ids):
                pending_leaves.append(lr)

    pending_pr: List[Dict[str, Any]] = []
    if user_role == "general_manager" or perms.get("approve_penalties") or perms.get("approve_rewards"):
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
    if user_role == "vice_chairman":
        for adv in advances:
            st_val = (adv.get("status") or "").strip().lower()
            if st_val in ("rejected", "cancelled", "cancelled_by_employee", "settled", "gm_approved"):
                continue
            if st_val in ("pending", "manager_approved"):
                pending_adv.append(adv)

    eff_org_bundle = get_effective_org_state(org_settings or {})
    ot_approval_enabled = bool(eff_org_bundle.get("overtime_requires_approval", True))

    pending_ot: List[Dict[str, Any]] = []
    for att in (attendance_logs if ot_approval_enabled else []):
        if int(att.get("overtime_minutes") or 0) <= 0:
            continue
        st_ot = (att.get("overtime_status") or "").strip().lower()
        if st_ot in ("approved", "rejected", "none", ""):
            continue

        req_emp_id = str(att.get("employee_id") or "")
        req_emp_obj = emp_by_any_id.get(req_emp_id, {})
        req_role_ot = str(req_emp_obj.get("role") or "employee").strip().lower()
        req_senior_id = str(req_emp_obj.get("senior_id") or "").strip() if req_role_ot == "employee" else ""
        raw_mgr_ot = str(req_emp_obj.get("direct_manager_id") or "").strip()
        req_mgr_id = "" if (raw_mgr_ot and raw_mgr_ot in gm_ids) else raw_mgr_ot

        eff_st_ot = st_ot
        if st_ot == "pending_senior" and not req_senior_id:
            eff_st_ot = "pending_manager" if req_mgr_id else "pending_gm"
        elif st_ot == "pending_manager" and not req_mgr_id:
            eff_st_ot = "pending_gm"

        if eff_st_ot == "pending_senior":
            if req_senior_id and req_senior_id in user_ids:
                pending_ot.append(att)
        elif eff_st_ot == "pending_manager":
            if req_mgr_id and req_mgr_id in user_ids:
                pending_ot.append(att)
        elif eff_st_ot == "pending_gm":
            if user_role == "general_manager":
                pending_ot.append(att)

    return {
        "leaves": pending_leaves,
        "pr": pending_pr,
        "advances": pending_adv,
        "overtime": pending_ot,
    }


import json as _notif_json
from db import fetch_table as _fetch_table_notif

_NOTIF_SEEN_PATH = "/tmp/osama_lab_seen_pr_adv_notifs.json"


def build_default_permissions_for_role(role_str: str) -> Dict[str, Any]:
    r_l = str(role_str or "employee").strip().lower()
    is_gm = r_l == "general_manager"
    is_exec = r_l in ("general_manager", "chairman", "vice_chairman")
    eff_base = get_effective_permissions({"role": r_l})
    perms_out: Dict[str, Any] = {
        "screen_dashboard": True,
        "screen_leaves": True,
        "sub_leaves_create": True,
        "sub_leaves_log": True,
        "sub_leaves_bal": True,
        "sub_leaves_notif": True,
        "sub_leaves_all_bal": is_gm or r_l in ("chairman", "vice_chairman", "hr"),
        "screen_pr": True,
        "sub_pr_add": is_gm or r_l in ("manager", "senior"),
        "sub_pr_track": True,
        "screen_adv": True,
        "sub_adv_req": True,
        "sub_adv_track": True,
        "sub_adv_notif": True,
        "sub_adv_carryover": is_gm,
        "sub_adv_manage": is_gm,
        "screen_pr_adv": True,
        "screen_att_pay": True,
        "sub_att_sheet": True,
        "sub_att_upload": is_gm or r_l in ("hr", "manager"),
        "sub_att_ot": is_gm,
        "sub_pay_my": True,
        "sub_pay_all": is_gm or r_l in ("hr", "chairman"),
        "screen_approvals": True,
        "approve_leaves": bool(eff_base.get("approve_leaves")),
        "approve_rewards": bool(eff_base.get("approve_rewards")),
        "approve_penalties": bool(eff_base.get("approve_penalties")),
        "approve_advances": r_l == "vice_chairman",
        "approve_overtime": bool(eff_base.get("approve_overtime")),
        "manage_payroll": bool(eff_base.get("manage_payroll")),
        "screen_reports": is_exec,
        "view_all_reports": is_exec,
        "screen_regulations": True,
        "screen_complaints": True,
        "create_complaints": is_gm,
        "sub_cmp_reply": True,
        "sub_cmp_decision": is_gm or r_l in ("senior", "manager", "chairman"),
        "sub_cmp_log": True,
        "sub_cmp_int_create": (not is_gm) and r_l != "chairman",
        "sub_cmp_int_reply": is_gm or r_l in ("chairman", "vice_chairman"),
        "sub_cmp_int_log": True,
        "screen_kpis": True,
        "screen_profile": True,
        "screen_admin": is_gm or r_l == "hr",
        "sub_admin_emp": is_gm or r_l == "hr",
        "sub_admin_org": is_gm or r_l == "hr",
        "sub_admin_perms": is_gm or r_l == "hr",
        "sub_admin_kpi_cfg": is_gm or r_l == "hr",
        "manage_settings": is_gm or r_l == "hr",
        "is_monitor_only": r_l == "chairman",
    }
    return perms_out


def _parse_raw_permissions(emp_obj: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(emp_obj, dict):
        return {}
    raw = emp_obj.get("permissions")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = _notif_json.loads(raw)
            if isinstance(parsed, dict):
                return dict(parsed)
        except Exception:
            pass
    return {}


def _perm_bool(p_dict: Dict[str, Any], key: str, default_val: bool) -> bool:
    if key not in p_dict or p_dict[key] is None:
        return bool(default_val)
    val = p_dict[key]
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return bool(val)



def _normalize_adv_notif_status(raw_st: Any) -> str:
    st_low = str(raw_st or "").strip().lower()
    if st_low in ("gm_approved", "approved"):
        return "approved"
    if st_low == "rejected":
        return "rejected"
    return st_low


def _hydrate_db_seen_notifs_for_user(uid: str) -> set:
    if not uid:
        return set()
    db_cache_key = f"_db_seen_notifs_loaded_{uid}"
    if db_cache_key in st.session_state and isinstance(st.session_state[db_cache_key], set):
        return set(st.session_state[db_cache_key])
    loaded_from_db: set = set()
    try:
        rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=1500)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("action") or "").strip() != "mark_notif_seen":
                continue
            row_uid = str(row.get("by_user_id") or "").strip()
            det = str(row.get("details") or "").strip()
            if ":::" in det:
                u_part, keys_json = det.split(":::", 1)
                if u_part.strip() != uid and row_uid != uid:
                    continue
                try:
                    arr = _notif_json.loads(keys_json)
                    if isinstance(arr, list):
                        loaded_from_db.update(str(x).strip() for x in arr if str(x).strip())
                except Exception:
                    pass
            elif row_uid == uid and det:
                loaded_from_db.add(det)
    except Exception:
        pass
    st.session_state[db_cache_key] = set(loaded_from_db)
    return loaded_from_db


def _load_persisted_seen_notifs(uid: str) -> set:
    if not uid:
        return set()
    out = set(st.session_state.get(f"seen_pr_adv_notif_ids_{uid}") or [])
    out.update(_hydrate_db_seen_notifs_for_user(uid))
    try:
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                raw_m = _notif_json.load(f)
            if isinstance(raw_m, dict) and isinstance(raw_m.get(uid), list):
                out.update(str(x) for x in raw_m[uid])
    except Exception:
        pass
    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(out)
    return out


def _save_persisted_seen_notifs(uid: str, seen_set: set) -> None:
    if not uid:
        return
    clean_seen = {str(x).strip() for x in seen_set if str(x).strip()}
    prev_db = _hydrate_db_seen_notifs_for_user(uid)
    newly_seen = sorted(clean_seen - prev_db)

    st.session_state[f"seen_pr_adv_notif_ids_{uid}"] = list(clean_seen)
    st.session_state[f"_db_seen_notifs_loaded_{uid}"] = set(clean_seen)

    try:
        raw_m: Dict[str, Any] = {}
        if os.path.exists(_NOTIF_SEEN_PATH):
            with open(_NOTIF_SEEN_PATH, "r", encoding="utf-8") as f:
                loaded = _notif_json.load(f)
            if isinstance(loaded, dict):
                raw_m = loaded
        raw_m[uid] = list(clean_seen)
        with open(_NOTIF_SEEN_PATH, "w", encoding="utf-8") as f:
            _notif_json.dump(raw_m, f, ensure_ascii=False)
    except Exception:
        pass

    if newly_seen:
        try:
            # Save in chunks so details text stays compact and always persists in Supabase audit_log
            for i in range(0, len(newly_seen), 40):
                chunk = newly_seen[i : i + 40]
                write_audit_log(
                    "notifications",
                    "mark_notif_seen",
                    "اطلاع",
                    f"{uid}:::{_notif_json.dumps(chunk, ensure_ascii=False)}",
                    by_name="",
                    by_user_id=uid,
                )
        except Exception:
            pass


def _build_pr_notif_key(pr: Dict[str, Any]) -> str:
    st_norm = str(pr.get("status") or "").strip().lower()
    return (
        f"pr_{str(pr.get('id') or '').strip()}_"
        f"{str(pr.get('entry_type') or '').strip().lower()}_"
        f"{st_norm}"
    )


def _build_adv_notif_key(adv: Dict[str, Any]) -> str:
    st_norm = _normalize_adv_notif_status(adv.get("status"))
    return f"adv_{str(adv.get('id') or '').strip()}_{st_norm}"


def _collect_employee_pr_only_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    seen_local = set()
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p in ("approved", "rejected"):
            k = _build_pr_notif_key(pr)
            if k not in seen_local:
                seen_local.add(k)
                keys_out.append(k)
    return keys_out


def _get_direct_subordinate_ids_for_adv_notif(
    current_user: Dict[str, Any],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> set:
    my_ids = _emp_identifiers(current_user)
    if not my_ids or not employees:
        return set()
    sub_ids = set()
    for e in employees:
        e_ids = _emp_identifiers(e)
        if not e_ids or (e_ids & my_ids):
            continue
        dm_id = str(e.get("direct_manager_id") or "").strip()
        if dm_id and dm_id in my_ids:
            sub_ids.update(e_ids)
    return sub_ids


def _collect_employee_adv_only_notif_items(
    current_user: Dict[str, Any],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    user_role = str(current_user.get("role") or "employee").strip().lower()
    is_gm = user_role == "general_manager"
    sub_ids = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)
    keys_out: List[str] = []
    seen_local = set()
    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if st_a not in ("gm_approved", "approved", "rejected"):
            continue
        base_k = _build_adv_notif_key(adv)
        if base_k in seen_local:
            continue
        if aid_emp in my_ids:
            seen_local.add(base_k)
            keys_out.append(base_k)
        elif sub_ids and aid_emp in sub_ids and st_a in ("gm_approved", "approved"):
            seen_local.add(base_k)
            keys_out.append(base_k)
        elif is_gm:
            seen_local.add(base_k)
            keys_out.append(base_k)
    return keys_out


def _collect_employee_pr_adv_notif_items(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    return (
        _collect_employee_pr_only_notif_items(current_user, penalties_rewards)
        + _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
    )


def mark_employee_pr_adv_notifications_seen(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> None:
    uid = str(current_user.get("id") or "")
    if not uid:
        return
    all_keys = _collect_employee_pr_adv_notif_items(current_user, penalties_rewards, advances, employees=employees)
    seen_set = _load_persisted_seen_notifs(uid)
    seen_set.update(all_keys)
    _save_persisted_seen_notifs(uid, seen_set)
    st.session_state[f"pr_adv_notif_acked_len_{uid}"] = len(all_keys)


def get_employee_pr_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت فقط."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    pr_keys = _collect_employee_pr_only_notif_items(current_user, penalties_rewards)
    acked_len = st.session_state.get(f"pr_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(pr_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in pr_keys if k not in seen_ids)


def get_employee_adv_notifications_count(
    current_user: Dict[str, Any],
    advances: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """حساب عدد الإشعارات الجديدة الخاصة بالسلف المعتمدة (للموظف وللمدير المباشر)."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    adv_keys = _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
    acked_len = st.session_state.get(f"adv_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(adv_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in adv_keys if k not in seen_ids)


def get_employee_pr_adv_notifications_count(
    current_user: Dict[str, Any],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> int:
    """حساب عدد الإشعارات الجديدة للموظف الخاصة بالجزاءات والمكافآت والسلف التي أنشأها أو اعتمدها المدير/السينيور."""
    return (
        get_employee_pr_notifications_count(current_user, penalties_rewards)
        + get_employee_adv_notifications_count(current_user, advances)
    )

def _build_leave_notif_key(lr: Dict[str, Any]) -> str:
    st_norm = str(lr.get("status") or "").strip().lower()
    return f"leave_{str(lr.get('id') or '').strip()}_{st_norm}"


def _collect_employee_leave_notif_items(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
) -> List[str]:
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return []
    keys_out: List[str] = []
    seen_local = set()
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "").strip()
        req_user = str(lr.get("employee_user_id") or "").strip()
        if req_emp not in my_ids and (not req_user or req_user not in my_ids):
            continue
        st_l = str(lr.get("status") or "").strip().lower()
        if st_l == "approved" or st_l.startswith("rejected"):
            k = _build_leave_notif_key(lr)
            if k not in seen_local:
                seen_local.add(k)
                keys_out.append(k)
    return keys_out


def get_employee_leave_notifications_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
) -> int:
    """حساب عدد إشعارات الإجازات الجديدة للموظف (أي رفض من البديل أو السينيور أو المدير المباشر أو المدير العام، أو الاعتماد)."""
    my_ids = _emp_identifiers(current_user)
    if not my_ids:
        return 0
    uid = str(current_user.get("id") or "")
    lv_keys = _collect_employee_leave_notif_items(current_user, leave_requests)
    acked_len = st.session_state.get(f"leave_only_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(lv_keys) <= acked_len:
        return 0
    seen_ids = _load_persisted_seen_notifs(uid)
    return sum(1 for k in lv_keys if k not in seen_ids)





def get_pending_approvals_count(
    current_user: Dict[str, Any],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
    org_settings: Optional[Dict[str, Any]] = None,
) -> int:
    bundle = get_pending_items_bundle(
        current_user, leave_requests, penalties_rewards, advances, attendance_logs, employees=employees, org_settings=org_settings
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
    hrs_clean = f"{float(w_hrs_val):g}"
    hrs_text = f"{hrs_clean} ساعة" if float(w_hrs_val) in (1.0, 2.0) or float(w_hrs_val) > 10 else f"{hrs_clean} ساعات"
    base_sal_val = float(current_user.get("base_salary") or 0)
    emp_name_disp = str(current_user.get("name_ar") or "—").strip()
    job_title_disp = str(current_user.get("job_title") or current_user.get("role") or "—").strip()

    st.markdown(
        """
        <style>
            .emp-prof-tbl-wrap {
                width: 100%;
                overflow-x: auto;
                direction: rtl;
                margin: 10px 0 18px 0;
            }
            .emp-prof-tbl {
                width: 100%;
                border-collapse: collapse;
                direction: rtl;
                font-family: 'Cairo', sans-serif;
                background: #ffffff;
                border-radius: 10px;
                overflow: hidden;
                box-shadow: 0 2px 8px rgba(15, 76, 92, 0.06);
            }
            .emp-prof-tbl th {
                background: #dbeafe;
                color: #0f172a;
                font-weight: 800 !important;
                font-size: 16.5px !important;
                padding: 12px 14px;
                border: 1px solid #cbd5e1;
                text-align: center !important;
                width: 22%;
                white-space: nowrap;
            }
            .emp-prof-tbl td {
                background: #ffffff;
                color: #0f172a;
                font-weight: 700 !important;
                font-size: 16.5px !important;
                padding: 12px 14px;
                border: 1px solid #cbd5e1;
                text-align: center !important;
                width: 28%;
            }
            .emp-prof-tbl td.emp-name-big {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
            }
            .pwd-sec-heading {
                font-size: 17px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 6px 0 12px 0 !important;
            }
            .pwd-compact-wrap {
                max-width: 460px !important;
                margin: 0 auto !important;
            }
            .pwd-lbl-center {
                font-size: 14.5px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .pwd-compact-wrap [data-testid="stTextInput"] {
                max-width: 340px !important;
                margin: 0 auto 6px auto !important;
            }
            .pwd-compact-wrap input {
                text-align: center !important;
                font-weight: 700 !important;
                font-size: 15px !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    profile_table_html = (
        "<div class='emp-prof-tbl-wrap'>"
        "<table class='emp-prof-tbl'>"
        "<tbody>"
        "<tr>"
        "<th>اسم الموظف</th>"
        f"<td class='emp-name-big'>{emp_name_disp}</td>"
        "<th>الدرجة الوظيفية</th>"
        f"<td>{job_title_disp}</td>"
        "</tr>"
        "<tr>"
        "<th>السينيور</th>"
        f"<td>{senior_name}</td>"
        "<th>المدير المباشر</th>"
        f"<td>{manager_name}</td>"
        "</tr>"
        "<tr>"
        "<th>وقت العمل</th>"
        f"<td>من {w_start_disp} إلى {w_end_disp}</td>"
        "<th>عدد ساعات العمل</th>"
        f"<td>{hrs_text}</td>"
        "</tr>"
        "<tr>"
        "<th>المرتب الأساسي</th>"
        f"<td colspan='3'>{base_sal_val:,.2f} جنيه</td>"
        "</tr>"
        "</tbody>"
        "</table>"
        "</div>"
    )
    st.markdown(profile_table_html, unsafe_allow_html=True)

    st.divider()
    st.markdown('<div class="pwd-sec-heading">🔑 تغيير الباسورد</div>', unsafe_allow_html=True)
    st.markdown('<div class="pwd-compact-wrap">', unsafe_allow_html=True)
    with st.form("profile_pwd_update_form", clear_on_submit=True):
        st.markdown('<div class="pwd-lbl-center">الباسورد الحالي</div>', unsafe_allow_html=True)
        old_p = st.text_input("الباسورد الحالي", type="password", label_visibility="collapsed")

        st.markdown('<div class="pwd-lbl-center">الباسورد الجديد</div>', unsafe_allow_html=True)
        new_p = st.text_input("الباسورد الجديد", type="password", label_visibility="collapsed")

        st.markdown('<div class="pwd-lbl-center">تأكيد الباسورد الجديد</div>', unsafe_allow_html=True)
        conf_p = st.text_input("تأكيد الباسورد الجديد", type="password", label_visibility="collapsed")

        st.write("")
        b_save, b_ref = st.columns(2)
        with b_save:
            do_save_pwd_btn = st.form_submit_button("💾 تغيير الباسورد", type="primary", use_container_width=True)
        with b_ref:
            do_refresh_btn = st.form_submit_button("🔄 تحديث البيانات", use_container_width=True)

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
    st.markdown("</div>", unsafe_allow_html=True)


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
        st.info("حساب رئيس مجلس الإدارة مخصص للمتابعة والاطلاع فقط بدون صلاحية موافقات.")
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
        e_ids_lr = {str(lr.get("employee_id") or "").strip(), str(lr.get("employee_user_id") or "").strip(), str(lr.get("backup_employee_id") or "").strip()} - {""}
        if user_role in ("general_manager", "chairman", "vice_chairman", "hr") or (e_ids_lr & allowed_filter_emp_ids) or (str(lr.get("backup_employee_id") or "").strip() in _emp_identifiers(current_user)):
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

    def _matches_emp_filter(emp_name_str: str, emp_id_str: str, emp_user_str: str = "", backup_id_str: str = "") -> bool:
        ids_set = {x for x in [str(emp_id_str or "").strip(), str(emp_user_str or "").strip()] if x}
        if user_role not in ("general_manager", "chairman", "vice_chairman", "hr"):
            is_backup_for_me = bool(backup_id_str and str(backup_id_str).strip() in _emp_identifiers(current_user))
            if not is_backup_for_me and ids_set and not (ids_set & allowed_filter_emp_ids):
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
            str(lr.get("backup_employee_id") or ""),
        )
    ]
    if sel_type_inbox in ("الكل", "الإجازات") and filtered_leaves:
        st.markdown('<div class="app-inbox-sec-center">موافقات الإجازات</div>', unsafe_allow_html=True)
        _gm_ids_inbox = {
            str(x).strip()
            for e in employees
            if str(e.get("role") or "").strip().lower() == "general_manager"
            for x in (e.get("id"), e.get("team_user_id"))
            if x
        }
        for lr in filtered_leaves:
            st_val = (lr.get("status") or "").strip().lower()
            _b_id_loop = str(lr.get("backup_employee_id") or "").strip()
            _b_emp_loop = emp_by_id.get(_b_id_loop) or next((e for e in employees if _b_id_loop and _b_id_loop in _emp_identifiers(e)), {})
            _b_ids_loop = _emp_identifiers(_b_emp_loop) | ({_b_id_loop} if _b_id_loop else set())
            _is_acting_as_backup = (st_val == "pending_backup") and bool(_b_ids_loop & _emp_identifiers(current_user))
            req_emp_obj = emp_by_id.get(str(lr.get("employee_id") or "").strip(), {})
            req_role_box = str(req_emp_obj.get("role") or "employee").strip().lower()
            eff_senior_id_box = str(lr.get("senior_id") or req_emp_obj.get("senior_id") or "").strip() if req_role_box == "employee" else ""
            raw_mgr_box = str(lr.get("direct_manager_id") or req_emp_obj.get("direct_manager_id") or "").strip()
            eff_mgr_id = "" if (raw_mgr_box and raw_mgr_box in _gm_ids_inbox) else raw_mgr_box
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
                app_btn_lbl = "✅ موافقة كبديل" if (st_val == "pending_backup" or _is_acting_as_backup) else "✅ موافقة"
                if st.button(app_btn_lbl, key=f"unif_app_lr_{lr['id']}", type="primary", use_container_width=True):
                    approvals = list(lr.get("approvals") or [])
                    if st_val == "pending_backup":
                        stage = "backup"
                        if eff_senior_id_box:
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
        emp_by_any_inbox: Dict[str, Dict[str, Any]] = {}
        for _ei in employees:
            for _ki in _emp_identifiers(_ei):
                emp_by_any_inbox[_ki] = _ei

        for adv in filtered_adv:
            emp_id_adv = str(adv.get("employee_id") or "").strip()
            emp_o = emp_by_id.get(emp_id_adv) or emp_by_any_inbox.get(emp_id_adv) or {}
            emp_all_ids_adv = _emp_identifiers(emp_o) | ({emp_id_adv} if emp_id_adv else set())

            base_sal_v = round_half_up_2(float(emp_o.get("base_salary") or 0))
            fixed_allow_v = round_half_up_2(sum(extract_active_fixed_allowances(emp_o).values()))
            emp_salary_total_v = round_half_up_2(base_sal_v + fixed_allow_v)

            # السلف المتبقية على الموظف (المعتمدة وغير المسددة بالكامل قبل هذه السلفة)
            emp_approved_advs = [
                a_item for a_item in advances
                if str(a_item.get("employee_id") or "").strip() in emp_all_ids_adv
                and str(a_item.get("id") or "") != str(adv.get("id") or "")
                and str(a_item.get("status") or "").strip().lower() in ("gm_approved", "approved")
                and float(a_item.get("remaining_amount") or 0) > 0
            ]
            prev_remaining_total = round_half_up_2(
                sum(float(a_item.get("remaining_amount") or 0) for a_item in emp_approved_advs)
            )

            # الشهر الإداري لبداية خصم السلفة المقدّمة
            target_admin_ym = str(adv.get("start_payroll_month") or "").strip()[:7]
            if len(target_admin_ym) != 7 or "-" not in target_admin_ym:
                req_dt_p = parse_date_safe(adv.get("request_date")) or date.today()
                target_admin_ym = get_payroll_cycle_key_for_date(req_dt_p)

            # حساب آخر شهر لسداد السلفة (من السلف السابقة + السلفة الحالية)
            end_months_candidates: List[str] = []
            for a_prev in emp_approved_advs:
                rem_p = round_half_up_2(float(a_prev.get("remaining_amount") or 0))
                if rem_p <= 0:
                    continue
                cnt_p = max(1, int(a_prev.get("installments_count") or 1))
                m_inst_p = round_half_up_2(float(a_prev.get("monthly_installment") or rem_p))
                l_inst_p = round_half_up_2(float(a_prev.get("last_installment_amount") or m_inst_p))
                s_m_p = str(a_prev.get("start_payroll_month") or target_admin_ym)[:7]
                rem_left_p = rem_p
                last_slot_p = s_m_p
                for idx_p in range(cnt_p):
                    if rem_left_p <= 0:
                        break
                    inst_a_p = l_inst_p if (idx_p == cnt_p - 1 and l_inst_p > 0) else m_inst_p
                    inst_a_p = min(inst_a_p, rem_left_p)
                    last_slot_p = _add_months_ym(s_m_p, idx_p)
                    rem_left_p = round_half_up_2(rem_left_p - inst_a_p)
                if last_slot_p:
                    end_months_candidates.append(last_slot_p)

            cur_cnt_adv = max(1, int(adv.get("installments_count") or 1))
            cur_last_ym = _add_months_ym(target_admin_ym, cur_cnt_adv - 1)
            end_months_candidates.append(cur_last_ym)
            final_last_repayment_ym = max(end_months_candidates) if end_months_candidates else cur_last_ym

            # مقدار الخصم المجمع في الشهر الإداري لبداية السلفة (أقساط السلف السابقة المستحقة في هذا الشهر + قسط السلفة الجديدة)
            existing_due_in_target_ym = 0.0
            for cid_a in emp_all_ids_adv:
                s_info = get_employee_monthly_advances_summary(cid_a, target_admin_ym, emp_approved_advs)
                existing_due_in_target_ym = round_half_up_2(existing_due_in_target_ym + float(s_info.get("total_due") or 0))
            new_adv_first_inst = round_half_up_2(
                float(adv.get("monthly_installment") or adv.get("total_amount") or 0)
            )
            combined_month_deduction = round_half_up_2(existing_due_in_target_ym + new_adv_first_inst)

            mode_ar = (
                "خصم كامل في نفس الشهر"
                if adv.get("repayment_mode") == "single_month"
                else f"تقسيط على {cur_cnt_adv} شهر"
            )
            stage_adv_ar = "في انتظار اعتماد نائب رئيس مجلس الإدارة"
            th_adv = "".join(
                f"<th>{c}</th>"
                for c in [
                    "اسم الموظف",
                    "المرتب (ج)",
                    "السلف المتبقية (ج)",
                    "إجمالي السلفة المطلوبة (ج)",
                    "نظام السداد",
                    "القسط الشهري",
                    "بداية الخصم",
                    "آخر شهر للسداد",
                    f"إجمالي خصم شهر ({target_admin_ym})",
                    "الحالة",
                ]
            )
            td_adv = "".join(
                f"<td>{v}</td>"
                for v in [
                    emp_o.get("name_ar") or "—",
                    f"{emp_salary_total_v:,.2f} ج",
                    f"{prev_remaining_total:,.2f} ج",
                    f"{float(adv.get('total_amount') or 0):,.2f} ج",
                    mode_ar,
                    f"{new_adv_first_inst:,.2f} ج",
                    target_admin_ym,
                    final_last_repayment_ym,
                    f"{combined_month_deduction:,.2f} ج",
                    stage_adv_ar,
                ]
            )
            st.markdown(
                f"<div class='app-inbox-tbl-wrap'><table class='app-inbox-tbl'><thead><tr>{th_adv}</tr></thead><tbody><tr>{td_adv}</tr></tbody></table></div>",
                unsafe_allow_html=True,
            )
            if adv.get("reason"):
                st.caption(f"السبب: {adv.get('reason')}")
            _, ca, cr = st.columns([3.4, 1.3, 1.3])
            with ca:
                if user_role == "vice_chairman":
                    if st.button("✅ موافقة", key=f"unif_vc_adv_{adv['id']}", type="primary", use_container_width=True):
                        update_record("advances", adv["id"], {
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                        })
                        write_audit_log(
                            "advances",
                            "vc_approved_advance",
                            "اعتماد",
                            f"اعتماد نائب رئيس مجلس الإدارة لسلفة {emp_o.get('name_ar', '')} (إشعار للموظف بالاعتماد)",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
            with cr:
                if user_role == "vice_chairman":
                    if st.button("❌ رفض", key=f"unif_rej_adv_{adv['id']}", use_container_width=True):
                        update_record("advances", adv["id"], {"status": "rejected"})
                        write_audit_log(
                            "advances",
                            "vc_rejected_advance",
                            "رفض",
                            f"رفض نائب رئيس مجلس الإدارة لسلفة {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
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
        _gm_ids_ot = {
            str(x).strip()
            for e in employees
            if str(e.get("role") or "").strip().lower() == "general_manager"
            for x in (e.get("id"), e.get("team_user_id"))
            if x
        }
        for rec in filtered_ot:
            emp_o = emp_by_id.get(str(rec.get("employee_id") or ""), {})
            emp_o_role = str(emp_o.get("role") or "employee").strip().lower()
            has_sen_ot = bool(str(emp_o.get("senior_id") or "").strip()) if emp_o_role == "employee" else False
            raw_mgr_o = str(emp_o.get("direct_manager_id") or "").strip()
            has_mgr = bool(raw_mgr_o and raw_mgr_o not in _gm_ids_ot)
            raw_st_ot = (rec.get("overtime_status") or "").strip().lower()
            st_ot = raw_st_ot
            if raw_st_ot == "pending_senior" and not has_sen_ot:
                st_ot = "pending_manager" if has_mgr else "pending_gm"
            elif raw_st_ot == "pending_manager" and not has_mgr:
                st_ot = "pending_gm"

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
                if st_ot == "pending_gm" and user_role == "general_manager":
                    if st.button("✅ موافقة", key=f"unif_ot_gm_one_{rec['id']}", type="primary", use_container_width=True):
                        update_record("attendance_logs", rec["id"], {
                            "overtime_status": "approved",
                            "overtime_manager_by": user_id,
                            "overtime_gm_by": user_id,
                        })
                        write_audit_log(
                            "attendance_logs",
                            "ot_gm_approved",
                            "اعتماد",
                            f"اعتماد المدير العام لوقت إضافي ({rec.get('overtime_minutes')} د) للموظف {emp_o.get('name_ar', '')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.rerun()
                elif st_ot == "pending_senior":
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
    ann_total = float(Decimal(str(my_bal.get("annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    ann_used = float(Decimal(str(my_bal.get("used_annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    annual_rem = float(Decimal(str(ann_total - ann_used)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    cas_total = float(Decimal(str(my_bal.get("casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    cas_used = float(Decimal(str(my_bal.get("used_casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    casual_rem = float(Decimal(str(cas_total - cas_used)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    raw_p_lv = _parse_raw_permissions(current_user)
    if user_role == "general_manager":
        can_manage_all_balances = True
        show_lv_create = True
        show_lv_log = True
        show_lv_bal = True
        show_lv_notif = _perm_bool(raw_p_lv, "sub_leaves_notif", True)
    else:
        can_manage_all_balances = _perm_bool(
            raw_p_lv,
            "sub_leaves_all_bal",
            user_role in ("chairman", "vice_chairman", "hr"),
        )
        show_lv_create = _perm_bool(raw_p_lv, "sub_leaves_create", True)
        show_lv_log = _perm_bool(raw_p_lv, "sub_leaves_log", True)
        show_lv_bal = _perm_bool(raw_p_lv, "sub_leaves_bal", True)
        show_lv_notif = _perm_bool(raw_p_lv, "sub_leaves_notif", True)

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
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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

    with st.container(key="subtabs_pill_leaves"):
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
                        _chosen_type_with_org = {**chosen_type, "_org_settings": get_effective_org_state(org_settings)}
                        pol_sub = get_resolved_leave_policy(_chosen_type_with_org, org_settings=get_effective_org_state(org_settings))
                        ok, msg = validate_leave_request(
                            employee=current_user,
                            leave_type=_chosen_type_with_org,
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
                                "deducts": bool(pol_sub["deduct_mode"] in ("annual", "casual")),
                                "balance_field": pol_sub["deduct_mode"] if pol_sub["deduct_mode"] in ("annual", "casual") else None,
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
                            st.session_state["leave_req_success_flash"] = "✅ تم إرسال طلب الإجازة بنجاح."
                            st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

    if st.session_state.get("leave_req_success_flash"):
        st.success(st.session_state.pop("leave_req_success_flash"))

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
                _lv_st_ar_map = {
                    "pending": "قيد المراجعة",
                    "pending_backup": "بانتظار موافقة البديل",
                    "pending_senior": "بانتظار موافقة السينيور",
                    "pending_manager": "بانتظار موافقة المدير المباشر",
                    "pending_gm": "بانتظار اعتماد المدير العام",
                    "approved": "✅ معتمدة",
                    "rejected_backup": "❌ مرفوضة من البديل",
                    "rejected_senior": "❌ مرفوضة من السينيور",
                    "rejected_manager": "❌ مرفوضة من المدير المباشر",
                    "rejected_gm": "❌ مرفوضة من المدير العام",
                    "rejected": "❌ مرفوضة",
                    "cancelled_by_employee": "ملغاة من الموظف",
                    "cancelled": "ملغاة",
                }
                _raw_lv_st = str(lr.get("status") or "").strip().lower()
                status_label = _lv_st_ar_map.get(_raw_lv_st, lr.get("status") or "—")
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

    elif active_sub == "notif_leaves":
        if my_ids:
            _seen_lv = _load_persisted_seen_notifs(user_id)
            _lv_keys_now = _collect_employee_leave_notif_items(current_user, leave_requests)
            _seen_lv.update(_lv_keys_now)
            _save_persisted_seen_notifs(user_id, _seen_lv)
            st.session_state[f"leave_only_notif_acked_len_{user_id}"] = len(_lv_keys_now)

        my_decided_leaves = [
            lr for lr in leave_requests
            if (
                str(lr.get("employee_id") or "").strip() in my_ids
                or str(lr.get("employee_user_id") or "").strip() in my_ids
            )
            and (
                str(lr.get("status") or "").strip().lower() == "approved"
                or str(lr.get("status") or "").strip().lower().startswith("rejected")
            )
        ]

        st.markdown('<div class="lv-center-heading">🔔 إشعارات قرارات طلبات الإجازة الخاصة بك</div>', unsafe_allow_html=True)
        if not my_decided_leaves:
            st.info("لا توجد إشعارات موافقة أو رفض على طلبات الإجازة الخاصة بك حالياً.")
        else:
            stage_reject_ar = {
                "rejected_backup": "الموظف البديل",
                "rejected_senior": "السينيور",
                "rejected_manager": "المدير المباشر",
                "rejected_gm": "المدير العام",
                "rejected": "الإدارة",
            }
            for lr_item in my_decided_leaves:
                st_low = str(lr_item.get("status") or "").strip().lower()
                t_name_disp = str(lr_item.get("type_name") or lr_item.get("type_code") or "إجازة").strip()
                s_p = parse_date_safe(lr_item.get("start_date"))
                e_p = parse_date_safe(lr_item.get("end_date"))
                period_str = (
                    f"من {s_p.strftime('%d/%m/%Y') if s_p else str(lr_item.get('start_date') or '')[:10]} "
                    f"إلى {e_p.strftime('%d/%m/%Y') if e_p else str(lr_item.get('end_date') or '')[:10]}"
                )
                days_v = lr_item.get("days") or 0
                approvals_list = lr_item.get("approvals") if isinstance(lr_item.get("approvals"), list) else []
                last_dec = approvals_list[-1] if approvals_list else {}
                actor_name = str(last_dec.get("name") or "").strip()
                dec_notes = str(last_dec.get("notes") or "").strip()

                if st_low == "approved":
                    by_txt = f" ({actor_name})" if actor_name else ""
                    note_html = f"<br/><strong>ملاحظة:</strong> {dec_notes}" if dec_notes else ""
                    st.markdown(
                        f"""
                        <div style="background:#f0fdf4;border:1.5px solid #86efac;border-right:6px solid #16a34a;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                            <div style="font-size:15.5px;font-weight:800;color:#14532d;margin-bottom:4px;">✅ تمت الموافقة النهائية على طلب الإجازة ({t_name_disp})</div>
                            <div style="font-size:14.5px;font-weight:700;color:#1e293b;line-height:1.6;">
                                تم اعتماد إجازتك <strong>{period_str}</strong> لمدة <strong>{days_v} يوم</strong> بواسطة <strong>المدير العام{by_txt}</strong>.
                                {note_html}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                else:
                    rejector_role_ar = stage_reject_ar.get(st_low, "المسؤول")
                    by_txt = f" ({actor_name})" if actor_name else ""
                    note_html = f"<br/><strong>سبب / ملاحظة الرفض:</strong> {dec_notes}" if dec_notes else ""
                    st.markdown(
                        f"""
                        <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                            <div style="font-size:15.5px;font-weight:800;color:#991b1b;margin-bottom:4px;">❌ تم رفض طلب الإجازة ({t_name_disp})</div>
                            <div style="font-size:14.5px;font-weight:700;color:#7f1d1d;line-height:1.6;">
                                تم رفض طلب إجازتك <strong>{period_str}</strong> لمدة <strong>{days_v} يوم</strong> من قِبل <strong>{rejector_role_ar}{by_txt}</strong>.
                                {note_html}
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

    elif active_sub == "all_bal" and can_manage_all_balances:
        admin_yr = str(org_settings.get("admin_year") or date.today().year)
        def_ann = float(org_settings.get("default_annual") or 15)
        def_cas = float(org_settings.get("default_casual") or 6)

        st.markdown(
            """
            <style>
                .bal-admin-bar {
                    background: #f8fafc;
                    border: 1.5px solid #cbd5e1;
                    border-radius: 12px;
                    padding: 12px 16px;
                    margin: 6px 0 14px 0;
                    text-align: center;
                }
                .bal-edit-card {
                    background: #ffffff;
                    border: 2px solid #0f4c5c;
                    border-radius: 14px;
                    padding: 16px 18px;
                    margin: 10px 0 16px 0;
                    box-shadow: 0 4px 14px rgba(15, 76, 92, 0.10);
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        # شريط التحديث الجماعي المبسط (يسحب مباشرة من إعدادات النظام ويحافظ على المستخدم)
        st.markdown('<div class="bal-admin-bar">', unsafe_allow_html=True)
        b_chk_c, b_btn_c = st.columns([2.4, 1.8])
        with b_chk_c:
            is_new_year_reset = st.checkbox(
                "تجديد بداية سنة جديدة (تصفير المستخدم للجميع)",
                value=False,
                key="bulk_bal_new_year_reset_chk",
            )
        with b_btn_c:
            if can_manage_all_balances or perms.get("manage_settings") or perms.get("manage_payroll") or user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
                if st.button("⚡ تحديث أرصدة الإجازات", type="primary", use_container_width=True, key="bulk_sync_all_bals_btn"):
                    for emp in employees:
                        if (emp.get("status") or "active") != "active":
                            continue
                        ann_ent, cas_ent, _ = calculate_prorated_leave_entitlement(
                            emp.get("hire_date"),
                            admin_year=admin_yr,
                            annual_base=def_ann,
                            casual_base=def_cas,
                            is_annual_reset=is_new_year_reset,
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
                                "used_annual": 0.0 if is_new_year_reset else float(existing_b.get("used_annual") or 0),
                                "used_casual": 0.0 if is_new_year_reset else float(existing_b.get("used_casual") or 0),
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
                        f"تحديث أرصدة الإجازات للسنة {admin_yr} من إعدادات النظام (اعتيادي: {def_ann:g}، عارضة: {def_cas:g}، تصفير المستخدم: {is_new_year_reset})",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم تحديث أرصدة الإجازات من إعدادات النظام مع الحفاظ على رصيد المستخدم.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        # نافذة تعديل رصيد موظف محدد عند الضغط على زر (تعديل) بجانب اسمه
        editing_emp_id = str(st.session_state.get("editing_single_bal_emp_id") or "").strip()
        if editing_emp_id:
            target_edit_emp = next((e for e in employees if str(e.get("id") or "") == editing_emp_id), None)
            if target_edit_emp:
                ex_b_s = bal_by_emp.get(str(target_edit_emp["id"])) or bal_by_emp.get(str(target_edit_emp.get("team_user_id") or "")) or {}
                cur_ann_s = round_half_up_2(float(ex_b_s.get("annual") or 0.0))
                cur_cas_s = round_half_up_2(float(ex_b_s.get("casual") or 0.0))
                cur_u_ann_s = round_half_up_2(float(ex_b_s.get("used_annual") or 0.0))
                cur_u_cas_s = round_half_up_2(float(ex_b_s.get("used_casual") or 0.0))

                pro_ann_s, pro_cas_s, pro_note_s = calculate_prorated_leave_entitlement(
                    target_edit_emp.get("hire_date"),
                    admin_year=admin_yr,
                    annual_base=def_ann,
                    casual_base=def_cas,
                    is_annual_reset=False,
                )

                st.markdown('<div class="bal-edit-card">', unsafe_allow_html=True)
                st.markdown(
                    f'<div class="lv-center-heading">✏️ تعديل رصيد الموظف: {target_edit_emp.get("name_ar")} (#{target_edit_emp.get("employee_no")})</div>',
                    unsafe_allow_html=True,
                )
                st.caption(
                    f"تاريخ التعيين: `{str(target_edit_emp.get('hire_date') or '—')[:10]}` | "
                    f"الاستحقاق النسبي المقترح حسب تاريخ التعيين: اعتيادي `{pro_ann_s:g}` يوم ، عارضة `{pro_cas_s:g}` يوم ({pro_note_s})"
                )

                with st.form(f"edit_single_emp_bal_form_{editing_emp_id}"):
                    ec1, ec2, ec3, ec4 = st.columns(4)
                    with ec1:
                        st.markdown('<div class="lv-field-label-center">الاعتيادي / السنوي المستحق</div>', unsafe_allow_html=True)
                        inp_ann_s = st.number_input(
                            "الاعتيادي / السنوي المستحق",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(cur_ann_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec2:
                        st.markdown('<div class="lv-field-label-center">المستخدم من الاعتيادي</div>', unsafe_allow_html=True)
                        inp_u_ann_s = st.number_input(
                            "المستخدم من الاعتيادي",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(cur_u_ann_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec3:
                        st.markdown('<div class="lv-field-label-center">العارضة المستحق</div>', unsafe_allow_html=True)
                        inp_cas_s = st.number_input(
                            "العارضة المستحق",
                            min_value=0.0,
                            max_value=30.0,
                            value=float(cur_cas_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )
                    with ec4:
                        st.markdown('<div class="lv-field-label-center">المستخدم من العارضة</div>', unsafe_allow_html=True)
                        inp_u_cas_s = st.number_input(
                            "المستخدم من العارضة",
                            min_value=0.0,
                            max_value=30.0,
                            value=float(cur_u_cas_s),
                            step=0.25,
                            label_visibility="collapsed",
                        )

                    btn_c1, btn_c2, btn_c3 = st.columns([1.4, 1.4, 1.0])
                    with btn_c1:
                        save_one_btn = st.form_submit_button("💾 حفظ رصيد الموظف", type="primary", use_container_width=True)
                    with btn_c2:
                        apply_pro_btn = st.form_submit_button("📐 تطبيق النسبي حسب التعيين", use_container_width=True)
                    with btn_c3:
                        cancel_one_btn = st.form_submit_button("✖️ إلغاء", use_container_width=True)

                    if cancel_one_btn:
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.rerun()

                    if apply_pro_btn:
                        final_a = round_half_up_2(pro_ann_s)
                        final_c = round_half_up_2(pro_cas_s)
                        final_ua = round_half_up_2(float(inp_u_ann_s))
                        final_uc = round_half_up_2(float(inp_u_cas_s))
                        if ex_b_s and ex_b_s.get("id"):
                            upsert_record(
                                "leave_balances",
                                {
                                    "id": ex_b_s["id"],
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                                on_conflict="id",
                            )
                        else:
                            insert_record(
                                "leave_balances",
                                {
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                            )
                        write_audit_log(
                            "leave_balances",
                            "prorate_single_employee_balance",
                            "تعديل",
                            f"تطبيق الاستحقاق النسبي للموظف {target_edit_emp.get('name_ar')} -> اعتيادي: {final_a:g}، عارضة: {final_c:g}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.success(f"✅ تم ضبط الرصيد النسبي للموظف ({target_edit_emp.get('name_ar')}).")
                        st.rerun()

                    if save_one_btn:
                        final_a = round_half_up_2(float(inp_ann_s))
                        final_c = round_half_up_2(float(inp_cas_s))
                        final_ua = round_half_up_2(float(inp_u_ann_s))
                        final_uc = round_half_up_2(float(inp_u_cas_s))
                        if ex_b_s and ex_b_s.get("id"):
                            upsert_record(
                                "leave_balances",
                                {
                                    "id": ex_b_s["id"],
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                                on_conflict="id",
                            )
                        else:
                            insert_record(
                                "leave_balances",
                                {
                                    "employee_id": target_edit_emp["id"],
                                    "team_user_id": target_edit_emp.get("team_user_id"),
                                    "admin_year": admin_yr,
                                    "annual": final_a,
                                    "casual": final_c,
                                    "used_annual": final_ua,
                                    "used_casual": final_uc,
                                },
                            )
                        write_audit_log(
                            "leave_balances",
                            "update_single_employee_balance",
                            "تعديل",
                            f"تعديل رصيد الموظف {target_edit_emp.get('name_ar')} -> اعتيادي: {final_a:g} (مستخدم {final_ua:g})، عارضة: {final_c:g} (مستخدم {final_uc:g})",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.session_state.pop("editing_single_bal_emp_id", None)
                        st.success(f"✅ تم حفظ رصيد الموظف ({target_edit_emp.get('name_ar')}) بنجاح.")
                        st.rerun()
                st.markdown("</div>", unsafe_allow_html=True)

        # جدول أرصدة الموظفين مع زر (✏️ تعديل) بجانب كل موظف
        st.markdown(
            """
            <style>
                .bal-grid-hdr {
                    background: #dbeafe;
                    color: #0f172a;
                    font-weight: 800;
                    font-size: 13.5px;
                    padding: 9px 4px;
                    border: 1px solid #cbd5e1;
                    border-radius: 6px;
                    text-align: center;
                }
                .bal-grid-cell {
                    background: #ffffff;
                    color: #0f172a;
                    font-weight: 700;
                    font-size: 13.5px;
                    padding: 8px 4px;
                    border-bottom: 1px solid #e2e8f0;
                    text-align: center;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        hdr_cols = st.columns([2.2, 0.9, 1.2, 1.1, 0.9, 0.9, 1.0, 1.0, 1.0, 1.1])
        hdr_titles = [
            "الاسم",
            "الرقم",
            "التعيين",
            "اعتيادي مستحق",
            "مستخدم",
            "متبقي",
            "عارضة مستحق",
            "مستخدم عارضة",
            "متبقي عارضة",
            "تعديل",
        ]
        for hc, htitle in zip(hdr_cols, hdr_titles):
            hc.markdown(f"<div class='bal-grid-hdr'>{htitle}</div>", unsafe_allow_html=True)

        for idx_emp_b, emp in enumerate(employees):
            b = bal_by_emp.get(str(emp.get("id"))) or bal_by_emp.get(str(emp.get("team_user_id") or "")) or {}
            ann_t = float(Decimal(str(b.get("annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            ann_u = float(Decimal(str(b.get("used_annual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            cas_t = float(Decimal(str(b.get("casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            cas_u = float(Decimal(str(b.get("used_casual") or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            h_d = parse_date_safe(emp.get("hire_date"))
            h_disp = h_d.strftime("%d/%m/%Y") if h_d else str(emp.get("hire_date") or "—")[:10]

            r_cols = st.columns([2.2, 0.9, 1.2, 1.1, 0.9, 0.9, 1.0, 1.0, 1.0, 1.1])
            vals_row = [
                str(emp.get("name_ar") or "—"),
                str(emp.get("employee_no") or "—"),
                h_disp,
                f"{ann_t:g}",
                f"{ann_u:g}",
                f"{float(Decimal(str(ann_t - ann_u)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)):g}",
                f"{cas_t:g}",
                f"{cas_u:g}",
                f"{float(Decimal(str(cas_t - cas_u)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)):g}",
            ]
            for rc, v_txt in zip(r_cols[:-1], vals_row):
                rc.markdown(f"<div class='bal-grid-cell'>{v_txt}</div>", unsafe_allow_html=True)
            with r_cols[-1]:
                if emp.get("id") and st.button("✏️ تعديل", key=f"edit_bal_row_btn_{emp['id']}_{idx_emp_b}", use_container_width=True):
                    st.session_state["editing_single_bal_emp_id"] = str(emp["id"])
                    st.rerun()

# =====================================================================
# 4. الجزاءات والمكافآت والسلف
# =====================================================================
def render_penalties_rewards_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    _uid_mark = str(current_user.get("id") or "")
    _my_ids_mark = _emp_identifiers(current_user)
    if _my_ids_mark:
        _seen_all = _load_persisted_seen_notifs(_uid_mark)
        _pr_keys_now = []
        for _pr_m in penalties_rewards:
            if str(_pr_m.get("employee_id") or "").strip() in _my_ids_mark:
                _cr_m = str(_pr_m.get("created_by") or "").strip()
                _st_m = str(_pr_m.get("status") or "").strip().lower()
                if (_cr_m and _cr_m not in _my_ids_mark) or _st_m == "approved":
                    _pk_m = _build_pr_notif_key(_pr_m)
                    _seen_all.add(_pk_m)
                    _pr_keys_now.append(_pk_m)
        _save_persisted_seen_notifs(_uid_mark, _seen_all)
        st.session_state[f"pr_only_notif_acked_len_{_uid_mark}"] = len(_pr_keys_now)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}

    raw_p_pr = _parse_raw_permissions(current_user)
    if user_role in ("general_manager", "vice_chairman"):
        can_create_pr = True
        show_pr_track = True
    else:
        default_can_pr = (
            user_role in ("manager", "senior")
            or bool(perms.get("approve_penalties"))
            or bool(perms.get("approve_rewards"))
        )
        can_create_pr = _perm_bool(raw_p_pr, "sub_pr_add", default_can_pr) and not bool(perms.get("is_monitor_only"))
        show_pr_track = _perm_bool(raw_p_pr, "sub_pr_track", True)

    tab_defs: List[Tuple[str, str]] = []
    if can_create_pr:
        tab_defs.append(("add_pr", "➕ إنشاء الجزاءات والمكافآت"))
    if show_pr_track:
        tab_defs.append(("track_pr", "📊 تتبع الجزاءات والمكافآت"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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
    if st.session_state.get("pr_only_active_sub_btn") not in valid_pr_keys:
        st.session_state["pr_only_active_sub_btn"] = valid_pr_keys[0]

    with st.container(key="subtabs_pill_pr_only"):
        pr_cols = st.columns(len(tab_defs))
        for idx_pt, (t_key, t_lbl) in enumerate(tab_defs):
            is_sel = st.session_state["pr_only_active_sub_btn"] == t_key
            with pr_cols[idx_pt]:
                if st.button(
                    t_lbl,
                    key=f"pr_only_active_sub_btn_{t_key}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["pr_only_active_sub_btn"] = t_key
                    st.session_state["show_pr_create_modal"] = (t_key == "add_pr")
                    st.rerun()

    active_sub = str(st.session_state.get("pr_only_active_sub_btn") or valid_pr_keys[0])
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
                        clean_reason = str(reason_inp or "").strip()
                        if not clean_reason:
                            st.error("❌ يرجى كتابة السبب؛ حقل السبب إجباري ولا يمكن حفظ الجزاء أو المكافأة بدونه.")
                        else:
                            target_emp = emp_options[sel_emp_lbl]
                            calc_amt = calculate_penalty_or_reward_amount(
                                float(target_emp.get("base_salary") or 0),
                                calc_mode,
                                float(val_inp),
                            )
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
                            st.session_state["pr_only_active_sub_btn"] = "track_pr"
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
                    "السبب": pr.get("reason") or pr.get("title") or "—",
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

    

def render_advances_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    advances = _hydrate_advances_from_audit_log(advances)
    _uid_mark = str(current_user.get("id") or "")
    _my_ids_mark = _emp_identifiers(current_user)
    _sub_ids_mark = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    emp_by_any_id: Dict[str, Dict[str, Any]] = {}
    for _e_it in employees:
        for _k_id in _emp_identifiers(_e_it):
            emp_by_any_id[_k_id] = _e_it

    raw_p_pr = _parse_raw_permissions(current_user)
    if user_role == "general_manager":
        show_adv_req = _perm_bool(raw_p_pr, "sub_adv_req", True)
        show_adv_track = _perm_bool(raw_p_pr, "sub_adv_track", True)
        show_adv_notif = _perm_bool(raw_p_pr, "sub_adv_notif", True)
        show_adv_carryover = _perm_bool(raw_p_pr, "sub_adv_carryover", True)
        show_adv_manage = _perm_bool(raw_p_pr, "sub_adv_manage", True)
    else:
        show_adv_req = _perm_bool(raw_p_pr, "sub_adv_req", True)
        show_adv_track = _perm_bool(raw_p_pr, "sub_adv_track", True)
        show_adv_notif = _perm_bool(raw_p_pr, "sub_adv_notif", True)
        show_adv_carryover = False
        show_adv_manage = False

    tab_defs: List[Tuple[str, str]] = []
    if show_adv_req:
        tab_defs.append(("req_adv", "💳 طلب سلفة"))
    if show_adv_track:
        tab_defs.append(("track_adv", "📌 تتبع السلف"))
    if show_adv_carryover and user_role == "general_manager":
        tab_defs.append(("carry_adv", "➕ إنشاء سلفة"))
    if show_adv_manage and user_role == "general_manager":
        tab_defs.append(("manage_adv", "🛠️ إدارة السلف"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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
            .adv-notif-card {
                background: #f0fdf4;
                border: 1.5px solid #86efac;
                border-right: 6px solid #16a34a;
                border-radius: 12px;
                padding: 14px 18px;
                margin-bottom: 12px;
                direction: rtl;
                text-align: right;
            }
            .adv-notif-card-mgr {
                background: #eff6ff;
                border: 1.5px solid #93c5fd;
                border-right: 6px solid #2563eb;
                border-radius: 12px;
                padding: 14px 18px;
                margin-bottom: 12px;
                direction: rtl;
                text-align: right;
            }
            .adv-notif-title {
                font-size: 15.5px;
                font-weight: 800;
                color: #0f172a;
                margin-bottom: 4px;
            }
            .adv-notif-body {
                font-size: 14.5px;
                font-weight: 700;
                color: #1e293b;
                line-height: 1.6;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    valid_adv_keys = [k for k, _ in tab_defs]
    if st.session_state.get("adv_only_active_sub_btn") not in valid_adv_keys:
        st.session_state["adv_only_active_sub_btn"] = valid_adv_keys[0]

    with st.container(key="subtabs_pill_adv_only"):
        adv_cols = st.columns(len(tab_defs))
        for idx_pt, (t_key, t_lbl) in enumerate(tab_defs):
            is_sel = st.session_state["adv_only_active_sub_btn"] == t_key
            with adv_cols[idx_pt]:
                if st.button(
                    t_lbl,
                    key=f"adv_only_active_sub_btn_{t_key}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["adv_only_active_sub_btn"] = t_key
                    st.rerun()

    active_sub = str(st.session_state.get("adv_only_active_sub_btn") or valid_adv_keys[0])
    cur_cycle_ym = get_payroll_cycle_key_for_date(date.today())

    if active_sub == "req_adv":
        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)
        chosen_adv_emp = current_user

        _, mid_rep_col, _ = st.columns([1.0, 1.8, 1.0])
        with mid_rep_col:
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
                    st.session_state["adv_only_active_sub_btn"] = "track_adv"
                    st.session_state["show_pr_create_modal"] = False
                    st.success("✅ تم إرسال طلب السلفة.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_sub == "track_adv":
        # تتبع السلف شخصي بالكامل للموظف الحالي فقط
        st.markdown('<div class="pr-adv-lbl-center">الشهر المستهدف</div>', unsafe_allow_html=True)
        st.markdown('<div class="pr-adv-box-narrow">', unsafe_allow_html=True)
        track_ym = st.text_input("الشهر المستهدف", value=cur_cycle_ym, key="adv_track_ym", label_visibility="collapsed")
        st.markdown("</div>", unsafe_allow_html=True)

        my_personal_advances = [
            adv for adv in advances
            if str(adv.get("employee_id") or "").strip() in my_ids
        ]

        month_summ = get_employee_monthly_advances_summary(user_id, track_ym, my_personal_advances)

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
            st.info(f"لا توجد سلف مستحقة لك في شهر {track_ym}.")

        rem_info = _build_remaining_schedule_for_employee(user_id, track_ym, my_personal_advances)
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
            st.success("لا توجد أقساط سلف متبقية عليك.")

        my_cancellable_advs = [
            a for a in my_personal_advances
            if str(a.get("status") or "").strip().lower() == "pending"
        ]
        if my_cancellable_advs:
            st.divider()
            st.markdown('<div class="pr-adv-sec-bold">إلغاء طلبات السلفة المعلقة (قبل موافقة نائب رئيس مجلس الإدارة)</div>', unsafe_allow_html=True)
            for idx_ca, a_can in enumerate(my_cancellable_advs):
                ac1, ac2 = st.columns([4.0, 1.5])
                ac1.write(
                    f"سلفة بقيمة **`{a_can.get('total_amount')} ج`** | بداية الخصم: `{a_can.get('start_payroll_month')}` | الحالة: `قيد المراجعة`"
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
        st.markdown('<div class="pr-adv-sec-bold">سجل سلفي وحالاتها</div>', unsafe_allow_html=True)
        if my_personal_advances:
            _status_ar_map = {
                "pending": "بانتظار موافقة نائب رئيس مجلس الإدارة",
                "manager_approved": "بانتظار موافقة نائب رئيس مجلس الإدارة",
                "gm_approved": "معتمدة",
                "approved": "معتمدة",
                "rejected": "مرفوضة",
                "settled": "مسددة بالكامل",
                "cancelled_by_employee": "ملغاة",
                "cancelled": "ملغاة",
            }
            _render_centered_html_table(
                [
                    {
                        "الإجمالي (ج)": adv.get("total_amount"),
                        "المتبقي (ج)": adv.get("remaining_amount"),
                        "نظام السداد": "خصم كامل في نفس الشهر" if adv.get("repayment_mode") == "single_month" else "تقسيط على عدد الشهور",
                        "عدد الشهور": adv.get("installments_count"),
                        "القسط الشهري": adv.get("monthly_installment"),
                        "بداية الخصم": adv.get("start_payroll_month"),
                        "الحالة": _status_ar_map.get(str(adv.get("status") or "").strip().lower(), adv.get("status")),
                    }
                    for adv in my_personal_advances
                ],
                ["الإجمالي (ج)", "المتبقي (ج)", "نظام السداد", "عدد الشهور", "القسط الشهري", "بداية الخصم", "الحالة"],
            )
        else:
            st.info("لا توجد طلبات سلف مسجلة لك حالياً.")

    elif active_sub == "notif_adv":
        # تعليم إشعارات قرارات السلف كمقروءة عند فتح التبويب
        if _my_ids_mark:
            _seen_all = _load_persisted_seen_notifs(_uid_mark)
            _adv_keys_now = _collect_employee_adv_only_notif_items(current_user, advances, employees=employees)
            _seen_all.update(_adv_keys_now)
            _save_persisted_seen_notifs(_uid_mark, _seen_all)
            st.session_state[f"adv_only_notif_acked_len_{_uid_mark}"] = len(_adv_keys_now)

        # 1) إشعارات للموظف نفسه بالسلف الخاصة به (سواء بالموافقة أو بالرفض)
        my_decided_advs = [
            a for a in advances
            if str(a.get("employee_id") or "").strip() in my_ids
            and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved", "rejected")
        ]

        # 2) إشعارات للمدير المباشر بالسلف المعتمدة فقط للموظفين التابعين له مباشرة (لا يذهب له إشعار في حالة الرفض)
        sub_approved_advs = [
            a for a in advances
            if str(a.get("employee_id") or "").strip() in _sub_ids_mark
            and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved")
        ]

        # 3) إشعارات للمدير العام بجميع قرارات السلف (الموافقة والرفض) لجميع الموظفين
        gm_all_decided_advs = (
            [
                a for a in advances
                if str(a.get("employee_id") or "").strip() not in my_ids
                and str(a.get("employee_id") or "").strip() not in _sub_ids_mark
                and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved", "rejected")
            ]
            if user_role == "general_manager"
            else []
        )

        if not my_decided_advs and not sub_approved_advs and not gm_all_decided_advs:
            st.info("لا توجد إشعارات موافقة أو رفض على السلف حالياً.")
        else:
            if my_decided_advs:
                st.markdown('<div class="pr-adv-title-center">🔔 إشعارات السلف الخاصة بك</div>', unsafe_allow_html=True)
                for a_item in my_decided_advs:
                    st_low = str(a_item.get("status") or "").strip().lower()
                    tot_v = float(a_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if a_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {a_item.get('installments_count')} شهر (قسط {float(a_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(a_item.get("start_payroll_month") or "—")
                    if st_low in ("gm_approved", "approved"):
                        st.markdown(
                            f"""
                            <div class="adv-notif-card">
                                <div class="adv-notif-title">✅ تمت الموافقة على طلب السلفة الخاص بك</div>
                                <div class="adv-notif-body">
                                    وافق <strong>نائب رئيس مجلس الإدارة</strong> على طلب السلفة الخاص بك بقيمة
                                    <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                    <br/>يمكنك التوجه لاستلام السلفة الآن.
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f"""
                            <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                                <div class="adv-notif-title" style="color:#991b1b;">❌ تم رفض طلب السلفة الخاص بك</div>
                                <div class="adv-notif-body" style="color:#7f1d1d;">
                                    رفض <strong>نائب رئيس مجلس الإدارة</strong> طلب السلفة الخاص بك بقيمة
                                    <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — شهر البداية المطلوب: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

            if sub_approved_advs:
                if my_decided_advs:
                    st.divider()
                st.markdown('<div class="pr-adv-title-center">📤 إشعارات صرف السلف للموظفين التابعين لك</div>', unsafe_allow_html=True)
                for s_item in sub_approved_advs:
                    sub_emp_obj = emp_by_any_id.get(str(s_item.get("employee_id") or "").strip(), {})
                    sub_emp_name = sub_emp_obj.get("name_ar") or "موظف"
                    sub_emp_no = sub_emp_obj.get("employee_no") or "—"
                    tot_v = float(s_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if s_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {s_item.get('installments_count')} شهر (قسط {float(s_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(s_item.get("start_payroll_month") or "—")
                    st.markdown(
                        f"""
                        <div class="adv-notif-card-mgr">
                            <div class="adv-notif-title">💳 اعتماد سلفة للموظف: {sub_emp_name} (#{sub_emp_no})</div>
                            <div class="adv-notif-body">
                                حصل الموظف <strong>{sub_emp_name}</strong> على موافقة <strong>نائب رئيس مجلس الإدارة</strong>
                                على سلفة بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                <br/>يرجى إخراج وصرف قيمة السلفة للموظف.
                            </div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

            if gm_all_decided_advs:
                if my_decided_advs or sub_approved_advs:
                    st.divider()
                st.markdown('<div class="pr-adv-title-center">🏛️ إشعارات المدير العام لقرارات السلف (موافقة / رفض)</div>', unsafe_allow_html=True)
                for g_item in gm_all_decided_advs:
                    g_st = str(g_item.get("status") or "").strip().lower()
                    g_emp_obj = emp_by_any_id.get(str(g_item.get("employee_id") or "").strip(), {})
                    g_emp_name = g_emp_obj.get("name_ar") or "موظف"
                    g_emp_no = g_emp_obj.get("employee_no") or "—"
                    tot_v = float(g_item.get("total_amount") or 0)
                    mode_txt = (
                        "خصم كامل في نفس الشهر"
                        if g_item.get("repayment_mode") == "single_month"
                        else f"تقسيط على {g_item.get('installments_count')} شهر (قسط {float(g_item.get('monthly_installment') or 0):,.2f} ج)"
                    )
                    start_m_txt = str(g_item.get("start_payroll_month") or "—")
                    if g_st in ("gm_approved", "approved"):
                        st.markdown(
                            f"""
                            <div class="adv-notif-card">
                                <div class="adv-notif-title">✅ موافقة على سلفة الموظف: {g_emp_name} (#{g_emp_no})</div>
                                <div class="adv-notif-body">
                                    وافق <strong>نائب رئيس مجلس الإدارة</strong> على طلب سلفة الموظف <strong>{g_emp_name}</strong>
                                    بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — بداية الخصم: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(
                            f"""
                            <div style="background:#fef2f2;border:1.5px solid #fca5a5;border-right:6px solid #dc2626;border-radius:12px;padding:14px 18px;margin-bottom:12px;direction:rtl;text-align:right;">
                                <div class="adv-notif-title" style="color:#991b1b;">❌ رفض سلفة الموظف: {g_emp_name} (#{g_emp_no})</div>
                                <div class="adv-notif-body" style="color:#7f1d1d;">
                                    رفض <strong>نائب رئيس مجلس الإدارة</strong> طلب سلفة الموظف <strong>{g_emp_name}</strong>
                                    بقيمة <strong>{tot_v:,.2f} جنيه</strong> ({mode_txt} — شهر البداية المطلوب: <code>{start_m_txt}</code>).
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )


    elif active_sub == "carry_adv" and user_role == "general_manager" and show_adv_carryover:
        carry_sample_rows: List[Dict[str, Any]] = []
        _seen_emp_tmpl = set()
        active_emps_for_tmpl = [
            e for e in employees
            if (e.get("status") or "active") == "active"
        ] or list(employees)
        for _emp_t in active_emps_for_tmpl:
            _eid_t = str(_emp_t.get("id") or "").strip()
            _eno_t = str(_emp_t.get("employee_no") or "").strip()
            if _eno_t.endswith(".0"):
                _eno_t = _eno_t[:-2]
            _ename_t = str(_emp_t.get("name_ar") or "").strip()
            uniq_k_t = _eid_t or f"{_eno_t}_{_ename_t}"
            if not uniq_k_t or uniq_k_t in _seen_emp_tmpl:
                continue
            _seen_emp_tmpl.add(uniq_k_t)
            carry_sample_rows.append({
                "الرقم الوظيفي": _eno_t,
                "اسم الموظف": _ename_t,
                "إجمالي السلفة": 0.0,
                "عدد الشهور": 1,
                "القسط الشهري": 0.0,
                "شهر بداية الخصم": cur_cycle_ym,
                "السبب": "",
            })
        if not carry_sample_rows:
            carry_sample_rows = [
                {
                    "الرقم الوظيفي": "1",
                    "اسم الموظف": "موظف",
                    "إجمالي السلفة": 0.0,
                    "عدد الشهور": 1,
                    "القسط الشهري": 0.0,
                    "شهر بداية الخصم": cur_cycle_ym,
                    "السبب": "",
                }
            ]
        carry_sample_df = pd.DataFrame(
            carry_sample_rows,
            columns=["الرقم الوظيفي", "اسم الموظف", "إجمالي السلفة", "عدد الشهور", "القسط الشهري", "شهر بداية الخصم", "السبب"],
        )
        carry_xl_buf = io.BytesIO()
        with pd.ExcelWriter(carry_xl_buf, engine="openpyxl") as writer:
            carry_sample_df.to_excel(writer, index=False, sheet_name="Advances")

        # شريط زرارين منسقين في المنتصف (نموذج Excel + رفع السلف) بدون تكرار عنوان إنشاء سلفة
        with st.container(key="subtabs_pill_carry_adv"):
            c_btn_tmpl, c_btn_up = st.columns(2)
            with c_btn_tmpl:
                st.download_button(
                    "📄 نموذج (Excel)",
                    data=carry_xl_buf.getvalue(),
                    file_name="advances_template.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_adv_carryover_tmpl_btn",
                )
            with c_btn_up:
                if st.button(
                    "📤 رفع السلف",
                    type="primary" if st.session_state.get("show_adv_carry_uploader_box", False) else "secondary",
                    key="toggle_adv_carry_uploader_btn",
                ):
                    st.session_state["show_adv_carry_uploader_box"] = not bool(
                        st.session_state.get("show_adv_carry_uploader_box", False)
                    )
                    st.rerun()

        st.markdown('<div class="pr-adv-form-wrap">', unsafe_allow_html=True)

        if st.session_state.get("show_adv_carry_uploader_box", False):
            st.markdown('<div class="pr-adv-lbl-center">رفع ملف السلف (Excel / CSV)</div>', unsafe_allow_html=True)
            carry_file = st.file_uploader(
                "رفع ملف السلف (Excel / CSV)",
                type=["xlsx", "xls", "csv"],
                key="adv_carryover_excel_uploader",
                label_visibility="collapsed",
            )
        else:
            carry_file = None

        if carry_file is not None:
            try:
                if carry_file.name.lower().endswith(".csv"):
                    df_carry = pd.read_csv(carry_file)
                else:
                    df_carry = pd.read_excel(carry_file)
            except Exception as exc_c:
                st.error(f"❌ تعذر قراءة الملف المرفوع: {exc_c}")
                df_carry = None

            if df_carry is not None and not df_carry.empty:
                col_map_c = {str(c).strip(): c for c in df_carry.columns}
                eno_col = col_map_c.get("الرقم الوظيفي") or col_map_c.get("رقم") or col_map_c.get("employee_no")
                name_col = col_map_c.get("اسم الموظف") or col_map_c.get("الاسم") or col_map_c.get("name_ar")
                rem_col = (
                    col_map_c.get("إجمالي السلفة")
                    or col_map_c.get("المتبقي")
                    or col_map_c.get("remaining_amount")
                    or col_map_c.get("total_amount")
                    or col_map_c.get("الإجمالي")
                )
                cnt_col = (
                    col_map_c.get("عدد الشهور")
                    or col_map_c.get("installments_count")
                    or col_map_c.get("الأقساط")
                )
                inst_col = (
                    col_map_c.get("القسط الشهري")
                    or col_map_c.get("monthly_installment")
                    or col_map_c.get("القسط")
                )
                start_col = (
                    col_map_c.get("شهر بداية الخصم")
                    or col_map_c.get("start_payroll_month")
                    or col_map_c.get("الشهر")
                )
                reason_col = (
                    col_map_c.get("السبب")
                    or col_map_c.get("reason")
                    or col_map_c.get("ملاحظات")
                )

                if (not eno_col and not name_col) or not rem_col:
                    st.error("❌ يجب أن يحتوي الملف على عمود (الرقم الوظيفي أو اسم الموظف) وعمود (إجمالي السلفة).")
                else:
                    emp_by_eno_c: Dict[str, Dict[str, Any]] = {}
                    emp_by_name_c: Dict[str, Dict[str, Any]] = {}
                    for _ec in employees:
                        _en_txt = str(_ec.get("employee_no") or "").strip()
                        if _en_txt.endswith(".0"):
                            _en_txt = _en_txt[:-2]
                        if _en_txt:
                            emp_by_eno_c[_en_txt] = _ec
                            emp_by_eno_c[_en_txt.lstrip("0") or "0"] = _ec
                        _nm_txt = " ".join(str(_ec.get("name_ar") or "").strip().split())
                        if _nm_txt:
                            emp_by_name_c[_nm_txt] = _ec

                    preview_carry_rows: List[Dict[str, Any]] = []
                    ready_carry_payloads: List[Dict[str, Any]] = []
                    carry_errors: List[str] = []

                    for idx_row_c, r_c in df_carry.iterrows():
                        raw_eno_c = str(r_c.get(eno_col) or "").strip() if eno_col else ""
                        if raw_eno_c.endswith(".0"):
                            raw_eno_c = raw_eno_c[:-2]
                        if raw_eno_c.lower() in ("nan", "none"):
                            raw_eno_c = ""
                        raw_name_c = " ".join(str(r_c.get(name_col) or "").strip().split()) if name_col else ""
                        if raw_name_c.lower() in ("nan", "none"):
                            raw_name_c = ""
                        raw_rem_c = r_c.get(rem_col)

                        if not raw_eno_c and not raw_name_c and (raw_rem_c is None or str(raw_rem_c).strip() == ""):
                            continue

                        # تخطي الموظفين الذين لم يُدخل لهم سلفة (0 أو فارغ)
                        if raw_rem_c is None or pd.isna(raw_rem_c) or str(raw_rem_c).strip() == "":
                            continue
                        try:
                            rem_val_c = round_half_up_2(float(raw_rem_c))
                        except Exception:
                            carry_errors.append(f"سطر {idx_row_c + 2}: قيمة سلفة غير صالحة ({raw_rem_c})")
                            continue
                        if rem_val_c <= 0:
                            continue

                        matched_emp_c = None
                        if raw_eno_c:
                            matched_emp_c = emp_by_eno_c.get(raw_eno_c) or emp_by_eno_c.get(raw_eno_c.lstrip("0") or "0")
                        if not matched_emp_c and raw_name_c:
                            matched_emp_c = emp_by_name_c.get(raw_name_c)
                        if not matched_emp_c:
                            carry_errors.append(f"سطر {idx_row_c + 2}: موظف غير موجود ({raw_name_c or raw_eno_c})")
                            continue

                        try:
                            cnt_val_c = max(1, int(float(r_c.get(cnt_col)))) if (cnt_col and r_c.get(cnt_col) is not None and not pd.isna(r_c.get(cnt_col)) and str(r_c.get(cnt_col)).strip() != "") else 1
                        except Exception:
                            cnt_val_c = 1

                        man_inst_val = 0.0
                        if inst_col and r_c.get(inst_col) is not None and not pd.isna(r_c.get(inst_col)) and str(r_c.get(inst_col)).strip() != "":
                            try:
                                man_inst_val = round_half_up_2(float(r_c.get(inst_col)))
                            except Exception:
                                man_inst_val = 0.0

                        if man_inst_val > 0 and cnt_val_c == 1 and man_inst_val < rem_val_c:
                            sched_c = calculate_advance_schedule(rem_val_c, "manual_installment", 1, man_inst_val)
                        elif man_inst_val > 0 and cnt_val_c > 1:
                            last_c = round_half_up_2(max(0.0, rem_val_c - (man_inst_val * (cnt_val_c - 1))))
                            if last_c <= 0:
                                last_c = man_inst_val
                            sched_c = {
                                "installments_count": cnt_val_c,
                                "monthly_installment": man_inst_val,
                                "last_installment_amount": last_c,
                            }
                        else:
                            mode_c = "single_month" if cnt_val_c <= 1 else "installments_count"
                            sched_c = calculate_advance_schedule(rem_val_c, mode_c, cnt_val_c, 0.0)

                        start_m_c = str(r_c.get(start_col) or cur_cycle_ym).strip()[:7] if start_col else cur_cycle_ym
                        if len(start_m_c) != 7 or "-" not in start_m_c or start_m_c.lower() in ("nan", "none"):
                            start_m_c = cur_cycle_ym

                        reason_c = str(r_c.get(reason_col) or "").strip() if reason_col else ""
                        if reason_c.lower() in ("nan", "none", ""):
                            reason_c = "إنشاء سلفة معتمدة"

                        final_cnt_c = max(1, int(sched_c["installments_count"]))
                        rep_mode_c = "single_month" if final_cnt_c <= 1 else "installments_count"

                        preview_carry_rows.append({
                            "الموظف": matched_emp_c.get("name_ar") or "—",
                            "إجمالي السلفة (ج)": f"{rem_val_c:,.2f}",
                            "عدد الشهور": final_cnt_c,
                            "القسط الشهري": f"{float(sched_c['monthly_installment']):,.2f} ج",
                            "بداية الخصم": start_m_c,
                            "السبب": reason_c,
                        })
                        ready_carry_payloads.append({
                            "employee_id": matched_emp_c["id"],
                            "request_date": date.today().isoformat(),
                            "total_amount": float(rem_val_c),
                            "repayment_mode": rep_mode_c,
                            "installments_count": final_cnt_c,
                            "monthly_installment": float(sched_c["monthly_installment"]),
                            "last_installment_amount": float(sched_c["last_installment_amount"]),
                            "remaining_amount": float(rem_val_c),
                            "start_payroll_month": start_m_c,
                            "reason": reason_c,
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                            "created_by": user_id,
                        })

                    if carry_errors:
                        st.error("❌ توجد ملاحظات في الملف: " + " | ".join(carry_errors))

                    if preview_carry_rows:
                        st.markdown('<div class="pr-adv-sec-bold">معاينة السلف قبل الحفظ والاعتماد</div>', unsafe_allow_html=True)
                        _render_centered_html_table(
                            preview_carry_rows,
                            ["الموظف", "إجمالي السلفة (ج)", "عدد الشهور", "القسط الشهري", "بداية الخصم", "السبب"],
                        )
                    elif not carry_errors:
                        st.info("لم يتم إدخال أي مبالغ سلف أكبر من صفر في الملف المرفوع.")

                    if ready_carry_payloads:
                        _, mid_commit_carry_col, _ = st.columns([1.3, 2.4, 1.3])
                        with mid_commit_carry_col:
                            if st.button(
                                "✅ حفظ واعتماد السلف",
                                type="primary",
                                key="commit_adv_carryover_btn",
                                use_container_width=True,
                            ):
                                for p_item in ready_carry_payloads:
                                    insert_record("advances", p_item)
                                write_audit_log(
                                    "advances",
                                    "carryover_advances_gm",
                                    "إضافة",
                                    f"إنشاء وحفظ {len(ready_carry_payloads)} سلفة معتمدة بواسطة المدير العام",
                                    by_name=current_user.get("name_ar", ""),
                                    by_user_id=user_id,
                                )
                                st.session_state["adv_only_active_sub_btn"] = "track_adv"
                                st.success(f"✅ تم إنشاء وحفظ ({len(ready_carry_payloads)}) سلفة معتمدة بنجاح.")
                                st.rerun()

        st.divider()
        man_adv_emps = {
            f"{e.get('name_ar')} (#{e.get('employee_no')})": e
            for e in active_emps_for_tmpl
        }
        if not man_adv_emps:
            st.info("لا يوجد موظفون نشطون حالياً.")
        else:
            st.markdown(
                """
                <style>
                    .gm-man-adv-compact-row [data-testid="stHorizontalBlock"] {
                        gap: 8px !important;
                        align-items: flex-end !important;
                    }
                    .gm-man-adv-btn-compact {
                        display: flex !important;
                        justify-content: center !important;
                        margin-top: 10px !important;
                    }
                    .gm-man-adv-btn-compact .stButton {
                        width: auto !important;
                        margin: 0 auto !important;
                    }
                    .gm-man-adv-btn-compact .stButton > button {
                        width: auto !important;
                        min-width: 140px !important;
                        min-height: 36px !important;
                        padding: 0.3rem 1.0rem !important;
                        font-size: 14px !important;
                        font-weight: 800 !important;
                        border-radius: 9px !important;
                        white-space: nowrap !important;
                    }
                </style>
                """,
                unsafe_allow_html=True,
            )

            st.markdown('<div class="gm-man-adv-compact-row">', unsafe_allow_html=True)
            mc_e, mc_t, mc_c, mc_s, mc_inst_col, mc_rsn_col = st.columns([1.8, 1.1, 0.9, 1.0, 1.0, 1.6])
            with mc_e:
                st.markdown('<div class="pr-adv-lbl-center">اسم الموظف</div>', unsafe_allow_html=True)
                sel_man_adv_emp_lbl = st.selectbox(
                    "اسم الموظف",
                    list(man_adv_emps.keys()),
                    key="gm_man_adv_emp_sel",
                    label_visibility="collapsed",
                )
            with mc_t:
                st.markdown('<div class="pr-adv-lbl-center">إجمالي السلفة (ج)</div>', unsafe_allow_html=True)
                man_tot_amt = st.number_input(
                    "إجمالي السلفة (ج)",
                    min_value=50.0,
                    value=1000.0,
                    step=50.0,
                    key="gm_man_adv_tot_amt",
                    label_visibility="collapsed",
                )
            with mc_c:
                st.markdown('<div class="pr-adv-lbl-center">عدد الشهور</div>', unsafe_allow_html=True)
                man_inst_cnt = st.number_input(
                    "عدد الشهور",
                    min_value=1,
                    max_value=36,
                    value=1,
                    step=1,
                    key="gm_man_adv_inst_cnt",
                    label_visibility="collapsed",
                )
            with mc_s:
                st.markdown('<div class="pr-adv-lbl-center">شهر بداية الخصم</div>', unsafe_allow_html=True)
                man_start_ym = st.text_input(
                    "شهر بداية الخصم",
                    value=cur_cycle_ym,
                    key="gm_man_adv_start_ym",
                    label_visibility="collapsed",
                )

            man_mode = "single_month" if int(man_inst_cnt) <= 1 else "installments_count"
            man_sched = calculate_advance_schedule(float(man_tot_amt), man_mode, int(man_inst_cnt), 0.0)

            with mc_inst_col:
                st.markdown('<div class="pr-adv-lbl-center">القسط الشهري</div>', unsafe_allow_html=True)
                st.text_input(
                    "القسط الشهري",
                    value=f"{float(man_sched['monthly_installment']):,.2f} ج",
                    disabled=True,
                    key=f"gm_man_adv_inst_prev_{man_sched['monthly_installment']}_{man_inst_cnt}",
                    label_visibility="collapsed",
                )
            with mc_rsn_col:
                st.markdown('<div class="pr-adv-lbl-center">السبب</div>', unsafe_allow_html=True)
                man_adv_reason = st.text_input(
                    "السبب",
                    placeholder="اكتب السبب (اختياري)",
                    key="gm_man_adv_reason_inp",
                    label_visibility="collapsed",
                )
            st.markdown("</div>", unsafe_allow_html=True)

            st.markdown('<div class="gm-man-adv-btn-compact">', unsafe_allow_html=True)
            _, mid_man_save_col, _ = st.columns([2.0, 1.2, 2.0])
            with mid_man_save_col:
                if st.button(
                    "➕ إنشاء سلفة",
                    type="primary",
                    key="gm_man_adv_save_btn",
                ):
                    chosen_man_emp = man_adv_emps[sel_man_adv_emp_lbl]
                    clean_m_ym = str(man_start_ym or cur_cycle_ym).strip()[:7]
                    if len(clean_m_ym) != 7 or "-" not in clean_m_ym:
                        st.error("❌ يرجى إدخال شهر بداية الخصم بصيغة صحيحة (YYYY-MM).")
                    else:
                        final_man_cnt = max(1, int(man_sched["installments_count"]))
                        insert_record("advances", {
                            "employee_id": chosen_man_emp["id"],
                            "request_date": date.today().isoformat(),
                            "total_amount": float(man_tot_amt),
                            "repayment_mode": "single_month" if final_man_cnt <= 1 else "installments_count",
                            "installments_count": final_man_cnt,
                            "monthly_installment": float(man_sched["monthly_installment"]),
                            "last_installment_amount": float(man_sched["last_installment_amount"]),
                            "remaining_amount": float(man_tot_amt),
                            "start_payroll_month": clean_m_ym,
                            "reason": (man_adv_reason or "").strip() or "إنشاء سلفة معتمدة",
                            "status": "gm_approved",
                            "gm_approved_at": datetime.utcnow().isoformat() + "Z",
                            "created_by": user_id,
                        })
                        write_audit_log(
                            "advances",
                            "manual_create_advance_gm",
                            "إضافة",
                            f"إنشاء سلفة معتمدة يدوياً بقيمة {man_tot_amt} ج ({final_man_cnt} شهر) للموظف {chosen_man_emp.get('name_ar')}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم إنشاء واعتماد سلفة الموظف ({chosen_man_emp.get('name_ar')}) بنجاح.")
                        st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown("</div>", unsafe_allow_html=True)


    elif active_sub == "manage_adv" and user_role == "general_manager" and show_adv_manage:
        import json as _madv_json

        st.markdown(
            """
            <style>
                .madv-row-hdr {
                    background: #dbeafe;
                    color: #0f172a;
                    font-weight: 800;
                    font-size: 14px;
                    padding: 8px 6px;
                    border: 1px solid #cbd5e1;
                    border-radius: 6px;
                    text-align: center !important;
                    display: flex !important;
                    align-items: center !important;
                    justify-content: center !important;
                    width: 100% !important;
                    min-height: 38px !important;
                }
                .madv-row-cell {
                    background: #ffffff;
                    color: #0f172a;
                    font-weight: 700;
                    font-size: 14px;
                    padding: 8px 6px;
                    border-bottom: 1px solid #e2e8f0;
                    text-align: center;
                    min-height: 38px;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                }
                .madv-tot-bar {
                    background: #f8fafc;
                    border: 1.5px solid #cbd5e1;
                    border-radius: 10px;
                    padding: 10px 14px;
                    margin-top: 10px;
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    font-weight: 800;
                    color: #0f172a;
                }
                .madv-compact-btns .stButton > button {
                    font-weight: 800 !important;
                    font-size: 13px !important;
                    min-height: 34px !important;
                    padding: 0.25rem 0.65rem !important;
                    border-radius: 8px !important;
                    white-space: nowrap !important;
                }
                .madv-defer-panel {
                    background: #ffffff;
                    border: 1.5px solid #0f4c5c;
                    border-radius: 12px;
                    padding: 14px 16px;
                    margin: 12px 0;
                    box-shadow: 0 2px 10px rgba(15, 76, 92, 0.08);
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        active_emps_madv = [
            e for e in employees
            if (e.get("status") or "active") == "active"
        ] or list(employees)

        if not active_emps_madv:
            st.info("لا يوجد موظفون نشطون حالياً.")
        else:
            madv_emp_map = {
                f"{e.get('name_ar')} (#{e.get('employee_no')})": e
                for e in active_emps_madv
            }

            _, mid_madv_emp_c, _ = st.columns([1.0, 2.6, 1.0])
            with mid_madv_emp_c:
                st.markdown('<div class="pr-adv-lbl-center">اختر الموظف</div>', unsafe_allow_html=True)
                sel_madv_emp_lbl = st.selectbox(
                    "اختر الموظف",
                    list(madv_emp_map.keys()),
                    key="gm_madv_emp_picker",
                    label_visibility="collapsed",
                )

            madv_emp = madv_emp_map[sel_madv_emp_lbl]
            madv_emp_ids = _emp_identifiers(madv_emp)

            emp_madv_list = [
                a for a in advances
                if str(a.get("employee_id") or "").strip() in madv_emp_ids
                and str(a.get("status") or "").strip().lower() in ("gm_approved", "approved")
                and round_half_up_2(float(a.get("remaining_amount") or 0)) > 0
            ]

            def _load_pm_dict_local(adv_obj: Dict[str, Any]) -> Dict[str, float]:
                raw_pm_l = adv_obj.get("paid_by_month")
                out_pm: Dict[str, float] = {}
                if isinstance(raw_pm_l, dict):
                    for k_p, v_p in raw_pm_l.items():
                        try:
                            out_pm[str(k_p)[:7]] = round_half_up_2(float(v_p or 0))
                        except Exception:
                            pass
                elif isinstance(raw_pm_l, str) and raw_pm_l.strip():
                    try:
                        parsed_p = _madv_json.loads(raw_pm_l)
                        if isinstance(parsed_p, dict):
                            for k_p, v_p in parsed_p.items():
                                out_pm[str(k_p)[:7]] = round_half_up_2(float(v_p or 0))
                    except Exception:
                        pass
                return out_pm

            def _load_def_list_local(adv_obj: Dict[str, Any]) -> List[str]:
                raw_dl = adv_obj.get("deferred_months")
                if isinstance(raw_dl, list):
                    return [str(x)[:7] for x in raw_dl if str(x).strip()]
                if isinstance(raw_dl, str) and raw_dl.strip():
                    try:
                        parsed_dl = _madv_json.loads(raw_dl)
                        if isinstance(parsed_dl, list):
                            return [str(x)[:7] for x in parsed_dl if str(x).strip()]
                    except Exception:
                        return [p.strip()[:7] for p in raw_dl.split(",") if p.strip()]
                return []

            def _load_def_pairs_local(adv_obj: Dict[str, Any]) -> List[Dict[str, str]]:
                raw_pr = adv_obj.get("deferrals")
                if isinstance(raw_pr, list):
                    return [dict(x) for x in raw_pr if isinstance(x, dict)]
                if isinstance(raw_pr, str) and raw_pr.strip():
                    try:
                        parsed_pr = _madv_json.loads(raw_pr)
                        if isinstance(parsed_pr, list):
                            return [dict(x) for x in parsed_pr if isinstance(x, dict)]
                    except Exception:
                        pass
                return []

            if not emp_madv_list:
                st.info(f"لا توجد سلف نشطة متبقية للموظف ({madv_emp.get('name_ar')}).")
            else:
                # بناء قائمة السلف المتبقية شهر بشهره بنفس منطق "تتبع السلف"
                monthly_slots_agg: Dict[str, Dict[str, Any]] = {}
                total_rem_all_madv = 0.0

                for a_item in emp_madv_list:
                    rem_a_item = round_half_up_2(float(a_item.get("remaining_amount") or 0))
                    if rem_a_item <= 0:
                        continue
                    total_rem_all_madv = round_half_up_2(total_rem_all_madv + rem_a_item)
                    eff_sl_item = get_advance_effective_schedule(a_item, fallback_ym=cur_cycle_ym)
                    for sl in eff_sl_item:
                        ym_s = str(sl.get("ym") or "")[:7]
                        amt_s = round_half_up_2(float(sl.get("amount") or 0))
                        if not ym_s or amt_s <= 0:
                            continue
                        if ym_s not in monthly_slots_agg:
                            monthly_slots_agg[ym_s] = {"ym": ym_s, "total": 0.0, "entries": []}
                        monthly_slots_agg[ym_s]["total"] = round_half_up_2(monthly_slots_agg[ym_s]["total"] + amt_s)
                        monthly_slots_agg[ym_s]["entries"].append({
                            "adv": a_item,
                            "amount": amt_s,
                        })

                sorted_ym_keys = sorted(monthly_slots_agg.keys())

                if not sorted_ym_keys:
                    st.success("لا توجد أقساط سلف متبقية على هذا الموظف.")
                else:
                    # رؤوس الجدول: الشهر | قيمة القسط / السلفة (ج) | الإجراءات
                    hc1, hc2, hc3, hc4 = st.columns([1.4, 1.8, 1.1, 1.1])
                    hc1.markdown("<div class='madv-row-hdr'>الشهر</div>", unsafe_allow_html=True)
                    hc2.markdown("<div class='madv-row-hdr'>قيمة القسط / السلفة (ج)</div>", unsafe_allow_html=True)
                    hc3.markdown("<div class='madv-row-hdr'>سداد السلفة</div>", unsafe_allow_html=True)
                    hc4.markdown("<div class='madv-row-hdr'>ترحيل</div>", unsafe_allow_html=True)

                    st.markdown('<div class="madv-compact-btns">', unsafe_allow_html=True)
                    for ym_row in sorted_ym_keys:
                        slot_data = monthly_slots_agg[ym_row]
                        slot_amt = round_half_up_2(float(slot_data["total"]))
                        rc1, rc2, rc3, rc4 = st.columns([1.4, 1.8, 1.1, 1.1])
                        rc1.markdown(f"<div class='madv-row-cell'>{ym_row}</div>", unsafe_allow_html=True)
                        rc2.markdown(f"<div class='madv-row-cell'>{slot_amt:,.2f}</div>", unsafe_allow_html=True)
                        with rc3:
                            if st.button("💵 سداد السلفة", key=f"madv_pay_month_{madv_emp.get('id')}_{ym_row}", use_container_width=True):
                                for ent in slot_data["entries"]:
                                    a_o = ent["adv"]
                                    pay_v = round_half_up_2(float(ent["amount"]))
                                    cur_rem_o = round_half_up_2(float(a_o.get("remaining_amount") or 0))
                                    new_rem_o = round_half_up_2(max(0.0, cur_rem_o - pay_v))
                                    pm_o = _load_pm_dict_local(a_o)
                                    pm_o[ym_row] = round_half_up_2(float(pm_o.get(ym_row) or 0) + pay_v)
                                    upd_p: Dict[str, Any] = {
                                        "remaining_amount": float(new_rem_o),
                                        "paid_by_month": pm_o,
                                    }
                                    if new_rem_o <= 0:
                                        upd_p["status"] = "settled"
                                        upd_p["monthly_installment"] = 0.0
                                        upd_p["last_installment_amount"] = 0.0
                                    try:
                                        update_record("advances", a_o["id"], upd_p)
                                    except Exception:
                                        upd_p.pop("paid_by_month", None)
                                        update_record("advances", a_o["id"], upd_p)
                                    write_audit_log(
                                        "advances",
                                        "pay_advance_month_cash",
                                        "سداد",
                                        f"سداد قسط شهر {ym_row} بقيمة {pay_v:,.2f} ج للموظف {madv_emp.get('name_ar')} | META::{_madv_json.dumps({'advance_id': str(a_o['id']), 'ym': ym_row, 'amount': float(pay_v)}, ensure_ascii=False)}",
                                        by_name=current_user.get("name_ar", ""),
                                        by_user_id=user_id,
                                    )
                                st.success(f"✅ تم سداد سلفة شهر ({ym_row}) بقيمة {slot_amt:,.2f} ج وإزالتها من الشاشة وتتبع السلف والمرتب.")
                                st.rerun()
                        with rc4:
                            if st.button("⏭️ ترحيل", key=f"madv_defer_month_{madv_emp.get('id')}_{ym_row}", use_container_width=True):
                                st.session_state["gm_madv_defer_open_ym"] = ym_row
                                st.rerun()
                    st.markdown("</div>", unsafe_allow_html=True)

                    # شريط إجمالي السلف المتبقية + زر واحد "سداد السلف بالكامل" مصغر وفي منتصف عمودَي السداد والترحيل
                    st.markdown(
                        """
                        <style>
                            .madv-settle-all-wrap {
                                display: flex !important;
                                align-items: center !important;
                                justify-content: center !important;
                                width: 100% !important;
                                min-height: 38px !important;
                            }
                            .madv-settle-all-wrap .stButton {
                                width: auto !important;
                                margin: 0 auto !important;
                            }
                            .madv-settle-all-wrap .stButton > button {
                                font-size: 13px !important;
                                font-weight: 800 !important;
                                padding: 0.28rem 1.1rem !important;
                                min-height: 36px !important;
                                height: 36px !important;
                                border-radius: 8px !important;
                                white-space: nowrap !important;
                                margin: 0 auto !important;
                            }
                        </style>
                        """,
                        unsafe_allow_html=True,
                    )
                    tc1, tc2, tc3 = st.columns([1.4, 1.8, 2.2])
                    tc1.markdown("<div class='madv-row-hdr'>إجمالي السلف المتبقية</div>", unsafe_allow_html=True)
                    tc2.markdown(f"<div class='madv-row-hdr'>{total_rem_all_madv:,.2f}</div>", unsafe_allow_html=True)
                    with tc3:
                        st.markdown('<div class="madv-settle-all-wrap">', unsafe_allow_html=True)
                        if st.button("💰 سداد السلف بالكامل", type="primary", key=f"madv_settle_all_{madv_emp.get('id')}", use_container_width=False):
                            for a_all in emp_madv_list:
                                rem_all_i = round_half_up_2(float(a_all.get("remaining_amount") or 0))
                                pm_all = _load_pm_dict_local(a_all)
                                pm_all[cur_cycle_ym] = round_half_up_2(float(pm_all.get(cur_cycle_ym) or 0) + rem_all_i)
                                upd_all: Dict[str, Any] = {
                                    "remaining_amount": 0.0,
                                    "monthly_installment": 0.0,
                                    "last_installment_amount": 0.0,
                                    "status": "settled",
                                    "paid_by_month": pm_all,
                                }
                                try:
                                    update_record("advances", a_all["id"], upd_all)
                                except Exception:
                                    upd_all.pop("paid_by_month", None)
                                    update_record("advances", a_all["id"], upd_all)
                            write_audit_log(
                                "advances",
                                "settle_all_advances_cash",
                                "سداد",
                                f"سداد كامل السلف المتبقية ({total_rem_all_madv:,.2f} ج) للموظف {madv_emp.get('name_ar')}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.session_state.pop("gm_madv_defer_open_ym", None)
                            st.success(f"✅ تم سداد كامل السلف المتبقية ({total_rem_all_madv:,.2f} ج) وإزالتها من الشاشة وتتبع السلف والمرتب.")
                            st.rerun()
                        st.markdown("</div>", unsafe_allow_html=True)

                    # لوحة "ترحيل السلفة" عند الضغط على زر ترحيل قصاد أي شهر
                    defer_open_ym = str(st.session_state.get("gm_madv_defer_open_ym") or "").strip()[:7]
                    if defer_open_ym and defer_open_ym in monthly_slots_agg:
                        last_m_now = sorted_ym_keys[-1]
                        default_dest_m = _add_months_ym(last_m_now, 1)
                        st.markdown('<div class="madv-defer-panel">', unsafe_allow_html=True)
                        st.markdown(f'<div class="pr-adv-sec-bold">⏭️ ترحيل سلفة شهر ({defer_open_ym})</div>', unsafe_allow_html=True)
                        d_c1, d_c2, d_c3 = st.columns([2.0, 1.2, 1.0])
                        with d_c1:
                            st.markdown('<div class="pr-adv-lbl-center">الشهر المرحّل إليه</div>', unsafe_allow_html=True)
                            dest_ym_inp = st.text_input(
                                "الشهر المرحّل إليه",
                                value=default_dest_m,
                                key=f"gm_madv_defer_dest_{madv_emp.get('id')}_{defer_open_ym}",
                                label_visibility="collapsed",
                            )
                        with d_c2:
                            st.write("")
                            st.write("")
                            if st.button("✅ تأكيد الترحيل", type="primary", key="gm_madv_confirm_defer_row_btn", use_container_width=True):
                                dst_clean = str(dest_ym_inp or default_dest_m).strip()[:7]
                                if len(dst_clean) != 7 or "-" not in dst_clean:
                                    st.error("❌ يرجى إدخال الشهر المرحّل إليه بصيغة صحيحة (YYYY-MM).")
                                else:
                                    for ent in monthly_slots_agg[defer_open_ym]["entries"]:
                                        a_o = ent["adv"]
                                        def_list = _load_def_list_local(a_o)
                                        if defer_open_ym not in def_list:
                                            def_list.append(defer_open_ym)
                                        def_pairs = _load_def_pairs_local(a_o)
                                        def_pairs = [p for p in def_pairs if str(p.get("from") or "")[:7] != defer_open_ym]
                                        def_pairs.append({"from": defer_open_ym, "to": dst_clean})
                                        upd_d: Dict[str, Any] = {
                                            "deferred_months": def_list,
                                            "deferrals": def_pairs,
                                        }
                                        cur_start_o = str(a_o.get("start_payroll_month") or "")[:7]
                                        cur_cnt_o = max(1, int(a_o.get("installments_count") or 1))
                                        if cur_start_o == defer_open_ym and cur_cnt_o == 1:
                                            upd_d["start_payroll_month"] = dst_clean
                                        try:
                                            update_record("advances", a_o["id"], upd_d)
                                        except Exception:
                                            upd_d.pop("deferrals", None)
                                            update_record("advances", a_o["id"], upd_d)
                                        write_audit_log(
                                            "advances",
                                            "defer_advance_month",
                                            "ترحيل",
                                            f"ترحيل سلفة شهر {defer_open_ym} إلى شهر {dst_clean} للموظف {madv_emp.get('name_ar')} | META::{_madv_json.dumps({'advance_id': str(a_o['id']), 'from': defer_open_ym, 'to': dst_clean}, ensure_ascii=False)}",
                                            by_name=current_user.get("name_ar", ""),
                                            by_user_id=user_id,
                                        )
                                    st.session_state.pop("gm_madv_defer_open_ym", None)
                                    st.success(f"✅ تم ترحيل سلفة شهر ({defer_open_ym}) إلى شهر ({dst_clean}) بنجاح.")
                                    st.rerun()
                        with d_c3:
                            st.write("")
                            st.write("")
                            if st.button("✖️ إلغاء", key="gm_madv_cancel_defer_row_btn", use_container_width=True):
                                st.session_state.pop("gm_madv_defer_open_ym", None)
                                st.rerun()
                        st.markdown("</div>", unsafe_allow_html=True)


def render_penalties_rewards_advances(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
) -> None:
    render_penalties_rewards_module(current_user, employees, penalties_rewards)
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
    advances = _hydrate_advances_from_audit_log(advances)
    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id"))
    my_ids = _emp_identifiers(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    all_leaves = leave_requests or []
    non_pay_holiday_map = _get_non_payroll_holiday_map(official_holidays)

    emp_by_no = {str(e.get("employee_no") or "").strip(): e for e in employees if e.get("employee_no")}
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    eff_org_att = get_effective_org_state(org_settings)
    grace_late = int(eff_org_att.get("grace_late_minutes") if eff_org_att.get("grace_late_minutes") is not None else 15)
    grace_early = int(eff_org_att.get("grace_early_minutes") if eff_org_att.get("grace_early_minutes") is not None else 5)
    ot_requires_approval = bool(eff_org_att.get("overtime_requires_approval", True))

    raw_p_att = _parse_raw_permissions(current_user)
    if user_role in ("general_manager", "vice_chairman"):
        show_att_sheet = _perm_bool(raw_p_att, "sub_att_sheet", True)
        can_upload_att = _perm_bool(raw_p_att, "sub_att_upload", True)
        can_view_ot_log = (user_role == "general_manager") and _perm_bool(raw_p_att, "sub_att_ot", False)
        show_pay_my = _perm_bool(raw_p_att, "sub_pay_my", True)
        can_view_all_payroll_sheet = _perm_bool(raw_p_att, "sub_pay_all", user_role == "general_manager")
    else:
        show_att_sheet = _perm_bool(raw_p_att, "sub_att_sheet", True)
        can_upload_att = _perm_bool(raw_p_att, "sub_att_upload", user_role in ("hr", "manager") or bool(perms.get("manage_payroll")))
        can_view_ot_log = False
        show_pay_my = _perm_bool(raw_p_att, "sub_pay_my", True)
        can_view_all_payroll_sheet = _perm_bool(raw_p_att, "sub_pay_all", user_role in ("hr", "chairman"))

    import json as _att_json_m
    _man_review_draft_file = "/tmp/osama_lab_man_att_review_draft.json"
    _review_draft_map: Dict[str, Dict[str, Any]] = {}
    try:
        if os.path.exists(_man_review_draft_file):
            with open(_man_review_draft_file, "r", encoding="utf-8") as _fn_r:
                _loaded_n = _att_json_m.load(_fn_r)
                if isinstance(_loaded_n, dict):
                    _review_draft_map = _loaded_n
    except Exception:
        _review_draft_map = {}

    if not isinstance(st.session_state.get("man_att_review_draft"), dict):
        st.session_state["man_att_review_draft"] = dict(_review_draft_map)
    else:
        for _ck_s, _cv_s in _review_draft_map.items():
            if isinstance(_cv_s, dict) and _ck_s not in st.session_state["man_att_review_draft"]:
                st.session_state["man_att_review_draft"][_ck_s] = dict(_cv_s)

    _live_review_map: Dict[str, Dict[str, Any]] = st.session_state["man_att_review_draft"]

    # Official attendance_logs map (only contains records that were finalized via "حفظ بصمات الشهر اليدوية")
    att_by_emp_date: Dict[tuple, Dict[str, Any]] = {}
    for rec in attendance_logs:
        eid_k = str(rec.get("employee_id") or "")
        dt_k = str(rec.get("work_date") or "")[:10]
        if eid_k and dt_k:
            att_by_emp_date[(eid_k, dt_k)] = dict(rec)

    tab_defs: List[Tuple[str, str]] = []
    if show_att_sheet:
        tab_defs.append(("sheet", "📋 شيت البصمة"))
    if can_upload_att:
        tab_defs.append(("upload", "📥 رفع البصمة"))
    if can_view_ot_log:
        tab_defs.append(("ot", "🕒 سجل الوقت الإضافي"))
    if show_pay_my:
        tab_defs.append(("my_pay", "💵 شيت المرتب"))
    if can_view_all_payroll_sheet:
        tab_defs.append(("all_pay", "📊 شيت المرتبات"))
    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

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

    with st.container(key="subtabs_pill_att_pay"):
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
            "الملاحظات",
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
            note_disp = str(rec.get("notes") or rec.get("note") or "").strip() or "—"

            row_vals = [
                d_disp,
                day_state,
                cin_disp,
                cout_disp,
                str(bd["late_in"]),
                str(bd["early_in"]),
                str(bd["early_out"]),
                str(bd["overtime_out"]),
                note_disp,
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

        if user_role == "manager":
            upload_scope_emps = _get_subordinate_employees(current_user, employees)
        else:
            upload_scope_emps = [e for e in employees if (e.get("status") or "active") == "active"]
        upload_scope_emp_ids = set()
        for _ue in upload_scope_emps:
            upload_scope_emp_ids.update(_emp_identifiers(_ue))

        st.markdown(
            """
            <style>
                [class*="st-key-att_mode_pill_"] {
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 6px auto 16px auto !important;
                    padding: 5px 10px !important;
                    background-color: #f8fafc !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 12px !important;
                    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05) !important;
                }
                [class*="st-key-att_mode_pill_"] [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    flex-wrap: wrap !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    width: fit-content !important;
                    margin: 0 auto !important;
                }
                [class*="st-key-att_mode_pill_"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                [class*="st-key-att_mode_pill_"] .stButton {
                    width: auto !important;
                    margin: 0 !important;
                }
                [class*="st-key-att_mode_pill_"] .stButton > button {
                    width: auto !important;
                    min-height: 36px !important;
                    padding: 0.3rem 0.9rem !important;
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                    margin: 0 !important;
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

        if st.session_state.get("att_sub_mode_btn") not in ("upload_excel", "review_att"):
            st.session_state["att_sub_mode_btn"] = "upload_excel"

        with st.container(key="att_mode_pill_box"):
            m_col1, m_col2 = st.columns(2)
            with m_col1:
                if st.button(
                    "📥 رفع البصمة",
                    key="att_mode_btn_upload_excel",
                    type="primary" if st.session_state["att_sub_mode_btn"] == "upload_excel" else "secondary",
                ):
                    st.session_state["att_sub_mode_btn"] = "upload_excel"
                    st.rerun()
            with m_col2:
                if st.button(
                    "📝 مراجعة البصمة",
                    key="att_mode_btn_review_att",
                    type="primary" if st.session_state["att_sub_mode_btn"] == "review_att" else "secondary",
                ):
                    st.session_state["att_sub_mode_btn"] = "review_att"
                    st.rerun()

        att_mode = st.session_state["att_sub_mode_btn"]

        if st.session_state.get("att_upload_flash_msg"):
            st.success(st.session_state.pop("att_upload_flash_msg"))

        if att_mode == "upload_excel":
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

                st.write("")
                _, mid_up_btn_col, _ = st.columns([1.6, 1.8, 1.6])
                with mid_up_btn_col:
                    do_stage_upload = st.button("📥 رفع البصمة", type="primary", key="save_uploaded_att_btn", use_container_width=True)

                if do_stage_upload:
                    def _clean_emp_no_key(raw_eno_val: Any) -> str:
                        txt_e = str(raw_eno_val or "").strip()
                        if txt_e.endswith(".0"):
                            txt_e = txt_e[:-2]
                        return txt_e.strip()

                    emp_lookup_clean: Dict[str, Dict[str, Any]] = {}
                    for _e_it in upload_scope_emps:
                        _raw_n = _clean_emp_no_key(_e_it.get("employee_no"))
                        if _raw_n:
                            emp_lookup_clean[_raw_n] = _e_it
                            emp_lookup_clean[_raw_n.lstrip("0") or "0"] = _e_it

                    blocked_upload_dates: List[str] = []
                    unauthorized_emp_nos: List[str] = []
                    staged_entries: List[Dict[str, Any]] = []
                    first_emp_label_detected: Optional[str] = None
                    first_ym_detected: Optional[str] = None

                    for _, r in df_att.iterrows():
                        eno_c = _clean_emp_no_key(r.get("employee_no"))
                        emp = emp_lookup_clean.get(eno_c) or emp_lookup_clean.get(eno_c.lstrip("0") or "0")
                        w_dt = parse_date_safe(r.get("work_date"))
                        if not w_dt:
                            continue
                        if not emp:
                            if eno_c and user_role == "manager":
                                unauthorized_emp_nos.append(eno_c)
                            continue

                        emp_lv_map = _get_leave_map_for_employee(emp, all_leaves)
                        if w_dt.weekday() == 4 or w_dt.isoformat() in emp_lv_map or w_dt.isoformat() in non_pay_holiday_map:
                            blocked_upload_dates.append(f"{eno_c} ({w_dt.strftime('%d/%m/%Y')})")
                            continue

                        s_start = str(emp.get("work_start_time") or "09:00:00")
                        s_end = str(emp.get("work_end_time") or "17:00:00")
                        cin_norm = _normalize_time_text(r.get("check_in"))
                        cout_norm = _normalize_time_text(r.get("check_out"))
                        note_from_xl = str(r.get("notes") or r.get("note") or r.get("ملاحظات") or "").strip()
                        if note_from_xl.lower() in ("nan", "none"):
                            note_from_xl = ""

                        eval_res = evaluate_attendance_record(
                            cin_norm or "",
                            cout_norm or "",
                            s_start,
                            s_end,
                            grace_late_minutes=grace_late,
                            grace_early_minutes=grace_early,
                            is_leave_day=False,
                            employee=emp,
                            overtime_requires_approval=ot_requires_approval,
                        )
                        staged_entries.append({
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
                            "notes": note_from_xl,
                        })
                        if first_emp_label_detected is None and (emp.get("status") or "active") == "active":
                            first_emp_label_detected = f"{emp.get('name_ar')} (#{emp.get('employee_no')})"
                        if first_ym_detected is None:
                            first_ym_detected = get_payroll_cycle_key_for_date(w_dt)

                    if unauthorized_emp_nos:
                        uniq_unauth = sorted(set(unauthorized_emp_nos))
                        st.error(
                            f"🚫 غير مسموح برفع بصمة لموظفين خارج فريقك؛ الأرقام التالية لا تتبعك: {', '.join(uniq_unauth)}."
                        )
                    elif blocked_upload_dates:
                        st.error(
                            f"🚫 ممنوع تسجيل بصمة في أيام الجمعة أو الإجازات؛ تم إيقاف الرفع لوجود: {', '.join(blocked_upload_dates)}. يرجى حذف هذه الأيام من الملف ثم إعادة المحاولة."
                        )
                    elif not staged_entries:
                        st.warning("لم يتم العثور على سجلات صالحة مطابقة لأرقام الموظفين التابعين لك في الملف.")
                    else:
                        _draft_store_xl = st.session_state.setdefault("man_att_review_draft", {})
                        _f_xl = {}
                        try:
                            if os.path.exists(_man_review_draft_file):
                                with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_xl:
                                    _f_xl = _att_json_m.load(_fr_xl) or {}
                        except Exception:
                            _f_xl = {}

                        for st_rec in staged_entries:
                            _k_xl = f"{st_rec['employee_id']}_{st_rec['work_date']}"
                            _prev_existing = _draft_store_xl.get(_k_xl) or _f_xl.get(_k_xl) or {}
                            if not st_rec.get("notes") and str(_prev_existing.get("notes") or "").strip():
                                st_rec["notes"] = str(_prev_existing.get("notes") or "").strip()
                            _draft_store_xl[_k_xl] = dict(st_rec)
                            _f_xl[_k_xl] = dict(st_rec)

                        try:
                            with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_xl:
                                _att_json_m.dump(_f_xl, _fw_xl, ensure_ascii=False)
                        except Exception:
                            pass

                        # Clear any old widget values for man_cin_/man_cout_/man_note_ so review screen loads fresh staged values
                        for _old_wk in [k for k in list(st.session_state.keys()) if str(k).startswith(("man_cin_", "man_cout_", "man_note_"))]:
                            st.session_state.pop(_old_wk, None)

                        if first_ym_detected:
                            st.session_state["man_att_ym"] = first_ym_detected
                        if first_emp_label_detected:
                            st.session_state["man_att_emp_sel"] = first_emp_label_detected

                        st.session_state["att_sub_mode_btn"] = "review_att"
                        st.session_state["att_upload_flash_msg"] = (
                            f"✅ تم رفع {len(staged_entries)} سجل بصمة بنجاح إلى شاشة «مراجعة البصمة» للمراجعة والتعديل قبل الحفظ للموظفين."
                        )
                        st.rerun()

        else:
            mc1, mc2 = st.columns(2)
            with mc1:
                st.markdown('<div class="att-lbl-bold-center">الشهر</div>', unsafe_allow_html=True)
                man_ym = st.text_input("الشهر", value=cur_cycle_ym, key="man_att_ym", label_visibility="collapsed")
            with mc2:
                st.markdown('<div class="att-lbl-bold-center">اسم الموظف</div>', unsafe_allow_html=True)
                active_emp_list = list(upload_scope_emps)
                if not active_emp_list:
                    st.info("لا يوجد موظفون تابعون لك حالياً لمراجعة بصمتهم.")
                    st.stop()
                man_emp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in active_emp_list}
                sel_man_emp_lbl = st.selectbox("اسم الموظف", list(man_emp_map.keys()), key="man_att_emp_sel", label_visibility="collapsed")

            man_emp = man_emp_map[sel_man_emp_lbl]
            man_emp_id = str(man_emp["id"])
            man_emp_all_ids = _emp_identifiers(man_emp)
            man_days = _get_cycle_dates_for_month(man_ym)
            man_leave_map = _get_leave_map_for_employee(man_emp, all_leaves)

            s_start = str(man_emp.get("work_start_time") or "09:00:00")
            s_end = str(man_emp.get("work_end_time") or "17:00:00")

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

                _draft_key = f"{man_emp_id}_{d_iso}"
                _draft_rec = _live_review_map.get(_draft_key)

                existing_rec: Dict[str, Any] = {}
                for cid in man_emp_all_ids:
                    if (cid, d_iso) in att_by_emp_date:
                        existing_rec = att_by_emp_date[(cid, d_iso)]
                        break

                if isinstance(_draft_rec, dict):
                    has_rec = bool(_draft_rec.get("check_in") or _draft_rec.get("check_out"))
                    bd = _compute_attendance_breakdown(_draft_rec, man_emp, grace_late, grace_early) if has_rec else {
                        "late_in": 0,
                        "early_in": 0,
                        "early_out": 0,
                        "overtime_out": 0,
                    }
                    cin_clean = "" if d_disp in blocked_reason_by_disp else str(_draft_rec.get("check_in") or "")[:5]
                    cout_clean = "" if d_disp in blocked_reason_by_disp else str(_draft_rec.get("check_out") or "")[:5]
                    note_clean = str(_draft_rec.get("notes") or "").strip()
                else:
                    has_rec = bool(existing_rec.get("check_in") or existing_rec.get("check_out"))
                    bd = _compute_attendance_breakdown(existing_rec, man_emp, grace_late, grace_early) if has_rec else {
                        "late_in": 0,
                        "early_in": 0,
                        "early_out": 0,
                        "overtime_out": 0,
                    }
                    cin_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_in") or "")[:5]
                    cout_clean = "" if d_disp in blocked_reason_by_disp else str(existing_rec.get("check_out") or "")[:5]
                    note_clean = str(existing_rec.get("notes") or existing_rec.get("note") or "").strip()

                if is_fri:
                    status_col = "جمعة"
                elif non_pay_hol_txt:
                    status_col = non_pay_hol_txt
                elif lv_label:
                    status_col = lv_label
                else:
                    status_col = "—"

                if status_col == "جمعة" or status_col.startswith("إجازة رسمية"):
                    bg_c = "#fee2e2"
                    fg_c = "#991b1b"
                elif status_col.startswith("إجازة"):
                    bg_c = "#fef9c3"
                    fg_c = "#854d0e"
                else:
                    bg_c = "#ffffff"
                    fg_c = "#0f172a"

                man_rows_payload.append({
                    "date_disp": d_disp,
                    "status": status_col,
                    "cin": cin_clean,
                    "cout": cout_clean,
                    "late": int(bd["late_in"]),
                    "ein": int(bd["early_in"]),
                    "eout": int(bd["early_out"]),
                    "ot": int(bd["overtime_out"]),
                    "notes": note_clean,
                    "blocked": d_disp in blocked_reason_by_disp,
                    "bg": bg_c,
                    "fg": fg_c,
                })

            st.markdown(
                """
                <style>
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell),
                    [data-testid="stHorizontalBlock"]:has(.man-grid-hdr) {
                        display: flex !important;
                        align-items: center !important;
                        gap: 6px !important;
                        margin-bottom: 6px !important;
                    }
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"],
                    [data-testid="stHorizontalBlock"]:has(.man-grid-hdr) > div[data-testid="stColumn"] {
                        display: flex !important;
                        align-items: center !important;
                        justify-content: center !important;
                        padding: 0 !important;
                        margin: 0 !important;
                    }
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"] > div,
                    [data-testid="stHorizontalBlock"]:has(.man-grid-cell) > div[data-testid="stColumn"] > div > div {
                        width: 100% !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-hdr {
                        background: #dbeafe;
                        color: #0f172a;
                        font-weight: 800;
                        font-size: 13px;
                        padding: 0 4px;
                        border: 1px solid #cbd5e1;
                        border-radius: 6px;
                        text-align: center !important;
                        justify-content: center !important;
                        display: flex !important;
                        align-items: center !important;
                        height: 36px !important;
                        min-height: 36px !important;
                        width: 100% !important;
                        white-space: nowrap;
                    }
                    .man-grid-cell {
                        padding: 0 4px;
                        border-bottom: 1px solid #e2e8f0;
                        border-radius: 6px;
                        font-size: 13px;
                        font-weight: 800;
                        text-align: center !important;
                        justify-content: center !important;
                        display: flex !important;
                        align-items: center !important;
                        height: 34px !important;
                        min-height: 34px !important;
                        width: 100% !important;
                        white-space: nowrap;
                    }
                    .man-grid-time-wrap {
                        width: 100% !important;
                        display: flex !important;
                        align-items: center !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-time-wrap [data-testid="stTextInput"] {
                        width: 100% !important;
                        margin: 0 !important;
                        padding: 0 !important;
                    }
                    .man-grid-time-wrap [data-testid="stTextInput"] > div,
                    .man-grid-time-wrap [data-baseweb="input"] {
                        min-height: 34px !important;
                        height: 34px !important;
                        margin: 0 !important;
                    }
                    .man-grid-time-wrap input {
                        padding: 0 0.35rem !important;
                        min-height: 34px !important;
                        height: 34px !important;
                        line-height: 34px !important;
                        font-size: 13px !important;
                        font-weight: 800 !important;
                        text-align: center !important;
                    }
                </style>
                """,
                unsafe_allow_html=True,
            )

            # In RTL layout, index 0 is rightmost and index 8 is leftmost (next to إضافي الحضور والانصراف)
            man_col_weights = [1.2, 1.4, 1.15, 1.15, 0.85, 0.85, 0.85, 1.25, 1.7]
            man_hdr_cols = st.columns(man_col_weights)
            man_hdr_titles = [
                "التاريخ",
                "الحالة / الإجازة",
                "دخول",
                "انصراف",
                "تأخير دخول",
                "إضافي دخول",
                "انصراف مبكر",
                "إضافي الحضور والانصراف",
                "ملاحظات",
            ]
            for mhc, mhtitle in zip(man_hdr_cols, man_hdr_titles):
                mhc.markdown(f"<div class='man-grid-hdr'>{mhtitle}</div>", unsafe_allow_html=True)

            if isinstance(st.session_state.get("pending_man_att_push"), dict):
                for _wk, _wv in st.session_state.pop("pending_man_att_push").items():
                    st.session_state[_wk] = _wv

            def _persist_man_review_row(_idx: int, _d_iso: str, _d_disp: str) -> None:
                _c_now = str(st.session_state.get(f"man_cin_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _o_now = str(st.session_state.get(f"man_cout_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _n_now = str(st.session_state.get(f"man_note_{man_emp_id}_{man_ym}_{_idx}") or "").strip()
                _draft_store = st.session_state.setdefault("man_att_review_draft", {})
                _key_full = f"{man_emp_id}_{_d_iso}"
                _c_norm = _normalize_time_text(_c_now) if _c_now else None
                _o_norm = _normalize_time_text(_o_now) if _o_now else None
                _ev_now = evaluate_attendance_record(
                    _c_norm or "",
                    _o_norm or "",
                    s_start,
                    s_end,
                    grace_late_minutes=grace_late,
                    grace_early_minutes=grace_early,
                    is_leave_day=False,
                    employee=man_emp,
                    overtime_requires_approval=ot_requires_approval,
                )
                _entry_draft = {
                    "employee_id": man_emp["id"],
                    "work_date": _d_iso,
                    "check_in": _c_norm or _c_now,
                    "check_out": _o_norm or _o_now,
                    "scheduled_start": s_start,
                    "scheduled_end": s_end,
                    "late_minutes": _ev_now["late_minutes"],
                    "early_leave_minutes": _ev_now["early_leave_minutes"],
                    "overtime_minutes": _ev_now["overtime_minutes"],
                    "overtime_status": _ev_now["overtime_status"],
                    "notes": _n_now,
                }
                _draft_store[_key_full] = _entry_draft
                try:
                    _f_all = {}
                    if os.path.exists(_man_review_draft_file):
                        with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_e:
                            _f_all = _att_json_m.load(_fr_e) or {}
                    _f_all[_key_full] = _entry_draft
                    with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_e:
                        _att_json_m.dump(_f_all, _fw_e, ensure_ascii=False)
                except Exception:
                    pass

            edited_inputs_by_disp: Dict[str, Tuple[str, str, str]] = {}
            for idx_mr, r_p in enumerate(man_rows_payload):
                d_disp_k = r_p["date_disp"]
                d_iso_k = disp_to_date_obj[d_disp_k].isoformat()
                row_style_str = f"background-color:{r_p['bg']}; color:{r_p['fg']}; text-align:center !important;"
                r_cols_ui = st.columns(man_col_weights)

                r_cols_ui[0].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{d_disp_k}</div>", unsafe_allow_html=True)
                r_cols_ui[1].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{r_p['status']}</div>", unsafe_allow_html=True)

                cin_widget_key = f"man_cin_{man_emp_id}_{man_ym}_{idx_mr}"
                cout_widget_key = f"man_cout_{man_emp_id}_{man_ym}_{idx_mr}"
                note_widget_key = f"man_note_{man_emp_id}_{man_ym}_{idx_mr}"

                if r_p["blocked"]:
                    r_cols_ui[2].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>—</div>", unsafe_allow_html=True)
                    r_cols_ui[3].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>—</div>", unsafe_allow_html=True)
                    cur_late_disp = r_p["late"]
                    cur_ein_disp = r_p["ein"]
                    cur_eout_disp = r_p["eout"]
                    cur_ot_disp = r_p["ot"]
                    c_txt_now = ""
                    o_txt_now = ""
                else:
                    with r_cols_ui[2]:
                        st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                        v_cin = st.text_input(
                            f"دخول {d_disp_k}",
                            value=r_p["cin"],
                            placeholder="09:00",
                            key=cin_widget_key,
                            on_change=_persist_man_review_row,
                            kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                            label_visibility="collapsed",
                        )
                        st.markdown("</div>", unsafe_allow_html=True)
                    with r_cols_ui[3]:
                        st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                        v_cout = st.text_input(
                            f"انصراف {d_disp_k}",
                            value=r_p["cout"],
                            placeholder="17:00",
                            key=cout_widget_key,
                            on_change=_persist_man_review_row,
                            kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                            label_visibility="collapsed",
                        )
                        st.markdown("</div>", unsafe_allow_html=True)
                    c_txt_now = str(v_cin or "").strip()
                    o_txt_now = str(v_cout or "").strip()

                    c_norm_prev = _normalize_time_text(c_txt_now) if c_txt_now else None
                    o_norm_prev = _normalize_time_text(o_txt_now) if o_txt_now else None
                    if c_norm_prev or o_norm_prev:
                        bd_prev = _compute_attendance_breakdown(
                            {"check_in": c_norm_prev, "check_out": o_norm_prev, "scheduled_start": s_start, "scheduled_end": s_end},
                            man_emp,
                            grace_late,
                            grace_early,
                        )
                        cur_late_disp = int(bd_prev["late_in"])
                        cur_ein_disp = int(bd_prev["early_in"])
                        cur_eout_disp = int(bd_prev["early_out"])
                        cur_ot_disp = int(bd_prev["overtime_out"])
                    else:
                        cur_late_disp = 0
                        cur_ein_disp = 0
                        cur_eout_disp = 0
                        cur_ot_disp = 0

                r_cols_ui[4].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_late_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[5].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_ein_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[6].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_eout_disp}</div>", unsafe_allow_html=True)
                r_cols_ui[7].markdown(f"<div class='man-grid-cell' style='{row_style_str}'>{cur_ot_disp}</div>", unsafe_allow_html=True)

                with r_cols_ui[8]:
                    st.markdown('<div class="man-grid-time-wrap">', unsafe_allow_html=True)
                    v_note = st.text_input(
                        f"ملاحظات {d_disp_k}",
                        value=r_p["notes"],
                        placeholder="ملاحظات...",
                        key=note_widget_key,
                        on_change=_persist_man_review_row,
                        kwargs={"_idx": idx_mr, "_d_iso": d_iso_k, "_d_disp": d_disp_k},
                        label_visibility="collapsed",
                    )
                    st.markdown("</div>", unsafe_allow_html=True)
                n_txt_now = str(v_note or "").strip()
                edited_inputs_by_disp[d_disp_k] = (c_txt_now, o_txt_now, n_txt_now)

            components.html(
                """
                <script>
                (function() {
                    const doc = window.parent.document;
                    function applyRedHighlightsAndCenter() {
                        const manCells = doc.querySelectorAll('.man-grid-cell');
                        manCells.forEach(mc => {
                            mc.style.setProperty('text-align', 'center', 'important');
                            mc.style.setProperty('justify-content', 'center', 'important');
                            const txt = (mc.innerText || '').trim();
                            if (txt === 'جمعة' || txt.startsWith('إجازة')) {
                                mc.style.setProperty('background-color', '#fecaca', 'important');
                                mc.style.setProperty('color', '#991b1b', 'important');
                            }
                        });
                    }
                    applyRedHighlightsAndCenter();
                    setTimeout(applyRedHighlightsAndCenter, 120);
                    setTimeout(applyRedHighlightsAndCenter, 400);
                })();
                </script>
                """,
                height=0,
            )

            st.write("")
            _, mid_save_man_col, _ = st.columns([1.5, 2.0, 1.5])
            with mid_save_man_col:
                save_man_clicked = st.button("💾 حفظ البصمات للموظفين", type="primary", key="save_manual_att_btn", use_container_width=True)

            if save_man_clicked:
                rows_to_process = []
                for r_p in man_rows_payload:
                    d_k = r_p["date_disp"]
                    c_val, o_val, n_val = edited_inputs_by_disp.get(d_k, (r_p["cin"], r_p["cout"], r_p["notes"]))
                    rows_to_process.append({
                        "date_disp": d_k,
                        "cin": c_val,
                        "cout": o_val,
                        "notes": n_val,
                        "blocked": r_p["blocked"],
                        "status": r_p["status"],
                    })

                blocked_hits: List[str] = []
                invalid_hits: List[str] = []
                valid_to_save: List[Dict[str, Any]] = []

                for row_item in rows_to_process:
                    d_disp = str(row_item.get("date_disp") or "").strip()
                    raw_cin = str(row_item.get("cin") or "").strip()
                    raw_cout = str(row_item.get("cout") or "").strip()
                    raw_note = str(row_item.get("notes") or "").strip()
                    if not raw_cin and not raw_cout and not raw_note:
                        continue

                    if d_disp in blocked_reason_by_disp and (raw_cin or raw_cout):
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
                        overtime_requires_approval=ot_requires_approval,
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
                        "notes": raw_note,
                    })

                if blocked_hits:
                    st.error(
                        f"🚫 ممنوع تسجيل بصمة في الأيام التالية وتم إيقاف الحفظ بالكامل ولم يسمع شيء في الشيتات: "
                        f"{' | '.join(blocked_hits)} — "
                        f"يرجى مسح القيم المدخلة/الملصوقة في هذه الأيام ثم الضغط على حفظ البصمات للموظفين."
                    )
                elif invalid_hits:
                    st.error(
                        f"⚠️ صيغة وقت غير صحيحة وتم إيقاف الحفظ في التواريخ: {', '.join(invalid_hits)} — يرجى الكتابة بصيغة HH:MM مثل 09:00 و 17:00."
                    )
                else:
                    _draft_store_after = st.session_state.setdefault("man_att_review_draft", {})
                    _f_after = {}
                    try:
                        if os.path.exists(_man_review_draft_file):
                            with open(_man_review_draft_file, "r", encoding="utf-8") as _fr_s:
                                _f_after = _att_json_m.load(_fr_s) or {}
                    except Exception:
                        _f_after = {}

                    # Also commit any other staged draft rows across all employees so "حفظ البصمات للموظفين" publishes everything reviewed
                    other_draft_payloads: List[Dict[str, Any]] = []
                    current_emp_saved_keys = {f"{p['employee_id']}_{p['work_date']}" for p in valid_to_save}
                    combined_draft_all = {**_f_after, **_draft_store_after}
                    for _dk_all, _dv_all in combined_draft_all.items():
                        if _dk_all in current_emp_saved_keys or not isinstance(_dv_all, dict):
                            continue
                        if user_role == "manager" and str(_dv_all.get("employee_id") or "") not in upload_scope_emp_ids:
                            continue
                        _c_o = _normalize_time_text(_dv_all.get("check_in"))
                        _o_o = _normalize_time_text(_dv_all.get("check_out"))
                        _n_o = str(_dv_all.get("notes") or "").strip()
                        if not _c_o and not _o_o and not _n_o:
                            continue
                        _emp_o_id = _dv_all.get("employee_id")
                        _wd_o = str(_dv_all.get("work_date") or "")[:10]
                        if _emp_o_id and _wd_o:
                            other_draft_payloads.append({
                                "employee_id": _emp_o_id,
                                "work_date": _wd_o,
                                "check_in": _c_o,
                                "check_out": _o_o,
                                "scheduled_start": _dv_all.get("scheduled_start") or "09:00:00",
                                "scheduled_end": _dv_all.get("scheduled_end") or "17:00:00",
                                "late_minutes": int(_dv_all.get("late_minutes") or 0),
                                "early_leave_minutes": int(_dv_all.get("early_leave_minutes") or 0),
                                "overtime_minutes": int(_dv_all.get("overtime_minutes") or 0),
                                "overtime_status": _dv_all.get("overtime_status") or "none",
                                "notes": _n_o,
                            })

                    all_final_payloads = valid_to_save + other_draft_payloads
                    for rec_payload in all_final_payloads:
                        _k_sv = f"{rec_payload['employee_id']}_{rec_payload['work_date']}"
                        upsert_record(
                            "attendance_logs",
                            rec_payload,
                            on_conflict="employee_id,work_date",
                        )
                        _draft_store_after.pop(_k_sv, None)
                        _f_after.pop(_k_sv, None)
                    try:
                        with open(_man_review_draft_file, "w", encoding="utf-8") as _fw_s:
                            _att_json_m.dump(_f_after, _fw_s, ensure_ascii=False)
                    except Exception:
                        pass

                    if all_final_payloads:
                        write_audit_log(
                            "attendance_logs",
                            "manual_attendance",
                            "تعديل",
                            f"اعتماد وحفظ {len(all_final_payloads)} سجل بصمة للموظفين لشهر {man_ym}",
                            by_name=current_user.get("name_ar", ""),
                            by_user_id=user_id,
                        )
                        st.success(f"✅ تم حفظ واعتماد {len(all_final_payloads)} سجل بصمة للموظفين بنجاح وتحديث شيت البصمة.")
                        st.rerun()
                    else:
                        st.info("لم يتم إدخال مواعيد جديدة لحفظها.")

    elif active_sub == "ot" and user_role == "general_manager" and can_view_ot_log:
        st.markdown('<div class="att-lbl-bold-center">🕒 سجل الوقت الإضافي التفصيلي (للمدير العام فقط)</div>', unsafe_allow_html=True)

        emp_by_any_ot: Dict[str, Dict[str, Any]] = {}
        for _eo in employees:
            for _kid in _emp_identifiers(_eo):
                emp_by_any_ot[_kid] = _eo

        ot_fc1, ot_fc2 = st.columns(2)
        with ot_fc1:
            st.markdown('<div class="att-lbl-bold-center">فلتر بالشهر الإداري</div>', unsafe_allow_html=True)
            ot_filter_ym = st.text_input("فلتر بالشهر الإداري", value=cur_cycle_ym, key="ot_f_ym", label_visibility="collapsed")
        with ot_fc2:
            st.markdown('<div class="att-lbl-bold-center">فلتر باسم الموظف</div>', unsafe_allow_html=True)
            ot_emp_opts = ["الكل"] + [
                f"{e.get('name_ar')} (#{e.get('employee_no')})"
                for e in employees
                if (e.get("status") or "active") == "active"
            ]
            sel_ot_emp = st.selectbox("فلتر باسم الموظف", ot_emp_opts, key="ot_f_emp", label_visibility="collapsed")

        ot_rows: List[Dict[str, Any]] = []
        ym_clean = ot_filter_ym.strip()[:7]
        total_ot_mins_all = 0
        total_ot_val_all = 0.0

        def _format_ot_hours_ar(mins_int: int) -> str:
            hrs_dec = round_half_up_2(mins_int / 60.0)
            h_part = mins_int // 60
            m_part = mins_int % 60
            if m_part == 0:
                return f"{hrs_dec:g} ساعة ({mins_int} د)"
            return f"{hrs_dec:g} ساعة ({h_part} س و {m_part} د)"

        sorted_att_logs = sorted(
            attendance_logs,
            key=lambda x: str(x.get("work_date") or ""),
        )

        for rec in sorted_att_logs:
            eid_ot_r = str(rec.get("employee_id") or "").strip()
            emp_o = emp_by_id.get(eid_ot_r) or emp_by_any_ot.get(eid_ot_r) or {}

            bd_ot = _compute_attendance_breakdown(rec, emp_o, grace_late, grace_early)
            ot_mins_val = int(bd_ot.get("overtime_out") or 0)
            if ot_mins_val <= 0:
                ot_mins_val = int(rec.get("overtime_minutes") or 0)
            if ot_mins_val <= 0:
                continue

            st_ot_r = str(rec.get("overtime_status") or "").strip().lower()
            if st_ot_r == "rejected":
                continue

            w_d = parse_date_safe(rec.get("work_date"))
            rec_cycle_ym = get_payroll_cycle_key_for_date(w_d) if w_d else str(rec.get("work_date") or "")[:7]
            if ym_clean and ym_clean.lower() not in ("الكل", "all") and rec_cycle_ym != ym_clean:
                continue

            emp_lbl = f"{emp_o.get('name_ar', '')} (#{emp_o.get('employee_no', '')})"
            if sel_ot_emp != "الكل" and emp_lbl != sel_ot_emp:
                continue

            base_sal_o = float(emp_o.get("base_salary") or 0)
            work_hrs_o = float(emp_o.get("work_hours") or 8.0)
            if work_hrs_o <= 0:
                work_hrs_o = 8.0
            day_rate_o = base_sal_o / 30.0 if base_sal_o > 0 else 0.0
            hour_rate_o = day_rate_o / work_hrs_o if day_rate_o > 0 else 0.0
            ot_money_val = round_half_up_2((ot_mins_val / 60.0) * hour_rate_o)

            total_ot_mins_all += ot_mins_val
            total_ot_val_all = round_half_up_2(total_ot_val_all + ot_money_val)

            sched_end_disp = str(rec.get("scheduled_end") or emp_o.get("work_end_time") or "")[:5] or "—"
            cout_disp = str(rec.get("check_out") or "")[:5] or "—"

            ot_rows.append({
                "الموظف": emp_o.get("name_ar") or "—",
                "الشهر": rec_cycle_ym,
                "التاريخ": w_d.strftime("%d/%m/%Y") if w_d else str(rec.get("work_date") or "")[:10],
                "من الساعة": sched_end_disp,
                "إلى الساعة": cout_disp,
                "عدد الساعات": _format_ot_hours_ar(ot_mins_val),
                "قيمة الإضافي (ج)": f"{ot_money_val:,.2f} ج",
            })

        if ot_rows:
            tot_hrs_summary = _format_ot_hours_ar(total_ot_mins_all)
            ot_rows.append({
                "الموظف": "الإجمالي",
                "الشهر": ym_clean if ym_clean else "—",
                "التاريخ": f"{len(ot_rows)} يوم",
                "من الساعة": "—",
                "إلى الساعة": "—",
                "عدد الساعات": tot_hrs_summary,
                "قيمة الإضافي (ج)": f"{total_ot_val_all:,.2f} ج",
            })
            _render_centered_html_table(
                ot_rows,
                ["الموظف", "الشهر", "التاريخ", "من الساعة", "إلى الساعة", "عدد الساعات", "قيمة الإضافي (ج)"],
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
            overtime_requires_approval=ot_requires_approval,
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
                overtime_requires_approval=ot_requires_approval,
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
            if st_a not in ("gm_approved", "approved"):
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
            if st_a not in ("gm_approved", "approved"):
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

    raw_p_adm = _parse_raw_permissions(current_user)
    if user_role not in ("general_manager", "chairman", "vice_chairman"):
        st.warning("هذا القسم مخصص للإدارة العليا فقط (المدير العام، رئيس مجلس الإدارة، نائب رئيس مجلس الإدارة).")
        return

    admin_tab_defs: List[Tuple[str, str]] = []
    if user_role in ("general_manager", "vice_chairman") or _perm_bool(raw_p_adm, "sub_admin_emp", True):
        admin_tab_defs.append(("emp", "👤 الموظفون"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_org", True):
        admin_tab_defs.append(("org", "🏢 الفروع"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_perms", True):
        admin_tab_defs.append(("perms", "🔐 الصلاحيات"))
    if user_role == "general_manager" or _perm_bool(raw_p_adm, "sub_admin_kpi_cfg", True):
        admin_tab_defs.append(("kpi_cfg", "🎯 KPIs"))
    if not admin_tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return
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
                hire_dt = st.date_input("تاريخ التعيين", value=date.today(), min_value=date(1980, 1, 1), max_value=date(2035, 12, 31), label_visibility="collapsed")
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
                        "permissions": build_default_permissions_for_role(role_val),
                        "status": "active",
                        "created_by": user_id,
                    }
                    clean_uname = "".join(str(uname_val or "").strip().lower().split())
                    if clean_uname:
                        new_emp_payload["permissions"]["_emp_username"] = clean_uname
                        new_emp_payload["username"] = clean_uname
                    try:
                        created_emp_res = insert_record("employees", new_emp_payload)
                    except Exception:
                        new_emp_payload.pop("username", None)
                        created_emp_res = insert_record("employees", new_emp_payload)
                    if clean_uname:
                        import json as _u_json
                        _u_map_path = "/tmp/osama_lab_usernames_map.json"
                        _u_map = {}
                        try:
                            if os.path.exists(_u_map_path):
                                with open(_u_map_path, "r", encoding="utf-8") as _fu:
                                    _u_map = _u_json.load(_fu) or {}
                        except Exception:
                            _u_map = {}
                        _created_id_str = str((created_emp_res or {}).get("id") or "").strip()
                        _eno_clean_s = eno.strip()
                        if _created_id_str:
                            _u_map[_created_id_str] = clean_uname
                        _u_map[f"eno_{_eno_clean_s}"] = clean_uname
                        try:
                            with open(_u_map_path, "w", encoding="utf-8") as _fw:
                                _u_json.dump(_u_map, _fw, ensure_ascii=False)
                        except Exception:
                            pass
                        try:
                            write_audit_log(
                                "employees",
                                "save_emp_username",
                                "حفظ_اسم_مستخدم",
                                f"eno_{_eno_clean_s}::{clean_uname}",
                                by_name=name_ar.strip(),
                                by_user_id=_created_id_str or user_id,
                            )
                            if _created_id_str:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"{_created_id_str}::{clean_uname}",
                                    by_name=name_ar.strip(),
                                    by_user_id=_created_id_str,
                                )
                        except Exception:
                            pass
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

            cur_role_code = str(target_e.get("role") or "employee").strip().lower()
            if cur_role_code not in role_code_keys:
                cur_role_code = "employee"
            def_role_idx = role_code_keys.index(cur_role_code)

            _raw_p_target = _parse_raw_permissions(target_e)
            locked_username_disp = (
                str(target_e.get("username") or "").strip()
                or str(_raw_p_target.get("_emp_username") or "").strip()
            )
            if not locked_username_disp:
                try:
                    import json as _u_json_ed
                    _u_map_p2 = "/tmp/osama_lab_usernames_map.json"
                    if os.path.exists(_u_map_p2):
                        with open(_u_map_p2, "r", encoding="utf-8") as _fe:
                            _um2 = _u_json_ed.load(_fe) or {}
                        locked_username_disp = str(
                            _um2.get(str(target_e.get("id") or ""))
                            or _um2.get(f"eno_{str(target_e.get('employee_no') or '').strip()}")
                            or ""
                        ).strip()
                except Exception:
                    pass
            if not locked_username_disp:
                try:
                    _al_ed_rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=1500)
                    _t_id_s = str(target_e.get("id") or "").strip()
                    _t_eno_s = str(target_e.get("employee_no") or "").strip()
                    for _al_ed in _al_ed_rows:
                        if isinstance(_al_ed, dict) and str(_al_ed.get("action") or "") == "save_emp_username":
                            _det_ed = str(_al_ed.get("details") or "")
                            if "::" in _det_ed:
                                _k_ed, _v_ed = _det_ed.split("::", 1)
                                if _k_ed.strip() in (_t_id_s, f"eno_{_t_eno_s}") and _v_ed.strip():
                                    locked_username_disp = _v_ed.strip()
                                    break
                except Exception:
                    pass
            if not locked_username_disp and str(target_e.get("employee_no") or "").strip().lstrip("0") == "1":
                locked_username_disp = "m.elnosary"

            dept_lbl_by_id = {str(v): k for k, v in dept_choices.items() if v is not None}
            dept_edit_opts = ["—"] + list(dept_choices.keys())
            cur_dept_lbl = dept_lbl_by_id.get(str(target_e.get("department_id") or ""), "—")
            def_dept_idx = dept_edit_opts.index(cur_dept_lbl) if cur_dept_lbl in dept_edit_opts else 0

            ref_lbl_by_id: Dict[str, str] = {"": "لا يوجد"}
            for r_lbl, r_id in emp_ref_choices.items():
                if r_id is not None:
                    ref_lbl_by_id[str(r_id)] = r_lbl
            ref_edit_opts = list(emp_ref_choices.keys())

            cur_sen_lbl = ref_lbl_by_id.get(str(target_e.get("senior_id") or "").strip(), "لا يوجد")
            def_sen_idx = ref_edit_opts.index(cur_sen_lbl) if cur_sen_lbl in ref_edit_opts else 0

            cur_mgr_lbl = ref_lbl_by_id.get(str(target_e.get("direct_manager_id") or "").strip(), "لا يوجد")
            def_mgr_idx = ref_edit_opts.index(cur_mgr_lbl) if cur_mgr_lbl in ref_edit_opts else 0

            with st.form(f"edit_emp_form_{target_e['id']}"):
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الاسم</div>', unsafe_allow_html=True)
                    new_name = st.text_input("الاسم", value=target_e.get("name_ar") or "", label_visibility="collapsed")
                with ec2:
                    st.markdown('<div class="emp-admin-lbl-bold-center">المسمى الوظيفي</div>', unsafe_allow_html=True)
                    new_title = st.selectbox("المسمى الوظيفي", jt_options_edit, index=def_jt_idx, label_visibility="collapsed")
                with ec3:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الدور الوظيفي</div>', unsafe_allow_html=True)
                    new_role = st.selectbox(
                        "الدور الوظيفي",
                        role_code_keys,
                        index=def_role_idx,
                        format_func=lambda r_k: role_ar_map.get(r_k, r_k),
                        label_visibility="collapsed",
                    )

                ec4, ec5, ec6 = st.columns(3)
                with ec4:
                    st.markdown('<div class="emp-admin-lbl-bold-center">تاريخ التعيين</div>', unsafe_allow_html=True)
                    new_hire = st.date_input("تاريخ التعيين", value=parse_date_safe(target_e.get("hire_date")) or date.today(), min_value=date(1980, 1, 1), max_value=date(2035, 12, 31), label_visibility="collapsed")
                with ec5:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الحالة</div>', unsafe_allow_html=True)
                    new_status = st.selectbox("الحالة", ["active", "inactive"], index=0 if (target_e.get("status") or "active") == "active" else 1, label_visibility="collapsed")
                with ec6:
                    st.markdown('<div class="emp-admin-lbl-bold-center">كلمة المرور / رمز الدخول</div>', unsafe_allow_html=True)
                    new_pin = st.text_input("كلمة المرور / رمز الدخول", value=str(target_e.get("pin_code") or ""), label_visibility="collapsed")

                ec7, ec8, ec9 = st.columns(3)
                with ec7:
                    st.markdown('<div class="emp-admin-lbl-bold-center">الفرع / الوحدة</div>', unsafe_allow_html=True)
                    new_dept_lbl = st.selectbox("الفرع / الوحدة", dept_edit_opts, index=def_dept_idx, label_visibility="collapsed")
                with ec8:
                    st.markdown('<div class="emp-admin-lbl-bold-center">السينيور</div>', unsafe_allow_html=True)
                    new_sen_lbl = st.selectbox("السينيور", ref_edit_opts, index=def_sen_idx, label_visibility="collapsed")
                with ec9:
                    st.markdown('<div class="emp-admin-lbl-bold-center">المدير المباشر / مدير الفرع</div>', unsafe_allow_html=True)
                    new_mgr_lbl = st.selectbox("المدير المباشر / مدير الفرع", ref_edit_opts, index=def_mgr_idx, label_visibility="collapsed")

                _, mid_un_col, _ = st.columns([1.2, 2.0, 1.2])
                with mid_un_col:
                    st.markdown('<div class="emp-admin-lbl-bold-center">اسم المستخدم (ثابت في قاعدة البيانات)</div>', unsafe_allow_html=True)
                    upd_uname_inp = st.text_input(
                        "اسم المستخدم (ثابت في قاعدة البيانات)",
                        value=locked_username_disp,
                        placeholder="أدخل اسم المستخدم",
                        key=f"edit_emp_username_{target_e['id']}",
                        label_visibility="collapsed",
                    )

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
                        "role": str(new_role).strip(),
                        "department_id": dept_choices.get(new_dept_lbl),
                        "senior_id": emp_ref_choices.get(new_sen_lbl),
                        "direct_manager_id": emp_ref_choices.get(new_mgr_lbl),
                        "hire_date": new_hire.isoformat(),
                        "base_salary": float(new_sal),
                        "fixed_allowances": clean_upd_fa,
                        "status": new_status,
                        "work_start_time": upd_w_start.strftime("%H:%M:%S"),
                        "work_end_time": upd_w_end.strftime("%H:%M:%S"),
                        "work_hours": float(upd_hours_val),
                    }
                    if str(new_pin or "").strip():
                        upd_payload["pin_code"] = str(new_pin).strip()
                    old_role_str = str(target_e.get("role") or "employee").strip().lower()
                    new_role_str = str(new_role or "employee").strip().lower()
                    existing_p_raw = _parse_raw_permissions(target_e)
                    if old_role_str != new_role_str or not existing_p_raw:
                        upd_payload["permissions"] = build_default_permissions_for_role(new_role_str)
                    else:
                        defaults_for_cur = build_default_permissions_for_role(new_role_str)
                        merged_p = {**defaults_for_cur, **existing_p_raw}
                        upd_payload["permissions"] = merged_p
                    clean_upd_uname = "".join(str(upd_uname_inp or "").strip().lower().split())
                    if clean_upd_uname and clean_upd_uname != "—":
                        upd_payload["permissions"]["_emp_username"] = clean_upd_uname
                        upd_payload["username"] = clean_upd_uname
                    try:
                        update_record("employees", target_e["id"], upd_payload)
                    except Exception:
                        upd_payload.pop("username", None)
                        update_record("employees", target_e["id"], upd_payload)
                    if clean_upd_uname and clean_upd_uname != "—":
                        import json as _u_json_sv
                        _u_map_sv_path = "/tmp/osama_lab_usernames_map.json"
                        _u_map_sv = {}
                        try:
                            if os.path.exists(_u_map_sv_path):
                                with open(_u_map_sv_path, "r", encoding="utf-8") as _fsv:
                                    _u_map_sv = _u_json_sv.load(_fsv) or {}
                        except Exception:
                            _u_map_sv = {}
                        _tid_sv = str(target_e.get("id") or "").strip()
                        _teno_sv = str(target_e.get("employee_no") or "").strip()
                        if _tid_sv:
                            _u_map_sv[_tid_sv] = clean_upd_uname
                        if _teno_sv:
                            _u_map_sv[f"eno_{_teno_sv}"] = clean_upd_uname
                        try:
                            with open(_u_map_sv_path, "w", encoding="utf-8") as _fwsv:
                                _u_json_sv.dump(_u_map_sv, _fwsv, ensure_ascii=False)
                        except Exception:
                            pass
                        try:
                            if _teno_sv:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"eno_{_teno_sv}::{clean_upd_uname}",
                                    by_name=new_name.strip(),
                                    by_user_id=_tid_sv or user_id,
                                )
                            if _tid_sv:
                                write_audit_log(
                                    "employees",
                                    "save_emp_username",
                                    "حفظ_اسم_مستخدم",
                                    f"{_tid_sv}::{clean_upd_uname}",
                                    by_name=new_name.strip(),
                                    by_user_id=_tid_sv,
                                )
                        except Exception:
                            pass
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

        emp_tbl_cols_rtl = [
            "الاسم",
            "رقم",
            "اسم المستخدم",
            "المسمى الوظيفي",
            "الدور",
            "من الساعة",
            "إلى الساعة",
            "ساعات العمل",
            "المرتب الأساسي",
            "مكافآت ثابتة",
            "الحالة",
        ]
        emp_tbl_rows = [
            {
                "الاسم": e.get("name_ar") or "—",
                "رقم": e.get("employee_no") if e.get("employee_no") not in (None, "") else "—",
                "اسم المستخدم": str(e.get("username") or _parse_raw_permissions(e).get("_emp_username") or "—").strip() or "—",
                "المسمى الوظيفي": e.get("job_title") or "—",
                "الدور": role_ar_map.get(str(e.get("role") or "").strip().lower(), e.get("role")) or "—",
                "من الساعة": str(e.get("work_start_time") or "09:00")[:5],
                "إلى الساعة": str(e.get("work_end_time") or "17:00")[:5],
                "ساعات العمل": (
                    e.get("work_hours")
                    if e.get("work_hours") is not None
                    else _calculate_work_hours(
                        _parse_time_safe(e.get("work_start_time"), time(9, 0)),
                        _parse_time_safe(e.get("work_end_time"), time(17, 0)),
                    )
                ),
                "المرتب الأساسي": (
                    f"{float(e.get('base_salary') or 0):,.2f}"
                    if e.get("base_salary") is not None
                    else "—"
                ),
                "مكافآت ثابتة": "، ".join(f"{k}: {v:g}" for k, v in extract_active_fixed_allowances(e).items()) or "—",
                "الحالة": e.get("status") or "—",
            }
            for e in employees
        ]
        _emp_th_html = "".join(f"<th>{c}</th>" for c in emp_tbl_cols_rtl)
        _emp_tr_html = "".join(
            "<tr>" + "".join(f"<td>{r_item.get(c) if r_item.get(c) not in (None, '') else '—'}</td>" for c in emp_tbl_cols_rtl) + "</tr>"
            for r_item in emp_tbl_rows
        )
        st.markdown(
            "<style>"
            ".emp-list-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:10px 0 16px 0;}"
            ".emp-list-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:10px;overflow:hidden;box-shadow:0 2px 8px rgba(15,76,92,0.06);}"
            ".emp-list-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14.5px !important;padding:11px 10px !important;border:1px solid #cbd5e1 !important;text-align:center !important;white-space:nowrap !important;}"
            ".emp-list-tbl td{padding:10px 10px !important;border:1px solid #e2e8f0 !important;font-size:14.5px !important;font-weight:800 !important;color:#0f172a !important;text-align:center !important;white-space:nowrap !important;}"
            ".emp-list-tbl tbody tr:nth-child(even) td{background:#f8fafc !important;}"
            "</style>"
            f"<div class='emp-list-tbl-wrap'><table class='emp-list-tbl'><thead><tr>{_emp_th_html}</tr></thead><tbody>{_emp_tr_html}</tbody></table></div>",
            unsafe_allow_html=True,
        )

        st.divider()

        def _compute_tenure_years_at_download(hire_val: Any, ref_d: Optional[date] = None) -> float:
            h_d = parse_date_safe(hire_val)
            if not h_d:
                return 0.0
            end_d = ref_d or date.today()
            if end_d <= h_d:
                return 0.0
            yrs = (end_d - h_d).days / 365.25
            return round_half_up_2(yrs)

        def _build_annual_raise_sheet_excel_bytes() -> bytes:
            dl_today = date.today()
            admin_yr_txt = str(eff_org.get("admin_year") or dl_today.year).strip()[:4] or str(dl_today.year)
            sal_col_name = f"مرتب {admin_yr_txt}"
            rows_raise: List[Dict[str, Any]] = []
            for emp_r in employees:
                w_st_t = _parse_time_safe(emp_r.get("work_start_time"), time(9, 0))
                w_en_t = _parse_time_safe(emp_r.get("work_end_time"), time(17, 0))
                w_hrs_v = (
                    float(emp_r.get("work_hours"))
                    if emp_r.get("work_hours") is not None and float(emp_r.get("work_hours") or 0) > 0
                    else _calculate_work_hours(w_st_t, w_en_t)
                )
                if w_hrs_v <= 0:
                    w_hrs_v = 8.0
                sal_v = round_half_up_2(float(emp_r.get("base_salary") or 0.0))
                day_rate_v = round_half_up_2(sal_v / 30.0) if sal_v > 0 else 0.0
                hour_rate_v = round_half_up_2(day_rate_v / w_hrs_v) if day_rate_v > 0 else 0.0
                exp_yrs_v = _compute_tenure_years_at_download(emp_r.get("hire_date"), dl_today)
                rows_raise.append({
                    "الرقم الوظيفي": str(emp_r.get("employee_no") or "").strip(),
                    "اسم الموظف": str(emp_r.get("name_ar") or "").strip(),
                    sal_col_name: sal_v,
                    "قيمة اليوم": day_rate_v,
                    "قيمة الساعة": hour_rate_v,
                    "من الساعة": w_st_t.strftime("%H:%M"),
                    "إلى الساعة": w_en_t.strftime("%H:%M"),
                    "عدد ساعات العمل": w_hrs_v,
                    "سنوات الخبرة": exp_yrs_v,
                })
            cols_order = [
                "الرقم الوظيفي",
                "اسم الموظف",
                sal_col_name,
                "قيمة اليوم",
                "قيمة الساعة",
                "من الساعة",
                "إلى الساعة",
                "عدد ساعات العمل",
                "سنوات الخبرة",
            ]
            df_raise = pd.DataFrame(rows_raise, columns=cols_order)
            buf_r = io.BytesIO()
            with pd.ExcelWriter(buf_r, engine="openpyxl") as writer:
                df_raise.to_excel(writer, index=False, sheet_name="الزيادة السنوية")
            return buf_r.getvalue()

        sal_tmpl_rows = [
            {
                "رقم": str(e.get("employee_no") or "").strip(),
                "الاسم": str(e.get("name_ar") or "").strip(),
                "المرتب الأساسي": round_half_up_2(float(e.get("base_salary") or 0)),
            }
            for e in employees
        ]
        sal_tmpl_df = pd.DataFrame(sal_tmpl_rows, columns=["رقم", "الاسم", "المرتب الأساسي"])
        sal_tmpl_buf = io.BytesIO()
        with pd.ExcelWriter(sal_tmpl_buf, engine="openpyxl") as writer:
            sal_tmpl_df.to_excel(writer, index=False, sheet_name="Salaries")

        st.markdown(
            """
            <style>
                .sal-annual-compact-btn .stDownloadButton > button {
                    max-width: 210px !important;
                    min-height: 36px !important;
                    padding: 0.3rem 0.75rem !important;
                    font-size: 13.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    margin: 0 auto !important;
                    display: flex !important;
                    justify-content: center !important;
                }
                .sal-three-btns-row [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 10px !important;
                    flex-wrap: wrap !important;
                    margin: 6px auto 12px auto !important;
                }
                .sal-three-btns-row [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                .sal-three-btns-row .stDownloadButton > button,
                .sal-three-btns-row .stButton > button {
                    min-height: 36px !important;
                    padding: 0.3rem 0.85rem !important;
                    font-size: 13.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

        st.markdown('<div class="emp-admin-sec-center">تحديث المرتبات</div>', unsafe_allow_html=True)

        # شريط 3 أزرار متناسقة في المنتصف بنفس شكل التبويبات العلوية (subtabs_pill_*)
        with st.container(key="subtabs_pill_salary_update"):
            sal_tab_c1, sal_tab_c2, sal_tab_c3 = st.columns(3)
            with sal_tab_c1:
                st.download_button(
                    "📈 الزيادة السنوية",
                    data=_build_annual_raise_sheet_excel_bytes(),
                    file_name=f"annual_raise_{str(eff_org.get('admin_year') or date.today().year)[:4]}_{date.today().isoformat()}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_annual_raise_sheet_btn",
                )
            with sal_tab_c2:
                st.download_button(
                    "📄 نموذج تحديث المرتبات",
                    data=sal_tmpl_buf.getvalue(),
                    file_name="base_salaries_template.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="download_bulk_salary_template_btn",
                )
            with sal_tab_c3:
                if st.button(
                    "📤 رفع المرتبات",
                    type="primary" if st.session_state.get("show_bulk_salary_uploader_box", False) else "secondary",
                    key="toggle_bulk_salary_uploader_btn",
                ):
                    st.session_state["show_bulk_salary_uploader_box"] = not bool(
                        st.session_state.get("show_bulk_salary_uploader_box", False)
                    )
                    st.rerun()

        st.markdown('<div class="emp-admin-form-wrap">', unsafe_allow_html=True)

        if st.session_state.get("show_bulk_salary_uploader_box", False):
            st.markdown('<div class="emp-admin-lbl-bold-center">رفع ملف المرتبات الأساسي (Excel / CSV)</div>', unsafe_allow_html=True)
            sal_up_file = st.file_uploader(
                "رفع ملف المرتبات الأساسي (Excel / CSV)",
                type=["xlsx", "xls", "csv"],
                key="bulk_salary_excel_uploader",
                label_visibility="collapsed",
            )
        else:
            sal_up_file = None

        if sal_up_file is not None:
            try:
                if sal_up_file.name.lower().endswith(".csv"):
                    df_sal_up = pd.read_csv(sal_up_file)
                else:
                    df_sal_up = pd.read_excel(sal_up_file)
            except Exception as exc_rd:
                st.error(f"❌ تعذر قراءة الملف المرفوع: {exc_rd}")
                df_sal_up = None

            if df_sal_up is not None and not df_sal_up.empty:
                col_lookup = {str(c).strip(): c for c in df_sal_up.columns}
                col_no_key = col_lookup.get("رقم") or col_lookup.get("employee_no") or col_lookup.get("الكود")
                col_name_key = col_lookup.get("الاسم") or col_lookup.get("name_ar")
                col_sal_key = (
                    col_lookup.get("المرتب الأساسي")
                    or col_lookup.get("المرتب")
                    or col_lookup.get("base_salary")
                    or col_lookup.get("المرتب الأساسي الجديد")
                )

                if not col_no_key or not col_sal_key:
                    st.error("❌ يجب أن يحتوي الملف على عمودي (رقم) و(المرتب الأساسي).")
                else:
                    emp_by_no_sal = {
                        str(e.get("employee_no") or "").strip(): e
                        for e in employees
                        if str(e.get("employee_no") or "").strip()
                    }
                    preview_sal_rows = []
                    valid_sal_updates = []
                    invalid_sal_items = []

                    for _, r_s in df_sal_up.iterrows():
                        raw_eno = str(r_s.get(col_no_key) or "").strip()
                        if raw_eno.endswith(".0"):
                            raw_eno = raw_eno[:-2]
                        raw_nm = str(r_s.get(col_name_key) or "").strip() if col_name_key else ""
                        raw_sal_val = r_s.get(col_sal_key)

                        if not raw_eno and (raw_sal_val is None or str(raw_sal_val).strip() == ""):
                            continue

                        matched_emp = emp_by_no_sal.get(raw_eno)
                        if not matched_emp:
                            invalid_sal_items.append(f"رقم غير موجود: {raw_eno or '—'}")
                            continue

                        try:
                            new_sal_num = round_half_up_2(float(raw_sal_val))
                            if new_sal_num < 0:
                                raise ValueError("negative")
                        except Exception:
                            invalid_sal_items.append(f"مرتب غير صالح للموظف ({matched_emp.get('name_ar')})")
                            continue

                        old_sal_num = round_half_up_2(float(matched_emp.get("base_salary") or 0))
                        diff_num = round_half_up_2(new_sal_num - old_sal_num)
                        preview_sal_rows.append({
                            "الاسم": raw_nm or matched_emp.get("name_ar") or "—",
                            "رقم": raw_eno,
                            "المرتب الحالي": f"{old_sal_num:,.2f}",
                            "المرتب الجديد": f"{new_sal_num:,.2f}",
                            "الفرق": f"{diff_num:+,.2f}",
                        })
                        valid_sal_updates.append({
                            "emp": matched_emp,
                            "new_salary": float(new_sal_num),
                        })

                    if preview_sal_rows:
                        _render_centered_html_table(
                            preview_sal_rows,
                            ["الاسم", "رقم", "المرتب الحالي", "المرتب الجديد", "الفرق"],
                        )

                    if invalid_sal_items:
                        st.warning("⚠️ ملاحظات في الملف: " + " | ".join(invalid_sal_items))

                    if valid_sal_updates:
                        _, mid_apply_sal_col, _ = st.columns([1.4, 2.2, 1.4])
                        with mid_apply_sal_col:
                            if st.button(
                                "💾 تطبيق وتحديث المرتبات الأساسي",
                                type="primary",
                                key="apply_bulk_salary_btn",
                                use_container_width=True,
                            ):
                                updated_sal_cnt = 0
                                for item_u in valid_sal_updates:
                                    emp_target = item_u["emp"]
                                    val_new = item_u["new_salary"]
                                    update_record("employees", emp_target["id"], {"base_salary": val_new})
                                    updated_sal_cnt += 1

                                write_audit_log(
                                    "employees",
                                    "bulk_update_base_salary",
                                    "تعديل",
                                    f"تحديث المرتب الأساسي لعدد {updated_sal_cnt} موظف عبر ملف {sal_up_file.name}",
                                    by_name=current_user.get("name_ar", ""),
                                    by_user_id=user_id,
                                )
                                st.success(f"✅ تم تحديث المرتب الأساسي لعدد ({updated_sal_cnt}) موظف بنجاح.")
                                st.rerun()

                st.markdown("</div>", unsafe_allow_html=True)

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
                    max-width: 480px !important;
                    margin: 6px auto 16px auto !important;
                }
                .perm-user-picker-wrap [data-baseweb="select"] > div,
                .perm-user-picker-wrap [data-baseweb="select"] span {
                    text-align: center !important;
                    justify-content: center !important;
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] {
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 6px auto 16px auto !important;
                    padding: 8px 14px !important;
                    background-color: #f8fafc !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 12px !important;
                    box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05) !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    flex-wrap: wrap !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    width: fit-content !important;
                    max-width: 100% !important;
                    margin: 4px auto !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    max-width: none !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] .stButton {
                    width: auto !important;
                    margin: 0 !important;
                }
                [class*="st-key-subtabs_pill_perm_screens"] .stButton > button {
                    width: auto !important;
                    min-width: fit-content !important;
                    min-height: 38px !important;
                    padding: 0.36rem 0.9rem !important;
                    font-size: 14.5px !important;
                    font-weight: 800 !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
                    margin: 0 !important;
                }
                .perm-card-shell {
                    background: #ffffff !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 14px !important;
                    padding: 16px 18px !important;
                    margin: 8px 0 14px 0 !important;
                    box-shadow: 0 3px 10px rgba(15, 76, 92, 0.06) !important;
                }
                .perm-card-title {
                    font-size: 18px !important;
                    font-weight: 800 !important;
                    color: #0d4b58 !important;
                    text-align: center !important;
                    padding-bottom: 10px !important;
                    margin-bottom: 12px !important;
                    border-bottom: 1.5px solid #e2e8f0 !important;
                }
                .perm-sub-item-card {
                    background: #f8fafc !important;
                    border: 1.5px solid #e2e8f0 !important;
                    border-radius: 10px !important;
                    padding: 8px 12px !important;
                    margin-bottom: 8px !important;
                }
                .perm-card-shell [data-testid="stCheckbox"] label p,
                .perm-card-shell [data-testid="stCheckbox"] label span,
                .perm-card-shell [data-testid="stCheckbox"] label strong {
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                    color: #0f172a !important;
                }
                .perm-monitor-card {
                    background: #fffbeb !important;
                    border: 1.5px solid #fcd34d !important;
                    border-radius: 12px !important;
                    padding: 12px 16px !important;
                    margin: 12px 0 14px 0 !important;
                }
                .perm-monitor-card [data-testid="stCheckbox"] label p,
                .perm-monitor-card [data-testid="stCheckbox"] label strong {
                    font-weight: 800 !important;
                    font-size: 15.5px !important;
                    color: #78350f !important;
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
            raw_p_dict = _parse_raw_permissions(p_emp)

            screen_tree: List[Dict[str, Any]] = [
                {
                    "main_key": "screen_dashboard",
                    "main_label": "📊 الداش بورد",
                    "short_btn": "📊 الداش بورد",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_leaves",
                    "main_label": "🗓️ الإجازات والأرصدة",
                    "short_btn": "🗓️ الإجازات والأرصدة",
                    "default_main": True,
                    "subs": [
                        ("sub_leaves_create", "➕ تقديم طلب إجازة", True),
                        ("sub_leaves_log", "📋 سجل الإجازات", True),
                        ("sub_leaves_bal", "⚖️ الرصيد", True),
                        ("sub_leaves_all_bal", "⚖️ أرصدة الإجازات", bool(raw_p_dict.get("sub_leaves_all_bal", False))),
                    ],
                },
                {
                    "main_key": "screen_pr",
                    "main_label": "💰 الجزاءات والمكافآت",
                    "short_btn": "💰 الجزاءات والمكافآت",
                    "default_main": _perm_bool(raw_p_dict, "screen_pr_adv", True),
                    "subs": [
                        ("sub_pr_add", "➕ إنشاء الجزاءات والمكافآت", is_gm_target or p_emp_role in ("manager", "senior")),
                        ("sub_pr_track", "📊 تتبع الجزاءات والمكافآت", True),
                    ],
                },
                {
                    "main_key": "screen_adv",
                    "main_label": "💳 السلف",
                    "short_btn": "💳 السلف",
                    "default_main": _perm_bool(raw_p_dict, "screen_pr_adv", True),
                    "subs": [
                        ("sub_adv_req", "💳 طلب سلفة", True),
                        ("sub_adv_track", "📌 تتبع السلف", True),
                        ("sub_adv_carryover", "➕ إنشاء سلفة (المدير العام فقط)", is_gm_target),
                        ("sub_adv_manage", "🛠️ إدارة السلف (المدير العام فقط)", is_gm_target),
                    ],
                },
                {
                    "main_key": "screen_att_pay",
                    "main_label": "⏱️ البصمة والمرتبات",
                    "short_btn": "⏱️ البصمة والمرتبات",
                    "default_main": True,
                    "subs": [
                        ("sub_att_sheet", "📋 شيت البصمة", True),
                        ("sub_att_upload", "📥 رفع البصمة", is_gm_target or p_emp_role in ("hr", "manager") or bool(eff.get("manage_payroll"))),
                        ("sub_att_ot", "🕒 سجل الوقت الإضافي (المدير العام فقط)", is_gm_target),
                        ("sub_pay_my", "💵 شيت المرتب", True),
                        ("sub_pay_all", "📊 شيت المرتبات", is_gm_target or p_emp_role in ("hr", "chairman")),
                    ],
                },
                {
                    "main_key": "screen_approvals",
                    "main_label": "🔔 الموافقات",
                    "short_btn": "🔔 الموافقات",
                    "default_main": True,
                    "subs": [
                        ("approve_leaves", "اعتماد الإجازات", bool(eff.get("approve_leaves"))),
                        ("approve_rewards", "إضافة/اعتماد المكافآت", bool(eff.get("approve_rewards"))),
                        ("approve_penalties", "إضافة/اعتماد الجزاءات", bool(eff.get("approve_penalties"))),
                        ("approve_advances", "اعتماد السلف (نائب رئيس مجلس الإدارة فقط)", p_emp_role == "vice_chairman"),
                        ("approve_overtime", "اعتماد الوقت الإضافي", bool(eff.get("approve_overtime"))),
                        ("manage_payroll", "إدارة المرتبات (Payroll)", bool(eff.get("manage_payroll"))),
                    ],
                },
                {
                    "main_key": "screen_reports",
                    "main_label": "📑 التقارير",
                    "short_btn": "📑 التقارير",
                    "default_main": p_emp_role in ("general_manager", "chairman", "vice_chairman"),
                    "subs": [
                        ("view_all_reports", "عرض كل التقارير / المتابعة", p_emp_role in ("general_manager", "chairman", "vice_chairman")),
                    ],
                },
                {
                    "main_key": "screen_regulations",
                    "main_label": "📜 اللوائح",
                    "short_btn": "📜 اللوائح",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_complaints",
                    "main_label": "📩 الشكاوى والاقتراحات",
                    "short_btn": "📩 الشكاوى",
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
                    "main_label": "🎯 تقييم الأداء",
                    "short_btn": "🎯 تقييم الأداء",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_profile",
                    "main_label": "🪪 البيانات الأساسية للموظف",
                    "short_btn": "🪪 البيانات الأساسية",
                    "default_main": True,
                    "subs": [],
                },
                {
                    "main_key": "screen_admin",
                    "main_label": "👥 الإعدادات والصلاحيات",
                    "short_btn": "👥 الإعدادات والصلاحيات",
                    "default_main": is_gm_target or p_emp_role == "hr",
                    "subs": [
                        ("sub_admin_emp", "👤 الموظفون", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_org", "🏢 الفروع", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_perms", "🔐 الصلاحيات", is_gm_target or p_emp_role == "hr"),
                        ("sub_admin_kpi_cfg", "🎯 تقييم الأداء", is_gm_target or p_emp_role == "hr"),
                    ],
                },
            ]

            all_m_keys = [g["main_key"] for g in screen_tree]
            if st.session_state.get("perm_active_screen_key") not in all_m_keys:
                st.session_state["perm_active_screen_key"] = all_m_keys[0]

            # تهيئة قيم الصلاحيات المؤقتة للموظف المختار في session_state
            perm_state_cache_key = f"perm_draft_map_{p_emp_id_str}"
            if perm_state_cache_key not in st.session_state:
                init_map: Dict[str, bool] = {}
                for grp in screen_tree:
                    m_k = grp["main_key"]
                    init_map[m_k] = _perm_bool(raw_p_dict, m_k, bool(grp["default_main"]))
                    for s_k, _, s_def_fb in grp["subs"]:
                        init_map[s_k] = _perm_bool(raw_p_dict, s_k, bool(s_def_fb))
                init_map["is_monitor_only"] = bool(eff.get("is_monitor_only", False))
                st.session_state[perm_state_cache_key] = init_map

            draft_perms: Dict[str, bool] = st.session_state[perm_state_cache_key]

            # شريط أزرار اختيار الشاشة بنفس ستايل شريط التبويبات العلوي دون أي قص للنص
            with st.container(key=f"subtabs_pill_perm_screens_{p_emp_id_str}"):
                for row_start in range(0, len(screen_tree), 6):
                    row_grps = screen_tree[row_start : row_start + 6]
                    s_btn_cols = st.columns(len(row_grps))
                    for idx_g, grp in enumerate(row_grps):
                        gk = grp["main_key"]
                        is_act_g = st.session_state["perm_active_screen_key"] == gk
                        with s_btn_cols[idx_g]:
                            if st.button(
                                grp["main_label"],
                                key=f"perm_pick_scr_{p_emp_id_str}_{gk}",
                                type="primary" if is_act_g else "secondary",
                            ):
                                st.session_state["perm_active_screen_key"] = gk
                                st.rerun()

            active_grp = next(
                (g for g in screen_tree if g["main_key"] == st.session_state["perm_active_screen_key"]),
                screen_tree[0],
            )
            m_key = active_grp["main_key"]
            m_lbl = active_grp["main_label"]
            sub_list = active_grp["subs"]

            st.markdown('<div class="perm-card-shell">', unsafe_allow_html=True)
            st.markdown(f'<div class="perm-card-title">{m_lbl}</div>', unsafe_allow_html=True)

            # أزرار تحديد الكل / إلغاء الكل للشاشة المختارة
            qa1, qa2, qa3 = st.columns([1.3, 1.3, 2.4])
            with qa1:
                if st.button("☑️ تحديد الكل", key=f"perm_sel_all_{p_emp_id_str}_{m_key}", use_container_width=True):
                    draft_perms[m_key] = True
                    st.session_state[f"chk_main_{p_emp_id_str}_{m_key}"] = True
                    for s_k, _, _ in sub_list:
                        draft_perms[s_k] = True
                        st.session_state[f"chk_sub_{p_emp_id_str}_{s_k}"] = True
                    st.rerun()
            with qa2:
                if st.button("⬜ إلغاء الكل", key=f"perm_clr_all_{p_emp_id_str}_{m_key}", use_container_width=True):
                    draft_perms[m_key] = False
                    st.session_state[f"chk_main_{p_emp_id_str}_{m_key}"] = False
                    for s_k, _, _ in sub_list:
                        draft_perms[s_k] = False
                        st.session_state[f"chk_sub_{p_emp_id_str}_{s_k}"] = False
                    st.rerun()

            main_chk_key = f"chk_main_{p_emp_id_str}_{m_key}"
            if main_chk_key not in st.session_state:
                st.session_state[main_chk_key] = bool(draft_perms.get(m_key, True))

            st.markdown('<div class="perm-sub-item-card">', unsafe_allow_html=True)
            m_checked_now = st.checkbox(
                f"تفعيل شاشة ({m_lbl})",
                key=main_chk_key,
            )
            draft_perms[m_key] = bool(m_checked_now)
            st.markdown("</div>", unsafe_allow_html=True)

            # عرض الصلاحيات الفرعية في كارتين في الصف بوضوح
            if sub_list:
                for row_s_i in range(0, len(sub_list), 2):
                    pair_subs = sub_list[row_s_i : row_s_i + 2]
                    sc_cols = st.columns(2)
                    for col_s_i, (s_key, s_lbl, _) in enumerate(pair_subs):
                        s_chk_key = f"chk_sub_{p_emp_id_str}_{s_key}"
                        if s_chk_key not in st.session_state:
                            st.session_state[s_chk_key] = bool(draft_perms.get(s_key, True))
                        with sc_cols[col_s_i]:
                            st.markdown('<div class="perm-sub-item-card">', unsafe_allow_html=True)
                            s_val_now = st.checkbox(s_lbl, key=s_chk_key)
                            draft_perms[s_key] = bool(s_val_now)
                            st.markdown("</div>", unsafe_allow_html=True)

            st.markdown("</div>", unsafe_allow_html=True)

            # كارت مستقل لوضع المتابعة فقط وزر حفظ الصلاحيات
            mon_chk_key = f"chk_mon_{p_emp_id_str}_is_monitor_only"
            if mon_chk_key not in st.session_state:
                st.session_state[mon_chk_key] = bool(draft_perms.get("is_monitor_only", False))

            st.markdown('<div class="perm-monitor-card">', unsafe_allow_html=True)
            p_mon_val = st.checkbox(
                "وضع المتابعة فقط (بدون موافقات)",
                key=mon_chk_key,
            )
            draft_perms["is_monitor_only"] = bool(p_mon_val)
            st.markdown("</div>", unsafe_allow_html=True)

            _, mid_save_p_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_save_p_col:
                if st.button("💾 حفظ الصلاحيات", type="primary", key=f"save_perms_btn_{p_emp_id_str}", use_container_width=True):
                    final_perm_payload: Dict[str, Any] = dict(raw_p_dict)
                    for grp in screen_tree:
                        gk = grp["main_key"]
                        final_perm_payload[gk] = bool(draft_perms.get(gk, False))
                        for sk, _, _ in grp["subs"]:
                            final_perm_payload[sk] = bool(draft_perms.get(sk, False))
                    final_perm_payload["screen_pr_adv"] = bool(
                        final_perm_payload.get("screen_pr") or final_perm_payload.get("screen_adv")
                    )
                    final_perm_payload["manage_settings"] = bool(
                        final_perm_payload.get("screen_admin") or eff.get("manage_settings", False)
                    )
                    final_perm_payload["is_monitor_only"] = bool(draft_perms.get("is_monitor_only", False))
                    _preserved_un = str(p_emp.get("username") or raw_p_dict.get("_emp_username") or "").strip()
                    if _preserved_un:
                        final_perm_payload["_emp_username"] = _preserved_un

                    update_record("employees", p_emp["id"], {"permissions": final_perm_payload})
                    p_emp["permissions"] = final_perm_payload
                    if str(current_user.get("id") or "") == str(p_emp.get("id") or ""):
                        st.session_state["current_user"] = {**current_user, "permissions": final_perm_payload}
                    try:
                        st.cache_data.clear()
                    except Exception:
                        pass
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

        st.divider()
        st.markdown('<div class="cfg-sec-hdr-center">🌴 إدارة الإجازات وصلاحياتها</div>', unsafe_allow_html=True)
        st.markdown('<div class="cfg-form-box">', unsafe_allow_html=True)

        deduct_mode_labels: Dict[str, str] = {
            "annual": "يُخصم من الرصيد الاعتيادي",
            "casual": "يُخصم من الرصيد العارضة",
            "none": "بدون خصم من الرصيد",
            "deduction": "إجازة بالخصم (تصاعدي من المرتب)",
        }
        deduct_mode_keys = list(deduct_mode_labels.keys())

        deadline_mode_labels: Dict[str, str] = {
            "days_before": "قبل تاريخ البداية بعدد أيام محددة",
            "same_day_only": "آخر موعد في نفس اليوم نفسه فقط",
            "any_time": "متاحة في أي وقت",
        }
        deadline_mode_keys = list(deadline_mode_labels.keys())

        repeat_mode_labels: Dict[str, str] = {
            "once_per_year": "مرة واحدة فقط في السنة تحت أي ظرف",
            "multiple_per_year": "مسموح تكرارها أكثر من مرة في السنة",
        }
        repeat_mode_keys = list(repeat_mode_labels.keys())

        days_rule_labels: Dict[str, str] = {
            "open": "مفتوحة (بدون حد أقصى أو اتصال إجباري)",
            "max_2_per_month": "بحد أقصى يومين في الشهر",
            "max_6_continuous": "بحد أقصى 6 أيام متصلة (لا تُقبل زيادة عنها)",
            "exact_10_continuous": "10 أيام متصلة على بعضها",
            "exact_15_continuous": "15 يوماً متصلة على بعضها",
            "custom": "تخصيص يدوي (حد أدنى / حد أقصى / متصلة)",
        }
        days_rule_keys = list(days_rule_labels.keys())

        def _build_policy_dict_from_ui(
            d_mode: str,
            dl_mode: str,
            days_before_v: int,
            rep_mode: str,
            d_rule: str,
            min_d_v: float,
            max_d_v: float,
            cont_v: bool,
        ) -> Dict[str, Any]:
            p_out: Dict[str, Any] = {
                "deduct_mode": d_mode,
                "same_day_only": dl_mode == "same_day_only",
                "any_time_allowed": dl_mode == "any_time",
                "notice_days_before": int(days_before_v) if dl_mode == "days_before" else 0,
                "once_per_year": rep_mode == "once_per_year",
                "max_per_month": 2.0 if d_rule == "max_2_per_month" else None,
                "min_days_per_request": None,
                "max_days_per_request": None,
                "continuous_only": False,
            }
            if d_rule == "max_6_continuous":
                p_out["max_days_per_request"] = 6.0
                p_out["continuous_only"] = True
            elif d_rule == "exact_10_continuous":
                p_out["min_days_per_request"] = 10.0
                p_out["max_days_per_request"] = 10.0
                p_out["continuous_only"] = True
            elif d_rule == "exact_15_continuous":
                p_out["min_days_per_request"] = 15.0
                p_out["max_days_per_request"] = 15.0
                p_out["continuous_only"] = True
            elif d_rule == "custom":
                p_out["min_days_per_request"] = float(min_d_v) if float(min_d_v or 0) > 0 else None
                p_out["max_days_per_request"] = float(max_d_v) if float(max_d_v or 0) > 0 else None
                p_out["continuous_only"] = bool(cont_v)
            return p_out

        # صلاحيات وضوابط أنواع الإجازات (إضافة نوع إجازة بصلاحياته الكاملة)
        lt_top1, lt_top2 = st.columns(2)
        with lt_top1:
            st.markdown('<div class="cfg-lbl-bold-center">آخر موعد للتقديم</div>', unsafe_allow_html=True)
            add_lt_dl_mode = st.selectbox(
                "آخر موعد للتقديم",
                deadline_mode_keys,
                format_func=lambda k: deadline_mode_labels.get(k, k),
                key="add_lt_deadline_mode_sel",
                label_visibility="collapsed",
            )
        with lt_top2:
            if add_lt_dl_mode == "days_before":
                st.markdown('<div class="cfg-lbl-bold-center">التقديم قبل البداية بكم يوم؟</div>', unsafe_allow_html=True)
                add_lt_days_before = st.number_input(
                    "التقديم قبل البداية بكم يوم؟",
                    min_value=1,
                    max_value=60,
                    value=1,
                    step=1,
                    key="add_lt_days_before_inp",
                    label_visibility="collapsed",
                )
            else:
                add_lt_days_before = 0

        lt_mid1, lt_mid2 = st.columns(2)
        with lt_mid1:
            st.markdown('<div class="cfg-lbl-bold-center">التكرار في السنة</div>', unsafe_allow_html=True)
            add_lt_rep_mode = st.selectbox(
                "التكرار في السنة",
                repeat_mode_keys,
                format_func=lambda k: repeat_mode_labels.get(k, k),
                key="add_lt_repeat_mode_sel",
                label_visibility="collapsed",
            )
        with lt_mid2:
            st.markdown('<div class="cfg-lbl-bold-center">ضوابط عدد الأيام والاتصال</div>', unsafe_allow_html=True)
            add_lt_days_rule = st.selectbox(
                "ضوابط عدد الأيام والاتصال",
                days_rule_keys,
                format_func=lambda k: days_rule_labels.get(k, k),
                key="add_lt_days_rule_sel",
                label_visibility="collapsed",
            )

        add_lt_min_d = 0.0
        add_lt_max_d = 0.0
        add_lt_cont_flag = False
        if add_lt_days_rule == "custom":
            cd1, cd2, cd3 = st.columns(3)
            with cd1:
                st.markdown('<div class="cfg-lbl-bold-center">حد أدنى أيام</div>', unsafe_allow_html=True)
                add_lt_min_d = float(st.number_input("حد أدنى أيام", min_value=0.0, max_value=90.0, value=0.0, step=1.0, key="add_lt_min_d_inp", label_visibility="collapsed"))
            with cd2:
                st.markdown('<div class="cfg-lbl-bold-center">حد أقصى أيام</div>', unsafe_allow_html=True)
                add_lt_max_d = float(st.number_input("حد أقصى أيام", min_value=0.0, max_value=90.0, value=0.0, step=1.0, key="add_lt_max_d_inp", label_visibility="collapsed"))
            with cd3:
                st.write("")
                add_lt_cont_flag = st.checkbox("أيام متصلة على بعضها", value=False, key="add_lt_cont_chk")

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
                    pol_built = _build_policy_dict_from_ui(
                        d_mode=new_lt_bal_field,
                        dl_mode=add_lt_dl_mode,
                        days_before_v=int(add_lt_days_before),
                        rep_mode=add_lt_rep_mode,
                        d_rule=add_lt_days_rule,
                        min_d_v=add_lt_min_d,
                        max_d_v=add_lt_max_d,
                        cont_v=add_lt_cont_flag,
                    )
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

                    try:
                        insert_record("leave_types", {
                            "id": f"lt_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}",
                            "code": auto_code,
                            "name_ar": clean_lt_name,
                            "deducts": bool(is_ded),
                            "balance_field": b_field_db,
                            "requires_attachment": bool(new_lt_att),
                            "notice_days": int(pol_built["notice_days_before"]),
                            "max_days_per_request": pol_built["max_days_per_request"],
                            "max_days_per_month": pol_built["max_per_month"],
                            "policy_rules": pol_built,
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
                    except Exception as exc_lt:
                        st.error(f"❌ تعذر إضافة نوع الإجازة في قاعدة البيانات: {exc_lt}")

        # تعديل صلاحيات وضوابط أي نوع إجازة قائم أو مضاف
        all_lt_list: List[Dict[str, Any]] = list(leave_types or [])
        if all_lt_list:
            st.markdown('<div class="cfg-lbl-bold-center">تعديل صلاحيات وضوابط أنواع الإجازات</div>', unsafe_allow_html=True)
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
                picked_lt = lt_edit_map[sel_lt_edit_lbl] if isinstance(lt_edit_map.get(sel_lt_edit_lbl), dict) else {}
                try:
                    res_pol = get_resolved_leave_policy(picked_lt, org_settings=get_effective_org_state(org_settings))
                except Exception:
                    res_pol = {
                        "deduct_mode": "none",
                        "notice_days_before": 0,
                        "same_day_only": False,
                        "any_time_allowed": False,
                        "min_days_per_request": None,
                        "max_days_per_request": None,
                        "max_per_month": None,
                        "once_per_year": False,
                        "continuous_only": False,
                    }
                cur_mode_k = res_pol["deduct_mode"]

                cur_dl_k = "any_time" if res_pol["any_time_allowed"] else ("same_day_only" if res_pol["same_day_only"] else "days_before")
                cur_rep_k = "once_per_year" if res_pol["once_per_year"] else "multiple_per_year"

                min_d_cur = res_pol["min_days_per_request"]
                max_d_cur = res_pol["max_days_per_request"]
                max_m_cur = res_pol["max_per_month"]
                cont_cur = bool(res_pol["continuous_only"])

                if max_m_cur is not None and abs(float(max_m_cur) - 2.0) < 1e-6 and max_d_cur is None:
                    cur_dr_k = "max_2_per_month"
                elif max_d_cur is not None and abs(float(max_d_cur) - 6.0) < 1e-6 and min_d_cur is None and cont_cur:
                    cur_dr_k = "max_6_continuous"
                elif min_d_cur is not None and max_d_cur is not None and abs(float(min_d_cur) - 10.0) < 1e-6 and abs(float(max_d_cur) - 10.0) < 1e-6 and cont_cur:
                    cur_dr_k = "exact_10_continuous"
                elif min_d_cur is not None and max_d_cur is not None and abs(float(min_d_cur) - 15.0) < 1e-6 and abs(float(max_d_cur) - 15.0) < 1e-6 and cont_cur:
                    cur_dr_k = "exact_15_continuous"
                elif min_d_cur is not None or max_d_cur is not None or cont_cur:
                    cur_dr_k = "custom"
                else:
                    cur_dr_k = "open"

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

                    ep1, ep2, ep3 = st.columns(3)
                    with ep1:
                        st.markdown('<div class="cfg-lbl-bold-center">آخر موعد للتقديم</div>', unsafe_allow_html=True)
                        upd_dl_mode = st.selectbox(
                            "آخر موعد للتقديم",
                            deadline_mode_keys,
                            index=deadline_mode_keys.index(cur_dl_k),
                            format_func=lambda k: deadline_mode_labels.get(k, k),
                            label_visibility="collapsed",
                        )
                    with ep2:
                        st.markdown('<div class="cfg-lbl-bold-center">التقديم قبلها بكم يوم</div>', unsafe_allow_html=True)
                        upd_days_before = int(st.number_input(
                            "التقديم قبلها بكم يوم",
                            min_value=0,
                            max_value=60,
                            value=int(res_pol["notice_days_before"] or 0),
                            step=1,
                            label_visibility="collapsed",
                        ))
                    with ep3:
                        st.markdown('<div class="cfg-lbl-bold-center">التكرار في السنة</div>', unsafe_allow_html=True)
                        upd_rep_mode = st.selectbox(
                            "التكرار في السنة",
                            repeat_mode_keys,
                            index=repeat_mode_keys.index(cur_rep_k),
                            format_func=lambda k: repeat_mode_labels.get(k, k),
                            label_visibility="collapsed",
                        )

                    ep4, ep5, ep6 = st.columns(3)
                    with ep4:
                        st.markdown('<div class="cfg-lbl-bold-center">ضوابط عدد الأيام</div>', unsafe_allow_html=True)
                        upd_days_rule = st.selectbox(
                            "ضوابط عدد الأيام",
                            days_rule_keys,
                            index=days_rule_keys.index(cur_dr_k),
                            format_func=lambda k: days_rule_labels.get(k, k),
                            label_visibility="collapsed",
                        )
                    with ep5:
                        st.markdown('<div class="cfg-lbl-bold-center">حد أقصى أيام (للتخصيص)</div>', unsafe_allow_html=True)
                        upd_max_d = float(st.number_input(
                            "حد أقصى أيام (للتخصيص)",
                            min_value=0.0,
                            max_value=90.0,
                            value=float(max_d_cur or 0.0),
                            step=1.0,
                            label_visibility="collapsed",
                        ))
                    with ep6:
                        st.write("")
                        upd_cont_flag = st.checkbox("متصلة على بعضها", value=cont_cur)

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
                            pol_upd = _build_policy_dict_from_ui(
                                d_mode=upd_lt_mode,
                                dl_mode=upd_dl_mode,
                                days_before_v=upd_days_before,
                                rep_mode=upd_rep_mode,
                                d_rule=upd_days_rule,
                                min_d_v=float(min_d_cur or 0.0),
                                max_d_v=upd_max_d,
                                cont_v=upd_cont_flag,
                            )
                            upd_payload_lt: Dict[str, Any] = {
                                "name_ar": clean_upd_lt_name,
                                "requires_attachment": bool(upd_lt_att),
                                "active": bool(upd_lt_active),
                                "notice_days": int(pol_upd["notice_days_before"]),
                                "max_days_per_request": pol_upd["max_days_per_request"],
                                "max_days_per_month": pol_upd["max_per_month"],
                                "policy_rules": pol_upd,
                            }
                            if upd_lt_mode == "deduction":
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None
                            elif upd_lt_mode in ("annual", "casual"):
                                upd_payload_lt["deducts"] = True
                                upd_payload_lt["balance_field"] = upd_lt_mode
                            else:
                                upd_payload_lt["deducts"] = False
                                upd_payload_lt["balance_field"] = None

                            try:
                                update_record("leave_types", picked_lt["id"], upd_payload_lt)
                            except Exception:
                                try:
                                    upsert_record("leave_types", {"id": picked_lt["id"], **upd_payload_lt}, on_conflict="id")
                                except Exception:
                                    pass
                            try:
                                import json as _json_lt_sv
                                _eff_pol_org = get_effective_org_state(org_settings)
                                _pol_map_cur = dict(_eff_pol_org.get("leave_type_policies_map") or {})
                                _aud_map_cur = dict(_eff_pol_org.get("_audit_leave_policies_map") or {})
                                for _k_id in (str(picked_lt.get("id") or "").strip(), str(picked_lt.get("code") or "").strip(), clean_upd_lt_name):
                                    if _k_id:
                                        _pol_map_cur[_k_id] = pol_upd
                                        _aud_map_cur[_k_id] = pol_upd
                                        try:
                                            write_audit_log(
                                                "leave_types",
                                                "save_leave_type_policy_json",
                                                "سياسة_إجازة",
                                                f"{_k_id}:::{_json_lt_sv.dumps(pol_upd, ensure_ascii=False)}",
                                                by_name=current_user.get("name_ar", ""),
                                                by_user_id=user_id,
                                            )
                                        except Exception:
                                            pass
                                save_org_settings_patch({
                                    "leave_type_policies_map": _pol_map_cur,
                                    "_audit_leave_policies_map": _aud_map_cur,
                                })
                            except Exception:
                                pass
                            write_audit_log(
                                "leave_types",
                                "update_leave_type",
                                "تعديل",
                                f"تعديل نوع الإجازة وصلاحياتها: {clean_upd_lt_name}",
                                by_name=current_user.get("name_ar", ""),
                                by_user_id=user_id,
                            )
                            st.success("✅ تم حفظ تعديل نوع الإجازة وصلاحياتها بنجاح.")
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
            _, mid_ot_mode_col, _ = st.columns([1.0, 2.4, 1.0])
            with mid_ot_mode_col:
                st.markdown('<div class="cfg-lbl-bold-center">⏱️ نظام احتساب الوقت الإضافي</div>', unsafe_allow_html=True)
                cur_ot_req_app = bool(eff_org.get("overtime_requires_approval", True))
                ot_mode_options = [
                    "بالموافقات (سينيور ← مدير مباشر ← مدير عام)",
                    "بدون موافقات (يُحسب ويُضاف للمرتب تلقائياً)",
                ]
                ot_sel_key = f"org_ot_mode_sel_{0 if cur_ot_req_app else 1}"
                picked_ot_mode_lbl = st.selectbox(
                    "نظام احتساب الوقت الإضافي",
                    ot_mode_options,
                    index=0 if cur_ot_req_app else 1,
                    key=ot_sel_key,
                    label_visibility="collapsed",
                )
                ot_req_app_flag = picked_ot_mode_lbl == ot_mode_options[0]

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
                    "overtime_requires_approval": bool(ot_req_app_flag),
                })
                st.success("✅ تم حفظ إعدادات النظام.")
                st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

        st.divider()
        st.markdown('<div class="org-sec-hdr-center">🖼️ لوجو المعمل (يظهر في واجهة الدخول والشريط العلوي)</div>', unsafe_allow_html=True)
        st.markdown('<div class="org-form-box">', unsafe_allow_html=True)
        up_logo_file = st.file_uploader(
            "اختر لوجو المعمل الجديد (PNG / JPG / WEBP)",
            type=["png", "jpg", "jpeg", "webp"],
            key="org_lab_logo_uploader",
            label_visibility="collapsed",
        )
        if up_logo_file is not None:
            st.image(up_logo_file, width=140, caption="معاينة اللوجو الجديد")
            _, mid_save_logo_col, _ = st.columns([1.4, 2.2, 1.4])
            with mid_save_logo_col:
                if st.button("💾 حفظ وتطبيق اللوجو الجديد", type="primary", key="save_new_lab_logo_btn", use_container_width=True):
                    save_lab_logo_bytes(up_logo_file.getvalue())
                    write_audit_log(
                        "org_settings",
                        "update_lab_logo",
                        "تعديل",
                        f"تحديث لوجو المعمل من الملف {up_logo_file.name}",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حفظ وتحديث لوجو المعمل في النظام.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_admin_tab == "kpi_cfg":
        render_kpi_settings_tab(eff_org)


def _parse_complaint_audit_details(raw_det: str) -> Tuple[Optional[str], str, str, bool]:
    """تحليل سطر audit_log الخاص بالشكاوى واستخراج (معرف_الشكوى، نص_نظيف_للمستخدم، العنوان، هل_داخلي)."""
    txt = str(raw_det or "").strip()
    if not txt:
        return None, "تحديث جديد في الشكاوى والمقترحات", "تحديث في الشكاوى", False

    # استخراج كائن JSON إن وجد داخل تفاصيل السجل (مثل save_complaint_json::: {...})
    json_payload: Optional[Dict[str, Any]] = None
    if ":::" in txt:
        _, right_part = txt.split(":::", 1)
        right_s = right_part.strip()
        if right_s.startswith("{"):
            try:
                parsed = _notif_json.loads(right_s)
                if isinstance(parsed, dict):
                    json_payload = parsed
            except Exception:
                json_payload = None
    elif txt.startswith("{"):
        try:
            parsed = _notif_json.loads(txt)
            if isinstance(parsed, dict):
                json_payload = parsed
        except Exception:
            json_payload = None

    if isinstance(json_payload, dict):
        cmp_uid = str(json_payload.get("cmp_uid") or json_payload.get("id") or "").strip() or None
        scope = str(json_payload.get("complaint_scope") or "").strip()
        is_internal = (scope == "internal") or ("داخلي" in scope) or ("اقتراح" in scope)
        title_ar = str(json_payload.get("title_ar") or json_payload.get("complaint_type_") or "").strip()
        branch_n = str(json_payload.get("branch_name") or "").strip()
        target_emp = str(json_payload.get("target_employee_name") or "").strip()
        visit_no = str(json_payload.get("visit_no") or "").strip()
        status_ar = str(json_payload.get("status") or "").strip()
        wf_stage = str(json_payload.get("workflow_stage") or "").strip().lower()
        final_dec = str(json_payload.get("final_decision_summary") or "").strip()

        parts_clean: List[str] = []
        if title_ar:
            parts_clean.append(title_ar)
        if branch_n:
            parts_clean.append(f"الفرع: {branch_n}")
        if target_emp:
            parts_clean.append(f"الموظف: {target_emp}")
        if visit_no:
            parts_clean.append(f"زيارة #{visit_no}")
        if final_dec and final_dec != "—":
            parts_clean.append(f"القرار: {final_dec}")
        elif status_ar:
            parts_clean.append(f"الحالة: {status_ar}")

        clean_msg = " | ".join(parts_clean) if parts_clean else "تحديث في سجل الشكاوى والمقترحات"

        if wf_stage == "completed" or (final_dec and final_dec != "—"):
            hdr = "قرار نهائي في شكوى" if not is_internal else "قرار في اقتراح / شكوى داخلية"
        elif "gm" in wf_stage or "decision" in wf_stage or "قرار" in status_ar:
            hdr = "شكوى بانتظار القرار" if not is_internal else "رد / متابعة اقتراح داخلي"
        elif json_payload.get("employee_reply") or json_payload.get("gm_reply") or json_payload.get("senior_reply") or json_payload.get("manager_reply"):
            hdr = "رد جديد على شكوى" if not is_internal else "رد جديد على اقتراح / شكوى داخلية"
        else:
            hdr = "شكوى مريض جديدة" if not is_internal else "اقتراح / شكوى داخلية جديدة"

        return cmp_uid, clean_msg, hdr, is_internal

    # نصوص عادية بدون JSON
    is_internal = ("داخلي" in txt) or ("اقتراح" in txt)
    clean_plain = txt.split(":::", 1)[-1].strip() if ":::" in txt else txt
    if len(clean_plain) > 180:
        clean_plain = clean_plain[:177] + "..."
    return None, clean_plain, ("اقتراح / شكوى داخلية" if is_internal else "تحديث في شكوى مريض"), is_internal


def _build_complaint_notif_keys_and_items(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """تجميع إشعارات الشكاوى والمقترحات بصورة نظيفة ومرتبة بدون تكرار أو نصوص JSON خام."""
    items: List[Dict[str, Any]] = []
    uid = str(current_user.get("id") or "").strip()
    user_role = str(current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    is_exec_or_mgr = user_role in ("general_manager", "chairman", "vice_chairman", "manager", "senior", "hr")
    seen_cmp_uids = set()
    try:
        al_rows = _fetch_table_notif("audit_log", order_by="created_at", desc=True, limit=250)
        for row in al_rows:
            if not isinstance(row, dict):
                continue
            mod_name = str(row.get("module") or row.get("table_name") or "").strip().lower()
            act_name = str(row.get("action") or "").strip().lower()
            det_txt = str(row.get("details") or "").strip()
            by_uid = str(row.get("by_user_id") or "").strip()
            if act_name == "mark_notif_seen":
                continue
            is_cmp = (
                "complaint" in mod_name
                or "شكو" in act_name
                or "شكو" in det_txt
                or "اقتراح" in det_txt
            )
            if not is_cmp:
                continue
            if not is_exec_or_mgr and by_uid and by_uid not in my_ids and uid not in det_txt:
                continue

            cmp_uid, clean_msg, parsed_hdr, is_internal = _parse_complaint_audit_details(det_txt)
            # تجميع التحديثات المتكررة لنفس الشكوى في أحدث حالة فقط حتى لا تتكرر
            if cmp_uid:
                if cmp_uid in seen_cmp_uids:
                    continue
                seen_cmp_uids.add(cmp_uid)

            r_id = str(row.get("id") or "").strip() or f"{cmp_uid or act_name}_{abs(hash(clean_msg))}"
            n_key = f"cmp_{r_id}"
            sub_k = "cmp_active_tab"
            sub_v = "internal" if is_internal else "patient"

            if "رد" in act_name or "reply" in act_name:
                lbl_t = parsed_hdr if "رد" in parsed_hdr else "رد على شكوى / اقتراح"
            elif "قرار" in act_name or "decision" in act_name:
                lbl_t = parsed_hdr if "قرار" in parsed_hdr else "قرار في شكوى"
            else:
                lbl_t = parsed_hdr

            items.append({
                "key": n_key,
                "badge": "الشكاوى والمقترحات",
                "title": lbl_t,
                "message": clean_msg,
                "target_page": "الشكاوى",
                "target_sub_key": sub_k,
                "target_sub_val": sub_v,
            })
    except Exception:
        pass
    return items[:25]


def collect_unified_notifications(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    org_settings: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """تجميع كل الإشعارات غير المقروءة للمستخدم الحالي مع مسار الانتقال المباشر لكل إشعار."""
    if not current_user or not current_user.get("id"):
        return []
    uid = str(current_user.get("id") or "").strip()
    seen_set = _load_persisted_seen_notifs(uid)
    user_role = str(current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_identifiers(current_user)
    emp_by_id = {str(e["id"]): e for e in employees if e.get("id")}
    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in _emp_identifiers(e):
            emp_by_any[k] = e

    raw_list: List[Dict[str, Any]] = []

    # 1) عناصر الموافقات المعلقة (إجازات، جزاءات/مكافآت، سلف، وقت إضافي)
    bundle = get_pending_items_bundle(
        current_user,
        leave_requests,
        penalties_rewards,
        advances,
        attendance_logs,
        employees=employees,
        org_settings=org_settings,
    )
    for lr in bundle.get("leaves") or []:
        n_key = f"pend_lr_{str(lr.get('id') or '').strip()}_{str(lr.get('status') or '').strip().lower()}"
        emp_n = lr.get("employee_name") or emp_by_id.get(str(lr.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        t_n = lr.get("type_name") or "إجازة"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"طلب {t_n} بانتظار موافقتك — {emp_n}",
            "message": f"من {str(lr.get('start_date') or '')[:10]} إلى {str(lr.get('end_date') or '')[:10]} ({lr.get('days') or 0} يوم)",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الإجازات",
        })

    for pr in bundle.get("pr") or []:
        n_key = f"pend_pr_{str(pr.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(pr.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        kind_n = "جزاء" if str(pr.get("entry_type") or "").lower() == "penalty" else "مكافأة"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"اعتماد {kind_n} — {emp_n}",
            "message": f"القيمة: {pr.get('calculated_amount') or pr.get('value') or 0} ج | {pr.get('reason') or pr.get('title') or ''}",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الجزاءات والمكافآت",
        })

    for adv in bundle.get("advances") or []:
        n_key = f"pend_adv_{str(adv.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(adv.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"طلب سلفة بانتظار الاعتماد — {emp_n}",
            "message": f"الإجمالي: {adv.get('total_amount') or 0} ج | بداية الخصم: {adv.get('start_payroll_month') or '—'}",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "السلف",
        })

    for rec in bundle.get("overtime") or []:
        n_key = f"pend_ot_{str(rec.get('id') or '').strip()}"
        emp_n = emp_by_id.get(str(rec.get("employee_id") or ""), {}).get("name_ar") or "موظف"
        raw_list.append({
            "key": n_key,
            "badge": "الموافقات",
            "title": f"وقت إضافي بانتظار الاعتماد — {emp_n}",
            "message": f"التاريخ: {str(rec.get('work_date') or '')[:10]} | المدة: {rec.get('overtime_minutes') or 0} دقيقة",
            "target_page": "الموافقات",
            "target_sub_key": "inbox_type_filter",
            "target_sub_val": "الوقت الإضافي",
        })

    # 2) قرارات الإجازات الخاصة بالموظف (موافقة أو رفض من أي مرحلة)
    stage_rej_lbl = {
        "rejected_backup": "رفض البديل",
        "rejected_senior": "رفض السينيور",
        "rejected_manager": "رفض المدير المباشر",
        "rejected_gm": "رفض المدير العام",
        "rejected": "رفض",
    }
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "").strip()
        req_usr = str(lr.get("employee_user_id") or "").strip()
        if req_emp not in my_ids and (not req_usr or req_usr not in my_ids):
            continue
        st_l = str(lr.get("status") or "").strip().lower()
        if st_l == "approved" or st_l.startswith("rejected"):
            n_key = _build_leave_notif_key(lr)
            t_n = lr.get("type_name") or "إجازة"
            dec_lbl = "تمت الموافقة على" if st_l == "approved" else f"تم {stage_rej_lbl.get(st_l, 'رفض')}"
            raw_list.append({
                "key": n_key,
                "badge": "الإجازات",
                "title": f"{dec_lbl} طلب {t_n}",
                "message": f"من {str(lr.get('start_date') or '')[:10]} إلى {str(lr.get('end_date') or '')[:10]} ({lr.get('days') or 0} يوم)",
                "target_page": "الإجازات والأرصدة",
                "target_sub_key": "leaves_active_sub_btn",
                "target_sub_val": "log",
            })

    # 3) إشعارات الجزاءات والمكافآت للموظف
    for pr in penalties_rewards:
        eid = str(pr.get("employee_id") or "").strip()
        if eid not in my_ids:
            continue
        creator = str(pr.get("created_by") or "").strip()
        st_p = str(pr.get("status") or "").strip().lower()
        if (creator and creator not in my_ids) or st_p in ("approved", "rejected"):
            n_key = _build_pr_notif_key(pr)
            kind_n = "جزاء" if str(pr.get("entry_type") or "").lower() == "penalty" else "مكافأة"
            st_ar = "معتمد" if st_p == "approved" else ("مرفوض" if st_p == "rejected" else "مسجل")
            raw_list.append({
                "key": n_key,
                "badge": "الجزاءات والمكافآت",
                "title": f"{kind_n} ({st_ar}) بقيمة {pr.get('calculated_amount') or pr.get('value') or 0} ج",
                "message": str(pr.get("reason") or pr.get("title") or "تم تسجيل بند على حسابك"),
                "target_page": "الجزاءات والمكافآت",
                "target_sub_key": "pr_only_active_sub_btn",
                "target_sub_val": "track_pr",
            })

    # 4) إشعارات السلف (للموظف، والمدير المباشر، والمدير العام)
    sub_ids_adv = _get_direct_subordinate_ids_for_adv_notif(current_user, employees)
    for adv in advances:
        aid_emp = str(adv.get("employee_id") or "").strip()
        st_a = str(adv.get("status") or "").strip().lower()
        if st_a not in ("gm_approved", "approved", "rejected"):
            continue
        base_k = _build_adv_notif_key(adv)
        tot_v = float(adv.get("total_amount") or 0)
        if aid_emp in my_ids:
            is_app = st_a in ("gm_approved", "approved")
            raw_list.append({
                "key": f"{base_k}_self",
                "badge": "السلف",
                "title": f"{'تمت الموافقة على' if is_app else 'تم رفض'} طلب السلفة ({tot_v:,.2f} ج)",
                "message": f"بداية الخصم: {adv.get('start_payroll_month') or '—'} | القسط: {float(adv.get('monthly_installment') or 0):,.2f} ج",
                "target_page": "السلف",
                "target_sub_key": "adv_only_active_sub_btn",
                "target_sub_val": "track_adv",
            })
        elif (sub_ids_adv and aid_emp in sub_ids_adv and st_a in ("gm_approved", "approved")) or (user_role == "general_manager"):
            e_inf = emp_by_any.get(aid_emp, {})
            e_nm = e_inf.get("name_ar") or "موظف"
            is_app = st_a in ("gm_approved", "approved")
            raw_list.append({
                "key": f"{base_k}_mgr_{uid}",
                "badge": "السلف",
                "title": f"{'اعتماد' if is_app else 'رفض'} سلفة {e_nm} ({tot_v:,.2f} ج)",
                "message": f"بداية الخصم: {adv.get('start_payroll_month') or '—'}",
                "target_page": "السلف",
                "target_sub_key": "adv_only_active_sub_btn",
                "target_sub_val": "track_adv",
            })

    # 5) إشعارات الشكاوى والمقترحات (تسجيل جديد، رد، أو قرار)
    raw_list.extend(_build_complaint_notif_keys_and_items(current_user, employees))

    session_just_read = set(st.session_state.get(f"_session_read_notifs_{uid}") or [])
    effective_seen = seen_set | session_just_read

    unread_items: List[Dict[str, Any]] = []
    seen_keys_loop = set()
    seen_sigs_loop = set()
    for it in raw_list:
        k_str = str(it.get("key") or "").strip()
        sig = (
            str(it.get("badge") or "").strip(),
            str(it.get("title") or "").strip(),
            str(it.get("message") or "").strip(),
            str(it.get("target_page") or "").strip(),
            str(it.get("target_sub_key") or "").strip(),
            str(it.get("target_sub_val") or "").strip(),
        )
        if not k_str or k_str in seen_keys_loop or k_str in effective_seen or sig in seen_sigs_loop:
            continue
        seen_keys_loop.add(k_str)
        seen_sigs_loop.add(sig)
        unread_items.append(it)
    return unread_items


def mark_unified_notification_read(user_id: str, notif_key: str) -> None:
    uid_c = str(user_id or "").strip()
    k_c = str(notif_key or "").strip()
    if not uid_c or not k_c:
        return
    sess_k = f"_session_read_notifs_{uid_c}"
    s_set = set(st.session_state.get(sess_k) or [])
    s_set.add(k_c)
    st.session_state[sess_k] = list(s_set)
    seen_set = _load_persisted_seen_notifs(uid_c)
    seen_set.add(k_c)
    _save_persisted_seen_notifs(uid_c, seen_set)


def mark_all_unified_notifications_read(user_id: str, notif_keys: List[str]) -> None:
    uid_c = str(user_id or "").strip()
    if not uid_c or not notif_keys:
        return
    clean_ks = [str(k).strip() for k in notif_keys if str(k or "").strip()]
    sess_k = f"_session_read_notifs_{uid_c}"
    s_set = set(st.session_state.get(sess_k) or [])
    s_set.update(clean_ks)
    st.session_state[sess_k] = list(s_set)
    seen_set = _load_persisted_seen_notifs(uid_c)
    seen_set.update(clean_ks)
    _save_persisted_seen_notifs(uid_c, seen_set)
