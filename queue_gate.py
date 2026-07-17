"""
queue_gate.py — a fair waiting-line "seat limit" for the sym_gr Streamlit app.

sym_gr runs on one small always-on box; too many people computing symbolic-GR
tensors at once will exhaust its RAM/CPU and everyone's session suffers. This
caps how many sessions are *active* at once and holds the rest in a first-come
queue, admitting them automatically as seats free up — so the box stays healthy
and nobody gets a crash, just a short, honest wait.

All state is in-process: Streamlit serves every session from one Python process,
so a module-level registry guarded by a lock is the entire mechanism — no
database, no external service. (This is the hard gate; the trevordick.dev site
also has a soft gate on the "open the app" link, but that can't catch people who
hit the Render URL directly — this can.)

Config (env vars; unset => the defaults below):
    SYMGR_QUEUE_MAX   seats: max concurrent active sessions. 0 DISABLES the gate
                      entirely (use for local dev).                  default 3
    SYMGR_QUEUE_TTL   seconds without a heartbeat before a seat / queue spot is
                      reclaimed — this is how a closed tab frees up.  default 180
    SYMGR_QUEUE_POLL  how often the waiting screen re-checks for a seat. default 3

Presence is refreshed on every Streamlit rerun: waiting sessions rerun on their
own poll timer; active sessions refresh whenever the visitor interacts. A user
who sits fully idle past SYMGR_QUEUE_TTL may have their seat reclaimed, but the
gate never exceeds SYMGR_QUEUE_MAX concurrent — worst case that idle user waits
briefly when they return and the app is full.
"""

from __future__ import annotations

import os
import time
import threading
import uuid

import streamlit as st

# One process => module-level state shared across all sessions, guarded by a lock.
_lock = threading.Lock()
_active: dict[str, float] = {}   # sid -> last_seen  (holds a seat)
_waiting: dict[str, float] = {}  # sid -> last_seen  (FIFO by insertion order)


def _cfg(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _sid() -> str:
    """Stable per-session id; reuses the beacon's _sid if the app already made one."""
    sid = st.session_state.get("_sid")
    if not sid:
        sid = uuid.uuid4().hex
        st.session_state["_sid"] = sid
    return sid


def _reap(now: float, ttl: int) -> None:
    """Drop sessions (seated or waiting) that haven't checked in within ttl."""
    for reg in (_active, _waiting):
        for k in [k for k, ts in reg.items() if now - ts > ttl]:
            del reg[k]


def _request_seat(sid: str, seats: int, ttl: int) -> tuple[bool, int]:
    """Register presence and try to seat `sid`.

    Returns (admitted, position): position is the 1-based place in line while
    waiting, or 0 once admitted. Fair FIFO — the front of the queue is seated
    first as seats open.
    """
    now = time.time()
    with _lock:
        _reap(now, ttl)

        if sid in _active:
            _active[sid] = now
            return True, 0

        # Not seated: hold our place in line. Refreshing an existing key keeps
        # its original insertion position (dicts preserve insertion order), so
        # polling doesn't send anyone to the back.
        _waiting[sid] = now

        # Promote from the front while seats are open.
        while len(_active) < seats and _waiting:
            head = next(iter(_waiting))
            _active[head] = now
            del _waiting[head]

        if sid in _active:
            return True, 0
        return False, list(_waiting).index(sid) + 1


def enforce_seat_limit() -> None:
    """Admit up to SYMGR_QUEUE_MAX sessions; queue the rest behind a waiting screen.

    Call once near the top of app.py, right after st.set_page_config(). Admitted
    sessions return immediately and run the app; waiting sessions render the
    line screen and never touch the heavy app below.
    """
    seats = _cfg("SYMGR_QUEUE_MAX", 3)
    if seats <= 0:
        return  # gate disabled (e.g. local dev)

    ttl = _cfg("SYMGR_QUEUE_TTL", 180)
    poll = max(1, _cfg("SYMGR_QUEUE_POLL", 3))

    admitted, position = _request_seat(_sid(), seats, ttl)
    if admitted:
        return

    # --- waiting screen (self-refreshing) ---
    st.title("sym_gr — Symbolic General Relativity")
    st.info(
        f"**You're #{position} in line.** sym_gr runs on a small server that "
        f"holds {seats} people at once — you'll be let in automatically the "
        f"moment a spot opens up. Just keep this tab open."
    )
    with st.spinner("Waiting for a free spot…"):
        time.sleep(poll)
    st.rerun()  # re-check: refreshes our place in line and seats us when one frees
