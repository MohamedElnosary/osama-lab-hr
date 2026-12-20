from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
import json
import os
import streamlit as st

from db import fetch_table, insert_record, update_record, write_audit_log
from kpi_module import apply_full_rtl_styles, get_effective_org_state, save_org_settings_patch
try:
    from payroll_engine import calculate_penalty_or_reward_amount as _pe_calc_pr
except Exception:
    _pe_calc_pr = None


def _calc_pr_amount_safe(base_salary: float, calc_mode: str, val: float) -> float:
    if callable(_pe_calc_pr):
        try:
            return float(_pe_calc_pr(base_salary, calc_mode, val))
        except Exception:
            pass
    b = float(base_salary or 0.0)
    v = float(val or 0.0)
    if str(calc_mode or "").strip().lower() == "days":
        return round_half_up_2((b / 30.0) * v)
    return round_half_up_2(v)
try:
    from rules_engine import get_payroll_cycle_key_for_date as _re_get_cycle_key
except Exception:
    _re_get_cycle_key = None


def _get_cycle_ym_safe(dt_val: date) -> str:
    if callable(_re_get_cycle_key):
        try:
            return str(_re_get_cycle_key(dt_val))[:7]
        except Exception:
            pass
    if dt_val.day >= 21:
        mo = dt_val.month + 1
        yr = dt_val.year
        if mo > 12:
            mo = 1
            yr += 1
        return f"{yr:04d}-{mo:02d}"
    return f"{dt_val.year:04d}-{dt_val.month:02d}"


from rules_engine import get_effective_permissions, parse_date_safe, round_half_up_2

_SHARED_COMPLAINTS_FILE = "/tmp/osama_lab_complaints_shared.json"
_SEEN_COMPLAINTS_NOTIF_FILE = "/tmp/osama_lab_seen_complaints_notifs.json"

DAY_SCALE_OPTIONS: List[float] = [
    0.25, 0.5,
    1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0,
    5.5, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.5, 10.0,
]


def _format_day_scale(val: float) -> str:
    if abs(val - 0.25) < 1e-6:
        return "ربع يوم (0.25)"
    if abs(val - 0.5) < 1e-6:
        return "نصف يوم (0.5)"
    if float(val).is_integer():
        return f"{int(val)} يوم"
    return f"{val:g} يوم"


def _format_decision_text(dec: Optional[Dict[str, Any]]) -> str:
    if not isinstance(dec, dict) or not dec.get("decision_type"):
        return "—"
    dtype = str(dec.get("decision_type") or "").strip()
    if dtype in ("جزاء", "مكافأة"):
        d_val = float(dec.get("days") or 0.0)
        return f"{dtype} ({_format_day_scale(d_val)})"
    return dtype


def _emp_ids_set(emp: Dict[str, Any]) -> set:
    ids = set()
    for k in ("id", "team_user_id", "employee_no"):
        if emp.get(k) is not None and str(emp.get(k)).strip():
            ids.add(str(emp.get(k)).strip())
    return {x for x in ids if x}


def _read_shared_complaints() -> List[Dict[str, Any]]:
    try:
        if os.path.exists(_SHARED_COMPLAINTS_FILE):
            with open(_SHARED_COMPLAINTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [dict(x) for x in data if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _persist_complaint_record_to_db(rec: Dict[str, Any]) -> None:
    """حفظ أو تحديث الشكوى في جدول complaints وسجل المزامنة المشترك بقاعدة البيانات."""
    clean_payload: Dict[str, Any] = {
        "complaint_type": str(rec.get("complaint_type") or "شكوى مريض"),
        "complaint_scope": str(rec.get("complaint_scope") or ""),
        "branch_name": str(rec.get("branch_name") or ""),
        "visit_no": str(rec.get("visit_no") or ""),
        "title_ar": str(rec.get("title_ar") or ""),
        "details_ar": str(rec.get("details_ar") or ""),
        "complaint_date": str(rec.get("complaint_date") or ""),
        "target_employee_id": str(rec.get("target_employee_id") or "") or None,
        "target_employee_name": str(rec.get("target_employee_name") or ""),
        "senior_id": str(rec.get("senior_id") or "") or None,
        "direct_manager_id": str(rec.get("direct_manager_id") or "") or None,
        "workflow_stage": str(rec.get("workflow_stage") or "pending_employee"),
        "status": str(rec.get("status") or ""),
        "employee_reply": str(rec.get("employee_reply") or ""),
        "senior_reply": str(rec.get("senior_reply") or ""),
        "manager_reply": str(rec.get("manager_reply") or ""),
        "gm_reply": str(rec.get("gm_reply") or ""),
        "chairman_reply": str(rec.get("chairman_reply") or ""),
        "final_decision_type": str(rec.get("final_decision_type") or ""),
        "final_decision_days": float(rec.get("final_decision_days") or 0.0),
        "final_decision_summary": str(rec.get("final_decision_summary") or "—"),
        "created_by": str(rec.get("created_by") or "") or None,
        "created_by_name": str(rec.get("created_by_name") or ""),
    }
    try:
        if rec.get("id"):
            update_record("complaints", rec["id"], clean_payload)
        else:
            inserted = insert_record("complaints", clean_payload)
            if isinstance(inserted, dict) and inserted.get("id"):
                rec["id"] = inserted["id"]
    except Exception as _db_exc:
        st.session_state["last_complaint_db_error"] = str(_db_exc)
    try:
        write_audit_log(
            "complaints_sync_state",
            str(rec.get("_cmp_uid") or ""),
            "مزامنة",
            json.dumps(rec, ensure_ascii=False),
            by_name=str(rec.get("target_employee_name") or ""),
            by_user_id=str(rec.get("created_by") or ""),
        )
    except Exception:
        pass


def _write_shared_complaints(items: List[Dict[str, Any]]) -> None:
    sanitized: List[Dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict):
            sanitized.append(dict(it))
    try:
        with open(_SHARED_COMPLAINTS_FILE, "w", encoding="utf-8") as f:
            json.dump(sanitized, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    try:
        save_org_settings_patch({"saved_complaints_list": sanitized})
    except Exception:
        pass


def _stage_rank(rec: Dict[str, Any]) -> int:
    st_code = str(rec.get("workflow_stage") or "").strip()
    has_rep = 1 if str(rec.get("employee_reply") or "").strip() else 0
    rank_map = {
        "pending_employee": 0,
        "pending_senior": 1,
        "pending_manager": 2,
        "pending_gm_chairman": 3,
        "completed": 4,
    }
    return rank_map.get(st_code, 0) * 10 + has_rep


def _load_all_complaints_safe() -> List[Dict[str, Any]]:
    by_uid: Dict[str, Dict[str, Any]] = {}
    order_uids: List[str] = []

    def _merge_cmp(raw: Dict[str, Any], prefix: str, idx: int) -> None:
        item = dict(raw)
        uid = str(
            item.get("_cmp_uid")
            or item.get("id")
            or f"{prefix}_{idx}_{item.get('created_at', '')}_{item.get('title_ar', '')}"
        ).strip()
        item["_cmp_uid"] = uid
        if uid not in by_uid:
            by_uid[uid] = item
            order_uids.append(uid)
        else:
            existing = by_uid[uid]
            if _stage_rank(item) > _stage_rank(existing):
                merged_item = dict(existing)
                for k_v, v_v in item.items():
                    if v_v not in (None, "", []):
                        merged_item[k_v] = v_v
                by_uid[uid] = merged_item
            else:
                for k_v, v_v in item.items():
                    if existing.get(k_v) in (None, "", []) and v_v not in (None, "", []):
                        existing[k_v] = v_v

    if isinstance(st.session_state.get("local_complaints_store"), list):
        for i_l, c_l in enumerate(st.session_state["local_complaints_store"]):
            if isinstance(c_l, dict):
                _merge_cmp(c_l, "local", i_l)

    for i_s, c_s in enumerate(_read_shared_complaints()):
        _merge_cmp(c_s, "shared", i_s)

    try:
        db_rows = fetch_table("complaints", order_by="created_at", desc=True, limit=1000)
        for i_d, c_d in enumerate(db_rows):
            if isinstance(c_d, dict):
                _merge_cmp(c_d, "db", i_d)
    except Exception:
        pass

    try:
        org_rows = fetch_table("org_settings", limit=2)
        if org_rows and isinstance(org_rows[0], dict):
            eff = get_effective_org_state(org_rows[0])
            saved_list = eff.get("saved_complaints_list")
            if isinstance(saved_list, list):
                for i_o, c_o in enumerate(saved_list):
                    if isinstance(c_o, dict):
                        _merge_cmp(c_o, "org", i_o)
    except Exception:
        pass

    try:
        sync_logs = fetch_table("audit_logs", order_by="created_at", desc=True, limit=500)
        for i_al, al_row in enumerate(sync_logs):
            if not isinstance(al_row, dict):
                continue
            if str(al_row.get("table_name") or "") != "complaints_sync_state":
                continue
            raw_desc = str(al_row.get("details") or al_row.get("description") or "").strip()
            if raw_desc.startswith("{"):
                parsed_c = json.loads(raw_desc)
                if isinstance(parsed_c, dict):
                    _merge_cmp(parsed_c, "audit", i_al)
    except Exception:
        pass

    return [by_uid[u] for u in order_uids if u in by_uid]


def _get_latest_proposed_decision(cmp_item: Dict[str, Any]) -> Dict[str, Any]:
    """إرجاع أحدث قرار مقترح من المراحل السابقة (المدير المباشر ثم السينيور)."""
    if isinstance(cmp_item.get("manager_decision"), dict) and cmp_item["manager_decision"].get("decision_type"):
        return dict(cmp_item["manager_decision"])
    if isinstance(cmp_item.get("senior_decision"), dict) and cmp_item["senior_decision"].get("decision_type"):
        return dict(cmp_item["senior_decision"])
    return {"decision_type": "لفت نظر", "days": 0.0}


def _push_decision_to_payroll_if_needed(
    cmp_item: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: Optional[List[Dict[str, Any]]],
    actor_user_id: str,
) -> None:
    if cmp_item.get("pushed_to_payroll"):
        return
    f_type = str(cmp_item.get("final_decision_type") or "").strip()
    f_days = float(cmp_item.get("final_decision_days") or 0.0)
    if f_type not in ("جزاء", "مكافأة") or f_days <= 0:
        return

    target_emp_id = str(cmp_item.get("target_employee_id") or "").strip()
    if not target_emp_id:
        return

    emp_obj = next(
        (e for e in employees if target_emp_id in _emp_ids_set(e)),
        None,
    )
    if not emp_obj:
        return

    entry_type_code = "penalty" if f_type == "جزاء" else "reward"
    base_sal = float(emp_obj.get("base_salary") or 0.0)
    calc_amt = _calc_pr_amount_safe(base_sal, "days", f_days)
    cmp_dt = parse_date_safe(cmp_item.get("complaint_date")) or date.today()
    pay_ym = _get_cycle_ym_safe(cmp_dt)
    reason_txt = f"قرار شكوى ({cmp_item.get('title_ar') or ''}): {cmp_item.get('final_decision_summary') or f_type}"

    try:
        insert_record("penalties_rewards", {
            "employee_id": emp_obj["id"],
            "entry_type": entry_type_code,
            "calc_mode": "days",
            "issue_date": date.today().isoformat(),
            "payroll_month": pay_ym,
            "value": float(f_days),
            "calculated_amount": calc_amt,
            "title": reason_txt[:120],
            "reason": reason_txt,
            "status": "approved",
            "approved_by_gm": actor_user_id or None,
            "created_by": actor_user_id or None,
        })
        cmp_item["pushed_to_payroll"] = True
    except Exception:
        pass


def _filter_visible_complaints_for_user(
    current_user: Dict[str, Any],
    all_complaints: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    user_role = str(current_user.get("role") or "employee").strip().lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return all_complaints

    my_ids = _emp_ids_set(current_user)
    if not my_ids:
        return []

    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in (employees or []):
        for k_e in _emp_ids_set(e):
            emp_by_any[k_e] = e

    subordinate_ids: set = set()
    if user_role == "senior":
        for e in (employees or []):
            e_ids = _emp_ids_set(e)
            if e_ids & my_ids:
                continue
            sen_id = str(e.get("senior_id") or "").strip()
            sen_obj = emp_by_any.get(sen_id, {}) if sen_id else {}
            sen_all = _emp_ids_set(sen_obj) | ({sen_id} if sen_id else set())
            if sen_all and (sen_all & my_ids):
                subordinate_ids.update(e_ids)
    elif user_role == "manager":
        # Direct reports + anyone whose senior reports to this manager
        my_senior_ids: set = set()
        for e in (employees or []):
            e_ids = _emp_ids_set(e)
            if e_ids & my_ids:
                continue
            dm_id = str(e.get("direct_manager_id") or "").strip()
            dm_obj = emp_by_any.get(dm_id, {}) if dm_id else {}
            dm_all = _emp_ids_set(dm_obj) | ({dm_id} if dm_id else set())
            if dm_all and (dm_all & my_ids):
                subordinate_ids.update(e_ids)
                if str(e.get("role") or "").strip().lower() == "senior":
                    my_senior_ids.update(e_ids)
        if my_senior_ids:
            for e in (employees or []):
                e_ids = _emp_ids_set(e)
                if e_ids & my_ids:
                    continue
                sen_id = str(e.get("senior_id") or "").strip()
                sen_obj = emp_by_any.get(sen_id, {}) if sen_id else {}
                sen_all = _emp_ids_set(sen_obj) | ({sen_id} if sen_id else set())
                if sen_all and (sen_all & my_senior_ids):
                    subordinate_ids.update(e_ids)

    visible: List[Dict[str, Any]] = []
    for c in all_complaints:
        target_id = str(c.get("target_employee_id") or "").strip()
        if not target_id:
            # Internal suggestions / complaints: visible only to their creator or GM/chairman
            creator_id = str(c.get("created_by") or "").strip()
            if creator_id and creator_id in my_ids:
                visible.append(c)
            continue

        target_obj = emp_by_any.get(target_id, {})
        target_ids = _emp_ids_set(target_obj) | {target_id}

        # 1) الشكوى تخص المستخدم نفسه
        if target_ids & my_ids:
            visible.append(c)
            continue

        # 2) الشكوى تخص موظف تحت إشرافه المباشر (سينيور أو مدير مباشر)
        if user_role in ("senior", "manager") and (target_ids & subordinate_ids):
            visible.append(c)
            continue

        # 3) احتياطي لو كان معرف السينيور/المدير المباشر محفوظاً على الشكوى نفسها
        if user_role == "senior":
            c_sen = str(c.get("senior_id") or "").strip()
            c_sen_obj = emp_by_any.get(c_sen, {}) if c_sen else {}
            c_sen_all = _emp_ids_set(c_sen_obj) | ({c_sen} if c_sen else set())
            if c_sen_all and (c_sen_all & my_ids):
                visible.append(c)
        elif user_role == "manager":
            c_mgr = str(c.get("direct_manager_id") or "").strip()
            c_mgr_obj = emp_by_any.get(c_mgr, {}) if c_mgr else {}
            c_mgr_all = _emp_ids_set(c_mgr_obj) | ({c_mgr} if c_mgr else set())
            if c_mgr_all and (c_mgr_all & my_ids):
                visible.append(c)

    return visible

def _derive_automatic_status(rec: Dict[str, Any]) -> str:
    stage = str(rec.get("workflow_stage") or "pending_employee").strip()
    if stage == "completed":
        f_sum = str(rec.get("final_decision_summary") or "").strip()
        return f"مغلقة — القرار النهائي: {f_sum}" if f_sum and f_sum != "—" else "مغلقة"
    if stage == "pending_gm_chairman":
        return "منتقلة إلى المدير العام لقرار الشكوى"
    if stage == "pending_manager":
        return "منتقلة إلى المدير المباشر لقرار الشكوى"
    if stage == "pending_senior":
        return "منتقلة إلى السينيور لقرار الشكوى"
    return "منتقلة إلى الموظف للرد"


def _can_user_reply_as_employee(current_user: Dict[str, Any], cmp_item: Dict[str, Any]) -> bool:
    my_ids = _emp_ids_set(current_user)
    target_id = str(cmp_item.get("target_employee_id") or "").strip()
    stage = str(cmp_item.get("workflow_stage") or "pending_employee").strip()
    has_emp_rep = bool(str(cmp_item.get("employee_reply") or "").strip())
    return bool(target_id and target_id in my_ids and stage == "pending_employee" and not has_emp_rep)


def _can_user_decide_complaint(
    current_user: Dict[str, Any],
    cmp_item: Dict[str, Any],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str]:
    user_role = str(current_user.get("role") or "employee").strip().lower()
    my_ids = _emp_ids_set(current_user)
    target_id = str(cmp_item.get("target_employee_id") or "").strip()
    senior_id = str(cmp_item.get("senior_id") or "").strip()
    mgr_id = str(cmp_item.get("direct_manager_id") or "").strip()
    stage = str(cmp_item.get("workflow_stage") or "pending_employee").strip()

    if stage == "completed":
        return False, ""

    if user_role in ("general_manager", "chairman"):
        if stage == "pending_gm_chairman":
            return True, user_role
        return False, ""

    if user_role == "manager":
        if stage == "pending_manager":
            if not mgr_id or mgr_id in my_ids:
                return True, "manager"
            if employees:
                target_emp = next((e for e in employees if target_id and target_id in _emp_ids_set(e)), None)
                if target_emp and str(target_emp.get("direct_manager_id") or "").strip() in my_ids:
                    return True, "manager"
        return False, ""

    if user_role == "senior":
        if stage == "pending_senior":
            if not senior_id or senior_id in my_ids:
                return True, "senior"
            if employees:
                target_emp = next((e for e in employees if target_id and target_id in _emp_ids_set(e)), None)
                if target_emp and str(target_emp.get("senior_id") or "").strip() in my_ids:
                    return True, "senior"
        return False, ""

    return False, ""


def _build_complaint_notif_key(cmp_item: Dict[str, Any]) -> str:
    return (
        f"cmp_{str(cmp_item.get('_cmp_uid') or cmp_item.get('id') or '')}_"
        f"{str(cmp_item.get('workflow_stage') or '').strip()}_"
        f"{str(cmp_item.get('final_decision_summary') or cmp_item.get('employee_reply') or '').strip()}"
    )


def _load_seen_complaints_notifs(uid: str) -> set:
    out = set(st.session_state.get(f"seen_complaints_notif_ids_{uid}") or [])
    try:
        if os.path.exists(_SEEN_COMPLAINTS_NOTIF_FILE):
            with open(_SEEN_COMPLAINTS_NOTIF_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get(uid), list):
                out.update(str(x) for x in data[uid])
    except Exception:
        pass
    return out


def _save_seen_complaints_notifs(uid: str, seen_set: set) -> None:
    st.session_state[f"seen_complaints_notif_ids_{uid}"] = list(seen_set)
    try:
        raw_m: Dict[str, Any] = {}
        if os.path.exists(_SEEN_COMPLAINTS_NOTIF_FILE):
            with open(_SEEN_COMPLAINTS_NOTIF_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                raw_m = loaded
        raw_m[uid] = list(seen_set)
        with open(_SEEN_COMPLAINTS_NOTIF_FILE, "w", encoding="utf-8") as f:
            json.dump(raw_m, f, ensure_ascii=False)
    except Exception:
        pass


def _collect_user_complaint_notif_keys(
    current_user: Dict[str, Any],
    all_complaints: List[Dict[str, Any]],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    my_ids = _emp_ids_set(current_user)
    if not my_ids:
        return []
    user_role = str(current_user.get("role") or "employee").strip().lower()
    emp_by_any: Dict[str, Dict[str, Any]] = {}
    for e in (employees or []):
        for k_e in _emp_ids_set(e):
            emp_by_any[k_e] = e

    visible = _filter_visible_complaints_for_user(current_user, all_complaints, employees=employees)
    keys: List[str] = []
    for c in visible:
        target_id = str(c.get("target_employee_id") or "").strip()
        target_obj = emp_by_any.get(target_id, {}) if target_id else {}
        target_ids = _emp_ids_set(target_obj) | ({target_id} if target_id else set())

        senior_id = str(c.get("senior_id") or target_obj.get("senior_id") or "").strip()
        sen_obj = emp_by_any.get(senior_id, {}) if senior_id else {}
        sen_ids = _emp_ids_set(sen_obj) | ({senior_id} if senior_id else set())

        mgr_id = str(c.get("direct_manager_id") or target_obj.get("direct_manager_id") or "").strip()
        mgr_obj = emp_by_any.get(mgr_id, {}) if mgr_id else {}
        mgr_ids = _emp_ids_set(mgr_obj) | ({mgr_id} if mgr_id else set())

        stage = str(c.get("workflow_stage") or "pending_employee").strip()

        if (target_ids & my_ids) and stage == "pending_employee":
            keys.append(_build_complaint_notif_key(c))
        elif user_role == "senior" and (sen_ids & my_ids) and stage == "pending_senior":
            keys.append(_build_complaint_notif_key(c))
        elif user_role == "manager" and (mgr_ids & my_ids) and stage == "pending_manager":
            keys.append(_build_complaint_notif_key(c))
        elif user_role in ("general_manager", "chairman") and stage == "pending_gm_chairman":
            keys.append(_build_complaint_notif_key(c))
    return keys

def mark_complaints_notifications_seen(
    current_user: Dict[str, Any],
    all_complaints: Optional[List[Dict[str, Any]]] = None,
    employees: Optional[List[Dict[str, Any]]] = None,
) -> None:
    uid = str(current_user.get("id") or "").strip()
    if not uid:
        return
    cmps = all_complaints if all_complaints is not None else _load_all_complaints_safe()
    all_keys = _collect_user_complaint_notif_keys(current_user, cmps, employees=employees)
    seen_set = _load_seen_complaints_notifs(uid)
    seen_set.update(all_keys)
    _save_seen_complaints_notifs(uid, seen_set)
    st.session_state[f"complaints_notif_acked_len_{uid}"] = len(all_keys)


def get_complaints_notifications_count(
    current_user: Dict[str, Any],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """حساب عدد إشعارات الشكاوى والاقتراحات غير المقروءة للمستخدم الحالي."""
    uid = str(current_user.get("id") or "").strip()
    if not uid:
        return 0
    cmps = _load_all_complaints_safe()
    all_keys = _collect_user_complaint_notif_keys(current_user, cmps, employees=employees)
    acked_len = st.session_state.get(f"complaints_notif_acked_len_{uid}")
    if isinstance(acked_len, int) and len(all_keys) <= acked_len:
        return 0
    seen_ids = _load_seen_complaints_notifs(uid)
    return sum(1 for k in all_keys if k not in seen_ids)


def _render_complaints_table(rows: List[Dict[str, Any]], cols_rtl: List[str]) -> None:
    if not rows:
        return
    th_html = "".join(f"<th>{c}</th>" for c in cols_rtl)
    tr_list: List[str] = []
    for r in rows:
        tds = "".join(f"<td>{r.get(c) or '—'}</td>" for c in cols_rtl)
        tr_list.append(f"<tr>{tds}</tr>")
    html = (
        "<style>"
        ".cmp-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
        ".cmp-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:8px;overflow:hidden;}"
        ".cmp-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14px !important;padding:10px 8px;border:1px solid #cbd5e1;text-align:center !important;white-space:nowrap;}"
        ".cmp-tbl td{padding:9px 8px;border:1px solid #e2e8f0;font-size:14px !important;font-weight:700;color:#0f172a;text-align:center !important;}"
        ".cmp-tbl tbody tr:nth-child(even) td{background:#f8fafc;}"
        "</style>"
        f"<div class='cmp-tbl-wrap'><table class='cmp-tbl'><thead><tr>{th_html}</tr></thead><tbody>{''.join(tr_list)}</tbody></table></div>"
    )
    st.markdown(html, unsafe_allow_html=True)


import json as _cmp_json

def _cmp_parse_perms(emp_obj: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(emp_obj, dict):
        return {}
    raw = emp_obj.get("permissions")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            p_ld = _cmp_json.loads(raw)
            if isinstance(p_ld, dict):
                return dict(p_ld)
        except Exception:
            pass
    return {}


def _cmp_bool(p_d: Dict[str, Any], key: str, default_v: bool) -> bool:
    if key not in p_d or p_d[key] is None:
        return bool(default_v)
    v = p_d[key]
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    return bool(v)


def render_complaints_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    penalties_rewards: Optional[List[Dict[str, Any]]] = None,
    departments: Optional[List[Dict[str, Any]]] = None,
) -> None:
    apply_full_rtl_styles()
    if st.session_state.get("last_complaint_db_error"):
        st.warning(f"⚠️ تنبيه حفظ قاعدة البيانات (complaints): {st.session_state.pop('last_complaint_db_error')}")
    all_complaints = _load_all_complaints_safe()
    mark_complaints_notifications_seen(current_user, all_complaints, employees=employees)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id") or "")
    user_role = str(current_user.get("role") or "employee").strip().lower()
    raw_p = _cmp_parse_perms(current_user)

    if user_role == "general_manager":
        can_create_patient_complaint = True
        can_view_reply_tab = True
        can_view_decision_tab = True
        can_view_patient_log_tab = True
        can_create_internal_suggestion = True
        can_manage_internal_items = True
        can_view_internal_log_tab = True
    else:
        can_create_patient_complaint = _cmp_bool(raw_p, "create_complaints", False) and not bool(perms.get("is_monitor_only"))
        can_view_reply_tab = _cmp_bool(raw_p, "sub_cmp_reply", False)
        can_view_decision_tab = _cmp_bool(raw_p, "sub_cmp_decision", False)
        can_view_patient_log_tab = _cmp_bool(raw_p, "sub_cmp_log", False)
        can_create_internal_suggestion = _cmp_bool(raw_p, "sub_cmp_int_create", False) and not bool(perms.get("is_monitor_only"))
        can_manage_internal_items = _cmp_bool(raw_p, "sub_cmp_int_reply", False)
        can_view_internal_log_tab = _cmp_bool(raw_p, "sub_cmp_int_log", False)
        if can_create_patient_complaint and not can_view_reply_tab and not can_view_decision_tab and user_role == "employee":
            can_view_patient_log_tab = False

    st.markdown(
        """
        <style>
            .cmp-subtabs-box [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 6px !important;
                justify-content: center !important;
                align-items: center !important;
                margin: 6px auto 14px auto !important;
            }
            .cmp-subtabs-box [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .cmp-subtabs-box .stButton > button,
            .cmp-subtabs-box .stButton > button p,
            .cmp-subtabs-box .stButton > button span {
                font-weight: 800 !important;
                font-size: 12.2px !important;
                padding: 0.24rem 0.56rem !important;
                min-height: 32px !important;
                line-height: 1.2 !important;
                white-space: nowrap !important;
                text-overflow: clip !important;
                overflow: visible !important;
            }
            .cmp-sec-title {
                font-size: 16.5px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 10px 0 8px 0 !important;
            }
            .cmp-lbl-center {
                font-size: 14px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .cmp-form-box input,
            .cmp-form-box textarea,
            .cmp-form-box [data-baseweb="select"] > div,
            .cmp-form-box [data-baseweb="select"] span,
            .cmp-form-box [data-testid="stDateInput"] input {
                text-align: center !important;
                justify-content: center !important;
                font-weight: 700 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    tab_defs: List[Tuple[str, str]] = []
    if can_create_patient_complaint:
        tab_defs.append(("patient_cmp", "🏥 تسجيل شكوى مريض"))
    if can_view_reply_tab:
        tab_defs.append(("patient_reply", "✍️ الرد على شكوى المريض"))
    if can_view_decision_tab:
        tab_defs.append(("patient_decision", "⚖️ قرار الشكوى"))
    if can_view_patient_log_tab:
        tab_defs.append(("patient_log", "📋 سجل شكاوى المرضى"))
    if can_create_internal_suggestion:
        tab_defs.append(("internal_create", "💡 الاقتراحات والشكاوى الداخلية"))
    if can_manage_internal_items:
        tab_defs.append(("internal_reply", "💬 الرد على الاقتراحات والشكاوى الداخلية"))
    if can_view_internal_log_tab:
        tab_defs.append(("internal_log", "🗂️ سجل الاقتراحات والشكاوى الداخلية"))

    if not tab_defs:
        st.info("الشاشة مفعّلة بدون أي صلاحيات فرعية حالياً.")
        return

    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get("cmp_active_sub_tab") not in valid_keys:
        st.session_state["cmp_active_sub_tab"] = valid_keys[0]

    with st.container(key="subtabs_pill_cmp"):
        t_cols = st.columns(len(tab_defs))
        for i_t, (tk, tl) in enumerate(tab_defs):
            with t_cols[i_t]:
                if st.button(
                    tl,
                    key=f"cmp_tab_btn_{tk}",
                    type="primary" if st.session_state["cmp_active_sub_tab"] == tk else "secondary",
                ):
                    st.session_state["cmp_active_sub_tab"] = tk
                    st.rerun()

    active_tab = st.session_state["cmp_active_sub_tab"]

    patient_emp_choices: Dict[str, Any] = {}
    for e in employees:
        if (e.get("status") or "active") == "active" and e.get("name_ar"):
            patient_emp_choices[f"{e.get('name_ar')} (#{e.get('employee_no')})"] = e

    dept_rows_list: List[Dict[str, Any]] = list(departments or [])
    if not dept_rows_list:
        try:
            dept_rows_list = fetch_table("departments", order_by="code", limit=200) or []
        except Exception:
            dept_rows_list = []
    branch_names_list: List[str] = [
        str(d.get("name") or "").strip()
        for d in dept_rows_list
        if str(d.get("name") or "").strip()
    ]
    if not branch_names_list:
        branch_names_list = ["الفرع الرئيسي"]

    patient_complaint_scopes: List[str] = [
        "تسجيل حالة",
        "سحب عينات",
        "تسليم نتايج",
        "كول سنتر",
        "خطأ نتيجة في وحدة الهرمونات",
        "خطأ نتيجة في وحدة الكيمياء",
        "خطأ نتيجة في وحدة البارا",
        "خطأ نتيجة في وحدة الميكروبيولوجي",
        "خطأ نتيجة في وحدة الهيماتولوجي",
        "نظافة المكان",
    ]

    visible_cmps = _filter_visible_complaints_for_user(current_user, all_complaints, employees=employees)
    patient_items = [
        c for c in visible_cmps
        if not bool(c.get("is_internal_suggestion")) and str(c.get("complaint_type") or "").strip() == "شكوى مريض"
    ]
    internal_items = [
        c for c in visible_cmps
        if bool(c.get("is_internal_suggestion")) or str(c.get("complaint_type") or "").strip() in ("اقتراح", "شكوى", "اقتراح / شكوى داخلية")
    ]

    def _save_complaint_mutation(updated_rec: Dict[str, Any], c_uid: str, audit_msg: str) -> None:
        updated_rec["status"] = _derive_automatic_status(updated_rec)
        _persist_complaint_record_to_db(updated_rec)
        merged_updated: List[Dict[str, Any]] = []
        replaced_flag = False
        for item_x in all_complaints:
            if str(item_x.get("_cmp_uid") or "") == c_uid:
                merged_updated.append(updated_rec)
                replaced_flag = True
            else:
                merged_updated.append(dict(item_x))
        if not replaced_flag:
            merged_updated.insert(0, updated_rec)
        st.session_state["local_complaints_store"] = merged_updated
        _write_shared_complaints(merged_updated)
        write_audit_log(
            "complaints",
            "workflow_step",
            "تعديل",
            audit_msg,
            by_name=str(current_user.get("name_ar") or ""),
            by_user_id=user_id,
        )

    if active_tab == "patient_cmp" and can_create_patient_complaint:
        st.markdown('<div class="cmp-sec-title">تسجيل شكوى مريض</div>', unsafe_allow_html=True)
        st.markdown('<div class="cmp-form-box">', unsafe_allow_html=True)
        if not patient_emp_choices:
            st.warning("لا توجد أسماء موظفين متاحة حالياً.")
        else:
            with st.form("create_patient_complaint_form", clear_on_submit=True):
                c1, c2, c3 = st.columns([2.2, 1.4, 1.4])
                with c1:
                    st.markdown('<div class="cmp-lbl-center">الموظف المعني بالشكوى</div>', unsafe_allow_html=True)
                    target_lbl_p = st.selectbox(
                        "الموظف المعني بالشكوى",
                        list(patient_emp_choices.keys()),
                        label_visibility="collapsed",
                    )
                with c2:
                    st.markdown('<div class="cmp-lbl-center">رقم الزيارة</div>', unsafe_allow_html=True)
                    visit_no_p = st.text_input(
                        "رقم الزيارة",
                        placeholder="أدخل رقم الزيارة",
                        label_visibility="collapsed",
                    )
                with c3:
                    st.markdown('<div class="cmp-lbl-center">التاريخ</div>', unsafe_allow_html=True)
                    cmp_dt_p = st.date_input("التاريخ", value=date.today(), label_visibility="collapsed")

                f_col1, f_col2 = st.columns(2)
                with f_col1:
                    st.markdown('<div class="cmp-lbl-center">الشكوى خاصة بـ</div>', unsafe_allow_html=True)
                    cmp_scope_p = st.selectbox(
                        "الشكوى خاصة بـ",
                        patient_complaint_scopes,
                        label_visibility="collapsed",
                    )
                with f_col2:
                    st.markdown('<div class="cmp-lbl-center">الفرع</div>', unsafe_allow_html=True)
                    cmp_branch_p = st.selectbox(
                        "الفرع",
                        branch_names_list,
                        label_visibility="collapsed",
                    )

                st.markdown('<div class="cmp-lbl-center">تفاصيل شكوى المريض</div>', unsafe_allow_html=True)
                cmp_details_p = st.text_area(
                    "تفاصيل شكوى المريض",
                    placeholder="اكتب تفاصيل شكوى المريض كاملة هنا...",
                    label_visibility="collapsed",
                )

                _, mid_btn_p, _ = st.columns([1.6, 1.8, 1.6])
                with mid_btn_p:
                    sub_cmp_p = st.form_submit_button("💾 حفظ شكوى المريض", type="primary", use_container_width=True)

                if sub_cmp_p:
                    clean_d = str(cmp_details_p or "").strip()
                    clean_visit = str(visit_no_p or "").strip()
                    if not clean_d:
                        st.error("❌ يرجى كتابة تفاصيل شكوى المريض.")
                    else:
                        target_emp_obj = patient_emp_choices[target_lbl_p]
                        target_id = str(target_emp_obj.get("id") or "")
                        target_name = str(target_emp_obj.get("name_ar") or "")
                        t_sen_id = str(target_emp_obj.get("senior_id") or "").strip()
                        t_mgr_id = str(target_emp_obj.get("direct_manager_id") or "").strip()

                        uid_cmp = f"cmp_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}_{user_id}"
                        auto_title = f"{cmp_scope_p} — {target_name}" + (f" (زيارة #{clean_visit})" if clean_visit else "")

                        rec_obj: Dict[str, Any] = {
                            "_cmp_uid": uid_cmp,
                            "complaint_type": "شكوى مريض",
                            "complaint_scope": cmp_scope_p,
                            "branch_name": cmp_branch_p,
                            "visit_no": clean_visit,
                            "title_ar": auto_title,
                            "details_ar": clean_d,
                            "complaint_date": cmp_dt_p.isoformat(),
                            "target_employee_id": target_id,
                            "target_employee_name": target_name,
                            "senior_id": t_sen_id,
                            "direct_manager_id": t_mgr_id,
                            "workflow_stage": "pending_employee" if target_id else "pending_gm_chairman",
                            "status": "منتقلة إلى الموظف للرد" if target_id else "منتقلة إلى المدير العام لقرار الشكوى",
                            "employee_reply": "",
                            "senior_reply": "",
                            "manager_reply": "",
                            "gm_reply": "",
                            "chairman_reply": "",
                            "senior_decision": None,
                            "manager_decision": None,
                            "gm_decision": None,
                            "chairman_decision": None,
                            "proposed_decision": None,
                            "final_decision_type": "",
                            "final_decision_days": 0.0,
                            "final_decision_summary": "—",
                            "pushed_to_payroll": False,
                            "created_by": user_id,
                            "created_by_name": str(current_user.get("name_ar") or ""),
                            "created_at": datetime.utcnow().isoformat() + "Z",
                        }

                        _persist_complaint_record_to_db(rec_obj)
                        if not isinstance(st.session_state.get("local_complaints_store"), list):
                            st.session_state["local_complaints_store"] = []
                        st.session_state["local_complaints_store"].insert(0, rec_obj)
                        _write_shared_complaints(st.session_state["local_complaints_store"] + all_complaints)

                        write_audit_log(
                            "complaints",
                            "create_patient_complaint",
                            "إضافة",
                            f"تسجيل شكوى مريض ({cmp_scope_p}) للموظف {target_name} — فرع {cmp_branch_p}",
                            by_name=str(current_user.get("name_ar") or ""),
                            by_user_id=user_id,
                        )
                        st.session_state["cmp_active_sub_tab"] = "patient_log"
                        st.success("✅ تم حفظ شكوى المريض وإرسالها للموظف للرد.")
                        st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_tab == "patient_reply":
        emp_actionable = [c for c in patient_items if _can_user_reply_as_employee(current_user, c)]
        if not emp_actionable:
            st.info("لا توجد شكاوى مريض بانتظار ردك حالياً.")
            return

        for idx_ac, picked_c in enumerate(emp_actionable, start=1):
            c_uid = str(picked_c.get("_cmp_uid") or idx_ac)
            with st.container(border=True):
                st.markdown(f'<div class="cmp-sec-title">شكوى {idx_ac}</div>', unsafe_allow_html=True)

                hdr_row = [{
                    "اسم الموظف": picked_c.get("target_employee_name") or "—",
                    "رقم الزيارة": picked_c.get("visit_no") or "—",
                    "الشكوى خاصة بـ": picked_c.get("complaint_scope") or "—",
                    "الفرع": picked_c.get("branch_name") or "—",
                }]
                _render_complaints_table(
                    hdr_row,
                    ["اسم الموظف", "رقم الزيارة", "الشكوى خاصة بـ", "الفرع"],
                )

                st.markdown('<div class="cmp-lbl-center">تفاصيل</div>', unsafe_allow_html=True)
                st.text_area(
                    "تفاصيل",
                    value=str(picked_c.get("details_ar") or ""),
                    disabled=True,
                    height=85,
                    key=f"cmp_emp_det_{c_uid}_{idx_ac}",
                    label_visibility="collapsed",
                )

                with st.form(f"cmp_emp_reply_form_{c_uid}_{idx_ac}"):
                    st.markdown('<div class="cmp-lbl-center">الرد</div>', unsafe_allow_html=True)
                    reply_box_val = st.text_area(
                        "الرد",
                        placeholder="اكتب ردك هنا...",
                        label_visibility="collapsed",
                    )

                    _, sub_c_col, _ = st.columns([1.6, 1.8, 1.6])
                    with sub_c_col:
                        sub_reply_btn = st.form_submit_button("💾 إرسال الرد", type="primary", use_container_width=True)

                    if sub_reply_btn:
                        clean_r = str(reply_box_val or "").strip()
                        updated_rec = dict(picked_c)
                        updated_rec["employee_reply"] = clean_r

                        t_emp_id_lookup = str(updated_rec.get("target_employee_id") or "").strip()
                        emp_record_found = next(
                            (e for e in employees if t_emp_id_lookup and t_emp_id_lookup in _emp_ids_set(e)),
                            None,
                        )
                        t_sen_id = str(updated_rec.get("senior_id") or (emp_record_found or {}).get("senior_id") or "").strip()
                        t_mgr_id = str(updated_rec.get("direct_manager_id") or (emp_record_found or {}).get("direct_manager_id") or "").strip()
                        updated_rec["senior_id"] = t_sen_id
                        updated_rec["direct_manager_id"] = t_mgr_id

                        gm_ids = set()
                        for _e_top in employees:
                            if str(_e_top.get("role") or "").strip().lower() in ("general_manager", "chairman"):
                                gm_ids.update(_emp_ids_set(_e_top))

                        mgr_is_gm = bool(t_mgr_id and t_mgr_id in gm_ids)

                        if t_sen_id:
                            updated_rec["workflow_stage"] = "pending_senior"
                        elif t_mgr_id and not mgr_is_gm:
                            updated_rec["workflow_stage"] = "pending_manager"
                        else:
                            updated_rec["workflow_stage"] = "pending_gm_chairman"

                        _save_complaint_mutation(
                            updated_rec,
                            c_uid,
                            f"رد الموظف على شكوى ({updated_rec.get('title_ar')})",
                        )
                        st.session_state["cmp_active_sub_tab"] = "patient_log"
                        st.success("✅ تم إرسال الرد وتحويل الشكوى إلى الخطوة التالية.")
                        st.rerun()

    elif active_tab == "patient_decision" and can_view_decision_tab:
        dec_actionable = []
        for c in patient_items:
            ok_d, d_role = _can_user_decide_complaint(current_user, c, employees=employees)
            if ok_d:
                dec_actionable.append((c, d_role))

        if not dec_actionable:
            st.info("لا توجد شكاوى بانتظار اتخاذ أو اعتماد القرار حالياً.")
            return

        for idx_d, (picked_c, actor_role_tag) in enumerate(dec_actionable, start=1):
            c_uid = str(picked_c.get("_cmp_uid") or idx_d)
            with st.container(border=True):
                st.markdown(f'<div class="cmp-sec-title">قرار الشكوى {idx_d}</div>', unsafe_allow_html=True)

                hdr_row = [{
                    "اسم الموظف": picked_c.get("target_employee_name") or "—",
                    "رقم الزيارة": picked_c.get("visit_no") or "—",
                    "الشكوى خاصة بـ": picked_c.get("complaint_scope") or "—",
                    "الفرع": picked_c.get("branch_name") or "—",
                }]
                _render_complaints_table(
                    hdr_row,
                    ["اسم الموظف", "رقم الزيارة", "الشكوى خاصة بـ", "الفرع"],
                )

                st.markdown('<div class="cmp-lbl-center">تفاصيل</div>', unsafe_allow_html=True)
                st.text_area(
                    "تفاصيل",
                    value=str(picked_c.get("details_ar") or ""),
                    disabled=True,
                    height=80,
                    key=f"cmp_dec_det_{c_uid}_{idx_d}",
                    label_visibility="collapsed",
                )

                emp_rep_txt = str(picked_c.get("employee_reply") or "").strip()
                st.markdown('<div class="cmp-lbl-center">رد الموظف</div>', unsafe_allow_html=True)
                st.text_area(
                    "رد الموظف",
                    value=emp_rep_txt if emp_rep_txt else "—",
                    disabled=True,
                    height=70,
                    key=f"cmp_dec_erep_{c_uid}_{idx_d}",
                    label_visibility="collapsed",
                )

                prev_dec = picked_c.get("proposed_decision")
                if not isinstance(prev_dec, dict) or not prev_dec.get("decision_type"):
                    prev_dec = _get_latest_proposed_decision(picked_c)

                prev_dec_txt = _format_decision_text(prev_dec)

                if actor_role_tag == "senior":
                    d_col1, d_col2 = st.columns(2)
                    with d_col1:
                        st.markdown('<div class="cmp-lbl-center">القرار</div>', unsafe_allow_html=True)
                        dec_type_choice = st.selectbox(
                            "القرار",
                            ["جزاء", "مكافأة", "لفت نظر", "شكر"],
                            key=f"sen_dec_type_{c_uid}_{idx_d}",
                            label_visibility="collapsed",
                        )
                    with d_col2:
                        if dec_type_choice in ("جزاء", "مكافأة"):
                            st.markdown('<div class="cmp-lbl-center">عدد الأيام (من ربع يوم إلى 10 أيام)</div>', unsafe_allow_html=True)
                            dec_days_val = st.selectbox(
                                "عدد الأيام",
                                DAY_SCALE_OPTIONS,
                                format_func=_format_day_scale,
                                key=f"sen_dec_days_{c_uid}_{idx_d}",
                                label_visibility="collapsed",
                            )
                        else:
                            dec_days_val = 0.0
                            st.caption(f"قرار ({dec_type_choice}) لا يتطلب تحديد أيام.")

                    with st.form(f"sen_dec_form_{c_uid}_{idx_d}"):
                        _, b_col_s, _ = st.columns([1.6, 1.8, 1.6])
                        with b_col_s:
                            sub_sen_btn = st.form_submit_button("💾 حفظ قرار السينيور", type="primary", use_container_width=True)

                        if sub_sen_btn:
                            updated_rec = dict(picked_c)
                            dec_obj = {"decision_type": dec_type_choice, "days": float(dec_days_val)}
                            updated_rec["senior_decision"] = dec_obj
                            updated_rec["proposed_decision"] = dec_obj

                            t_emp_id_lookup = str(updated_rec.get("target_employee_id") or "").strip()
                            emp_record_found = next(
                                (e for e in employees if t_emp_id_lookup and t_emp_id_lookup in _emp_ids_set(e)),
                                None,
                            )
                            t_mgr_id = str(updated_rec.get("direct_manager_id") or (emp_record_found or {}).get("direct_manager_id") or "").strip()
                            gm_ids = set()
                            for _e_top in employees:
                                if str(_e_top.get("role") or "").strip().lower() in ("general_manager", "chairman"):
                                    gm_ids.update(_emp_ids_set(_e_top))
                            mgr_is_gm = bool(t_mgr_id and t_mgr_id in gm_ids)

                            if t_mgr_id and not mgr_is_gm:
                                updated_rec["workflow_stage"] = "pending_manager"
                            else:
                                updated_rec["workflow_stage"] = "pending_gm_chairman"

                            _save_complaint_mutation(
                                updated_rec,
                                c_uid,
                                f"قرار السينيور على شكوى ({updated_rec.get('title_ar')}): {_format_decision_text(dec_obj)}",
                            )
                            st.success("✅ تم حفظ قرار السينيور وتوجيه الشكوى.")
                            st.rerun()

                else:
                    # المدير المباشر أو المدير العام أو رئيس مجلس الإدارة: يرى القرار السابق ويختار (موافقة) أو (تغيير)
                    st.info(f"⚖️ القرار الحالي المقترح: **{prev_dec_txt}**")

                    mode_col, _ = st.columns([1.6, 2.4])
                    with mode_col:
                        st.markdown('<div class="cmp-lbl-center">الإجراء على القرار</div>', unsafe_allow_html=True)
                        action_choice = st.selectbox(
                            "الإجراء على القرار",
                            ["موافقة", "تغيير"],
                            key=f"mgr_gm_act_{c_uid}_{actor_role_tag}_{idx_d}",
                            label_visibility="collapsed",
                        )

                    if action_choice == "تغيير":
                        ch_c1, ch_c2 = st.columns(2)
                        with ch_c1:
                            st.markdown('<div class="cmp-lbl-center">القرار الجديد</div>', unsafe_allow_html=True)
                            new_dec_type = st.selectbox(
                                "القرار الجديد",
                                ["جزاء", "مكافأة", "لفت نظر", "شكر"],
                                key=f"mgr_gm_new_type_{c_uid}_{actor_role_tag}_{idx_d}",
                                label_visibility="collapsed",
                            )
                        with ch_c2:
                            if new_dec_type in ("جزاء", "مكافأة"):
                                st.markdown('<div class="cmp-lbl-center">عدد الأيام (من ربع يوم إلى 10 أيام)</div>', unsafe_allow_html=True)
                                new_dec_days = st.selectbox(
                                    "عدد الأيام",
                                    DAY_SCALE_OPTIONS,
                                    format_func=_format_day_scale,
                                    key=f"mgr_gm_new_days_{c_uid}_{actor_role_tag}_{idx_d}",
                                    label_visibility="collapsed",
                                )
                            else:
                                new_dec_days = 0.0
                                st.caption(f"قرار ({new_dec_type}) لا يتطلب تحديد أيام.")
                        chosen_dec_obj = {"decision_type": new_dec_type, "days": float(new_dec_days)}
                    else:
                        chosen_dec_obj = dict(prev_dec)

                    with st.form(f"mgr_gm_dec_form_{c_uid}_{actor_role_tag}_{idx_d}"):
                        _, b_col_mg, _ = st.columns([1.6, 1.8, 1.6])
                        with b_col_mg:
                            btn_mg_lbl = (
                                "💾 اعتماد القرار النهائي"
                                if actor_role_tag in ("general_manager", "chairman")
                                else "💾 حفظ وتوجيه للمدير العام"
                            )
                            sub_mg_btn = st.form_submit_button(btn_mg_lbl, type="primary", use_container_width=True)

                        if sub_mg_btn:
                            updated_rec = dict(picked_c)
                            updated_rec["proposed_decision"] = chosen_dec_obj

                            if actor_role_tag == "manager":
                                updated_rec["manager_decision"] = chosen_dec_obj
                                updated_rec["workflow_stage"] = "pending_gm_chairman"
                                _save_complaint_mutation(
                                    updated_rec,
                                    c_uid,
                                    f"قرار المدير المباشر ({action_choice}) على شكوى ({updated_rec.get('title_ar')}): {_format_decision_text(chosen_dec_obj)}",
                                )
                                st.success("✅ تم حفظ قرار المدير المباشر وتوجيه الشكوى إلى المدير العام.")
                            else:
                                if actor_role_tag == "general_manager":
                                    updated_rec["gm_decision"] = chosen_dec_obj
                                else:
                                    updated_rec["chairman_decision"] = chosen_dec_obj

                                f_txt = _format_decision_text(chosen_dec_obj)
                                updated_rec["final_decision_type"] = str(chosen_dec_obj.get("decision_type") or "")
                                updated_rec["final_decision_days"] = float(chosen_dec_obj.get("days") or 0.0)
                                updated_rec["final_decision_summary"] = f_txt
                                updated_rec["workflow_stage"] = "completed"

                                _push_decision_to_payroll_if_needed(
                                    updated_rec,
                                    employees=employees,
                                    penalties_rewards=penalties_rewards,
                                    actor_user_id=user_id,
                                )
                                _save_complaint_mutation(
                                    updated_rec,
                                    c_uid,
                                    f"اعتماد القرار النهائي ({action_choice}) على شكوى ({updated_rec.get('title_ar')}): {f_txt}",
                                )
                                st.success("✅ تم اعتماد القرار النهائي وإغلاق الشكوى.")
                            st.rerun()

    elif active_tab == "patient_log":
        st.markdown('<div class="cmp-sec-title">سجل شكاوى المرضى</div>', unsafe_allow_html=True)
        if not patient_items:
            st.info("لا توجد شكاوى مرضى مسجلة حالياً.")
            return

        tbl_rows: List[Dict[str, Any]] = []
        for idx_c, c in enumerate(patient_items, start=1):
            d_p = parse_date_safe(c.get("complaint_date"))
            dt_disp = d_p.strftime("%d/%m/%Y") if d_p else str(c.get("complaint_date") or "")[:10]
            tbl_rows.append({
                "مسلسل": idx_c,
                "رقم الزيارة": c.get("visit_no") or "—",
                "التاريخ": dt_disp or "—",
                "الموظف المعني": c.get("target_employee_name") or "—",
                "الشكوى خاصة بـ": c.get("complaint_scope") or "—",
                "الفرع": c.get("branch_name") or "—",
                "التفاصيل": c.get("details_ar") or "—",
                "رد الموظف": c.get("employee_reply") or "—",
                "حالة الشكوى": _derive_automatic_status(c),
                "القرار النهائي": c.get("final_decision_summary") or "—",
            })

        _render_complaints_table(
            tbl_rows,
            ["مسلسل", "رقم الزيارة", "التاريخ", "الموظف المعني", "الشكوى خاصة بـ", "الفرع", "التفاصيل", "رد الموظف", "حالة الشكوى", "القرار النهائي"],
        )

    elif active_tab == "internal_create" and can_create_internal_suggestion:
        st.markdown('<div class="cmp-sec-title">الاقتراحات والشكاوى الداخلية</div>', unsafe_allow_html=True)
        st.markdown('<div class="cmp-form-box">', unsafe_allow_html=True)
        with st.form("create_suggestion_or_complaint_form", clear_on_submit=True):
            s1, s2 = st.columns(2)
            with s1:
                st.markdown('<div class="cmp-lbl-center">النوع</div>', unsafe_allow_html=True)
                picked_sug_type = st.selectbox(
                    "النوع",
                    ["اقتراح", "شكوى"],
                    label_visibility="collapsed",
                )
            with s2:
                st.markdown('<div class="cmp-lbl-center">التاريخ</div>', unsafe_allow_html=True)
                cmp_dt_s = st.date_input("التاريخ", value=date.today(), label_visibility="collapsed")

            st.markdown('<div class="cmp-lbl-center">التفاصيل</div>', unsafe_allow_html=True)
            cmp_details_s = st.text_area("التفاصيل", placeholder="اكتب التفاصيل هنا...", label_visibility="collapsed")

            _, mid_btn_s, _ = st.columns([1.6, 1.8, 1.6])
            with mid_btn_s:
                sub_cmp_s = st.form_submit_button("💾 إرسال", type="primary", use_container_width=True)

            if sub_cmp_s:
                clean_d = str(cmp_details_s or "").strip()
                if not clean_d:
                    st.error("❌ يرجى كتابة التفاصيل.")
                else:
                    uid_cmp = f"cmp_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}_{user_id}"
                    short_title = clean_d[:60] + ("..." if len(clean_d) > 60 else "")
                    rec_obj: Dict[str, Any] = {
                        "_cmp_uid": uid_cmp,
                        "complaint_type": picked_sug_type,
                        "is_internal_suggestion": True,
                        "title_ar": short_title,
                        "details_ar": clean_d,
                        "complaint_date": cmp_dt_s.isoformat(),
                        "target_employee_id": "",
                        "target_employee_name": "المدير العام ورئيس مجلس الإدارة",
                        "senior_id": "",
                        "direct_manager_id": "",
                        "workflow_stage": "pending_gm_chairman",
                        "status": "منتقلة إلى المدير العام ورئيس مجلس الإدارة",
                        "employee_reply": "",
                        "senior_reply": "",
                        "manager_reply": "",
                        "gm_reply": "",
                        "chairman_reply": "",
                        "senior_decision": None,
                        "manager_decision": None,
                        "gm_decision": None,
                        "chairman_decision": None,
                        "final_decision_type": "",
                        "final_decision_days": 0.0,
                        "final_decision_summary": "—",
                        "pushed_to_payroll": False,
                        "created_by": user_id,
                        "created_by_name": str(current_user.get("name_ar") or ""),
                        "created_at": datetime.utcnow().isoformat() + "Z",
                    }

                    if not isinstance(st.session_state.get("local_complaints_store"), list):
                        st.session_state["local_complaints_store"] = []
                    st.session_state["local_complaints_store"].insert(0, rec_obj)
                    _write_shared_complaints(st.session_state["local_complaints_store"] + all_complaints)

                    write_audit_log(
                        "complaints",
                        "create_internal_suggestion",
                        "إضافة",
                        f"إرسال ({picked_sug_type}) داخلي إلى المدير العام ورئيس مجلس الإدارة",
                        by_name=str(current_user.get("name_ar") or ""),
                        by_user_id=user_id,
                    )
                    st.session_state["cmp_active_sub_tab"] = "internal_log"
                    st.success(f"✅ تم إرسال ({picked_sug_type}) إلى المدير العام ورئيس مجلس الإدارة بنجاح.")
                    st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    elif active_tab == "internal_reply" and can_manage_internal_items:
        st.markdown('<div class="cmp-sec-title">الرد على الاقتراحات والشكاوى الداخلية</div>', unsafe_allow_html=True)
        if not internal_items:
            st.info("لا توجد اقتراحات أو شكاوى داخلية متاحة للرد حالياً.")
            return

        int_pick_map = {
            f"#{i + 1} — {c.get('complaint_type')} | مقدم الطلب: {c.get('created_by_name') or '—'} | الحالة: {c.get('status')}": c
            for i, c in enumerate(internal_items)
        }
        sel_int_lbl = st.selectbox("اختر اقتراحاً أو شكوى داخلية للرد", list(int_pick_map.keys()), key="int_cmp_reply_sel")
        picked_int = int_pick_map[sel_int_lbl]

        with st.container(border=True):
            st.markdown(f"**النوع:** {picked_int.get('complaint_type') or '—'} | **مقدم الطلب:** {picked_int.get('created_by_name') or '—'}")
            st.markdown(f"**التفاصيل:** {picked_int.get('details_ar') or '—'}")

            with st.form(f"int_cmp_reply_form_{picked_int.get('_cmp_uid')}"):
                st.markdown('<div class="cmp-lbl-center">رد الإدارة</div>', unsafe_allow_html=True)
                int_reply_txt = st.text_area("رد الإدارة", value=str(picked_int.get("gm_reply") or picked_int.get("chairman_reply") or ""), label_visibility="collapsed")

                st.markdown('<div class="cmp-lbl-center">حالة الطلب</div>', unsafe_allow_html=True)
                int_st_opts = ["تم الاطلاع والرد", "قيد الدراسة", "مغلق"]
                cur_ist = str(picked_int.get("status") or "")
                picked_ist = st.selectbox("حالة الطلب", int_st_opts, index=int_st_opts.index(cur_ist) if cur_ist in int_st_opts else 0, label_visibility="collapsed")

                _, mid_ir_btn, _ = st.columns([1.6, 1.8, 1.6])
                with mid_ir_btn:
                    sub_ir_btn = st.form_submit_button("💾 حفظ الرد", type="primary", use_container_width=True)

                if sub_ir_btn:
                    upd_int = dict(picked_int)
                    upd_int["gm_reply"] = int_reply_txt.strip()
                    upd_int["chairman_reply"] = int_reply_txt.strip()
                    upd_int["status"] = picked_ist
                    upd_int["workflow_stage"] = "completed"

                    t_uid = str(picked_int.get("_cmp_uid") or "")
                    merged_u: List[Dict[str, Any]] = []
                    found_i = False
                    for ix in all_complaints:
                        if str(ix.get("_cmp_uid") or "") == t_uid:
                            merged_u.append(upd_int)
                            found_i = True
                        else:
                            merged_u.append(dict(ix))
                    if not found_i:
                        merged_u.insert(0, upd_int)

                    st.session_state["local_complaints_store"] = merged_u
                    _write_shared_complaints(merged_u)
                    st.success("✅ تم حفظ الرد وتحديث الحالة بنجاح.")
                    st.rerun()

    else:
        st.markdown('<div class="cmp-sec-title">سجل الاقتراحات والشكاوى الداخلية</div>', unsafe_allow_html=True)
        if not internal_items:
            st.info("لا توجد اقتراحات أو شكاوى داخلية مسجلة حالياً.")
            return

        sug_rows: List[Dict[str, Any]] = []
        for idx_s, c in enumerate(internal_items, start=1):
            d_p = parse_date_safe(c.get("complaint_date"))
            dt_disp = d_p.strftime("%d/%m/%Y") if d_p else str(c.get("complaint_date") or "")[:10]
            admin_resp = str(c.get("gm_reply") or c.get("chairman_reply") or "").strip()
            sug_rows.append({
                "مسلسل": idx_s,
                "النوع": c.get("complaint_type") or "—",
                "التاريخ": dt_disp or "—",
                "مقدم الطلب": c.get("created_by_name") or "—",
                "التفاصيل": c.get("details_ar") or "—",
                "الحالة": c.get("status") or "—",
                "رد الإدارة": admin_resp or "—",
            })

        _render_complaints_table(
            sug_rows,
            ["مسلسل", "النوع", "التاريخ", "مقدم الطلب", "التفاصيل", "الحالة", "رد الإدارة"],
        )
