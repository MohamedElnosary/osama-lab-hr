from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Set, Tuple


def round_half_up_2(val: float) -> float:
    return float(Decimal(str(val or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def parse_date_safe(val: Any) -> Optional[date]:
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, str):
        s = val.strip()[:10]
        if len(s) == 10:
            try:
                return datetime.strptime(s, "%Y-%m-%d").date()
            except ValueError:
                return None
    return None


def get_payroll_cycle_key_for_date(dt: date) -> str:
    """
    تحديد مفتاح الشهر الإداري (YYYY-MM) لتاريخ معين علماً بأن الدورة تمتد من 21 الشهر السابق إلى 20 الشهر الحالي.
    مثال: 2026-11-25 يتبع دورة 2026-12، بينما 2026-12-15 يتبع دورة 2026-12.
    """
    if dt.day >= 21:
        yr = dt.year + 1 if dt.month == 12 else dt.year
        mo = 1 if dt.month == 12 else dt.month + 1
        return f"{yr:04d}-{mo:02d}"
    return f"{dt.year:04d}-{dt.month:02d}"


def get_effective_permissions(user: Dict[str, Any]) -> Dict[str, bool]:
    role = (user.get("role") or "employee").strip().lower()
    base = {
        "approve_leaves": False,
        "approve_rewards": False,
        "approve_penalties": False,
        "approve_advances": False,
        "approve_overtime": False,
        "manage_payroll": False,
        "view_all_reports": False,
        "manage_settings": False,
        "is_monitor_only": False,
    }
    if role in ("chairman", "vice_chairman"):
        base["view_all_reports"] = True
        base["is_monitor_only"] = True
    elif role == "general_manager":
        base.update({k: True for k in base if k != "is_monitor_only"})
    elif role == "hr":
        base.update({
            "approve_leaves": True,
            "approve_rewards": True,
            "approve_penalties": True,
            "approve_advances": True,
            "approve_overtime": True,
            "manage_payroll": True,
            "view_all_reports": True,
            "manage_settings": True,
        })
    elif role == "manager":
        base.update({
            "approve_leaves": True,
            "approve_rewards": True,
            "approve_penalties": True,
            "approve_advances": True,
            "approve_overtime": True,
            "view_all_reports": True,
        })
    elif role == "senior":
        base.update({
            "approve_leaves": True,
            "approve_penalties": True,
            "approve_overtime": True,
        })

    custom = user.get("permissions")
    if isinstance(custom, dict):
        for k, v in custom.items():
            if k in base and isinstance(v, bool):
                base[k] = v
    return base


def _is_regular_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("regular", "annual", "regular_leave", "annual_leave") or (
        ("اعتياد" in name) or ("سنو" in name)
    )


def _is_unpaid_deduction_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("unpaid", "deduction", "unpaid_leave") or ("بالخصم" in name)


def calculate_unpaid_leave_progressive_days(prior_approved_days_in_month: float, new_days: float) -> float:
    """
    حساب أيام الخصم التصاعدية للإجازة بالخصم في نفس الشهر:
    - اليوم الأول: 1.00 يوم
    - اليوم الثاني: 1.25 يوم
    - اليوم الثالث: 1.50 يوم
    - اليوم الرابع فأكثر: 2.00 يوم لكل يوم
    """
    added = max(0.0, float(new_days or 0.0))
    if added <= 0.0:
        return 0.0

    prior = max(0.0, float(prior_approved_days_in_month or 0.0))
    total_deduction = 0.0
    step = 0.25
    remaining = added
    cursor = prior

    while remaining > 1e-9:
        chunk = min(step, remaining)
        day_index = int(cursor) + 1
        if day_index <= 1:
            rate = 1.00
        elif day_index == 2:
            rate = 1.25
        elif day_index == 3:
            rate = 1.50
        else:
            rate = 2.00

        total_deduction += chunk * rate
        cursor += chunk
        remaining -= chunk

    return round_half_up_2(total_deduction)


def validate_leave_request(
    employee: Dict[str, Any],
    leave_type: Dict[str, Any],
    start_date: date,
    end_date: date,
    days_requested: float,
    existing_requests: List[Dict[str, Any]],
    leave_balance: Optional[Dict[str, Any]] = None,
    has_attachment: bool = False,
    reason_text: str = "",
) -> Tuple[bool, str]:
    if end_date < start_date:
        return False, "تاريخ النهاية يجب أن يكون مساوياً أو بعد تاريخ البداية."
    if days_requested <= 0:
        return False, "عدد أيام الإجازة يجب أن يكون أكبر من صفر."

    emp_ids = {str(x) for x in [employee.get("id"), employee.get("team_user_id")] if x}
    emp_reqs = [
        r for r in existing_requests
        if str(r.get("employee_id") or "") in emp_ids
        or (r.get("employee_user_id") and str(r.get("employee_user_id")) in emp_ids)
    ]

    # 1) منع تسجيل أو قبول أي إجازة في يوم يوجد فيه إجازة بالفعل لنفس الموظف (أياً كان نوعها)
    active_leave_days_map: Dict[date, str] = {}
    for r in emp_reqs:
        st_val = str(r.get("status") or "").strip().lower()
        if st_val.startswith("rejected") or st_val.startswith("cancelled"):
            continue
        r_start = parse_date_safe(r.get("start_date"))
        r_end = parse_date_safe(r.get("end_date")) or r_start
        if not r_start or not r_end or r_end < r_start:
            continue
        r_label = str(r.get("type_name") or r.get("type_code") or "إجازة").strip()
        cur = r_start
        while cur <= r_end:
            active_leave_days_map[cur] = r_label
            cur += timedelta(days=1)

    req_days_list: List[date] = []
    cur_req = start_date
    while cur_req <= end_date:
        req_days_list.append(cur_req)
        cur_req += timedelta(days=1)

    overlapping_days: List[str] = []
    for d_item in req_days_list:
        if d_item in active_leave_days_map:
            overlapping_days.append(f"{d_item.isoformat()} ({active_leave_days_map[d_item]})")

    if overlapping_days:
        return False, f"غير مسموح بعمل أكثر من إجازة في نفس اليوم؛ يوجد إجازة مسجلة بالفعل في: {', '.join(overlapping_days)}."

    # 2) قاعدة الإجازة الاعتيادي: بحد أقصى يومين فقط في الشهر الإداري (من 21 إلى 20)
    if _is_regular_leave_type(leave_type):
        existing_regular_by_cycle: Dict[str, float] = {}
        for r in emp_reqs:
            st_val = str(r.get("status") or "").strip().lower()
            if st_val.startswith("rejected") or st_val.startswith("cancelled"):
                continue
            r_code = str(r.get("type_code") or "").strip().lower()
            r_name = str(r.get("type_name") or "").strip()
            is_reg = r_code in ("regular", "annual", "regular_leave", "annual_leave") or (
                ("اعتياد" in r_name) or ("سنو" in r_name)
            )
            if not is_reg:
                continue

            r_start = parse_date_safe(r.get("start_date"))
            r_end = parse_date_safe(r.get("end_date")) or r_start
            if r_start and r_end and r_end >= r_start:
                c_day = r_start
                while c_day <= r_end:
                    ck = get_payroll_cycle_key_for_date(c_day)
                    existing_regular_by_cycle[ck] = existing_regular_by_cycle.get(ck, 0.0) + 1.0
                    c_day += timedelta(days=1)
            elif r_start:
                ck = get_payroll_cycle_key_for_date(r_start)
                existing_regular_by_cycle[ck] = existing_regular_by_cycle.get(ck, 0.0) + float(r.get("days") or 0.0)

        new_regular_by_cycle: Dict[str, float] = {}
        for d_item in req_days_list:
            ck = get_payroll_cycle_key_for_date(d_item)
            new_regular_by_cycle[ck] = new_regular_by_cycle.get(ck, 0.0) + 1.0

        for ck, added_cnt in new_regular_by_cycle.items():
            if (existing_regular_by_cycle.get(ck, 0.0) + added_cnt) > 2.0:
                return False, "أنت مسموح لك يومين بس في الشهر."

    today_d = date.today()
    t_code_chk = str(leave_type.get("code") or "").strip().lower()
    t_name_chk = str(leave_type.get("name_ar") or "").strip()
    is_casual_chk = ("عارض" in t_name_chk) or (t_code_chk == "casual") or (str(leave_type.get("balance_field") or "").strip().lower() == "casual")
    is_regular_chk = _is_regular_leave_type(leave_type)

    # شرط الإجازة الاعتيادي: يجب طلبها قبلها بـ 24 ساعة على الأقل (أي لا تقبل في نفس اليوم أو بأثر رجعي)
    if is_regular_chk:
        if start_date <= today_d:
            return False, "الإجازة الاعتيادي يجب تقديمها قبل تاريخ البداية بـ 24 ساعة على الأقل ولا تُقبل في نفس اليوم."

    # شرط الإجازة العارضة: تُقبل فقط في نفس اليوم (ولا تُقبل قبل اليوم أو بعده)
    if is_casual_chk:
        if start_date != today_d or end_date != today_d:
            return False, "الإجازة العارضة تُقبل في نفس اليوم فقط ولا تُقبل في أيام سابقة أو تالية."

    hire_dt = parse_date_safe(employee.get("hire_date"))
    min_tenure = int(leave_type.get("min_tenure_days") or 30)
    if hire_dt and min_tenure > 0:
        tenure_days = (start_date - hire_dt).days
        if tenure_days < min_tenure:
            return False, f"يجب إتمام {min_tenure} يوم من تاريخ التعيين قبل طلب هذا النوع من الإجازة."

    if leave_type.get("requires_attachment") and not has_attachment:
        return False, "هذا النوع من الإجازات يتطلب إرفاق مستند/تقرير."

    if leave_type.get("requires_reason") and not (reason_text or "").strip():
        return False, "يرجى كتابة سبب الإجازة."

    notice_days = int(leave_type.get("notice_days") or 0)
    notice_hours = int(leave_type.get("notice_hours") or 0)
    now_dt = datetime.now()
    req_start_dt = datetime.combine(start_date, time(9, 0))
    if notice_days > 0:
        min_allowed_date = today_d + timedelta(days=notice_days)
        if start_date < min_allowed_date:
            return False, f"يجب تقديم الطلب قبل تاريخ البداية بـ {notice_days} يوم على الأقل."
    elif notice_hours > 0:
        hours_diff = (req_start_dt - now_dt).total_seconds() / 3600.0
        if hours_diff < notice_hours:
            return False, f"يجب تقديم الطلب قبل الموعد بـ {notice_hours} ساعة على الأقل."

    max_per_req = leave_type.get("max_days_per_request")
    if max_per_req is not None and float(days_requested) > float(max_per_req):
        return False, f"الحد الأقصى المسموح في الطلب الواحد هو {max_per_req} يوم."

    max_per_month = leave_type.get("max_days_per_month")
    if max_per_month is not None and not _is_regular_leave_type(leave_type):
        req_cycle = get_payroll_cycle_key_for_date(start_date)
        month_used = sum(
            float(r.get("days") or 0)
            for r in emp_reqs
            if str(r.get("type_code") or "") == str(leave_type.get("code") or "")
            and parse_date_safe(r.get("start_date")) is not None
            and get_payroll_cycle_key_for_date(parse_date_safe(r.get("start_date"))) == req_cycle
            and not str(r.get("status") or "").lower().startswith("rejected")
            and not str(r.get("status") or "").lower().startswith("cancelled")
        )
        if month_used + float(days_requested) > float(max_per_month):
            return False, f"تجاوزت الحد الأقصى الشهري ({max_per_month} يوم) لهذا النوع من الإجازة."

    if leave_type.get("deducts") and leave_balance:
        bf = (leave_type.get("balance_field") or "annual").lower()
        if bf == "casual":
            avail = float(leave_balance.get("casual") or 0) - float(leave_balance.get("used_casual") or 0)
        else:
            avail = float(leave_balance.get("annual") or 0) - float(leave_balance.get("used_annual") or 0)
        if float(days_requested) > avail:
            return False, f"الرصيد المتاح ({avail:g} يوم) أقل من المطلوب ({days_requested:g} يوم)."

    return True, "مقبول"


def determine_initial_approval_route(
    employee: Dict[str, Any],
    all_employees: List[Dict[str, Any]],
    backup_employee: Optional[Dict[str, Any]] = None,
) -> Dict[str, Optional[str]]:
    role = (employee.get("role") or "employee").strip().lower()
    senior_id = str(employee.get("senior_id") or "").strip() or None
    direct_mgr_id = str(employee.get("direct_manager_id") or "").strip() or None

    gm_emp = next((e for e in all_employees if (e.get("role") or "").lower() == "general_manager"), None)
    gm_id = str(gm_emp["id"]) if gm_emp and gm_emp.get("id") else None

    if backup_employee and backup_employee.get("id"):
        return {
            "status": "pending_backup",
            "senior_id": senior_id,
            "direct_manager_id": direct_mgr_id,
            "gm_id": gm_id,
        }

    if role == "employee":
        if senior_id:
            return {"status": "pending_senior", "senior_id": senior_id, "direct_manager_id": direct_mgr_id, "gm_id": gm_id}
        if direct_mgr_id:
            return {"status": "pending_manager", "senior_id": None, "direct_manager_id": direct_mgr_id, "gm_id": gm_id}
        return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}

    if role in ("senior", "manager"):
        if direct_mgr_id:
            return {"status": "pending_manager", "senior_id": None, "direct_manager_id": direct_mgr_id, "gm_id": gm_id}
        return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}

    return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}


def calculate_prorated_leave_entitlement(
    hire_date_val: Any,
    admin_year: str = "2026",
    annual_base: float = 15.0,
    casual_base: float = 6.0,
    is_annual_reset: bool = False,
) -> Tuple[float, float, str]:
    try:
        yr = int(str(admin_year).strip()[:4])
    except Exception:
        yr = date.today().year

    if is_annual_reset:
        return round_half_up_2(annual_base), round_half_up_2(casual_base), "تجديد سنوي كامل"

    h_dt = parse_date_safe(hire_date_val)
    if not h_dt:
        return round_half_up_2(annual_base), round_half_up_2(casual_base), "افتراضي (بدون تاريخ تعيين)"

    year_start = date(yr, 1, 1)
    year_end = date(yr, 12, 31)

    if h_dt <= year_start:
        return round_half_up_2(annual_base), round_half_up_2(casual_base), "سنة كاملة"
    if h_dt > year_end:
        return 0.0, 0.0, "تعيين بعد نهاية السنة"

    remaining_months = (12 - h_dt.month) + (1 if h_dt.day <= 15 else 0)
    remaining_months = max(1, min(12, remaining_months))
    ratio = remaining_months / 12.0

    ann_ent = round_half_up_2(float(annual_base) * ratio)
    cas_ent = round_half_up_2(float(casual_base) * ratio)
    return ann_ent, cas_ent, f"احتساب نسبي ({remaining_months}/12 شهر)"
