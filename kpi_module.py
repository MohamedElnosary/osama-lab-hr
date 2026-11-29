from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
import streamlit as st

from db import fetch_table, insert_record, update_record, write_audit_log
from rules_engine import (
    get_effective_permissions,
    get_payroll_cycle_key_for_date,
    parse_date_safe,
    round_half_up_2,
)

DEFAULT_KPI_WEIGHTS: Dict[str, float] = {
    "attendance": 25.0,
    "leaves": 20.0,
    "discipline": 25.0,
    "manager_eval": 30.0,
}

DEFAULT_KPI_CONFIG: Dict[str, Any] = {
    "kpi_enabled": True,
    "kpi_weights": DEFAULT_KPI_WEIGHTS,
    "kpi_grade_thresholds": {
        "excellent": 90.0,
        "very_good": 80.0,
        "good": 70.0,
        "acceptable": 60.0,
    },
    "kpi_max_late_minutes_ref": 180,
    "kpi_max_leave_days_ref": 10,
    "kpi_max_penalty_amount_ref": 1000.0,
    "kpi_reward_bonus_cap": 15.0,
    "kpi_allow_employee_self_view": True,
    "kpi_allow_senior_view_team": True,
    "kpi_allow_manager_view_dept": True,
}


def _fmt_kpi_date(val: Any) -> str:
    if val is None or val == "":
        return "—"
    dt_obj = parse_date_safe(val)
    if dt_obj:
        return dt_obj.strftime("%d/%m/%Y")
    txt = str(val).strip()[:10]
    if len(txt) == 10 and txt[4] == "-" and txt[7] == "-":
        parts = txt.split("-")
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return txt or "—"


def _render_kpi_table(rows: List[Dict[str, Any]], columns_rtl: List[str]) -> None:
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

    html_tbl = (
        "<style>"
        ".kpi-rtl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:6px 0 12px 0;}"
        ".kpi-rtl-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;}"
        ".kpi-rtl-tbl th{background:#dbeafe;color:#0f172a;font-weight:800;font-size:14px;padding:9px 8px;border:1px solid #cbd5e1;text-align:center !important;white-space:nowrap;}"
        ".kpi-rtl-tbl td{padding:8px 8px;border:1px solid #e2e8f0;font-size:14px;font-weight:600;color:#0f172a;text-align:center !important;white-space:nowrap;}"
        "</style>"
        f"<div class='kpi-rtl-wrap'><table class='kpi-rtl-tbl'><thead><tr>{th_html}</tr></thead><tbody>{''.join(body_html)}</tbody></table></div>"
    )
    st.markdown(html_tbl, unsafe_allow_html=True)


def _render_kpi_subtabs(tab_defs: List[Tuple[str, str]], state_key: str) -> str:
    if not tab_defs:
        return ""
    valid_keys = [k for k, _ in tab_defs]
    if st.session_state.get(state_key) not in valid_keys:
        st.session_state[state_key] = valid_keys[0]

    st.markdown(
        """
        <style>
            .kpi-subtab-bar {
                display: flex;
                flex-wrap: wrap;
                gap: 8px;
                justify-content: flex-start;
                align-items: center;
                margin-bottom: 10px;
            }
            .kpi-subtab-bar [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                gap: 8px !important;
                justify-content: flex-start !important;
                align-items: center !important;
            }
            .kpi-subtab-bar [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
                align-self: center !important;
            }
        </style>
        <div class="kpi-subtab-bar"></div>
        """,
        unsafe_allow_html=True,
    )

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


def apply_full_rtl_styles() -> None:
    """تطبيق تنسيق عربي RTL موحد على كامل الواجهة."""
    st.markdown(
        """
        <style>
            html, body, .stApp, .main, [data-testid="stAppViewContainer"],
            [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
            p, span, div, label, h1, h2, h3, h4, h5, h6 {
                font-family: 'Cairo', sans-serif !important;
                font-size: 14px !important;
                direction: rtl !important;
                text-align: right !important;
            }
            .stButton > button {
                border-radius: 8px !important;
                font-weight: 700 !important;
                font-size: 15px !important;
                padding: 0.34rem 0.72rem !important;
                min-height: 36px !important;
                line-height: 1.25 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )


def get_effective_org_state(org_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    base: Dict[str, Any] = dict(org_settings or {})
    patch = st.session_state.get("live_org_patch")
    if isinstance(patch, dict):
        for k, v in patch.items():
            base[k] = v
    return base


def save_org_settings_patch(patch_values: Dict[str, Any]) -> None:
    cur_patch = dict(st.session_state.get("live_org_patch") or {})
    cur_patch.update(patch_values)
    st.session_state["live_org_patch"] = cur_patch

    try:
        rows = fetch_table("org_settings", limit=5)
        if rows and rows[0].get("id"):
            update_record("org_settings", rows[0]["id"], patch_values)
        else:
            insert_record("org_settings", patch_values)
    except Exception:
        pass


def get_effective_kpi_config(org_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    eff_org = get_effective_org_state(org_settings)
    cfg = dict(DEFAULT_KPI_CONFIG)

    if "kpi_enabled" in eff_org and eff_org["kpi_enabled"] is not None:
        cfg["kpi_enabled"] = bool(eff_org["kpi_enabled"])

    raw_w = eff_org.get("kpi_weights")
    if isinstance(raw_w, dict):
        w_copy = dict(DEFAULT_KPI_WEIGHTS)
        for k in DEFAULT_KPI_WEIGHTS:
            if k in raw_w and raw_w[k] is not None:
                try:
                    w_copy[k] = float(raw_w[k])
                except (ValueError, TypeError):
                    pass
        total_w = sum(w_copy.values())
        if total_w > 0:
            cfg["kpi_weights"] = {
                k: round_half_up_2((v / total_w) * 100.0) for k, v in w_copy.items()
            }

    raw_th = eff_org.get("kpi_grade_thresholds")
    if isinstance(raw_th, dict):
        th_copy = dict(DEFAULT_KPI_CONFIG["kpi_grade_thresholds"])
        for k in th_copy:
            if k in raw_th and raw_th[k] is not None:
                try:
                    th_copy[k] = float(raw_th[k])
                except (ValueError, TypeError):
                    pass
        cfg["kpi_grade_thresholds"] = th_copy

    for num_key in (
        "kpi_max_late_minutes_ref",
        "kpi_max_leave_days_ref",
        "kpi_max_penalty_amount_ref",
        "kpi_reward_bonus_cap",
    ):
        if num_key in eff_org and eff_org[num_key] is not None:
            try:
                cfg[num_key] = float(eff_org[num_key])
            except (ValueError, TypeError):
                pass

    for bool_key in (
        "kpi_allow_employee_self_view",
        "kpi_allow_senior_view_team",
        "kpi_allow_manager_view_dept",
    ):
        if bool_key in eff_org and eff_org[bool_key] is not None:
            cfg[bool_key] = bool(eff_org[bool_key])

    return cfg


def classify_kpi_score(score: float, cfg: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    c = cfg or DEFAULT_KPI_CONFIG
    th = c.get("kpi_grade_thresholds") or DEFAULT_KPI_CONFIG["kpi_grade_thresholds"]
    exc = float(th.get("excellent", 90.0))
    vgd = float(th.get("very_good", 80.0))
    gd = float(th.get("good", 70.0))
    acc = float(th.get("acceptable", 60.0))

    if score >= exc:
        return "ممتاز 🌟", "#15803d"
    if score >= vgd:
        return "جيد جداً 💪", "#1d4ed8"
    if score >= gd:
        return "جيد 👍", "#0f766e"
    if score >= acc:
        return "مقبول ⚠️", "#b45309"
    return "يحتاج تحسين 🚨", "#b91c1c"


def compute_employee_kpi_breakdown(
    employee: Dict[str, Any],
    eval_month: str,
    attendance_logs: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    kpi_evaluations: List[Dict[str, Any]],
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    c = cfg or DEFAULT_KPI_CONFIG
    weights = c.get("kpi_weights") or DEFAULT_KPI_WEIGHTS

    emp_id = str(employee.get("id") or "")
    emp_team_id = str(employee.get("team_user_id") or "")
    emp_ids = {x for x in (emp_id, emp_team_id) if x}
    ym = (eval_month or "").strip()[:7]

    late_mins = 0
    early_mins = 0
    present_days = 0
    for att in attendance_logs:
        if str(att.get("employee_id") or "") not in emp_ids:
            continue
        if str(att.get("work_date") or "")[:7] != ym:
            continue
        lm = int(att.get("late_minutes") or 0)
        em = int(att.get("early_leave_minutes") or 0)
        late_mins += lm
        early_mins += em
        if att.get("check_in") or att.get("check_out"):
            present_days += 1

    total_att_pen_mins = late_mins + early_mins
    max_late_ref = max(1.0, float(c.get("kpi_max_late_minutes_ref") or 180.0))
    att_ratio = min(1.0, total_att_pen_mins / max_late_ref)
    att_score = round_half_up_2((1.0 - att_ratio) * 100.0)

    leave_days = 0.0
    for lr in leave_requests:
        req_e = str(lr.get("employee_id") or "")
        req_u = str(lr.get("employee_user_id") or "")
        if req_e not in emp_ids and (not req_u or req_u not in emp_ids):
            continue
        if (lr.get("status") or "").lower() != "approved":
            continue
        if str(lr.get("start_date") or "")[:7] == ym:
            leave_days += float(lr.get("days") or 0)

    max_lv_ref = max(1.0, float(c.get("kpi_max_leave_days_ref") or 10.0))
    lv_ratio = min(1.0, leave_days / max_lv_ref)
    leave_score = round_half_up_2((1.0 - lv_ratio) * 100.0)

    penalties_sum = 0.0
    rewards_sum = 0.0
    for pr in penalties_rewards:
        if str(pr.get("employee_id") or "") not in emp_ids:
            continue
        if (pr.get("status") or "").lower() != "approved":
            continue
        pr_ym = str(pr.get("payroll_month") or pr.get("issue_date") or "")[:7]
        if pr_ym != ym:
            continue
        amt = float(pr.get("calculated_amount") or 0)
        if (pr.get("entry_type") or "").lower() == "penalty":
            penalties_sum += amt
        elif (pr.get("entry_type") or "").lower() == "reward":
            rewards_sum += amt

    max_pen_ref = max(1.0, float(c.get("kpi_max_penalty_amount_ref") or 1000.0))
    pen_ratio = min(1.0, penalties_sum / max_pen_ref)
    rew_cap = max(0.0, float(c.get("kpi_reward_bonus_cap") or 15.0))
    rew_bonus = min(rew_cap, (rewards_sum / 200.0) * 5.0) if rewards_sum > 0 else 0.0
    disc_score = round_half_up_2(max(0.0, min(100.0, (1.0 - pen_ratio) * 100.0 + rew_bonus)))

    mgr_score = 80.0
    mgr_notes = ""
    for ev in kpi_evaluations:
        if str(ev.get("employee_id") or "") in emp_ids and str(ev.get("eval_month") or "")[:7] == ym:
            try:
                mgr_score = float(ev.get("manager_score") if ev.get("manager_score") is not None else 80.0)
            except (ValueError, TypeError):
                mgr_score = 80.0
            mgr_notes = ev.get("notes") or ""
            break
    mgr_score = max(0.0, min(100.0, round_half_up_2(mgr_score)))

    w_att = float(weights.get("attendance", 25.0))
    w_lv = float(weights.get("leaves", 20.0))
    w_disc = float(weights.get("discipline", 25.0))
    w_mgr = float(weights.get("manager_eval", 30.0))
    w_sum = max(1.0, w_att + w_lv + w_disc + w_mgr)

    final_score = round_half_up_2(
        (
            att_score * w_att
            + leave_score * w_lv
            + disc_score * w_disc
            + mgr_score * w_mgr
        )
        / w_sum
    )
    grade_lbl, grade_color = classify_kpi_score(final_score, c)

    return {
        "employee_id": emp_id,
        "name_ar": employee.get("name_ar") or "غير محدد",
        "employee_no": employee.get("employee_no") or "",
        "role": employee.get("role") or "employee",
        "eval_month": ym,
        "present_days": present_days,
        "late_minutes": late_mins,
        "early_minutes": early_mins,
        "leave_days": leave_days,
        "penalties_amount": round_half_up_2(penalties_sum),
        "rewards_amount": round_half_up_2(rewards_sum),
        "attendance_score": att_score,
        "leave_score": leave_score,
        "discipline_score": disc_score,
        "manager_score": mgr_score,
        "final_score": final_score,
        "grade_label": grade_lbl,
        "grade_color": grade_color,
        "notes": mgr_notes,
    }


def _can_evaluate_target_employee(
    evaluator: Dict[str, Any],
    target_emp: Dict[str, Any],
) -> bool:
    ev_role = (evaluator.get("role") or "employee").lower()
    ev_id = str(evaluator.get("id") or "")
    ev_team = str(evaluator.get("team_user_id") or "")
    ev_ids = {x for x in (ev_id, ev_team) if x}

    tg_id = str(target_emp.get("id") or "")
    tg_team = str(target_emp.get("team_user_id") or "")
    if tg_id and tg_id == ev_id:
        return False

    if ev_role == "general_manager":
        return True

    if ev_role == "manager":
        same_dept = (
            bool(evaluator.get("department_id"))
            and str(target_emp.get("department_id") or "") == str(evaluator.get("department_id") or "")
        )
        is_direct = str(target_emp.get("direct_manager_id") or "") in ev_ids
        return same_dept or is_direct

    if ev_role == "senior":
        return str(target_emp.get("senior_id") or "") in ev_ids

    return False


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
    apply_full_rtl_styles()
    st.markdown("### 🎯 مؤشرات الأداء (KPIs)")

    cfg = get_effective_kpi_config(org_settings)
    if not cfg.get("kpi_enabled", True):
        st.warning("نظام مؤشرات الأداء (KPIs) متوقف حالياً من إعدادات النظام.")
        return

    perms = get_effective_permissions(current_user)
    user_id = str(current_user.get("id") or "")
    user_role = (current_user.get("role") or "employee").lower()
    default_ym = get_payroll_cycle_key_for_date(date.today())

    eval_month = st.text_input("شهر التقييم (YYYY-MM)", value=default_ym, key="kpi_eval_month_inp")

    evaluatable_emps = [
        e for e in employees
        if (e.get("status") or "active") == "active" and _can_evaluate_target_employee(current_user, e)
    ]
    can_see_team_tab = bool(evaluatable_emps) or (
        user_role in ("general_manager", "chairman", "vice_chairman", "hr")
        or perms.get("view_all_reports")
    )

    tab_defs: List[Tuple[str, str]] = [("my_kpi", "📌 مؤشر أدائي")]
    if can_see_team_tab:
        tab_defs.append(("team_kpi", "👥 تقييم ومؤشرات الفريق"))

    active_tab = _render_kpi_subtabs(tab_defs, "kpi_main_active_tab")

    if active_tab == "my_kpi":
        my_kpi = compute_employee_kpi_breakdown(
            employee=current_user,
            eval_month=eval_month,
            attendance_logs=attendance_logs,
            leave_requests=leave_requests,
            penalties_rewards=penalties_rewards,
            kpi_evaluations=kpi_evaluations,
            cfg=cfg,
        )

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("النتيجة النهائية", f"{my_kpi['final_score']} / 100")
        m2.metric("التقدير", my_kpi["grade_label"])
        m3.metric("الحضور والانضباط", f"{my_kpi['attendance_score']} %")
        m4.metric("تقييم المسؤول", f"{my_kpi['manager_score']} %")

        st.divider()
        st.markdown("#### تفصيل المحاور")
        _render_kpi_table(
            [
                {
                    "المحور": "الحضور والالتزام بالمواعيد",
                    "الدرجة": f"{my_kpi['attendance_score']} %",
                    "المؤشرات": f"حضور {my_kpi['present_days']} يوم | تأخير {my_kpi['late_minutes']} د | مبكر {my_kpi['early_minutes']} د",
                },
                {
                    "المحور": "الإجازات",
                    "الدرجة": f"{my_kpi['leave_score']} %",
                    "المؤشرات": f"إجازات معتمدة في الشهر: {my_kpi['leave_days']} يوم",
                },
                {
                    "المحور": "الجزاءات والمكافآت",
                    "الدرجة": f"{my_kpi['discipline_score']} %",
                    "المؤشرات": f"جزاءات: {my_kpi['penalties_amount']} ج | مكافآت: {my_kpi['rewards_amount']} ج",
                },
                {
                    "المحور": "تقييم المدير / المسؤول",
                    "الدرجة": f"{my_kpi['manager_score']} %",
                    "المؤشرات": my_kpi["notes"] or "—",
                },
            ],
            ["المحور", "الدرجة", "المؤشرات"],
        )

    elif active_tab == "team_kpi" and can_see_team_tab:
        target_pool = (
            [e for e in employees if (e.get("status") or "active") == "active"]
            if user_role in ("general_manager", "chairman", "vice_chairman", "hr")
            else evaluatable_emps
        )

        if evaluatable_emps and not perms.get("is_monitor_only"):
            st.markdown("#### ✍️ إدخال / تحديث تقييم المسؤول للشهر")
            ev_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in evaluatable_emps}
            with st.form("save_kpi_eval_form"):
                c1, c2 = st.columns(2)
                with c1:
                    sel_lbl = st.selectbox("اختر الموظف", list(ev_map.keys()))
                with c2:
                    mgr_pts = st.number_input("درجة التقييم (من 0 إلى 100)", min_value=0.0, max_value=100.0, value=85.0, step=5.0)
                notes_txt = st.text_area("ملاحظات التقييم", placeholder="أضف ملاحظات الأداء لهذا الشهر")

                if st.form_submit_button("حفظ التقييم", type="primary"):
                    target_obj = ev_map[sel_lbl]
                    ym_clean = (eval_month or default_ym).strip()[:7]
                    existing_ev = next(
                        (
                            ev for ev in kpi_evaluations
                            if str(ev.get("employee_id")) == str(target_obj["id"])
                            and str(ev.get("eval_month") or "")[:7] == ym_clean
                        ),
                        None,
                    )
                    payload = {
                        "employee_id": target_obj["id"],
                        "evaluator_id": user_id,
                        "eval_month": ym_clean,
                        "manager_score": float(mgr_pts),
                        "notes": notes_txt.strip(),
                    }
                    if existing_ev and existing_ev.get("id"):
                        update_record("kpi_evaluations", existing_ev["id"], payload)
                    else:
                        insert_record("kpi_evaluations", payload)

                    write_audit_log(
                        "kpi_evaluations",
                        "save_kpi_evaluation",
                        "تقييم",
                        f"تقييم KPI للموظف {target_obj.get('name_ar')} لشهر {ym_clean}: {mgr_pts}/100",
                        by_name=current_user.get("name_ar", ""),
                        by_user_id=user_id,
                    )
                    st.success("✅ تم حفظ التقييم بنجاح.")
                    st.rerun()

        st.divider()
        st.markdown("#### 📊 جدول مؤشرات الأداء للفريق")
        rows_out = []
        for emp in target_pool:
            k = compute_employee_kpi_breakdown(
                employee=emp,
                eval_month=eval_month,
                attendance_logs=attendance_logs,
                leave_requests=leave_requests,
                penalties_rewards=penalties_rewards,
                kpi_evaluations=kpi_evaluations,
                cfg=cfg,
            )
            rows_out.append({
                "الاسم": k["name_ar"],
                "الرقم الوظيفي": k["employee_no"],
                "الحضور": f"{k['attendance_score']}%",
                "الإجازات": f"{k['leave_score']}%",
                "الجزاءات/المكافآت": f"{k['discipline_score']}%",
                "تقييم المسؤول": f"{k['manager_score']}%",
                "النتيجة النهائية": f"{k['final_score']}%",
                "التقدير": k["grade_label"],
            })
        render_styled_rtl_table(
            rows_out,
            [
                "الاسم",
                "الرقم الوظيفي",
                "الحضور",
                "الإجازات",
                "الجزاءات/المكافآت",
                "تقييم المسؤول",
                "النتيجة النهائية",
                "التقدير",
            ],
        )


def render_kpi_settings_tab(eff_org: Dict[str, Any]) -> None:
    apply_full_rtl_styles()
    st.markdown("#### 🎯 إعدادات مؤشرات الأداء (KPIs)")
    cfg = get_effective_kpi_config(eff_org)
    weights = cfg.get("kpi_weights") or DEFAULT_KPI_WEIGHTS
    th = cfg.get("kpi_grade_thresholds") or DEFAULT_KPI_CONFIG["kpi_grade_thresholds"]

    with st.form("kpi_settings_form"):
        kpi_en = st.checkbox("تفعيل نظام مؤشرات الأداء (KPIs)", value=bool(cfg.get("kpi_enabled", True)))
        w1, w2, w3, w4 = st.columns(4)
        wa = w1.number_input("وزن الحضور (%)", min_value=0.0, max_value=100.0, value=float(weights.get("attendance", 25.0)), step=5.0)
        wl = w2.number_input("وزن الإجازات (%)", min_value=0.0, max_value=100.0, value=float(weights.get("leaves", 20.0)), step=5.0)
        wd = w3.number_input("وزن الجزاءات والمكافآت (%)", min_value=0.0, max_value=100.0, value=float(weights.get("discipline", 25.0)), step=5.0)
        wm = w4.number_input("وزن تقييم المسؤول (%)", min_value=0.0, max_value=100.0, value=float(weights.get("manager_eval", 30.0)), step=5.0)

        t1, t2, t3, t4 = st.columns(4)
        te = t1.number_input("حد الممتاز", min_value=50.0, max_value=100.0, value=float(th.get("excellent", 90.0)), step=1.0)
        tv = t2.number_input("حد الجيد جداً", min_value=40.0, max_value=99.0, value=float(th.get("very_good", 80.0)), step=1.0)
        tg = t3.number_input("حد الجيد", min_value=30.0, max_value=95.0, value=float(th.get("good", 70.0)), step=1.0)
        ta = t4.number_input("حد المقبول", min_value=20.0, max_value=90.0, value=float(th.get("acceptable", 60.0)), step=1.0)

        if st.form_submit_button("حفظ إعدادات KPIs", type="primary"):
            save_org_settings_patch({
                "kpi_enabled": bool(kpi_en),
                "kpi_weights": {
                    "attendance": float(wa),
                    "leaves": float(wl),
                    "discipline": float(wd),
                    "manager_eval": float(wm),
                },
                "kpi_grade_thresholds": {
                    "excellent": float(te),
                    "very_good": float(tv),
                    "good": float(tg),
                    "acceptable": float(ta),
                },
            })
            st.success("✅ تم حفظ إعدادات KPIs بنجاح.")
            st.rerun()
