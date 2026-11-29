"""Shared visual system for the Arabic HRMS Streamlit application.

This module contains presentation-only helpers. It must not import or call
business, payroll, permissions, or database logic.
"""
from __future__ import annotations

from html import escape
import base64
from pathlib import Path
import streamlit as st


BRAND_MARK = """
<svg class="brand-mark-svg" viewBox="0 0 96 96" role="img" aria-label="شعار المعامل">
  <defs>
    <linearGradient id="brandGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#0F766E"/>
      <stop offset="1" stop-color="#123B54"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="88" height="88" rx="25" fill="url(#brandGrad)"/>
  <path d="M35 22h26v7H35zM42 29v12L28 63a8 8 0 0 0 7 12h26a8 8 0 0 0 7-12L54 41V29" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M34 62h28M39 53h18" fill="none" stroke="#BFE8DF" stroke-width="4" stroke-linecap="round"/>
  <circle cx="48" cy="49" r="3.5" fill="#E8C879"/>
</svg>
"""


def apply_global_theme() -> None:
    """Inject the shared LTR page layout and consistent Arabic typography."""
    st.markdown(
        r"""
        <style>
          @import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800&display=swap');
          :root {
            --hr-primary: #123B54;
            --hr-primary-strong: #0B2E43;
            --hr-teal: #0F766E;
            --hr-teal-soft: #E7F4F1;
            --hr-gold: #C6A45A;
            --hr-bg: #F4F7FA;
            --hr-surface: #FFFFFF;
            --hr-text: #182B3A;
            --hr-muted: #657789;
            --hr-border: #DCE5EC;
            --hr-radius: 14px;
            --hr-shadow: 0 8px 24px rgba(18, 59, 84, .07);
          }

          /* Page and layout flow: left-to-right, as requested. */
          html, body, .stApp, [data-testid="stAppViewContainer"],
          [data-testid="stMain"], .main, .main .block-container {
            direction: ltr !important;
            text-align: left !important;
            font-family: 'Cairo', sans-serif !important;
            background: var(--hr-bg) !important;
            color: var(--hr-text) !important;
          }
          [data-testid="stHorizontalBlock"] {
            direction: ltr !important;
            flex-direction: row !important;
          }
          [data-testid="column"] { direction: ltr !important; min-width: 0 !important; }
          [data-testid="stVerticalBlock"] { direction: ltr !important; }
          [data-testid="stSidebar"], [data-testid="collapsedControl"] { display:none !important; }
          .main .block-container {
            max-width: 1500px !important;
            padding: 1.35rem clamp(1rem, 2.2vw, 2.2rem) 2.5rem !important;
            margin: 0 auto !important;
          }

          /* Arabic text keeps correct reading direction but is aligned to the left. */
          p, label, .stMarkdown, .stMarkdown p, .stCaption,
          [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"],
          [data-testid="stText"], [data-testid="stMetricLabel"],
          [data-testid="stAlert"], h1, h2, h3, h4, h5, h6 {
            font-family: 'Cairo', sans-serif !important;
            direction: rtl !important;
            text-align: left !important;
          }
          p, label, [data-testid="stMarkdownContainer"] { color: var(--hr-text); }
          h1, h2, h3, h4, h5, h6 {
            color: var(--hr-primary) !important;
            font-weight: 800 !important;
            letter-spacing: -.25px;
          }
          h1 { font-size: 1.8rem !important; }
          h2 { font-size: 1.55rem !important; }
          h3 { font-size: 1.3rem !important; }
          h4 { font-size: 1.08rem !important; }
          [data-testid="stCaptionContainer"] { color: var(--hr-muted) !important; }

          .lab-center-title {
            direction:ltr !important; display:flex; align-items:center; justify-content:center; gap:15px;
            background: linear-gradient(120deg, #0B2E43 0%, #123B54 58%, #0F766E 100%);
