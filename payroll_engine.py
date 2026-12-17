from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple
from rules_engine import calculate_unpaid_leave_progressive_days, parse_date_safe, round_half_up_2


APPROVED_ADVANCE_STATUSES = {"gm_approved", "approved"}


def is_advance_approved(adv: Dict[str, Any]) -> bool:
    st_val = str((adv or {}).get("status") or "").strip().lower()
    return st_val in APPROVED_ADVANCE_STATUSES


def get_payroll_cycle_bounds(payroll_month: str) -> Tuple[date, date]:
    try:
        parts = payroll_month.strip().split("-")
        yr = int(parts[0])
        mo = int(parts[1])
        end_dt = date(yr, mo, 20)
    except Exception:
        today = date.today()
        end_dt = date(today.year, today.month, 20)

    prev_yr = end_dt.year - 1 if end_dt.month == 1 else end_dt.year
    prev_mo = 12 if end_dt.month == 1 else end_dt.month - 1
    start_dt = date(prev_yr, prev_mo, 21)
    return start_dt, end_dt


def _parse_hhmm(val: Any) -> Optional[Tuple[int, int]]:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.hour, val.minute
    if isinstance(val, time):
        return val.hour, val.minute
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 5 and ":" in s:
            try:
                p = s.split(":")
                return int(p[0]), int(p[1])
            except ValueError:
                return None
    return None


def _emp_id_set(employee: Dict[str, Any]) -> set:
    return {str(x) for x in [employee.get("id"), employee.get("team_user_id")] if x}


def evaluate_attendance_record(
    check_in_str: str,
    check_out_str: str,
    scheduled_start_str: str,
    scheduled_end_str: str,
    grace_late_minutes: int = 15,
    grace_early_minutes: int = 5,
    is_leave_day: bool = False,
    employee: Optional[Dict[str, Any]] = None,
    overtime_requires_approval: bool = True,
) -> Dict[str, Any]:
    if is_leave_day:
        return {
            "late_minutes": 0,
            "early_leave_minutes": 0,
            "overtime_minutes": 0,
            "overtime_status": "none",
        }

    emp_start = _parse_hhmm((employee or {}).get("work_start_time"))
    emp_end = _parse_hhmm((employee or {}).get("work_end_time"))
    s_start = emp_start or _parse_hhmm(scheduled_start_str) or (9, 0)
    s_end = emp_end or _parse_hhmm(scheduled_end_str) or (17, 0)

    cin = _parse_hhmm(check_in_str)
    cout = _parse_hhmm(check_out_str)

    start_mins = s_start[0] * 60 + s_start[1]
    end_mins = s_end[0] * 60 + s_end[1]
    if end_mins <= start_mins:
        end_mins += 24 * 60

    late_mins = 0
    if cin is not None:
        cin_mins = cin[0] * 60 + cin[1]
        diff_in = cin_mins - start_mins
        if diff_in > grace_late_minutes:
            late_mins = int(diff_in)

    early_mins = 0
    overtime_mins = 0
    if cout is not None:
        cout_mins = cout[0] * 60 + cout[1]
        if cout_mins < start_mins:
            cout_mins += 24 * 60
        if cout_mins < end_mins:
            diff_out = end_mins - cout_mins
            if diff_out > grace_early_minutes:
                early_mins = int(diff_out)
        elif cout_mins > end_mins:
            overtime_mins = int(cout_mins - end_mins)

    if overtime_mins > 0:
        ot_status = "pending_senior" if overtime_requires_approval else "approved"
    else:
        ot_status = "none"

    return {
        "late_minutes": late_mins,
        "early_leave_minutes": early_mins,
        "overtime_minutes": overtime_mins,
        "overtime_status": ot_status,
    }


def calculate_penalty_or_reward_amount(base_salary: float, calc_mode: str, value: float) -> float:
    mode = (calc_mode or "amount").strip().lower()
    val = float(value or 0)
    if mode == "days":
        day_rate = float(base_salary or 0) / 30.0
        return round_half_up_2(day_rate * val)
    return round_half_up_2(val)


def calculate_advance_schedule(
    total_amount: float,
    repayment_mode: str,
    installments_count: int = 1,
    manual_installment: float = 0.0,
) -> Dict[str, Any]:
    tot = round_half_up_2(float(total_amount or 0))
    mode = (repayment_mode or "single_month").strip().lower()

    if mode == "single_month" or installments_count <= 1:
        return {
            "installments_count": 1,
            "monthly_installment": tot,
            "last_installment_amount": tot,
        }

    cnt = max(1, int(installments_count))
    if mode == "manual_installment" and float(manual_installment or 0) > 0:
        inst = round_half_up_2(float(manual_installment))
        full_months = int(tot // inst)
        rem = round_half_up_2(tot - (inst * full_months))
        if rem > 0:
            return {
                "installments_count": full_months + 1,
                "monthly_installment": inst,
                "last_installment_amount": rem,
            }
        return {
            "installments_count": max(1, full_months),
            "monthly_installment": inst,
            "last_installment_amount": inst,
        }

    base_inst = round_half_up_2(tot / cnt)
    last_inst = round_half_up_2(tot - (base_inst * (cnt - 1)))
    if last_inst <= 0:
        base_inst = round_half_up_2(tot / cnt)
        last_inst = base_inst

    return {
        "installments_count": cnt,
        "monthly_installment": base_inst,
        "last_installment_amount": last_inst,
    }


def _month_diff(start_ym: str, target_ym: str) -> int:
    try:
        sy, sm = [int(x) for x in start_ym.strip()[:7].split("-")]
        ty, tm = [int(x) for x in target_ym.strip()[:7].split("-")]
        return (ty - sy) * 12 + (tm - sm)
    except Exception:
        return 0


def _add_ym_offset_pe(ym_str: str, offset_m: int) -> str:
    try:
        yr, mo = [int(x) for x in str(ym_str or "").strip()[:7].split("-")]
    except Exception:
        return str(ym_str or "")[:7]
    tot = (yr * 12 + (mo - 1)) + int(offset_m)
    return f"{tot // 12:04d}-{(tot % 12) + 1:02d}"


def _parse_deferrals_pe(adv: Dict[str, Any], default_target_ym: str = "") -> Tuple[List[Dict[str, str]], set]:
    """
    إرجاع:
    - قائمة الترحيلات المرتبة [{"from": "2026-12", "to": "2027-01"}]
    - مجموعة الأشهر المرحّلة (التي تم نقلها من هذا الشهر)
    """
    import json as _pe_json_d

    def_pairs: List[Dict[str, str]] = []
    deferred_from_set: set = set()

    raw_pairs = adv.get("deferrals")
    parsed_pairs = None
    if isinstance(raw_pairs, list):
        parsed_pairs = raw_pairs
    elif isinstance(raw_pairs, str) and raw_pairs.strip():
        try:
            tmp_p = _pe_json_d.loads(raw_pairs)
            if isinstance(tmp_p, list):
                parsed_pairs = tmp_p
        except Exception:
            parsed_pairs = None

    if parsed_pairs:
        for item in parsed_pairs:
            if not isinstance(item, dict):
                continue
            f_ym = str(item.get("from") or item.get("from_ym") or "").strip()[:7]
            t_ym = str(item.get("to") or item.get("to_ym") or "").strip()[:7]
            if f_ym:
                deferred_from_set.add(f_ym)
                if not t_ym:
                    t_ym = _add_ym_offset_pe(f_ym, 1)
                def_pairs.append({"from": f_ym, "to": t_ym})

    raw_def = adv.get("deferred_months")
    legacy_months: List[str] = []
    if isinstance(raw_def, list):
        legacy_months = [str(x).strip()[:7] for x in raw_def if str(x).strip()]
    elif isinstance(raw_def, str) and raw_def.strip():
        try:
            parsed_d = _pe_json_d.loads(raw_def)
            if isinstance(parsed_d, list):
                legacy_months = [str(x).strip()[:7] for x in parsed_d if str(x).strip()]
        except Exception:
            legacy_months = [p.strip()[:7] for p in raw_def.split(",") if p.strip()]

    for lm in legacy_months:
        if lm not in deferred_from_set:
            deferred_from_set.add(lm)
            t_guess = default_target_ym or _add_ym_offset_pe(lm, 1)
            def_pairs.append({"from": lm, "to": t_guess})

    return def_pairs, deferred_from_set


def get_advance_effective_schedule(adv: Dict[str, Any], fallback_ym: str = "") -> List[Dict[str, Any]]:
    """
    بناء الجدول الفعلي للأقساط بالترتيب الزمني بعد تطبيق أي ترحيل:
    - القسط المرحّل من شهر (from) يُزال من (from) ويُوضع في الشهر المرحّل إليه (to).
    - إذا تم ترحيل قسط (2026-12) إلى (2027-01)، يصبح شهر السداد الفعلي (2027-01) ولا يوجد شيء في (2026-12).
    """
    rem_amt = round_half_up_2(float(adv.get("remaining_amount") or 0))
    if rem_amt <= 0 or str(adv.get("status") or "").strip().lower() == "settled":
        return []

    start_m = str(adv.get("start_payroll_month") or fallback_ym)[:7]
    cnt = max(1, int(adv.get("installments_count") or 1))
    m_inst = round_half_up_2(float(adv.get("monthly_installment") or rem_amt))
    l_inst = round_half_up_2(float(adv.get("last_installment_amount") or m_inst))

    def_pairs, deferred_from_set = _parse_deferrals_pe(adv)

    # بناء الأقساط الأصلية المجدولة
    raw_slots: List[Dict[str, Any]] = []
    rem_left = rem_amt
    for idx_s in range(cnt):
        if rem_left <= 0:
            break
        slot_ym = _add_ym_offset_pe(start_m, idx_s)
        inst_amt = l_inst if idx_s == cnt - 1 else m_inst
        inst_amt = round_half_up_2(min(rem_left, inst_amt))
        if inst_amt <= 0:
            continue
        raw_slots.append({
            "ym": slot_ym,
            "installment_no": idx_s + 1,
            "installments_count": cnt,
            "amount": inst_amt,
        })
        rem_left = round_half_up_2(rem_left - inst_amt)

    # نقل الأقساط التي تم ترحيلها من شهرها إلى الشهر المرحّل إليه
    moved_slots: List[Dict[str, Any]] = []
    kept_slots: List[Dict[str, Any]] = []

    pair_by_from: Dict[str, str] = {}
    for dp in def_pairs:
        if dp.get("from") and dp.get("to"):
            pair_by_from[dp["from"]] = dp["to"]

    for sl in raw_slots:
        if sl["ym"] in deferred_from_set:
            dest_ym = pair_by_from.get(sl["ym"])
            if not dest_ym:
                base_last = max([s["ym"] for s in raw_slots] or [sl["ym"]])
                dest_ym = _add_ym_offset_pe(base_last, 1)
            moved_slots.append({
                "ym": dest_ym,
                "installment_no": sl["installment_no"],
                "installments_count": sl["installments_count"],
                "amount": sl["amount"],
            })
        else:
            kept_slots.append(dict(sl))

    # إذا لم يكن هناك قسط أصلي مسجل في الشهر المرحّل منه (مثلاً سلفة مستوردة)، ننقل قسطاً من المتبقي إلى شهر الترحيل
    if not moved_slots and def_pairs:
        for dp in def_pairs:
            f_ym = dp.get("from") or ""
            t_ym = dp.get("to") or ""
            if t_ym and rem_amt > 0:
                amt_m = round_half_up_2(min(rem_amt, m_inst if m_inst > 0 else rem_amt))
                moved_slots.append({
                    "ym": t_ym,
                    "installment_no": 1,
                    "installments_count": max(1, cnt),
                    "amount": amt_m,
                })

    combined = kept_slots + moved_slots
    combined.sort(key=lambda x: str(x.get("ym") or ""))
    return combined


def get_employee_monthly_advances_summary(
    employee_id: str,
    payroll_month: str,
    advances: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    حساب السلف المستحقة للخصم في شهر محدد:
    - لا يتم احتساب أو خصم أي سلفة إلا بعد اعتمادها رسمياً (gm_approved / approved).
    - يراعي السداد النقدي/الكاش المسجل للشهر أو المخصوم من الرصيد المتبقي.
    - يراعي الترحيل بحيث لا تُخصم من الشهر المرحّل منه وتُخصم من الشهر المرحّل إليه.
    """
    import json as _pe_json2

    total_due = 0.0
    items: List[Dict[str, Any]] = []
    target_ym = str(payroll_month or "")[:7]

    for adv in advances:
        if str(adv.get("employee_id")) != str(employee_id):
            continue
        if not is_advance_approved(adv):
            continue
        if str(adv.get("status") or "").strip().lower() == "settled":
            continue
        rem_amt = round_half_up_2(float(adv.get("remaining_amount") or 0))
        if rem_amt <= 0:
            continue

        raw_paid_map = adv.get("paid_by_month")
        paid_map: Dict[str, float] = {}
        if isinstance(raw_paid_map, dict):
            for pk, pv in raw_paid_map.items():
                try:
                    paid_map[str(pk).strip()[:7]] = round_half_up_2(float(pv or 0))
                except Exception:
                    pass
        elif isinstance(raw_paid_map, str) and raw_paid_map.strip():
            try:
                pm_d = _pe_json2.loads(raw_paid_map)
                if isinstance(pm_d, dict):
                    for pk, pv in pm_d.items():
                        paid_map[str(pk).strip()[:7]] = round_half_up_2(float(pv or 0))
            except Exception:
                pass

        eff_sched = get_advance_effective_schedule(adv, fallback_ym=target_ym)
        # حساب إجمالي المسدد والمخصوم مسبقاً من الجدول الفعلي بحيث يخصم السداد من الشهر المراد تسديده بدقة
        paid_total_map = round_half_up_2(sum(float(v or 0.0) for v in paid_map.values()))
        # نطرح المسدد من الأقساط المطابقة للشهر المحدد في paid_map أولاً، ثم أي فائض إضافي من أول الأقساط
        rem_paid_credit = paid_total_map
        for pm_k, pm_v in paid_map.items():
            pm_amt_c = round_half_up_2(float(pm_v or 0.0))
            if pm_amt_c <= 0:
                continue
            for sl in eff_sched:
                if str(sl.get("ym") or "")[:7] == str(pm_k)[:7] and float(sl.get("_avail_amt", sl.get("amount") or 0)) > 0:
                    cur_av = round_half_up_2(float(sl.get("_avail_amt", sl.get("amount") or 0)))
                    ded_now = round_half_up_2(min(cur_av, pm_amt_c))
                    sl["_avail_amt"] = round_half_up_2(cur_av - ded_now)
                    pm_amt_c = round_half_up_2(pm_amt_c - ded_now)
                    rem_paid_credit = round_half_up_2(max(0.0, rem_paid_credit - ded_now))
                    if pm_amt_c <= 0:
                        break
        if rem_paid_credit > 0:
            for sl in eff_sched:
                if rem_paid_credit <= 0:
                    break
                cur_av = round_half_up_2(float(sl.get("_avail_amt", sl.get("amount") or 0)))
                if cur_av > 0:
                    ded_now = round_half_up_2(min(cur_av, rem_paid_credit))
                    sl["_avail_amt"] = round_half_up_2(cur_av - ded_now)
                    rem_paid_credit = round_half_up_2(rem_paid_credit - ded_now)

        for sl in eff_sched:
            if str(sl.get("ym") or "")[:7] != target_ym:
                continue
            net_inst_due = round_half_up_2(float(sl.get("_avail_amt", sl.get("amount") or 0)))
            due = round_half_up_2(min(rem_amt, net_inst_due))

            if due > 0:
                total_due = round_half_up_2(total_due + due)
                items.append({
                    "advance_id": adv.get("id"),
                    "installment_no": int(sl.get("installment_no") or 1),
                    "installments_count": int(sl.get("installments_count") or 1),
                    "due_amount": due,
                    "remaining_after": round_half_up_2(rem_amt - due),
                })

    return {"total_due": total_due, "items": items}


def extract_active_fixed_allowances(employee: Dict[str, Any]) -> Dict[str, float]:
    """استخراج بنود المكافآت الثابتة المفعّلة للموظف (أكبر من صفر)."""
    raw_fa = employee.get("fixed_allowances")
    if not isinstance(raw_fa, dict):
        return {}
    active_fa: Dict[str, float] = {}
    for k, v in raw_fa.items():
        lbl = str(k or "").strip()
        try:
            amt = round_half_up_2(float(v or 0))
        except (ValueError, TypeError):
            amt = 0.0
        if lbl and amt > 0:
            active_fa[lbl] = amt
    return active_fa


def _compute_approved_unpaid_leave_deduction_in_cycle(
    emp_ids: set,
    cycle_start: date,
    cycle_end: date,
    day_rate: float,
    leave_requests: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """حساب خصم الإجازة بالخصم المعتمدة داخل دورة المرتب بالنظام التصاعدي."""
    if not leave_requests or day_rate <= 0:
        return {"unpaid_days": 0.0, "deduction_days": 0.0, "deduction_amount": 0.0}

    unpaid_approved: List[Dict[str, Any]] = []
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "")
        req_usr = str(lr.get("employee_user_id") or "")
        if req_emp not in emp_ids and (not req_usr or req_usr not in emp_ids):
            continue
        if str(lr.get("status") or "").strip().lower() != "approved":
            continue

        t_code = str(lr.get("type_code") or "").strip().lower()
        t_name = str(lr.get("type_name") or "").strip()
        if t_code not in ("unpaid", "deduction", "unpaid_leave") and ("بالخصم" not in t_name):
            continue

        s_dt = parse_date_safe(lr.get("start_date"))
        e_dt = parse_date_safe(lr.get("end_date")) or s_dt
        if not s_dt or not e_dt or e_dt < s_dt:
            continue

        overlap_days = 0.0
        cur = s_dt
        while cur <= e_dt:
            if cycle_start <= cur <= cycle_end:
                overlap_days += 1.0
            cur += timedelta(days=1)

        if overlap_days > 0:
            unpaid_approved.append({"start": s_dt, "days": overlap_days})

    unpaid_approved.sort(key=lambda x: x["start"])

    cumulative_unpaid_days = 0.0
    total_deduction_days = 0.0
    for item in unpaid_approved:
        d_item = float(item["days"])
        step_ded_days = calculate_unpaid_leave_progressive_days(cumulative_unpaid_days, d_item)
        total_deduction_days = round_half_up_2(total_deduction_days + step_ded_days)
        cumulative_unpaid_days = round_half_up_2(cumulative_unpaid_days + d_item)

    deduction_amount = round_half_up_2(total_deduction_days * day_rate)
    return {
        "unpaid_days": cumulative_unpaid_days,
        "deduction_days": total_deduction_days,
        "deduction_amount": deduction_amount,
    }


def compute_employee_monthly_payroll(
    employee: Dict[str, Any],
    payroll_month: str,
    shift: Optional[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    official_holidays: List[Dict[str, Any]],
    grace_late_minutes: int = 15,
    grace_early_minutes: int = 5,
    leave_requests: Optional[List[Dict[str, Any]]] = None,
    overtime_requires_approval: bool = True,
) -> Dict[str, Any]:
    emp_id = str(employee.get("id") or "")
    emp_ids = _emp_id_set(employee)
    base_salary = round_half_up_2(float(employee.get("base_salary") or 0))
    day_rate = base_salary / 30.0 if base_salary > 0 else 0.0
    work_hours = float(employee.get("work_hours") or 8.0)
    if work_hours <= 0:
        work_hours = 8.0
    hour_rate = day_rate / work_hours if day_rate > 0 else 0.0

    cycle_start, cycle_end = get_payroll_cycle_bounds(payroll_month)

    holiday_days_count = 0
    for hol in official_holidays:
        if hol.get("active", True) is False:
            continue
        if not hol.get("add_day_to_payroll"):
            continue
        s_h = parse_date_safe(hol.get("start_date")) or parse_date_safe(hol.get("holiday_date"))
        e_h = parse_date_safe(hol.get("end_date")) or s_h
        if s_h and e_h and e_h >= s_h:
            cur_h = s_h
            while cur_h <= e_h:
                if cycle_start <= cur_h <= cycle_end:
                    holiday_days_count += 1
                cur_h += timedelta(days=1)

    holiday_bonus = round_half_up_2(holiday_days_count * day_rate)

    variable_rewards_total = 0.0
    penalties_deduction = 0.0

    for pr in penalties_rewards:
        if str(pr.get("employee_id") or "") not in emp_ids:
            continue
        if (pr.get("status") or "").lower() != "approved":
            continue
        pm = str(pr.get("payroll_month") or "")[:7]
        iss_dt = parse_date_safe(pr.get("issue_date"))
        in_cycle = (pm == payroll_month[:7]) or (iss_dt is not None and cycle_start <= iss_dt <= cycle_end)
        if not in_cycle:
            continue

        amt = float(pr.get("calculated_amount") or 0)
        etype = (pr.get("entry_type") or "").lower()
        if etype == "reward":
            variable_rewards_total = round_half_up_2(variable_rewards_total + amt)
        elif etype == "penalty":
            penalties_deduction = round_half_up_2(penalties_deduction + amt)

    active_fixed_allowances = extract_active_fixed_allowances(employee)
    fixed_allowances_total = round_half_up_2(sum(active_fixed_allowances.values()))
    rewards_total = round_half_up_2(variable_rewards_total + fixed_allowances_total)

    adv_summary = get_employee_monthly_advances_summary(emp_id, payroll_month, advances)
    advances_deduction = round_half_up_2(adv_summary["total_due"])

    unpaid_info = _compute_approved_unpaid_leave_deduction_in_cycle(
        emp_ids=emp_ids,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
        day_rate=day_rate,
        leave_requests=leave_requests,
    )
    unpaid_leave_deduction = round_half_up_2(unpaid_info["deduction_amount"])

    total_late_mins = 0
    total_early_mins = 0
    approved_ot_mins = 0

    for att in attendance_logs:
        if str(att.get("employee_id") or "") not in emp_ids:
            continue
        w_dt = parse_date_safe(att.get("work_date"))
        if not w_dt or not (cycle_start <= w_dt <= cycle_end):
            continue

        total_late_mins += int(att.get("late_minutes") or 0)
        total_early_mins += int(att.get("early_leave_minutes") or 0)

        ot_m = int(att.get("overtime_minutes") or 0)
        ot_st = (att.get("overtime_status") or "").strip().lower()
        is_ot_counted = (ot_st == "approved") if overtime_requires_approval else (ot_st != "rejected")
        if ot_m > 0 and is_ot_counted:
            approved_ot_mins += ot_m

    late_deduction = round_half_up_2(((total_late_mins + total_early_mins) / 60.0) * hour_rate)
    overtime_pay = round_half_up_2((approved_ot_mins / 60.0) * hour_rate)

    net_salary = round_half_up_2(
        base_salary
        + holiday_bonus
        + rewards_total
        + overtime_pay
        - advances_deduction
        - penalties_deduction
        - unpaid_leave_deduction
        - late_deduction
    )

    return {
        "employee_id": emp_id,
        "employee_no": employee.get("employee_no"),
        "name_ar": employee.get("name_ar"),
        "job_title": employee.get("job_title"),
        "payroll_month": payroll_month[:7],
        "cycle_start": cycle_start.isoformat(),
        "cycle_end": cycle_end.isoformat(),
        "base_salary": base_salary,
        "holiday_days": holiday_days_count,
        "holiday_bonus": holiday_bonus,
        "variable_rewards_total": variable_rewards_total,
        "fixed_allowances": active_fixed_allowances,
        "fixed_allowances_total": fixed_allowances_total,
        "rewards_total": rewards_total,
        "overtime_minutes": approved_ot_mins,
        "overtime_pay": overtime_pay,
        "advances_deduction": advances_deduction,
        "unpaid_leave_days": unpaid_info["unpaid_days"],
        "unpaid_leave_deduction_days": unpaid_info["deduction_days"],
        "unpaid_leave_deduction": unpaid_leave_deduction,
        "penalties_deduction": penalties_deduction,
        "late_minutes": total_late_mins,
        "early_leave_minutes": total_early_mins,
        "late_deduction": late_deduction,
        "net_salary": net_salary,
    }


def build_employee_period_summary(
    employee: Dict[str, Any],
    start_date: date,
    end_date: date,
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    overtime_requires_approval: bool = True,
) -> Dict[str, Any]:
    emp_ids = _emp_id_set(employee)
    emp_id = str(employee.get("id") or "")

    approved_leaves_days = 0.0
    for lr in leave_requests:
        req_emp = str(lr.get("employee_id") or "")
        req_usr = str(lr.get("employee_user_id") or "")
        if req_emp not in emp_ids and (not req_usr or req_usr not in emp_ids):
            continue
        if (lr.get("status") or "").lower() != "approved":
            continue
        s_dt = parse_date_safe(lr.get("start_date"))
        if s_dt and start_date <= s_dt <= end_date:
            approved_leaves_days += float(lr.get("days") or 0)

    late_days_count = 0
    total_late_minutes = 0
    approved_ot_minutes = 0

    for att in attendance_logs:
        if str(att.get("employee_id") or "") not in emp_ids:
            continue
        w_dt = parse_date_safe(att.get("work_date"))
        if not w_dt or not (start_date <= w_dt <= end_date):
            continue
        lm = int(att.get("late_minutes") or 0)
        if lm > 0:
            late_days_count += 1
            total_late_minutes += lm
        ot_m = int(att.get("overtime_minutes") or 0)
        ot_st_s = (att.get("overtime_status") or "").strip().lower()
        is_ot_s_counted = (ot_st_s == "approved") if overtime_requires_approval else (ot_st_s != "rejected")
        if ot_m > 0 and is_ot_s_counted:
            approved_ot_minutes += ot_m

    total_penalties = 0.0
    total_rewards = 0.0
    for pr in penalties_rewards:
        if str(pr.get("employee_id") or "") not in emp_ids:
            continue
        if (pr.get("status") or "").lower() != "approved":
            continue
        i_dt = parse_date_safe(pr.get("issue_date"))
        if i_dt and start_date <= i_dt <= end_date:
            amt = float(pr.get("calculated_amount") or 0)
            if (pr.get("entry_type") or "").lower() == "penalty":
                total_penalties += amt
            elif (pr.get("entry_type") or "").lower() == "reward":
                total_rewards += amt

    total_advances = 0.0
    for adv in advances:
        if str(adv.get("employee_id") or "") != emp_id and str(adv.get("employee_id") or "") not in emp_ids:
            continue
        if not is_advance_approved(adv):
            continue
        r_dt = parse_date_safe(adv.get("request_date"))
        if r_dt and start_date <= r_dt <= end_date:
            total_advances += float(adv.get("total_amount") or 0)

    return {
        "approved_leaves_days": round_half_up_2(approved_leaves_days),
        "late_days_count": late_days_count,
        "total_late_minutes": total_late_minutes,
        "approved_ot_minutes": approved_ot_minutes,
        "total_penalties": round_half_up_2(total_penalties),
        "total_rewards": round_half_up_2(total_rewards),
        "total_advances": round_half_up_2(total_advances),
    }
