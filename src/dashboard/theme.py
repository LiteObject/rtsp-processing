"""Design tokens and the small amount of CSS the dashboard needs.

Streamlit's native theme (``.streamlit/config.toml``) carries colors and fonts;
this module only adds badges and layout helpers that use stable selectors.
"""

import streamlit as st

STATUS_STYLES = {
    "person_confirmed": ("ok", "✅", "Person confirmed"),
    "person_not_confirmed": ("warn", "🚫", "No person"),
    "no_person": ("muted", "👁️", "No person"),
    "saved": ("info", "📸", "Saved"),
    "detected": ("ok", "📸", "Detected"),
    "error": ("error", "⚠️", "Error"),
    "hourly_cap": ("warn", "⏳", "Hourly cap"),
    "cooldown": ("muted", "⏱️", "Cooldown"),
}

_CSS = """
<style>
  .rtsp-badge {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.15rem 0.55rem;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 600;
    border: 1px solid transparent;
  }
  .rtsp-ok { background: #ecfdf5; color: #065f46; border-color: #a7f3d0; }
  .rtsp-warn { background: #fffbeb; color: #92400e; border-color: #fde68a; }
  .rtsp-error { background: #fef2f2; color: #991b1b; border-color: #fecaca; }
  .rtsp-info { background: #eff6ff; color: #1e40af; border-color: #bfdbfe; }
  .rtsp-muted { background: #f8fafc; color: #475569; border-color: #e2e8f0; }
  .rtsp-note { color: #475569; font-size: 0.85rem; }
</style>
"""


def apply_theme() -> None:
    """Inject the badge styles once per rerun."""
    st.markdown(_CSS, unsafe_allow_html=True)


def badge(status: str) -> str:
    """Return HTML for a status badge; never color-only."""
    css, icon, label = STATUS_STYLES.get(
        status, ("muted", "ℹ️", status.replace("_", " ").title()))
    return f'<span class="rtsp-badge rtsp-{css}">{icon} {label}</span>'


def status_label(status: str) -> str:
    """Return a text label for a status (used in dataframes)."""
    _css, icon, label = STATUS_STYLES.get(
        status, ("muted", "ℹ️", status.replace("_", " ").title()))
    return f"{icon} {label}"
