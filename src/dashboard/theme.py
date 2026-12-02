"""Design tokens, small HTML helpers and the CSS the dashboard needs.

Streamlit's theme (``.streamlit/config.toml``) carries the palette, radii and
fonts. This module adds the Atlas-style pieces Streamlit has no native
equivalent for: status badges, page eyebrows, KPI cards and the pipeline strip.

Only our own ``atlas-*`` classes carry layout and type. A small set of Streamlit
test ids is touched only where the theme engine has no equivalent: heading
scale, main padding, sidebar link contrast, code-block height, and the
access-token field width. Everything else stays on the theme config so upgrades
remain safe.
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence

import streamlit as st

STATUS_STYLES = {
    "person_confirmed": ("ok", "✅", "Person confirmed"),
    "person_not_confirmed": ("warn", "🚫", "No person"),
    "no_person": ("muted", "👁️", "No person"),
    "saved": ("info", "📸", "Saved"),
    "detected": ("ok", "📸", "Detected"),
    "completed": ("ok", "✅", "Completed"),
    "healthy": ("ok", "✅", "Healthy"),
    "unhealthy": ("error", "⚠️", "Unavailable"),
    "error": ("error", "⚠️", "Error"),
    "hourly_cap": ("warn", "⏳", "Hourly cap"),
    "token_budget": ("warn", "🔋", "Token budget"),
    "cooldown": ("muted", "⏱️", "Cooldown"),
}

_CSS = """
<style>
  :root {
    --atlas-ink: #185679;
    --atlas-muted: #326b89;
    --atlas-card: #faf8f4;
    --atlas-line: rgba(24, 86, 121, 0.2);
    --atlas-gold: #84b8cb;
    --atlas-coral: #a34d3c;
    --atlas-ok: #1f6b57;
    --atlas-warn: #8a5220;
    --atlas-mono: "Consolas", "Cascadia Mono", "SF Mono", monospace;
  }

  /* Typographic scale: medium-weight headings and tighter page padding. */
  [data-testid="stHeading"] h1 {
    font-size: 2rem;
    line-height: 1.2;
    font-weight: 500;
    letter-spacing: -0.01em;
  }
  [data-testid="stHeading"] h2,
  [data-testid="stHeading"] h3 { font-weight: 500; }
  [data-testid="stHeading"] h3 { font-size: 1.15rem; line-height: 1.35; }
  [data-testid="stMainBlockContainer"] { padding-top: 2.25rem; }
  /* Sidebar links default to 80% opacity; restore AA contrast. */
  [data-testid="stSidebarNav"] a,
  [data-testid="stSidebarNav"] a span { color: var(--atlas-ink); }
  /* Long log tails and error payloads scroll instead of stretching the page. */
  [data-testid="stCode"] pre { max-height: 26rem; overflow: auto; }
  /* Access gate: keep the only password field at a readable width. */
  [data-testid="stTextInput"]:has(input[type="password"]) { max-width: 24rem; }

  .atlas-eyebrow {
    margin: 0 0 0.3rem;
    font: 11px/1.5 var(--atlas-mono);
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--atlas-muted);
  }
  .atlas-rule { height: 1px; background: var(--atlas-line); border: 0; margin: 0.9rem 0 1.1rem; }
  .atlas-eyebrow--spaced { margin-top: 1.1rem; }
  .atlas-eyebrow--section { margin-top: 1.35rem; }

  .atlas-kpi {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    min-height: 104px;
    padding: 0.9rem 1rem 0.85rem;
    background: var(--atlas-card);
    border: 1px solid var(--atlas-line);
    border-radius: 5px;
  }
  .atlas-kpi-label {
    min-height: 2.8em;
    font: 11px/1.4 var(--atlas-mono);
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--atlas-muted);
  }
  .atlas-kpi-value {
    font-size: 1.95rem;
    line-height: 1.1;
    font-weight: 500;
    color: var(--atlas-ink);
    font-variant-numeric: tabular-nums;
  }
  .atlas-kpi-meta { margin-top: auto; font: 11px/1.5 var(--atlas-mono); color: var(--atlas-muted); }

  .atlas-pipe { display: flex; align-items: stretch; margin: 0.35rem 0 0.1rem; }
  .atlas-stage {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    flex: 1 1 0;
    min-width: 0;
    padding: 0.7rem 0.8rem 0.65rem;
    background: var(--atlas-card);
    border: 1px solid var(--atlas-line);
    border-left: 3px solid var(--atlas-gold);
    border-radius: 5px;
  }
  .atlas-stage-no { font: 10px/1.4 var(--atlas-mono); color: var(--atlas-muted); }
  .atlas-stage-name { font-size: 0.95rem; line-height: 1.3; font-weight: 500; color: var(--atlas-ink); }
  .atlas-stage-note { font: 11px/1.5 var(--atlas-mono); color: var(--atlas-muted); overflow-wrap: anywhere; }
  .atlas-stage.is-ok { border-left-color: var(--atlas-ok); }
  .atlas-stage.is-warn { border-left-color: var(--atlas-warn); }
  .atlas-stage.is-error { border-left-color: var(--atlas-coral); }
  .atlas-stage.is-muted { border-left-color: var(--atlas-gold); }
  .atlas-link {
    position: relative;
    flex: 0 0 26px;
    align-self: center;
    height: 1px;
    background: var(--atlas-gold);
  }
  .atlas-link::after {
    content: "";
    position: absolute;
    right: 0;
    top: -3px;
    width: 6px;
    height: 6px;
    border-right: 1px solid var(--atlas-gold);
    border-bottom: 1px solid var(--atlas-gold);
    transform: rotate(-45deg);
  }

  .atlas-facts > div {
    display: flex;
    justify-content: space-between;
    gap: 0.9rem;
    padding: 0.45rem 0;
    border-bottom: 1px solid var(--atlas-line);
  }
  .atlas-facts dt {
    font: 11px/1.6 var(--atlas-mono);
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--atlas-muted);
  }
  .atlas-facts dd { margin: 0; font-size: 0.85rem; text-align: right; overflow-wrap: anywhere; }

  .rtsp-badge {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.15rem 0.55rem;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    border: 1px solid transparent;
  }
  .rtsp-ok { background: #e2ece4; color: #1d5a4a; border-color: #bcd4c8; }
  .rtsp-warn { background: #f7ecdf; color: #8a5220; border-color: #e4c9a8; }
  .rtsp-error { background: #f7e2db; color: #843d30; border-color: #e7bdb0; }
  .rtsp-info { background: #e3edf0; color: #185679; border-color: #bcd3da; }
  .rtsp-muted { background: #eef1f0; color: #4a5f66; border-color: #d6dedd; }
  .rtsp-note { color: var(--atlas-muted); font-size: 0.85rem; }

  @media (max-width: 760px) {
    .atlas-pipe { flex-direction: column; }
    .atlas-link {
      flex: 0 0 14px;
      width: 1px;
      height: 14px;
      align-self: flex-start;
      margin-left: 1.1rem;
    }
    .atlas-link::after {
      right: -3px;
      top: auto;
      bottom: 0;
      transform: rotate(45deg);
    }
  }
</style>
"""


def apply_theme() -> None:
    """Inject the Atlas styles once per rerun."""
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


def page_header(title: str, eyebrow: str, description: str | None = None) -> None:
    """Render the Atlas page heading: monospace eyebrow, title, thin rule."""
    st.markdown(f'<p class="atlas-eyebrow">{html.escape(eyebrow)}</p>',
                unsafe_allow_html=True)
    st.title(title)
    if description:
        st.caption(description)
    st.markdown('<hr class="atlas-rule">', unsafe_allow_html=True)


def section_header(title: str, eyebrow: str | None = None) -> None:
    """Render a section label above a Streamlit subheader."""
    if eyebrow:
        st.markdown(
            f'<p class="atlas-eyebrow atlas-eyebrow--section">{html.escape(eyebrow)}</p>',
            unsafe_allow_html=True)
    st.subheader(title)


def kpi_row(items: Sequence[tuple[str, str, str]]) -> None:
    """Render KPI cards in equal columns: ``(label, value, meta)`` tuples."""
    columns = st.columns(len(items), gap="medium")
    for column, (label, value, meta) in zip(columns, items, strict=True):
        with column:
            st.markdown(
                '<div class="atlas-kpi">'
                f'<span class="atlas-kpi-label">{html.escape(label)}</span>'
                f'<span class="atlas-kpi-value">{html.escape(value)}</span>'
                f'<span class="atlas-kpi-meta">{html.escape(meta)}</span>'
                '</div>',
                unsafe_allow_html=True,
            )


def pipeline_strip(stages: Sequence[Mapping[str, str]]) -> None:
    """Render the capture → detect → analyse → announce strip.

    Each stage carries ``name``, ``note`` and ``state`` (ok, warn, error,
    muted). State is always paired with the note text, never color alone.
    """
    parts = []
    for index, stage in enumerate(stages):
        if index:
            parts.append('<span class="atlas-link" aria-hidden="true"></span>')
        state = stage.get("state", "muted")
        parts.append(
            f'<div class="atlas-stage is-{html.escape(state)}" role="listitem">'
            f'<span class="atlas-stage-no">{html.escape(stage.get("index", ""))}</span>'
            f'<span class="atlas-stage-name">{html.escape(stage["name"])}</span>'
            f'<span class="atlas-stage-note">{html.escape(stage.get("note", ""))}</span>'
            '</div>'
        )
    st.markdown(f'<div class="atlas-pipe" role="list">{"".join(parts)}</div>',
                unsafe_allow_html=True)


def facts(items: Sequence[tuple[str, str]]) -> None:
    """Render compact label/value rows for configuration summaries."""
    rows = "".join(
        f"<div><dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd></div>"
        for label, value in items
    )
    st.markdown(f'<dl class="atlas-facts">{rows}</dl>', unsafe_allow_html=True)

