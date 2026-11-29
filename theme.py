# Shared visual system for the Arabic HRMS Streamlit application.
# Presentation-only helpers; no business, payroll, permissions, or database logic.
from __future__ import annotations

from html import escape
import base64
from pathlib import Path
import streamlit as st

BRAND_MARK = (
    '\n'
    '<svg class="brand-mark-svg" viewBox="0 0 96 96" role="img" aria-label="شعار المعامل">\n'
    '  <defs>\n'
    '    <linearGradient id="brandGrad" x1="0" y1="0" x2="1" y2="1">\n'
    '      <stop offset="0" stop-color="#0F766E"/>\n'
    '      <stop offset="1" stop-color="#123B54"/>\n'
    '    </linearGradient>\n'
    '  </defs>\n'
    '  <rect x="4" y="4" width="88" height="88" rx="25" fill="url(#brandGrad)"/>\n'
    '  <path d="M35 22h26v7H35zM42 29v12L28 63a8 8 0 0 0 7 12h26a8 8 0 0 0 7-12L54 41V29" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>\n'
    '  <path d="M34 62h28M39 53h18" fill="none" stroke="#BFE8DF" stroke-width="4" stroke-linecap="round"/>\n'
    '  <circle cx="48" cy="49" r="3.5" fill="#E8C879"/>\n'
    '</svg>\n'
)

_GLOBAL_CSS = "\n".join([
    '        <style>',
    "          @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800&display=swap');",
    '          :root {',
    '            --hr-primary: #123B54;',
    '            --hr-primary-strong: #0B2E43;',
    '            --hr-teal: #0F766E;',
    '            --hr-teal-soft: #E7F4F1;',
    '            --hr-gold: #C6A45A;',
    '            --hr-bg: #F4F7FA;',
    '            --hr-surface: #FFFFFF;',
    '            --hr-text: #182B3A;',
    '            --hr-muted: #657789;',
    '            --hr-border: #DCE5EC;',
    '            --hr-radius: 14px;',
    '            --hr-shadow: 0 8px 24px rgba(18, 59, 84, .07);',
    '          }',
    '',
    '          /* Page and layout flow: left-to-right, as requested. */',
    '          html, body, .stApp, [data-testid="stAppViewContainer"],',
    '          [data-testid="stMain"], .main, .main .block-container {',
    '            direction: ltr !important;',
    '            text-align: left !important;',
    "            font-family: 'Cairo', sans-serif !important;",
    '            background: var(--hr-bg) !important;',
    '            color: var(--hr-text) !important;',
    '          }',
    '          [data-testid="stHorizontalBlock"] {',
    '            direction: ltr !important;',
    '            flex-direction: row !important;',
    '          }',
    '          [data-testid="column"] { direction: ltr !important; min-width: 0 !important; }',
    '          [data-testid="stVerticalBlock"] { direction: ltr !important; }',
    '          [data-testid="stSidebar"], [data-testid="collapsedControl"] { display:none !important; }',
    '          .main .block-container {',
    '            max-width: 1500px !important;',
    '            padding: 1.35rem clamp(1rem, 2.2vw, 2.2rem) 2.5rem !important;',
    '            margin: 0 auto !important;',
    '          }',
    '',
    '          /* Arabic text keeps correct reading direction but is aligned to the left. */',
    '          p, label, .stMarkdown, .stMarkdown p, .stCaption,',
    '          [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],',
    '          [data-testid="stText"], [data-testid="stMetricLabel"],',
    '          [data-testid="stAlert"], h1, h2, h3, h4, h5, h6 {',
    "            font-family: 'Cairo', sans-serif !important;",
    '            direction: rtl !important;',
    '            text-align: left !important;',
    '          }',
    '          p, label, [data-testid="stMarkdownContainer"] { color: var(--hr-text); }',
    '          h1, h2, h3, h4, h5, h6 {',
    '            color: var(--hr-primary) !important;',
    '            font-weight: 800 !important;',
    '            letter-spacing: -.25px;',
    '          }',
    '          h1 { font-size: 1.8rem !important; }',
    '          h2 { font-size: 1.55rem !important; }',
    '          h3 { font-size: 1.3rem !important; }',
    '          h4 { font-size: 1.08rem !important; }',
    '          [data-testid="stCaptionContainer"] { color: var(--hr-muted) !important; }',
    '',
    '          .lab-center-title {',
    '            direction:ltr !important; display:flex; align-items:center; justify-content:center; gap:15px;',
    '            background: linear-gradient(120deg, #0B2E43 0%, #123B54 58%, #0F766E 100%);',
    '            padding: 17px 22px; border-radius: 17px; margin: 0 0 18px;',
    '            box-shadow: 0 10px 26px rgba(11,46,67,.16); color:#fff;',
    '            border: 1px solid rgba(255,255,255,.12);',
    '          }',
    '          .brand-mark-svg, .brand-logo-img { width:68px; height:68px; flex:0 0 68px; object-fit:contain; }',
    '          .brand-copy { display:flex; flex-direction:column; gap:2px; align-items:center; direction:rtl; }',
    '          .lab-center-title h2 { margin:0 !important; color:#fff !important; font-size:1.24rem !important; font-weight:800 !important; text-align:center !important; direction:rtl !important; }',
    '          .brand-subtitle { color:rgba(255,255,255,.78); font-size:.82rem; font-weight:600; direction:rtl; text-align:center; }',
    '          .top-user-right { display:flex; flex-direction:column; justify-content:center; align-items:flex-start; min-height:42px; color:var(--hr-primary); font-weight:800; direction:rtl; text-align:left; }',
    '          .top-user-right small { color:var(--hr-muted); font-weight:600; font-size:.78rem; }',
    '          .login-subtitle { direction:rtl; text-align:center !important; color:var(--hr-muted); margin:0 auto 1.2rem; font-weight:600; }',
    '          .home-page-title { direction:rtl; text-align:center !important; color:var(--hr-primary); font-size:1.55rem; font-weight:800; margin:0 0 .55rem; }',
    '',
    '          [data-testid="stForm"] {',
    '            max-width: 570px; margin: 0 auto !important; padding: 1.45rem 1.6rem 1.2rem !important;',
    '            border:1px solid var(--hr-border) !important; border-radius:18px !important;',
    '            background:var(--hr-surface) !important; box-shadow:var(--hr-shadow) !important;',
    '          }',
    '          .stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] button {',
    '            min-height:44px !important; height:auto !important; border-radius:10px !important;',
    "            padding:.55rem 1rem !important; font-family:'Cairo',sans-serif !important;",
    '            font-size:.94rem !important; font-weight:800 !important; line-height:1.35 !important;',
    '            text-align:center !important; direction:rtl !important;',
    '            transition:all .16s ease-in-out !important; border:1px solid var(--hr-border) !important;',
    '          }',
    '          .stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] button[kind="primary"] {',
    '            background:var(--hr-teal) !important; color:#fff !important; border-color:var(--hr-teal) !important;',
    '            box-shadow:0 4px 10px rgba(15,118,110,.13) !important;',
    '          }',
    '          .stButton > button[kind="secondary"], .stDownloadButton > button {',
    '            background:#fff !important; color:var(--hr-primary) !important;',
    '          }',
    '          .stButton > button:hover, .stDownloadButton > button:hover {',
    '            border-color:var(--hr-teal) !important; transform:translateY(-1px);',
    '            box-shadow:0 5px 14px rgba(18,59,84,.10) !important;',
    '          }',
    '',
    '          [data-testid="stTextInput"] input, [data-testid="stNumberInput"] input,',
    '          [data-testid="stDateInput"] input, [data-testid="stTimeInput"] input,',
    '          [data-testid="stSelectbox"] div[data-baseweb="select"],',
    '          [data-testid="stMultiSelect"] div[data-baseweb="select"],',
    '          [data-testid="stTextArea"] textarea {',
    "            font-family:'Cairo',sans-serif !important; border-radius:9px !important;",
    '            text-align:left !important;',
    '          }',
    '          [data-testid="stTextInput"] input, [data-testid="stNumberInput"] input,',
    '          [data-testid="stDateInput"] input, [data-testid="stTimeInput"] input { min-height:42px !important; }',
    '',
    '          /* All Streamlit tabs share the same visual language as module buttons. */',
    '          [data-testid="stTabs"] [role="tablist"] {',
    '            direction:ltr !important; justify-content:flex-start !important;',
    '            gap:8px !important; flex-wrap:wrap !important;',
    '            border-bottom:1px solid var(--hr-border) !important;',
    '            padding:0 0 8px !important;',
    '          }',
    '          [data-testid="stTabs"] button[role="tab"] {',
    '            direction:rtl !important; text-align:center !important;',
    "            font-family:'Cairo',sans-serif !important; font-weight:800 !important;",
    '            font-size:.9rem !important; min-height:42px !important;',
    '            border:1px solid var(--hr-border) !important; border-radius:10px !important;',
    '            padding:.5rem .9rem !important; background:#fff !important;',
    '            color:var(--hr-primary) !important;',
    '          }',
    '          [data-testid="stTabs"] button[role="tab"][aria-selected="true"] {',
    '            background:var(--hr-teal) !important; color:#fff !important;',
    '            border-color:var(--hr-teal) !important;',
    '            box-shadow:0 4px 10px rgba(15,118,110,.13) !important;',
    '          }',
    '          [data-testid="stTabs"] [data-testid="stTabContent"] { direction:ltr !important; }',
    '',
    '          [data-testid="stVerticalBlockBorderWrapper"] {',
    '            border-color:var(--hr-border) !important; border-radius:var(--hr-radius) !important;',
    '            background:var(--hr-surface) !important; box-shadow:0 3px 12px rgba(18,59,84,.035);',
    '          }',
    '          [data-testid="stMetric"] {',
    '            direction:ltr !important; text-align:left !important;',
    '            background:var(--hr-surface) !important; border:1px solid var(--hr-border) !important;',
    '            border-radius:13px !important; padding:14px 16px !important;',
    '            box-shadow:0 3px 12px rgba(18,59,84,.04); min-height:104px;',
    '          }',
    '          [data-testid="stMetricLabel"], [data-testid="stMetricValue"] { text-align:left !important; direction:ltr !important; }',
    '          [data-testid="stMetricLabel"] { font-weight:800 !important; font-size:.83rem !important; }',
    '          [data-testid="stMetricValue"] { color:var(--hr-primary) !important; font-weight:800 !important; font-size:1.55rem !important; }',
    '',
    '          /* Tables: first column begins on the left, then proceeds left-to-right. */',
    '          [data-testid="stDataFrame"], [data-testid="stDataEditor"], [data-testid="stTable"] {',
    '            direction:ltr !important; text-align:center !important;',
    '            border:1px solid var(--hr-border) !important; border-radius:12px !important;',
    '            overflow:hidden !important; background:#fff !important;',
    '          }',
    '          [data-testid="stDataFrame"] [role="grid"], [data-testid="stDataEditor"] [role="grid"] {',
    '            direction:ltr !important;',
    '          }',
    '          [data-testid="stDataFrame"] [role="columnheader"], [data-testid="stDataEditor"] [role="columnheader"] {',
    '            direction:rtl !important; text-align:center !important;',
    "            font-family:'Cairo',sans-serif !important; font-weight:800 !important; font-size:.88rem !important;",
    '            color:var(--hr-primary) !important; background:#EAF1F5 !important;',
    '            border-bottom:2px solid var(--hr-teal) !important;',
    '          }',
    '          [data-testid="stDataFrame"] [role="gridcell"], [data-testid="stDataEditor"] [role="gridcell"] {',
    '            direction:rtl !important; text-align:center !important;',
    "            font-family:'Cairo',sans-serif !important; font-size:.86rem !important;",
    '          }',
    '          [data-testid="stTable"] table { direction:ltr !important; }',
    '          [data-testid="stTable"] th, [data-testid="stTable"] td { text-align:center !important; }',
    '',
    '          [data-testid="stAlert"] { border-radius:11px !important; font-family:\'Cairo\',sans-serif !important; }',
    '          [data-testid="stExpander"] { border:1px solid var(--hr-border) !important; border-radius:11px !important; background:#fff !important; }',
    '          hr { border-color:var(--hr-border) !important; }',
    '          @media (max-width: 720px) {',
    '            .main .block-container { padding: .8rem .65rem 1.5rem !important; }',
    '            .lab-center-title { padding:13px 12px; gap:9px; }',
    '            .brand-mark-svg, .brand-logo-img { width:50px; height:50px; flex-basis:50px; }',
    '            .lab-center-title h2 { font-size:1rem !important; }',
    '            [data-testid="stMetric"] { padding:10px !important; }',
    '            [data-testid="stTabs"] button[role="tab"] { padding:.45rem .65rem !important; font-size:.82rem !important; }',
    '          }',
    '        </style>',
])


def apply_global_theme() -> None:
    # Inject the shared LTR layout and consistent Arabic typography.
    st.markdown(_GLOBAL_CSS, unsafe_allow_html=True)


def render_brand_header(org_title: str, subtitle: str = "نظام إدارة الموارد البشرية") -> None:
    # Render the shared, scalable brand header.
    safe_title = escape(str(org_title or "نظام إدارة الموارد البشرية"))
    safe_subtitle = escape(str(subtitle or ""))
    logo_path = Path(__file__).with_name("logo.png")
    if logo_path.exists():
        logo_b64 = base64.b64encode(logo_path.read_bytes()).decode("ascii")
        logo_html = f'<img class="brand-logo-img" src="data:image/png;base64,{logo_b64}" alt="شعار المعامل">'
    else:
        logo_html = BRAND_MARK
    st.markdown(
        f'<div class="lab-center-title">{logo_html}<div class="brand-copy">'
        f'<h2>{safe_title}</h2><div class="brand-subtitle">{safe_subtitle}</div>'
        f'</div></div>',
        unsafe_allow_html=True,
    )
