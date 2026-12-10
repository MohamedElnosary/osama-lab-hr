import os, shutil, zipfile, py_compile

with open("pkg_v22/app.py", "r", encoding="utf-8") as f:
    app_src = f.read()

start_marker = "        st.markdown(\n            \"\"\"\n            <style>\n                .stApp {\n                    background: linear-gradient(135deg, #e8f1f8 0%, #f4f8fb 55%, #e3eef6 100%) !important;\n                }"
end_marker = "        def _clean_username_input(raw_val: str) -> str:"

s_idx = app_src.find(start_marker)
e_idx = app_src.find(end_marker)
assert s_idx != -1 and e_idx != -1, f"Markers not found: {s_idx}, {e_idx}"

clean_login_css_block = '''        st.markdown(
            """
            <style>
                .stApp {
                    background: linear-gradient(135deg, #e8f1f8 0%, #f4f8fb 55%, #e3eef6 100%) !important;
                }
                .main .block-container {
                    padding-top: 2.2rem !important;
                    padding-bottom: 2rem !important;
                    max-width: 980px !important;
                }
                [data-testid="stVerticalBlockBorderWrapper"]:has(.login-right-brand-panel) {
                    background: #ffffff !important;
                    border-radius: 18px !important;
                    border: 1.5px solid #cbd5e1 !important;
                    box-shadow: 0 12px 32px rgba(11, 61, 92, 0.10) !important;
                    padding: 18px !important;
                }
                [data-testid="stHorizontalBlock"]:has(.login-right-brand-panel) {
                    align-items: stretch !important;
                    gap: 18px !important;
                }
                [data-testid="stHorizontalBlock"]:has(.login-right-brand-panel) > div[data-testid="stColumn"] {
                    display: flex !important;
                    flex-direction: column !important;
                    justify-content: center !important;
                }
                .login-right-brand-panel {
                    background: linear-gradient(155deg, #0b3d5c 0%, #0f4c5c 52%, #136f82 100%) !important;
                    padding: 36px 24px !important;
                    height: 100% !important;
                    min-height: 455px !important;
                    display: flex !important;
                    flex-direction: column !important;
                    align-items: center !important;
                    justify-content: center !important;
                    text-align: center !important;
                    color: #ffffff !important;
                    gap: 16px !important;
                    border-radius: 14px !important;
                }
                .login-right-brand-panel div,
                .login-right-brand-panel p,
                .login-right-brand-panel span {
                    text-align: center !important;
                    color: #ffffff !important;
                }
                .login-brand-title-big {
                    font-size: 21px !important;
                    font-weight: 800 !important;
                    line-height: 1.5 !important;
                    margin-top: 4px !important;
                }
                [data-testid="stForm"] {
                    border: none !important;
                    padding: 0 !important;
                    background: transparent !important;
                    box-shadow: none !important;
                }
                .login-left-panel-box {
                    padding: 8px 14px 4px 14px !important;
                    max-width: 320px !important;
                    width: 100% !important;
                    margin: 0 auto !important;
                }
                .login-top-badge-icon {
                    display: flex !important;
                    justify-content: center !important;
                    align-items: center !important;
                    gap: 8px !important;
                    font-size: 28px !important;
                    margin: 0 auto 4px auto !important;
                }
                .login-form-heading {
                    font-size: 22px !important;
                    font-weight: 800 !important;
                    color: #0b3d5c !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin-bottom: 2px !important;
                }
                .login-form-sub {
                    font-size: 13px !important;
                    font-weight: 700 !important;
                    color: #64748b !important;
                    text-align: center !important;
                    width: 100% !important;
                    display: block !important;
                    margin-bottom: 14px !important;
                }
                .login-field-lbl-center {
                    font-size: 14px !important;
                    font-weight: 800 !important;
                    color: #0f172a !important;
                    text-align: center !important;
                    width: 280px !important;
                    max-width: 280px !important;
                    margin: 10px auto 5px auto !important;
                    display: block !important;
                }
                /* حقل إدخال موحد كقطعة واحدة متصلة بدون أي تقسيم أو صندوق داخلي */
                [data-testid="stForm"] [data-testid="stTextInput"] {
                    width: 280px !important;
                    max-width: 280px !important;
                    margin: 0 auto 8px auto !important;
                }
                [data-testid="stForm"] [data-testid="stTextInput"] > div,
                [data-testid="stForm"] [data-testid="stTextInput"] [data-baseweb="input"],
                [data-testid="stForm"] [data-testid="stTextInput"] [data-baseweb="base-input"] {
                    width: 280px !important;
                    max-width: 280px !important;
                    min-height: 44px !important;
                    height: 44px !important;
                    border-radius: 11px !important;
                    border: 1.5px solid #cbd5e1 !important;
                    background-color: #f8fafc !important;
                    box-shadow: none !important;
                    padding: 0 !important;
                    margin: 0 !important;
                    display: flex !important;
                    align-items: center !important;
                }
                [data-testid="stForm"] [data-testid="stTextInput"] input {
                    width: 100% !important;
                    max-width: 100% !important;
                    flex: 1 1 100% !important;
                    min-width: 0 !important;
                    height: 42px !important;
                    min-height: 42px !important;
                    padding: 0 12px !important;
                    margin: 0 !important;
                    border: none !important;
                    outline: none !important;
                    box-shadow: none !important;
                    background: transparent !important;
                    background-color: transparent !important;
                    text-align: center !important;
                    font-weight: 800 !important;
                    font-size: 15px !important;
                    color: #0f172a !important;
                    -webkit-text-fill-color: #0f172a !important;
                    caret-color: #0b3d5c !important;
                    opacity: 1 !important;
                }
                [data-testid="stForm"] [data-testid="stTextInput"] button,
                [data-testid="stForm"] [data-testid="stTextInput"] [data-testid="stIconMaterial"],
                [data-testid="stForm"] [data-testid="stTextInput"] svg,
                [data-testid="stForm"] [data-testid="InputInstructions"] {
                    display: none !important;
                }
                /* تذكرني أسفل حقل كلمة السر مباشرة بمحاذاة متناسقة */
                [data-testid="stForm"] [data-testid="stCheckbox"] {
                    width: 280px !important;
                    max-width: 280px !important;
                    margin: 4px auto 12px auto !important;
                    padding: 0 !important;
                    display: flex !important;
                    justify-content: flex-start !important;
                }
                [data-testid="stForm"] [data-testid="stCheckbox"] > label,
                [data-testid="stForm"] [data-testid="stCheckbox"] label {
                    display: flex !important;
                    flex-direction: row !important;
                    align-items: center !important;
                    justify-content: flex-start !important;
                    gap: 8px !important;
                    width: auto !important;
                    margin: 0 !important;
                }
                [data-testid="stForm"] [data-testid="stCheckbox"] label p {
                    font-weight: 800 !important;
                    font-size: 13.5px !important;
                    color: #0f172a !important;
                    margin: 0 !important;
                    white-space: nowrap !important;
                }
                [data-testid="stForm"] [data-testid="stFormSubmitButton"] {
                    width: 205px !important;
                    max-width: 205px !important;
                    margin: 6px auto 0 auto !important;
                }
                [data-testid="stForm"] [data-testid="stFormSubmitButton"] button,
                [data-testid="stForm"] [data-testid="stBaseButton-primary"] > button,
                [data-testid="stForm"] button[kind="primaryFormSubmit"] {
                    background: linear-gradient(90deg, #0b3d5c 0%, #0e7490 100%) !important;
                    border: none !important;
                    border-radius: 11px !important;
                    min-height: 42px !important;
                    height: 42px !important;
                    font-size: 15px !important;
                    font-weight: 800 !important;
                    color: #ffffff !important;
                    box-shadow: 0 4px 12px rgba(11, 61, 92, 0.22) !important;
                }
                .login-security-footer {
                    margin-top: 16px !important;
                    padding-top: 10px !important;
                    border-top: 1px solid #e2e8f0 !important;
                    text-align: center !important;
                    font-size: 12px !important;
                    font-weight: 700 !important;
                    color: #64748b !important;
                    width: 100% !important;
                }
                .login-security-footer div,
                .login-security-footer span {
                    text-align: center !important;
                    color: #64748b !important;
                }
            </style>
            """,
            unsafe_allow_html=True,
        )

'''

app_src_v23 = app_src[:s_idx] + clean_login_css_block + app_src[e_idx:]

out_dir = "pkg_v23"
if os.path.exists(out_dir):
    shutil.rmtree(out_dir)
os.makedirs(out_dir, exist_ok=True)

with open(os.path.join(out_dir, "app.py"), "w", encoding="utf-8") as f:
    f.write(app_src_v23)

py_compile.compile(os.path.join(out_dir, "app.py"), doraise=True)

zip_name = "app_py_only_v23.zip"
with zipfile.ZipFile(zip_name, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.write(os.path.join(out_dir, "app.py"), arcname="app.py")

print("Built & verified:", zip_name, os.path.getsize(zip_name))
