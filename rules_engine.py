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
    if role == "chairman":
        base["view_all_reports"] = True
        base["is_monitor_only"] = True
    elif role == "vice_chairman":
        base["view_all_reports"] = True
        base["approve_advances"] = True
    elif role == "general_manager":
        base.update({k: True for k in base if k not in ("is_monitor_only", "approve_advances")})
    elif role == "hr":
        base.update({
            "approve_leaves": True,
            "approve_rewards": True,
            "approve_penalties": True,
            "approve_overtime": True,
            "manage_payroll": True,
            "view_all_reports": False,
            "manage_settings": True,
        })
    elif role == "manager":
        base.update({
            "approve_leaves": True,
            "approve_rewards": True,
            "approve_penalties": True,
            "approve_overtime": True,
            "view_all_reports": False,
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


def _is_annual_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("annual", "annual_leave") or ("سنو" in name)


def _is_regular_leave_type(leave_type: Dict[str, Any]) -> bool:
    if _is_annual_leave_type(leave_type):
        return False
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("regular", "regular_leave") or ("اعتياد" in name)


def _is_casual_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    bf = str(leave_type.get("balance_field") or "").strip().lower()
    return code == "casual" or bf == "casual" or ("عارض" in name)


def _is_sick_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("sick", "sick_leave") or ("مرض" in name)


def _is_hajj_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("hajj", "hajj_leave") or ("حج" in name)


def _is_umrah_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("umrah", "umrah_leave") or ("عمر" in name)


def _is_unpaid_deduction_leave_type(leave_type: Dict[str, Any]) -> bool:
    code = str(leave_type.get("code") or "").strip().lower()
    name = str(leave_type.get("name_ar") or "").strip()
    return code in ("unpaid", "deduction", "unpaid_leave") or ("بالخصم" in name)


def _safe_float_or_none(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f_v = float(val)
        return f_v if f_v > 0 else None
    if isinstance(val, str):
        s_v = val.strip()
        if not s_v:
            return None
        try:
            f_v = float(s_v)
            return f_v if f_v > 0 else None
        except ValueError:
            return None
    return None


def _safe_int_val(val: Any, default_v: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return int(default_v)
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        s_v = val.strip()
        if not s_v:
            return int(default_v)
        try:
            return int(float(s_v))
        except ValueError:
            return int(default_v)
    return int(default_v)


def _safe_bool_val(val: Any, default_v: bool = False) -> bool:
    if val is None:
        return bool(default_v)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low_s = val.strip().lower()
        if low_s in ("true", "1", "yes", "on", "نعم"):
            return True
        if low_s in ("false", "0", "no", "off", "لا", ""):
            return False
    return bool(default_v)


def get_resolved_leave_policy(leave_type: Dict[str, Any], org_settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """استخراج السياسة الكاملة لنوع الإجازة سواء من الإعدادات المحفوظة أو من القواعد الافتراضية للنوع."""
    lt = leave_type if isinstance(leave_type, dict) else {}
    is_ann = _is_annual_leave_type(lt)
    is_reg = _is_regular_leave_type(lt)
    is_cas = _is_casual_leave_type(lt)
    is_sick = _is_sick_leave_type(lt)
    is_hajj = _is_hajj_leave_type(lt)
    is_umrah = _is_umrah_leave_type(lt)
    is_ded = _is_unpaid_deduction_leave_type(lt)

    def_deduct_mode = "none"
    if is_ded:
        def_deduct_mode = "deduction"
    elif is_ann or is_reg:
        def_deduct_mode = "annual"
    elif is_cas:
        def_deduct_mode = "casual"
    elif _safe_bool_val(lt.get("deducts"), False):
        bf = str(lt.get("balance_field") or "annual").strip().lower()
        def_deduct_mode = "casual" if bf == "casual" else "annual"

    def_notice_days = 0
    if is_hajj:
        def_notice_days = 15
    elif is_ann:
        def_notice_days = 7
    elif is_reg:
        def_notice_days = 1
    elif lt.get("notice_days") is not None:
        def_notice_days = _safe_int_val(lt.get("notice_days"), 0)

    def_same_day_only = bool(is_cas)
    def_any_time = bool(is_sick or is_ded)

    def_min_days: Optional[float] = None
    def_max_days: Optional[float] = None
    if is_hajj:
        def_min_days = 15.0
        def_max_days = 15.0
    elif is_umrah:
        def_min_days = 10.0
        def_max_days = 10.0
    elif is_ann:
        def_max_days = 6.0

    def_max_per_month: Optional[float] = 2.0 if is_reg else None
    def_once_per_year: bool = bool(is_ann or is_hajj or is_umrah)
    def_continuous: bool = bool(is_ann or is_hajj or is_umrah)

    raw_pol: Dict[str, Any] = {}
    if isinstance(org_settings, dict):
        for map_k in ("_audit_leave_policies_map", "leave_type_policies_map"):
            _pmap = org_settings.get(map_k)
            if isinstance(_pmap, dict):
                for _pk in (str(lt.get("name_ar") or "").strip(), str(lt.get("code") or "").strip(), str(lt.get("id") or "").strip()):
                    if _pk and isinstance(_pmap.get(_pk), dict):
                        raw_pol.update(_pmap[_pk])

    lt_pol = lt.get("policy_rules")
    if isinstance(lt_pol, dict):
        raw_pol.update(lt_pol)
    elif isinstance(lt_pol, str) and lt_pol.strip():
        try:
            import json as _json_re
            parsed_p = _json_re.loads(lt_pol)
            if isinstance(parsed_p, dict):
                raw_pol.update(parsed_p)
        except Exception:
            pass

    deduct_mode = str(raw_pol.get("deduct_mode") or def_deduct_mode).strip().lower()
    if deduct_mode not in ("annual", "casual", "none", "deduction"):
        deduct_mode = def_deduct_mode

    notice_days_before = (
        _safe_int_val(raw_pol.get("notice_days_before"), def_notice_days)
        if raw_pol.get("notice_days_before") is not None
        else def_notice_days
    )
    same_day_only = (
        _safe_bool_val(raw_pol.get("same_day_only"), def_same_day_only)
        if raw_pol.get("same_day_only") is not None
        else def_same_day_only
    )
    any_time_allowed = (
        _safe_bool_val(raw_pol.get("any_time_allowed"), def_any_time)
        if raw_pol.get("any_time_allowed") is not None
        else def_any_time
    )

    if "min_days_per_request" in raw_pol:
        min_days = _safe_float_or_none(raw_pol.get("min_days_per_request"))
    else:
        min_days = def_min_days

    if "max_days_per_request" in raw_pol:
        max_days = _safe_float_or_none(raw_pol.get("max_days_per_request"))
    else:
        max_days = def_max_days

    if "max_per_month" in raw_pol:
        max_per_month = _safe_float_or_none(raw_pol.get("max_per_month"))
    else:
        max_per_month = def_max_per_month

    once_per_year = (
        _safe_bool_val(raw_pol.get("once_per_year"), def_once_per_year)
        if raw_pol.get("once_per_year") is not None
        else def_once_per_year
    )
    continuous_only = (
        _safe_bool_val(raw_pol.get("continuous_only"), def_continuous)
        if raw_pol.get("continuous_only") is not None
        else def_continuous
    )

    return {
        "deduct_mode": deduct_mode,
        "notice_days_before": max(0, notice_days_before),
        "same_day_only": same_day_only,
        "any_time_allowed": any_time_allowed,
        "min_days_per_request": min_days,
        "max_days_per_request": max_days,
        "max_per_month": max_per_month,
        "once_per_year": once_per_year,
        "continuous_only": continuous_only,
    }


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
    if not start_date or not end_date or end_date < start_date:
        return False, "تاريخ النهاية يجب أن يكون مساوياً أو بعد تاريخ البداية."
    if days_requested <= 0:
        return False, "عدد أيام الإجازة يجب أن يكون أكبر من صفر."

    pol = get_resolved_leave_policy(leave_type, org_settings=(leave_type or {}).get('_org_settings'))
    today_d = date.today()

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

    # 2) التحقق من اتصال الأيام (للإجازات التي تشترط أن تكون متصلة على بعضها)
    calendar_span_days = float((end_date - start_date).days + 1)
    if pol["continuous_only"] and abs(float(days_requested) - calendar_span_days) > 1e-6:
        return False, "يجب أن تكون هذه الإجازة متصلة على بعضها بدون تقطيع."

    # 3) شرط العارضة: آخر موعد لتقديمها هو في نفس اليوم نفسه (ولا تُقبل بعد انتهاء اليوم أو في أيام أخرى)
    if pol["same_day_only"]:
        if start_date != today_d or end_date != today_d:
            return False, "آخر موعد لتقديم الإجازة العارضة هو في نفس اليوم نفسه ولا تُقبل في أيام أخرى."

    # 4) شرط المدة المسبقة للتقديم (بالأيام) لغير الإجازات المتاحة في أي وقت أو نفس اليوم
    if not pol["any_time_allowed"] and not pol["same_day_only"]:
        req_before_days = int(pol["notice_days_before"] or 0)
        if req_before_days > 0:
            min_start_allowed = today_d + timedelta(days=req_before_days)
            if start_date < min_start_allowed:
                if req_before_days == 1:
                    return False, "يجب تقديم الإجازة الاعتيادي قبل تاريخ البداية بـ 24 ساعة على الأقل."
                if req_before_days == 7:
                    return False, "يجب تقديم الإجازة السنوية قبل تاريخ البداية بأسبوع (7 أيام) على الأقل."
                return False, f"يجب تقديم هذه الإجازة قبل تاريخ البداية بـ {req_before_days} يوم على الأقل."

    # 5) شرط مرة واحدة فقط في السنة تحت أي ظرف (مثل السنوية والحج والعمرة)
    if pol["once_per_year"]:
        target_yr = start_date.year
        t_code_cur = str(leave_type.get("code") or "").strip().lower()
        t_name_cur = str(leave_type.get("name_ar") or "").strip()
        already_used_in_year = False
        for r in emp_reqs:
            st_val = str(r.get("status") or "").strip().lower()
            if st_val.startswith("rejected") or st_val.startswith("cancelled"):
                continue
            r_start = parse_date_safe(r.get("start_date"))
            if not r_start or r_start.year != target_yr:
                continue
            r_code = str(r.get("type_code") or "").strip().lower()
            r_name = str(r.get("type_name") or "").strip()
            same_kind = (
                (bool(t_code_cur) and r_code == t_code_cur)
                or (bool(t_name_cur) and r_name == t_name_cur)
                or (_is_annual_leave_type(leave_type) and ("سنو" in r_name or r_code in ("annual", "annual_leave")))
                or (_is_hajj_leave_type(leave_type) and ("حج" in r_name or r_code in ("hajj", "hajj_leave")))
                or (_is_umrah_leave_type(leave_type) and ("عمر" in r_name or r_code in ("umrah", "umrah_leave")))
            )
            if same_kind:
                already_used_in_year = True
                break
        if already_used_in_year:
            return False, f"لا يمكن تقديم ({t_name_cur or 'هذه الإجازة'}) أكثر من مرة واحدة في السنة تحت أي ظرف."

    # 6) الحد الأقصى والأدنى لأيام الطلب الواحد
    if pol["min_days_per_request"] is not None and float(days_requested) < float(pol["min_days_per_request"]):
        return False, f"يجب أن تكون هذه الإجازة {float(pol['min_days_per_request']):g} أيام متصلة على الأقل."

    if pol["max_days_per_request"] is not None and float(days_requested) > float(pol["max_days_per_request"]):
        return False, f"الحد الأقصى المسموح لهذه الإجازة هو {float(pol['max_days_per_request']):g} أيام ولا تُقبل زيادة عنها."

    # 7) الحد الأقصى في الشهر الإداري (مثل الاعتيادي: بحد أقصى يومين في الشهر)
    if pol["max_per_month"] is not None:
        max_m_val = float(pol["max_per_month"])
        existing_by_cycle: Dict[str, float] = {}
        for r in emp_reqs:
            st_val = str(r.get("status") or "").strip().lower()
            if st_val.startswith("rejected") or st_val.startswith("cancelled"):
                continue
            r_code = str(r.get("type_code") or "").strip().lower()
            r_name = str(r.get("type_name") or "").strip()
            t_code_c = str(leave_type.get("code") or "").strip().lower()
            t_name_c = str(leave_type.get("name_ar") or "").strip()
            same_m_type = (
                (bool(t_code_c) and r_code == t_code_c)
                or (bool(t_name_c) and r_name == t_name_c)
                or (_is_regular_leave_type(leave_type) and _is_regular_leave_type(r))
            )
            if not same_m_type:
                continue

            r_start = parse_date_safe(r.get("start_date"))
            r_end = parse_date_safe(r.get("end_date")) or r_start
            if r_start and r_end and r_end >= r_start:
                c_day = r_start
                while c_day <= r_end:
                    ck = get_payroll_cycle_key_for_date(c_day)
                    existing_by_cycle[ck] = existing_by_cycle.get(ck, 0.0) + 1.0
                    c_day += timedelta(days=1)
            elif r_start:
                ck = get_payroll_cycle_key_for_date(r_start)
                existing_by_cycle[ck] = existing_by_cycle.get(ck, 0.0) + float(r.get("days") or 0.0)

        new_by_cycle: Dict[str, float] = {}
        for d_item in req_days_list:
            ck = get_payroll_cycle_key_for_date(d_item)
            new_by_cycle[ck] = new_by_cycle.get(ck, 0.0) + 1.0

        for ck, added_cnt in new_by_cycle.items():
            if (existing_by_cycle.get(ck, 0.0) + added_cnt) > max_m_val:
                if _is_regular_leave_type(leave_type) and abs(max_m_val - 2.0) < 1e-6:
                    return False, "أنت مسموح لك يومين بس في الشهر."
                return False, f"تجاوزت الحد الأقصى المسموح في الشهر ({max_m_val:g} يوم)."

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

    # 8) التحقق من الرصيد إذا كانت الإجازة تخصم من رصيد (اعتيادي أو عارضة)
    deduct_mode = pol["deduct_mode"]
    if deduct_mode in ("annual", "casual"):
        bal_obj = leave_balance if isinstance(leave_balance, dict) else {}
        if deduct_mode == "casual":
            raw_tot = round_leave_days_whole(float(bal_obj.get("casual") or 0))
            raw_used = round_leave_days_whole(float(bal_obj.get("used_casual") or 0))
            avail = round_leave_days_whole(raw_tot - raw_used)
            bal_label_ar = "العارضة"
        else:
            raw_tot = round_leave_days_whole(float(bal_obj.get("annual") or 0))
            raw_used = round_leave_days_whole(float(bal_obj.get("used_annual") or 0))
            avail = round_leave_days_whole(raw_tot - raw_used)
            bal_label_ar = "الاعتيادي"
        if avail <= 0 or float(days_requested) > avail:
            return False, f"لا يوجد رصيد كافٍ من الإجازة ({bal_label_ar})؛ المتاح ({max(0.0, avail):g} يوم) والمطلوب ({float(days_requested):g} يوم)."

    return True, "مقبول"


def determine_initial_approval_route(
    employee: Dict[str, Any],
    all_employees: List[Dict[str, Any]],
    backup_employee: Optional[Dict[str, Any]] = None,
) -> Dict[str, Optional[str]]:
    role = (employee.get("role") or "employee").strip().lower()
    senior_id = str(employee.get("senior_id") or "").strip() or None
    direct_mgr_id = str(employee.get("direct_manager_id") or "").strip() or None

    gm_emps = [e for e in all_employees if (e.get("role") or "").strip().lower() == "general_manager"]
    gm_ids = set()
    for ge in gm_emps:
        for k in (ge.get("id"), ge.get("team_user_id")):
            if k:
                gm_ids.add(str(k).strip())
    gm_id = str(gm_emps[0]["id"]) if gm_emps and gm_emps[0].get("id") else None

    mgr_is_gm = bool(direct_mgr_id and direct_mgr_id in gm_ids)
    eff_mgr_id = None if mgr_is_gm else direct_mgr_id

    if backup_employee and backup_employee.get("id"):
        return {
            "status": "pending_backup",
            "senior_id": senior_id if role == "employee" else None,
            "direct_manager_id": eff_mgr_id,
            "gm_id": gm_id,
        }

    if role == "employee":
        if senior_id:
            return {"status": "pending_senior", "senior_id": senior_id, "direct_manager_id": eff_mgr_id, "gm_id": gm_id}
        if eff_mgr_id:
            return {"status": "pending_manager", "senior_id": None, "direct_manager_id": eff_mgr_id, "gm_id": gm_id}
        return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}

    if role == "senior":
        if eff_mgr_id:
            return {"status": "pending_manager", "senior_id": None, "direct_manager_id": eff_mgr_id, "gm_id": gm_id}
        return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}

    if role == "manager":
        if eff_mgr_id:
            return {"status": "pending_manager", "senior_id": None, "direct_manager_id": eff_mgr_id, "gm_id": gm_id}
        return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}

    return {"status": "pending_gm", "senior_id": None, "direct_manager_id": None, "gm_id": gm_id}


def round_leave_days_whole(val: float) -> float:
    """تقريب أيام رصيد الإجازات إلى عدد صحيح: الكسر >= 0.5 يُقرّب لأعلى، وأقل من 0.5 يُقرّب لأسفل."""
    f_val = float(val or 0.0)
    if f_val <= 0.0:
        return 0.0
    return float(Decimal(str(f_val)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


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
        return round_leave_days_whole(annual_base), round_leave_days_whole(casual_base), "تجديد سنوي كامل"

    h_dt = parse_date_safe(hire_date_val)
    if not h_dt:
        return round_leave_days_whole(annual_base), round_leave_days_whole(casual_base), "افتراضي (بدون تاريخ تعيين)"

    year_start = date(yr, 1, 1)
    year_end = date(yr, 12, 31)

    if h_dt <= year_start:
        return round_leave_days_whole(annual_base), round_leave_days_whole(casual_base), "سنة كاملة"
    if h_dt > year_end:
        return 0.0, 0.0, "تعيين بعد نهاية السنة"

    remaining_months = (12 - h_dt.month) + (1 if h_dt.day <= 15 else 0)
    remaining_months = max(1, min(12, remaining_months))
    ratio = remaining_months / 12.0

    ann_ent = round_leave_days_whole(float(annual_base) * ratio)
    cas_ent = round_leave_days_whole(float(casual_base) * ratio)
    return ann_ent, cas_ent, f"احتساب نسبي ({remaining_months}/12 شهر)"
