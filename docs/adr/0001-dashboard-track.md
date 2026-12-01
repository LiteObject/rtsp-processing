# ADR 0001: Keep the Streamlit dashboard (Track A) and defer an SPA rewrite

- **Status:** Accepted
- **Date:** 2026-11-29
- **Deciders:** maintainers
- **Related:** UIM-16, UIM-01..UIM-17 in [IMPROVEMENT_PLAN.md](../../IMPROVEMENT_PLAN.md)

## Context

The plan identifies two dashboard tracks:

- **Track A** — modernize the existing Streamlit app: a SQLite event store,
  fragment-based live updates, a theme, and real pages.
- **Track B** — replace it with a single-page app (SPA) plus an API.

Track B was gated on a spike and an architecture decision (UIM-16) rather than
being the default. The dashboard is an operator-facing, single-user monitoring
surface that runs next to the worker on the same host. Its jobs are: show
current state, a live event feed, a capture gallery, dependency health, logs,
and masked settings.

## Decision

Ship Track A now. Do not build an SPA or a separate API for the dashboard in
this release.

Concrete reasons:

1. **The gaps Track B would close are now closed in Streamlit.** The store
   provides real totals and history; `st.fragment` updates only the live
   sections every 2 s; `st.navigation` gives an app shell; `st.dialog` gives a
   capture detail view. There is no remaining "full page reload" problem for
   the operator to work around.
2. **No second process or API surface.** An SPA needs an HTTP API, auth, CORS,
   and a frontend build toolchain. That is a new attack surface and a new
   deployment artifact for a localhost-only monitoring page.
3. **One dependency chain.** Streamlit is already required. An SPA would add a
   Node/Python build pipeline to a project whose contributors are Python-first.
4. **The event schema is the contract either way.** `src/event_store.py` and
   `src/event_schema.py` are UI-agnostic, so a future SPA can read the same
   data without rework.

## Consequences

- Live updates are limited to what Streamlit can render; very high event rates
  (hundreds per second) would make a fragment-based table sluggish. The default
  cadence is one capture per 10 s, so this is far from the limit.
- The dashboard remains a single-user tool. `DASHBOARD_ACCESS_TOKEN` is a shared
  secret, not per-user accounts or SSO.
- Mobile layout relies on Streamlit's responsive containers; it is usable but
  not app-grade.
- If the requirements change (multi-user access, remote deployment, per-user
  auth, custom visualizations), revisit this ADR and run the Track B spike
  before committing to an SPA.

## Alternatives considered

- **SPA + FastAPI backend now.** Rejected: large cost, new process and auth
  surface, and no requirement that Streamlit cannot meet at the current cadence.
- **Static HTML/JS page polling `events.json`.** Rejected: loses history,
  filtering, and gallery detail, and duplicates the store's query logic.
- **Grafana or another dashboard product.** Rejected: another service to run
  and secure, and the domain views (gallery, masked settings, test
  announcement) would still need custom work.
