import os, zipfile, py_compile

ui_path = "hr_final_v1/ui_components.py"
with open(ui_path, "r", encoding="utf-8") as f:
    src = f.read()

s_p = src.find('    elif active_admin_tab == "perms":')
e_p = src.find('        st.divider()\n        st.markdown(\'<div class="cfg-sec-hdr-center">🌴 إدارة الإجازات</div>\'')
assert s_p != -1 and e_p != -1

new_perms_block = '''    elif active_admin_tab == "perms":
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
                .perm-screen-bar [data-testid="stHorizontalBlock"] {
                    display: flex !important;
                    flex-wrap: wrap !important;
                    gap: 8px !important;
                    justify-content: center !important;
                    align-items: center !important;
                    margin: 6px auto 16px auto !important;
                    padding: 10px 12px !important;
                    background: #f8fafc !important;
                    border: 1.5px solid #cbd5e1 !important;
                    border-radius: 12px !important;
                }
                .perm-screen-bar [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 0 0 auto !important;
                    width: auto !important;
                    min-width: fit-content !important;
                    padding: 0 !important;
                    margin: 0 !important;
                }
                .perm-screen-bar .stButton > button {
                    font-weight: 800 !important;
                    font-size: 13.5px !important;
                    padding: 0.34rem 0.72rem !important;
                    min-height: 36px !important;
                    border-radius: 9px !important;
                    white-space: nowrap !important;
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
                    "main_key": "screen_pr_adv",
                    "main_label": "💰 الجزاءات والمكافآت والسلف",
                    "short_btn": "💰 الجزاءات والسلف",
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
                    "main_label": "⏱️ البصمة والمرتبات",
                    "short_btn": "⏱️ البصمة والمرتبات",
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
                    "short_btn": "🔔 الموافقات",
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
                    "short_btn": "📑 التقارير",
                    "default_main": True,
                    "subs": [
                        ("view_all_reports", "عرض كل التقارير / المتابعة", bool(eff.get("view_all_reports"))),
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

            # شريط أزرار اختيار الشاشة (عرض شاشة واحدة فقط في كل مرة)
            st.markdown('<div class="perm-screen-bar">', unsafe_allow_html=True)
            s_btn_cols = st.columns(len(screen_tree))
            for idx_g, grp in enumerate(screen_tree):
                gk = grp["main_key"]
                is_act_g = st.session_state["perm_active_screen_key"] == gk
                with s_btn_cols[idx_g]:
                    if st.button(
                        grp["short_btn"],
                        key=f"perm_pick_scr_{p_emp_id_str}_{gk}",
                        type="primary" if is_act_g else "secondary",
                    ):
                        st.session_state["perm_active_screen_key"] = gk
                        st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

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
                    final_perm_payload["manage_settings"] = bool(
                        final_perm_payload.get("screen_admin") or eff.get("manage_settings", False)
                    )
                    final_perm_payload["is_monitor_only"] = bool(draft_perms.get("is_monitor_only", False))

                    update_record("employees", p_emp["id"], {"permissions": final_perm_payload})
                    p_emp["permissions"] = final_perm_payload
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

'''

updated_ui = src[:s_p] + new_perms_block + src[e_p:]
with open(ui_path, "w", encoding="utf-8") as f:
    f.write(updated_ui)

py_compile.compile(ui_path, doraise=True)

zip_out = "ui_components_perms_cards_updated.zip"
with zipfile.ZipFile(zip_out, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.write(ui_path, arcname="ui_components.py")

print("Built & verified:", zip_out, os.path.getsize(zip_out))
