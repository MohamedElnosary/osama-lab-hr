
    _, bar_right_user, bar_left_home, bar_left_exit = st.columns([4.4, 3.0, 1.3, 1.2])
    with bar_right_user:
        user_name = str(current_user.get("name_ar") or "مستخدم النظام").replace("<", "&lt;").replace(">", "&gt;")
        user_role = str(current_user.get("job_title") or current_user.get("role") or "")
        user_role = user_role.replace("<", "&lt;").replace(">", "&gt;")
        st.markdown(f'<div class="top-user-right">👤 {user_name}<small>{user_role}</small></div>', unsafe_allow_html=True)
    with bar_left_home:
        if st.button("🏠 الرئيسية", key="top_home_btn", use_container_width=True):
            st.session_state["active_page"] = "الرئيسية"
            st.rerun()
    with bar_left_exit:
        if st.button("خروج", key="top_logout_btn", use_container_width=True):
            del st.session_state["current_user"]
            st.session_state.pop("active_page", None)
            st.rerun()

    page = st.session_state["active_page"]

    if page == "الرئيسية":
        st.markdown('<div class="home-page-title">القائمة الرئيسية</div>', unsafe_allow_html=True)
        st.caption("اختر اسم الوحدة التي تريد العمل عليها.")
        home_modules = [
            ("الداش بورد", "📊 الداش بورد", "مؤشرات الأداء والمتابعة التنفيذية"),
            ("الإجازات والأرصدة", "🗓️ الإجازات والأرصدة", "طلبات الإجازات والأرصدة والمتابعة"),
            ("الجزاءات والمكافآت والسلف", "💰 الجزاءات والمكافآت والسلف", "القرارات المالية والسلف"),
            ("البصمة والـ Payroll", "⏱️ البصمة والـ Payroll", "الحضور والانصراف ومسير الرواتب"),
            ("التقارير", "📑 التقارير", "التقارير الإدارية والمالية"),
            ("الـ KPIs", "🎯 الـ KPIs", "تقييم الأداء ومؤشرات الموظفين"),
            ("الموظفون والفروع والصلاحيات", "👥 الموظفون والفروع والصلاحيات", "بيانات العاملين والهيكل التنظيمي"),
            ("اللوائح", "📜 اللوائح", "اللوائح والقرارات المعتمدة"),
            ("الشكاوى", "📩 الشكاوى", "تسجيل الشكاوى ومتابعة نتائجها"),
            ("الموافقات", approvals_lbl, "الطلبات التي تتطلب إجراءً أو اعتمادًا"),
            ("البيانات الأساسية للموظف", "🪪 البيانات الأساسية للموظف", "الملف الوظيفي والبيانات الشخصية"),
        ]
        for row_start in range(0, len(home_modules), 2):
            cols = st.columns(2, gap="large")
            for idx_c in range(2):
                if row_start + idx_c < len(home_modules):
                    p_key, p_lbl, p_desc = home_modules[row_start + idx_c]
                    with cols[idx_c]:
                        with st.container(border=True):
                            # The module name itself is the navigation control; no separate "open" button.
                            if st.button(p_lbl, key=f"home_mod_btn_{p_key}", use_container_width=True, type="secondary"):
                                st.session_state["active_page"] = p_key
                                st.rerun()
                            st.caption(p_desc)
        return

    if page == "البيانات الأساسية للموظف":
        render_basic_employee_profile(current_user=current_user, employees=employees)
    elif page == "الداش بورد":
        render_dashboard(
            employees, departments, shifts, leave_requests, attendance_logs, advances,
            penalties_rewards=penalties_rewards,
            payroll_runs=payroll_runs,
            kpi_evaluations=kpi_evaluations,
            complaints=complaints,
            regulations=regulations,
            pending_approvals=pending_cnt,
        )
    elif page == "الإجازات والأرصدة":
        render_leaves_module(current_user, employees, departments, leave_types, leave_balances, leave_requests, org_settings)
    elif page == "الموافقات":
        render_approvals_inbox(
            current_user,
            employees,
            leave_balances,
            leave_requests,
            penalties_rewards,
            advances,
            attendance_logs,
        )
    elif page == "الجزاءات والمكافآت والسلف":
        render_penalties_rewards_advances(current_user, employees, penalties_rewards, advances)
    elif page == "البصمة والـ Payroll":
        render_attendance_and_payroll(
            current_user,
            employees,
            shifts,
            attendance_logs,
            penalties_rewards,
            advances,
            official_holidays,
            payroll_runs,
            org_settings,
            leave_requests=leave_requests,
        )
    elif page == "التقارير":
        render_reports_module(
            current_user,
            employees,
            leave_requests,
            attendance_logs,
            penalties_rewards,
            advances,
            kpi_evaluations,
        )
    elif page == "الـ KPIs":
        render_kpis_module(
            current_user,
            employees,
            leave_requests,
            attendance_logs,
            penalties_rewards,
            advances,
            kpi_evaluations,
            org_settings,
        )
    elif page == "الموظفون والفروع والصلاحيات":
        render_admin_and_staff(
            current_user,
            employees,
            departments,
            shifts,
            org_settings,
            official_holidays=official_holidays,
        )
    elif page == "اللوائح":
        render_regulations_module(current_user=current_user, org_settings=org_settings)
    elif page == "الشكاوى":
        render_complaints_module(current_user=current_user, employees=employees)


if __name__ == "__main__":
    main()
