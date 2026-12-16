"""
pages/my_positions.py — 💼 我的持股（使用者真實持倉）
"""

import streamlit as st


def page_my_positions() -> None:
    st.markdown('<div class="section-title">💼 我的持股</div>', unsafe_allow_html=True)
    from dashboard._pages.position import _render_actual_section

    _render_actual_section()
