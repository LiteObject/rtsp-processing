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
    "animal_subject": ("info", "Animal detected"),
    "person_confirmed": ("ok", "Person confirmed"),
    "person_not_confirmed": ("warn", "No person"),
    "person_outside_roi": ("muted", "Outside ROI"),
    "no_person": ("muted", "No person"),
    "saved": ("info", "Saved"),
    "detected": ("ok", "Detected"),
    "completed": ("ok", "Completed"),
    "healthy": ("ok", "Healthy"),
    "connecting": ("info", "Connecting"),
    "unhealthy": ("error", "Unavailable"),
    "error": ("error", "Error"),
    "hourly_cap": ("warn", "Hourly cap"),
    "token_budget": ("warn", "Token budget"),
    "cooldown": ("muted", "Cooldown"),
    "outside_schedule": ("muted", "Outside schedule"),
}

STATUS_ICONS = {
    "animal_subject": "pets",
    "person_confirmed": "check_circle",
    "person_not_confirmed": "visibility_off",
    "person_outside_roi": "visibility_off",
    "no_person": "visibility_off",
    "saved": "photo_camera",
    "detected": "photo_camera",
    "completed": "check_circle",
    "healthy": "check_circle",
    "connecting": "sync",
    "unhealthy": "error",
    "error": "error",
    "hourly_cap": "hourglass_top",
    "token_budget": "battery_alert",
    "cooldown": "schedule",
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

  /* Informational note card: same surface as the KPI cards, with clear
     separation from whatever sits above it. */
  .atlas-info-card {
    display: flex;
    align-items: flex-start;
    gap: 0.55rem;
    margin-top: 1.25rem;
    padding: 0.8rem 1rem;
    background: var(--atlas-card);
    border: 1px solid var(--atlas-line);
    border-left: 3px solid var(--atlas-gold);
    border-radius: 5px;
    color: var(--atlas-muted);
    font-size: 0.85rem;
    line-height: 1.55;
  }
  .atlas-info-card .atlas-icon { color: var(--atlas-ink); flex: 0 0 auto; margin-top: 0.1rem; }
  .atlas-info-card p { margin: 0; }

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

  /* Capture tiles (Overview, Detections): the whole card is the button,
     with a hover cue. */
  [data-testid="stMarkdownContainer"] p.atlas-capture-meta {
    margin: 0.4rem 0 0;
    font: 11px/1.6 var(--atlas-mono);
    color: var(--atlas-muted);
  }
  /* The live table's icon column holds data URLs; the page offers a clean CSV. */
  .st-key-live-event-table [data-testid="stElementToolbar"] button[aria-label="Download as CSV"] {
    display: none;
  }
  [class*="st-key-capture-tile-"] { position: relative; }
  [class*="st-key-capture-tile-"] [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
    position: absolute;
    inset: 0;
    z-index: 2;
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"],
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button {
    width: 100%;
    height: 100%;
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button {
    position: relative;
    padding: 0;
    background: transparent;
    border: 0;
    color: transparent;
    cursor: zoom-in;
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button:hover {
    background: rgba(24, 86, 121, 0.08);
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button:focus-visible {
    outline: 2px solid var(--atlas-ink);
    outline-offset: -2px;
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button::after {
    content: "Open details" / "";
    position: absolute;
    right: 0.55rem;
    top: 0.55rem;
    padding: 0.15rem 0.55rem;
    border: 1px solid var(--atlas-line);
    border-radius: 999px;
    background: rgba(250, 248, 244, 0.94);
    color: var(--atlas-ink);
    font: 11px/1.5 var(--atlas-mono);
    letter-spacing: 0.06em;
    text-transform: uppercase;
    opacity: 0;
    transition: opacity 120ms ease;
  }
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button:hover::after,
  [class*="st-key-capture-tile-"] [data-testid="stButton"] button:focus-visible::after {
    opacity: 1;
  }
  [class*="st-key-capture-tile-"] [data-testid="stImage"] { cursor: zoom-in; }
  [class*="st-key-capture-tile-"] [data-testid="stElementToolbar"] { display: none; }

  /* Live page: one responsive grid for every feed. The feeds are keyed
     containers (so each caption can poll in a fragment without touching
     its image); the keyed grid block itself becomes a wrapping flex row
     whose items are the per-cell border wrappers. The marker div's
     data-columns attribute carries the user's desktop choice (reached
     with :has(), since keyed containers take no attributes), and the
     media queries below collapse it as the window narrows so a feed
     never gets squeezed below a readable width. Streamlit columns
     cannot wrap, hence plain CSS. */
  [class*="st-key-live-grid"] {
    flex-direction: row;
    flex-wrap: wrap;
    gap: 1rem;
  }
  [class*="st-key-live-grid"] > [data-testid="stVerticalBlockBorderWrapper"] {
    flex: 1 1 calc(50% - 0.5rem);
    min-width: 0;
  }
  [class*="st-key-live-grid"]:has(.atlas-live-grid[data-columns="1"]) > [data-testid="stVerticalBlockBorderWrapper"] {
    flex-basis: 100%;
  }
  [class*="st-key-live-grid"]:has(.atlas-live-grid[data-columns="3"]) > [data-testid="stVerticalBlockBorderWrapper"] {
    flex: 1 1 calc(33.333% - 0.667rem);
  }
  /* Live page header (keyed container): the "Live" title and the
     "N in a row" radio stack in the left column (the radio's own label is
     collapsed), and the refresh button sits at its natural width on the
     right edge of the same row. The row wraps onto a second line on
     narrow windows instead of squeezing — Streamlit columns never wrap
     alone. The columns are grandchildren of the keyed vertical block
     (the horizontal block sits between), hence descendant selectors. */
  [class*="st-key-live-header"] [data-testid="stHorizontalBlock"] {
    flex-wrap: wrap;
    row-gap: 0.75rem;
  }
  [class*="st-key-live-header"] [data-testid="stColumn"] {
    min-width: 0;
  }
  [class*="st-key-live-header"] [data-testid="stColumn"]:last-child [data-testid="stButton"] {
    display: flex;
    justify-content: flex-end;
  }
  /* Each feed cell is a keyed container: the caption fragment and the
     image stack inside it. The keyed block is the vertical block itself,
     nested in its border wrapper, so the column direction is set on it
     directly. */
  [class*="st-key-live-cell-"] {
    flex-direction: column;
    min-width: 0;
  /* Person-alert dot overlaid on the feed corner. The dot is rendered by
     a polling fragment inside the cell container, after the image block,
     so CSS anchors it to the cell's top-right (over the image) while the
     fragment never re-renders the MJPEG image itself. ~1Hz pulse;
     reduced motion gets a solid dot. The text label means state is never
     conveyed by color alone. */
  .atlas-alert-slot { position: relative; height: 0; margin: 0; }
  .atlas-alert-dot {
    position: absolute;
    /* The slot sits directly after the image block, so a negative top
       lifts the dot onto the image's top-right corner. */
    bottom: 0.5rem;
    right: 0.5rem;
    z-index: 2;
    transform: translateY(100%);
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.2rem 0.5rem;
    border-radius: 999px;
    background: rgba(13, 27, 34, 0.82);
    color: #fff;
    font: 600 11px/1.2 var(--atlas-mono);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    pointer-events: none;
  }
  .atlas-alert-dot::before {
    content: "";
    width: 0.6rem;
    height: 0.6rem;
    flex: 0 0 auto;
    border-radius: 50%;
    background: #e5484d;
    animation: atlas-alert-pulse 1s ease-in-out infinite;
  }
  @keyframes atlas-alert-pulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.35; transform: scale(0.8); }
  }
  @media (prefers-reduced-motion: reduce) {
    .atlas-alert-dot::before { animation: none; }
  }
  [class*="st-key-live-cell-"] { position: relative; }
  /* MJPEG previews keep the camera's 16:9 shape at every width instead of
     stretching to a fixed minimum height. */
  .rtsp-preview {
    display: block;
    width: 100%;
    aspect-ratio: 16 / 9;
    object-fit: cover;
    border: 1px solid var(--atlas-line);
    border-radius: 5px;
    background: #0d1b22;
  }
  /* Live page: name, status icon, and frame count share one small caption
     line above the feed, outside the image, so the camera's own timestamp
     overlay stays readable. */
  .atlas-live-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.2rem 0.4rem;
    margin: 0 0 0.3rem;
    color: var(--atlas-ink);
    font: 11px/1.5 var(--atlas-mono);
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }
  .atlas-live-head .atlas-live-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .atlas-live-head .atlas-icon { font-size: 0.95rem; flex: 0 0 auto; }
  .atlas-live-head .is-ok { color: var(--atlas-ok); }
  .atlas-live-head .is-warn { color: var(--atlas-warn); }
  .atlas-live-head .is-error { color: var(--atlas-coral); }
  .atlas-live-head .is-info { color: var(--atlas-ink); }
  .atlas-live-head .is-muted { color: var(--atlas-muted); }
  .atlas-live-head .atlas-live-meta { color: var(--atlas-muted); white-space: nowrap; }

  .atlas-table-wrap { overflow-x: auto; }
  .atlas-table { width: 100%; min-width: 680px; border-collapse: collapse; table-layout: fixed; }
  .atlas-table th:nth-child(1), .atlas-table td:nth-child(1) { width: 10rem; }
  .atlas-table th:nth-child(2), .atlas-table td:nth-child(2) { width: 7.5rem; }
  .atlas-table th:nth-child(3), .atlas-table td:nth-child(3) { width: 9.5rem; }
  .atlas-table th:nth-child(5), .atlas-table td:nth-child(5) { width: 8.5rem; }
  .atlas-table th {
    padding: 0.45rem 0.6rem;
    text-align: left;
    font: 11px/1.5 var(--atlas-mono);
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--atlas-muted);
    border-bottom: 1px solid var(--atlas-line);
    white-space: nowrap;
  }
  .atlas-table td {
    padding: 0.5rem 0.6rem;
    font-size: 0.82rem;
    border-bottom: 1px solid rgba(24, 86, 121, 0.12);
    vertical-align: top;
  }
  .atlas-table tbody tr:hover { background: rgba(24, 86, 121, 0.05); }
  .atlas-td-time,
  .atlas-td-frame { font: 11px/1.5 var(--atlas-mono); color: var(--atlas-muted); white-space: nowrap; }
  .atlas-td-type { white-space: nowrap; }
  .atlas-td-detail {
    max-width: 34rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .atlas-status {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-size: 0.8rem;
    white-space: nowrap;
  }
  .atlas-status.is-ok { color: #1d5a4a; }
  .atlas-status.is-warn { color: var(--atlas-warn); }
  .atlas-status.is-error { color: #843d30; }
  .atlas-status.is-info { color: var(--atlas-ink); }
  .atlas-status.is-muted { color: #4a5f66; }
  .atlas-icon {
    display: inline-block;
    font-family: "Material Symbols Rounded";
    font-weight: 400;
    font-style: normal;
    font-size: 1rem;
    line-height: 1;
    letter-spacing: normal;
    text-transform: none;
    font-variation-settings: "FILL" 0, "wght" 400, "GRAD" 0, "opsz" 20;
    -webkit-font-smoothing: antialiased;
  }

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

  /* Live grid breakpoints: the user's column choice is the wide-screen
     layout; narrower windows step down so feeds stay readable. */
  @media (max-width: 1100px) {
    [class*="st-key-live-grid"]:has(.atlas-live-grid[data-columns="3"]) > [data-testid="stVerticalBlockBorderWrapper"] {
      flex: 1 1 calc(50% - 0.5rem);
    }
  }
  @media (max-width: 760px) {
    [class*="st-key-live-grid"]:has(.atlas-live-grid[data-columns="3"]) > [data-testid="stVerticalBlockBorderWrapper"],
    [class*="st-key-live-grid"] > [data-testid="stVerticalBlockBorderWrapper"] {
      flex-basis: 100%;
    }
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
    css, label = STATUS_STYLES.get(status, ("muted", status.replace("_", " ").title()))
    icon = STATUS_ICONS.get(status, "info")
    return (
        f'<span class="rtsp-badge rtsp-{css}">'
        f'<span class="atlas-icon" aria-hidden="true">{icon}</span>'
        f"{html.escape(label)}</span>"
    )


def status_label(status: str) -> str:
    """Return a plain text label for a status (used in dataframe cells)."""
    _css, label = STATUS_STYLES.get(status, ("muted", status.replace("_", " ").title()))
    return label


def status_icon(status: str) -> str:
    """Return a compact icon-only status indicator; never color-only.

    The full label stays available to assistive technology and as a tooltip,
    so dense layouts can show the icon next to a name without losing meaning.
    """
    css, label = STATUS_STYLES.get(status, ("muted", status.replace("_", " ").title()))
    icon = STATUS_ICONS.get(status, "info")
    return (
        f'<span class="atlas-icon is-{css}" role="img" '
        f'aria-label="{html.escape(label)}" title="{html.escape(label)}">'
        f'<span aria-hidden="true">{icon}</span></span>'
    )


def page_header(title: str, eyebrow: str, description: str | None = None) -> None:
    """Render the Atlas page heading: monospace eyebrow, title, thin rule."""
    st.markdown(
        f'<p class="atlas-eyebrow">{html.escape(eyebrow)}</p>', unsafe_allow_html=True
    )
    st.title(title)
    if description:
        st.caption(description)
    st.markdown('<hr class="atlas-rule">', unsafe_allow_html=True)


def section_header(title: str, eyebrow: str | None = None) -> None:
    """Render a section label above a Streamlit subheader."""
    if eyebrow:
        st.markdown(
            f'<p class="atlas-eyebrow atlas-eyebrow--section">{html.escape(eyebrow)}</p>',
            unsafe_allow_html=True,
        )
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
                "</div>",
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
            "</div>"
        )
    st.markdown(
        f'<div class="atlas-pipe" role="list">{"".join(parts)}</div>',
        unsafe_allow_html=True,
    )


def facts(items: Sequence[tuple[str, str]]) -> None:
    """Render compact label/value rows for configuration summaries."""
    rows = "".join(
        f"<div><dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd></div>"
        for label, value in items
    )
    st.markdown(f'<dl class="atlas-facts">{rows}</dl>', unsafe_allow_html=True)


def event_table(rows: Sequence[Mapping[str, str]]) -> None:
    """Render the event feed as a table with Material status icons.

    Rows come from :func:`src.dashboard.data.event_feed_rows` and carry raw
    status keys; the icon and tone are resolved here so the table matches the
    navigation icon set instead of using emoji.
    """
    body = []
    for row in rows:
        status = row.get("status", "")
        if status:
            tone, label = STATUS_STYLES.get(
                status, ("muted", status.replace("_", " ").title())
            )
            icon = STATUS_ICONS.get(status, "info")
            status_cell = (
                f'<span class="atlas-status is-{tone}">'
                f'<span class="atlas-icon" aria-hidden="true">{icon}</span>'
                f"{html.escape(label)}</span>"
            )
        else:
            status_cell = '<span class="atlas-status is-muted">—</span>'
        detail = row.get("detail", "")
        body.append(
            "<tr>"
            f'<td class="atlas-td-time">{html.escape(row.get("time", ""))}</td>'
            f'<td class="atlas-td-type">{html.escape(row.get("type", ""))}</td>'
            f"<td>{status_cell}</td>"
            f'<td class="atlas-td-detail" title="{html.escape(detail)}">'
            f"{html.escape(detail)}</td>"
            f'<td class="atlas-td-frame">{html.escape(row.get("frame", ""))}</td>'
            "</tr>"
        )
    table = (
        '<div class="atlas-table-wrap"><table class="atlas-table">'
        "<thead><tr>"
        '<th scope="col">Time</th><th scope="col">Type</th>'
        '<th scope="col">Status</th><th scope="col">Detail</th>'
        '<th scope="col">Frame</th>'
        "</tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )
    st.markdown(table, unsafe_allow_html=True)
