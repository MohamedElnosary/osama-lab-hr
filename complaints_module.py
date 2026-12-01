from datetime import date, datetime
from typing import Any, Dict, List, Optional
import json
import os
import streamlit as st

from db import fetch_table, insert_record, update_record, write_audit_log
from kpi_module import apply_full_rtl_styles, get_effective_org_state, save_org_settings_patch
from rules_engine import get_effective_permissions, parse_date_safe

_SHARED_COMPLAINTS_FILE = "/tmp/osama_lab_complaints_shared.json"
_SEEN_COMPLAINTS_NOTIF_FILE = "/tmp/osama_lab_seen_complaints_notifs.json"


def _emp_ids_set(emp: Dict[str, Any]) -> set:
    ids = set()
    if emp.get("id"):
        ids.add(str(emp["id"]).strip())
    if emp.get("team_user_id"):
        ids.add(str(emp["team_user_id"]).strip())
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


def _load_all_complaints_safe() -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen_uids = set()

    def _add_cmp(raw: Dict[str, Any], prefix: str, idx: int) -> None:
        item = dict(raw)
        uid = str(
            item.get("_cmp_uid")
            or item.get("id")
            or f"{prefix}_{idx}_{item.get('created_at', '')}_{item.get('title_ar', '')}"
        ).strip()
        item["_cmp_uid"] = uid
        if uid in seen_uids:
            return
        seen_uids.add(uid)
        merged.append(item)

    if isinstance(st.session_state.get("local_complaints_store"), list):
        for i_l, c_l in enumerate(st.session_state["local_complaints_store"]):
            if isinstance(c_l, dict):
                _add_cmp(c_l, "local", i_l)

    for i_s, c_s in enumerate(_read_shared_complaints()):
        _add_cmp(c_s, "shared", i_s)

    try:
        db_rows = fetch_table("complaints", order_by="created_at", desc=True, limit=1000)
        for i_d, c_d in enumerate(db_rows):
            if isinstance(c_d, dict):
                _add_cmp(c_d, "db", i_d)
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
                        _add_cmp(c_o, "org", i_o)
    except Exception:
        pass

    return merged


def _filter_visible_complaints_for_user(
    current_user: Dict[str, Any],
    all_complaints: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    user_role = str(current_user.get("role") or "employee").strip().lower()
    if user_role in ("general_manager", "chairman", "vice_chairman", "hr"):
        return all_complaints

    my_ids = _emp_ids_set(current_user)
    visible: List[Dict[str, Any]] = []
    for c in all_complaints:
        target_id = str(c.get("target_employee_id") or "").strip()
        creator_id = str(c.get("created_by") or "").strip()
        if target_id in my_ids or creator_id in my_ids:
            visible.append(c)
    return visible


def _build_complaint_notif_key(cmp_item: Dict[str, Any]) -> str:
    return (
        f"cmp_{str(cmp_item.get('_cmp_uid') or cmp_item.get('id') or '')}_"
        f"{str(cmp_item.get('status') or 'new').strip().lower()}_"
        f"{str(cmp_item.get('gm_reply') or '').strip()}"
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
) -> List[str]:
    my_ids = _emp_ids_set(current_user)
    if not my_ids:
        return []
    user_role = str(current_user.get("role") or "employee").strip().lower()
    visible = _filter_visible_complaints_for_user(current_user, all_complaints)
    keys: List[str] = []
    for c in visible:
        creator_id = str(c.get("created_by") or "").strip()
        target_id = str(c.get("target_employee_id") or "").strip()
        has_reply = bool(str(c.get("gm_reply") or "").strip())
        if user_role in ("general_manager", "hr", "chairman", "vice_chairman"):
            if creator_id not in my_ids:
                keys.append(_build_complaint_notif_key(c))
        else:
            if (target_id in my_ids and creator_id not in my_ids) or (creator_id in my_ids and has_reply):
                keys.append(_build_complaint_notif_key(c))
    return keys


def mark_complaints_notifications_seen(
    current_user: Dict[str, Any],
    all_complaints: Optional[List[Dict[str, Any]]] = None,
) -> None:
    uid = str(current_user.get("id") or "").strip()
    if not uid:
        return
    cmps = all_complaints if all_complaints is not None else _load_all_complaints_safe()
    all_keys = _collect_user_complaint_notif_keys(current_user, cmps)
    seen_set = _load_seen_complaints_notifs(uid)
    seen_set.update(all_keys)
    _save_seen_complaints_notifs(uid, seen_set)
    st.session_state[f"complaints_notif_acked_len_{uid}"] = len(all_keys)


def get_complaints_notifications_count(
    current_user: Dict[str, Any],
    employees: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """حساب عدد إشعارات الشكاوى غير المقروءة للمستخدم الحالي."""
    uid = str(current_user.get("id") or "").strip()
    if not uid:
        return 0
    cmps = _load_all_complaints_safe()
    all_keys = _collect_user_complaint_notif_keys(current_user, cmps)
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


def render_complaints_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
) -> None:
    apply_full_rtl_styles()
    all_complaints = _load_all_complaints_safe()
    # تصفير عدّاد إشعارات الشكاوى تلقائياً بمجرد فتح شاشة الشكاوى
    mark_complaints_notifications_seen(current_user, all_complaints)

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id") or "")
    user_role = str(current_user.get("role") or "employee").strip().lower()
    raw_p = current_user.get("permissions") if isinstance(current_user.get("permissions"), dict) else {}

    can_add_patient_cmp = (
        user_role in ("general_manager", "hr", "manager", "senior")
        or bool(raw_p.get("create_complaints"))
    ) and not perms.get("is_monitor_only")

    can_manage_all_cmp = user_role in ("general_manager", "hr", "chairman", "vice_chairman")

    st.markdown(
        """
        <style>
            .cmp-sec-title {
                font-size: 17px !important;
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
        </style>
        """,
        unsafe_allow_html=True,
    )

    tab_defs = [("list", "📋 سجل الشكاوى")]
    if not perms.get("is_monitor_only"):
        tab_defs.insert(0, ("create", "➕ تسجيل شكوى جديدة"))

    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get("cmp_active_sub_tab") not in valid_keys:
        st.session_state["cmp_active_sub_tab"] = valid_keys[0]

    t_cols = st.columns(len(tab_defs))
    for i_t, (tk, tl) in enumerate(tab_defs):
        with t_cols[i_t]:
            if st.button(
                tl,
                key=f"cmp_tab_btn_{tk}",
                type="primary" if st.session_state["cmp_active_sub_tab"] == tk else "secondary",
                use_container_width=True,
            ):
                st.session_state["cmp_active_sub_tab"] = tk
                st.rerun()

    active_tab = st.session_state["cmp_active_sub_tab"]

    emp_choices: Dict[str, Any] = {"عامة / الإدارة": None}
    for e in employees:
        if (e.get("status") or "active") == "active":
            emp_choices[f"{e.get('name_ar')} (#{e.get('employee_no')})"] = e

    if active_tab == "create" and not perms.get("is_monitor_only"):
        st.markdown('<div class="cmp-sec-title">تسجيل شكوى جديدة</div>', unsafe_allow_html=True)
        cmp_types = ["شكوى إدارية / داخلية"]
        if can_add_patient_cmp:
            cmp_types.insert(0, "شكوى مريض")

        with st.form("create_complaint_form", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                st.markdown('<div class="cmp-lbl-center">نوع الشكوى</div>', unsafe_allow_html=True)
                cmp_kind = st.selectbox("نوع الشكوى", cmp_types, label_visibility="collapsed")
            with c2:
                st.markdown('<div class="cmp-lbl-center">الموظف المعني (إن وجد)</div>', unsafe_allow_html=True)
                target_lbl = st.selectbox("الموظف المعني", list(emp_choices.keys()), label_visibility="collapsed")
            with c3:
                st.markdown('<div class="cmp-lbl-center">التاريخ</div>', unsafe_allow_html=True)
                cmp_dt = st.date_input("التاريخ", value=date.today(), label_visibility="collapsed")

            st.markdown('<div class="cmp-lbl-center">عنوان الشكوى</div>', unsafe_allow_html=True)
            cmp_title = st.text_input("عنوان الشكوى", placeholder="اكتب عنواناً مختصراً للشكوى", label_visibility="collapsed")

            st.markdown('<div class="cmp-lbl-center">تفاصيل الشكوى</div>', unsafe_allow_html=True)
            cmp_details = st.text_area("تفاصيل الشكوى", placeholder="اكتب تفاصيل الشكوى كاملة هنا...", label_visibility="collapsed")

            _, mid_btn, _ = st.columns([1.4, 2.2, 1.4])
            with mid_btn:
                sub_cmp = st.form_submit_button("💾 حفظ وإرسال الشكوى", type="primary", use_container_width=True)

            if sub_cmp:
                clean_t = str(cmp_title or "").strip()
                clean_d = str(cmp_details or "").strip()
                if not clean_t or not clean_d:
                    st.error("❌ يرجى كتابة عنوان الشكوى وتفاصيلها.")
                else:
                    target_emp_obj = emp_choices.get(target_lbl)
                    target_id = str(target_emp_obj.get("id") or "") if target_emp_obj else ""
                    target_name = str(target_emp_obj.get("name_ar") or "الإدارة") if target_emp_obj else "الإدارة"
                    uid_cmp = f"cmp_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}_{user_id}"

                    rec_obj: Dict[str, Any] = {
                        "_cmp_uid": uid_cmp,
                        "complaint_type": cmp_kind,
                        "title_ar": clean_t,
                        "details_ar": clean_d,
                        "complaint_date": cmp_dt.isoformat(),
                        "target_employee_id": target_id,
                        "target_employee_name": target_name,
                        "status": "قيد المراجعة",
                        "gm_reply": "",
                        "created_by": user_id,
                        "created_by_name": str(current_user.get("name_ar") or ""),
                        "created_at": datetime.utcnow().isoformat() + "Z",
                    }

                    if not isinstance(st.session_state.get("local_complaints_store"), list):
                        st.session_state["local_complaints_store"] = []
                    st.session_state["local_complaints_store"].insert(0, rec_obj)
                    _write_shared_complaints(st.session_state["local_complaints_store"] + all_complaints)

                    try:
                        insert_record("complaints", {
                            "complaint_type": cmp_kind,
                            "title_ar": clean_t,
                            "details_ar": clean_d,
                            "complaint_date": cmp_dt.isoformat(),
                            "target_employee_id": target_id or None,
                            "target_employee_name": target_name,
                            "status": "قيد المراجعة",
                            "created_by": user_id,
                            "created_by_name": str(current_user.get("name_ar") or ""),
                        })
                    except Exception:
                        pass

                    write_audit_log(
                        "complaints",
                        "create_complaint",
                        "إضافة",
                        f"تسجيل {cmp_kind}: {clean_t}",
                        by_name=str(current_user.get("name_ar") or ""),
                        by_user_id=user_id,
                    )
                    st.session_state["cmp_active_sub_tab"] = "list"
                    st.success("✅ تم تسجيل الشكوى وإرسالها بنجاح.")
                    st.rerun()

    else:
        st.markdown('<div class="cmp-sec-title">سجل الشكاوى والمتابعة</div>', unsafe_allow_html=True)
        visible_cmps = _filter_visible_complaints_for_user(current_user, all_complaints)
        if not visible_cmps:
            st.info("لا توجد شكاوى مسجلة حالياً.")
            return

        tbl_rows: List[Dict[str, Any]] = []
        for idx_c, c in enumerate(visible_cmps, start=1):
            d_p = parse_date_safe(c.get("complaint_date"))
            dt_disp = d_p.strftime("%d/%m/%Y") if d_p else str(c.get("complaint_date") or "")[:10]
            tbl_rows.append({
                "مسلسل": idx_c,
                "النوع": c.get("complaint_type") or "—",
                "التاريخ": dt_disp or "—",
                "الموظف المعني": c.get("target_employee_name") or "الإدارة",
                "العنوان": c.get("title_ar") or "—",
                "التفاصيل": c.get("details_ar") or "—",
                "مقدم الشكوى": c.get("created_by_name") or "—",
                "الحالة": c.get("status") or "قيد المراجعة",
                "رد الإدارة": c.get("gm_reply") or "—",
            })

        _render_complaints_table(
            tbl_rows,
            ["مسلسل", "النوع", "التاريخ", "الموظف المعني", "العنوان", "التفاصيل", "مقدم الشكوى", "الحالة", "رد الإدارة"],
        )

        if can_manage_all_cmp and not perms.get("is_monitor_only"):
            st.divider()
            st.markdown('<div class="cmp-sec-title">الرد على شكوى وتحديث حالتها</div>', unsafe_allow_html=True)
            cmp_pick_map = {
                f"#{i + 1} — {c.get('title_ar')} ({c.get('target_employee_name') or 'الإدارة'})": c
                for i, c in enumerate(visible_cmps)
            }
            picked_lbl = st.selectbox("اختر الشكوى", list(cmp_pick_map.keys()), key="gm_cmp_reply_sel")
            picked_cmp = cmp_pick_map[picked_lbl]

            with st.form("gm_reply_complaint_form"):
                rc1, rc2 = st.columns([1.4, 2.6])
                with rc1:
                    st.markdown('<div class="cmp-lbl-center">حالة الشكوى</div>', unsafe_allow_html=True)
                    st_opts = ["قيد المراجعة", "تم الحل", "مرفوضة / مغلقة"]
                    cur_st = str(picked_cmp.get("status") or "قيد المراجعة")
                    new_st = st.selectbox("حالة الشكوى", st_opts, index=st_opts.index(cur_st) if cur_st in st_opts else 0, label_visibility="collapsed")
                with rc2:
                    st.markdown('<div class="cmp-lbl-center">رد الإدارة / الإجراء المتخذ</div>', unsafe_allow_html=True)
                    reply_txt = st.text_input("رد الإدارة", value=str(picked_cmp.get("gm_reply") or ""), label_visibility="collapsed")

                if st.form_submit_button("💾 حفظ الرد وتحديث الحالة", type="primary"):
                    target_uid = str(picked_cmp.get("_cmp_uid") or "")
                    updated_all: List[Dict[str, Any]] = []
                    for item in all_complaints:
                        c_copy = dict(item)
                        if str(c_copy.get("_cmp_uid") or "") == target_uid:
                            c_copy["status"] = new_st
                            c_copy["gm_reply"] = reply_txt.strip()
                        updated_all.append(c_copy)
                    st.session_state["local_complaints_store"] = updated_all
                    _write_shared_complaints(updated_all)
                    try:
                        if picked_cmp.get("id"):
                            update_record("complaints", picked_cmp["id"], {
                                "status": new_st,
                                "gm_reply": reply_txt.strip(),
                            })
                    except Exception:
                        pass
                    st.success("✅ تم حفظ الرد وتحديث حالة الشكوى.")
                    st.rerun()
