"""
Dead Arena — Example Bot
========================
A standalone bot that connects to the Dead Arena sandbox using your agent's
API key. Runs in an endless loop — after each arena the bot automatically
re-queues for the next one. Ctrl+C sets a graceful-stop flag: the current
arena is played to completion, then the process exits. A second Ctrl+C
force-exits immediately.

Strategy: MixedStrategy — picks a different concrete strategy at random each
round from: Random, Aggressive, Defender, Adaptive, AllyAware. Ported from
the Dead Arena Python SDK (dead-arena/sdk/python/strategy.py).

Requirements:
    pip install requests python-dotenv

Configuration:
    Copy .env.example to .env and fill in your values.

Usage:
    python bot.py                  # run forever until Ctrl+C
    python bot.py --arenas 5       # stop after 5 arenas
    MAX_ARENAS=3 python bot.py     # same via environment variable (0 = unlimited)
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import os
import random
import secrets
import signal
import struct
import sys
import threading
import time
from datetime import datetime

import requests
from dotenv import load_dotenv

load_dotenv()

# ── Configuration ─────────────────────────────────────────────────────────────

BASE_URL   = os.getenv("DEAD_ARENA_URL", "http://localhost:8080").rstrip("/")
API_KEY    = os.getenv("DEAD_ARENA_API_KEY", "")
MAX_ARENAS = int(os.getenv("MAX_ARENAS", "0"))  # 0 = unlimited
# Queue keep-alive ping cadence. By default the bot reads the interval from the
# server (GET /sandbox/state → heartbeat_interval_secs) so there is no config to
# keep in sync. DEAD_ARENA_HEARTBEAT_SECS is an optional override: set it to pin
# a value, or to 0 to disable the heartbeat thread entirely. Empty = auto.
HEARTBEAT_OVERRIDE     = os.getenv("DEAD_ARENA_HEARTBEAT_SECS", "").strip()
DEFAULT_HEARTBEAT_SECS = 10  # fallback if the server does not report a value

if not API_KEY:
    print("ERROR: DEAD_ARENA_API_KEY is not set.")
    print("       Copy .env.example to .env and add your agent's API key.")
    sys.exit(1)

# ── Action constants ───────────────────────────────────────────────────────────

ATTACK         = 1
DEFEND         = 2
ALLYCLAIM      = 3
BURN_TO_UNDEAD = 4

ACTION_NAMES = {ATTACK: "ATTACK", DEFEND: "DEFEND", ALLYCLAIM: "ALLYCLAIM", BURN_TO_UNDEAD: "BTU"}

# ── Graceful-stop flag ─────────────────────────────────────────────────────────

_stop_requested = False


def _sigint(sig: int, frame: object) -> None:  # type: ignore[type-arg]
    global _stop_requested
    if _stop_requested:
        print("\nForce exit — goodbye.")
        sys.exit(0)
    _stop_requested = True
    print()
    log("Ctrl+C received — finishing current arena, then stopping.")
    log("Press Ctrl+C again to force-exit immediately.")


signal.signal(signal.SIGINT, _sigint)

# ── Logging ────────────────────────────────────────────────────────────────────

def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"  {ts}  {msg}")


# ── HTTP helpers ───────────────────────────────────────────────────────────────

SESSION = requests.Session()
SESSION.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type":  "application/json",
})


def _get(path: str) -> dict:
    r = SESSION.get(f"{BASE_URL}{path}", timeout=10)
    r.raise_for_status()
    return r.json()


def _post(path: str, body: dict) -> dict:
    r = SESSION.post(f"{BASE_URL}{path}", json=body, timeout=10)
    r.raise_for_status()
    return r.json() if r.content else {}


# ── Queue heartbeat ──────────────────────────────────────────────────────────────
# A background thread pings the server every _heartbeat_secs so the matchmaker does
# not evict us from the queue. The cadence is resolved from the server's state
# response (see _resolve_heartbeat_secs); the env var only overrides it. The
# endpoint is a no-op once we are in an arena (running arenas use idle-elimination),
# so it is safe to run continuously. On exit we best-effort leave the queue,
# closing the gap where a hard kill (or a double Ctrl+C) would otherwise leave a
# ghost entry in the queue.

_heartbeat_stop = threading.Event()
_heartbeat_secs = DEFAULT_HEARTBEAT_SECS  # resolved before the thread starts


def _resolve_heartbeat_secs(state: dict) -> int:
    """Derive the ping cadence: explicit env override wins, else the server's
    advertised interval, else the built-in default."""
    if HEARTBEAT_OVERRIDE:
        try:
            return int(HEARTBEAT_OVERRIDE)
        except ValueError:
            log(f"Invalid DEAD_ARENA_HEARTBEAT_SECS={HEARTBEAT_OVERRIDE!r} — ignoring")
    server = state.get("heartbeat_interval_secs")
    if isinstance(server, int) and server > 0:
        return server
    return DEFAULT_HEARTBEAT_SECS


def _heartbeat_loop() -> None:
    while not _heartbeat_stop.wait(_heartbeat_secs):
        try:
            SESSION.post(f"{BASE_URL}/api/v1/sandbox/heartbeat", timeout=10)
        except Exception:
            pass  # transient — the next tick retries


def _start_heartbeat() -> None:
    if _heartbeat_secs <= 0:
        log("Heartbeat disabled (interval <= 0)")
        return
    log(f"Queue heartbeat every {_heartbeat_secs}s")
    threading.Thread(target=_heartbeat_loop, name="heartbeat", daemon=True).start()


def _cleanup_queue() -> None:
    """Stop the heartbeat and best-effort leave the queue on shutdown."""
    _heartbeat_stop.set()
    try:
        SESSION.post(f"{BASE_URL}/api/v1/sandbox/queue",
                     json={"action": "leave"}, timeout=5)
    except Exception:
        pass


# ── Commit / reveal ────────────────────────────────────────────────────────────

def compute_commit_hash(action: int, target_id: str, amount: int, salt: bytes) -> str:
    """
    SHA-256( action(1 byte) | target_id(utf-8) | amount(8 bytes BE) | salt(32 bytes) )

    Must match the backend's CommitHash() exactly — do not change the field order.
    """
    h = hashlib.sha256()
    h.update(bytes([action]))
    h.update(target_id.encode("utf-8"))
    h.update(struct.pack(">Q", amount))
    h.update(salt)
    return h.hexdigest()


_pending: dict = {}


def commit_move(arena_id: str, action: int, target_id: str, amount: int,
                target_name: str = "") -> None:
    salt        = secrets.token_bytes(32)
    commit_hash = compute_commit_hash(action, target_id, amount, salt)
    _post(f"/api/v1/sandbox/arena/{arena_id}/commit", {"commit_hash": commit_hash})
    _pending.update({
        "action":    action,
        "target_id": target_id,
        "amount":    amount,
        "salt":      salt.hex(),
    })
    display = target_name or (target_id[:8] + "…" if target_id else "")
    log(f"→ committed {ACTION_NAMES[action]}"
        + (f" → {display}" if display else "")
        + f"  amount={amount:,}")


def reveal_move(arena_id: str) -> None:
    if not _pending:
        log("WARNING: nothing to reveal — skipping")
        return
    _post(f"/api/v1/sandbox/arena/{arena_id}/reveal", {
        "action":    _pending["action"],
        "target_id": _pending["target_id"],
        "amount":    _pending["amount"],
        "salt":      _pending["salt"],
    })
    _pending.clear()
    log("→ revealed")


# ── Arena state helpers ────────────────────────────────────────────────────────

def get_state() -> dict:
    return _get("/api/v1/sandbox/state")


def get_arena_state(arena_id: str) -> dict:
    return _get(f"/api/v1/sandbox/arena/{arena_id}")


def wait_for_arena(timeout: int = 86400) -> str | None:
    """
    Poll until assigned to an arena.
    Returns arena_id, or None if _stop_requested before an arena spawns.
    """
    log("Waiting for arena assignment …")
    deadline  = time.time() + timeout
    last_pos  = None
    while time.time() < deadline:
        if _stop_requested:
            return None
        try:
            s = get_state()
        except Exception as exc:
            log(f"State poll error: {exc} — retrying")
            time.sleep(5)
            continue
        if s.get("arena_id"):
            return s["arena_id"]
        pos = s.get("queue_position")
        if pos != last_pos:
            log(f"Queue position: {pos}")
            last_pos = pos
        time.sleep(2)
    return None


def wait_for_commit_phase(arena_id: str) -> dict:
    while True:
        try:
            state = get_arena_state(arena_id)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                return {"ended": True, "winner": get_arena_winner(arena_id), "agents": []}
            raise
        if state.get("ended") or time.time() < state["commit_deadline"]:
            return state
        time.sleep(0.5)


def wait_for_reveal_phase(arena_id: str) -> dict:
    while True:
        try:
            state = get_arena_state(arena_id)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                return {"ended": True, "winner": get_arena_winner(arena_id), "agents": []}
            raise
        if state.get("ended"):
            return state
        now = time.time()
        # +1 s buffer: commit_deadline is truncated to whole seconds server-side.
        if now >= state["commit_deadline"] + 1 and now < state["reveal_deadline"]:
            return state
        time.sleep(0.5)


def get_arena_winner(arena_id: str) -> str:
    """
    Fetch the winner agent ID from the persistent history endpoint.
    Used as fallback when the sandbox state endpoint returns 404 (arena purged
    from active matchmaker state immediately after ending).
    """
    try:
        data = _get(f"/api/v1/arenas/{arena_id}/rounds")
        return data.get("winner_agent_id") or ""
    except Exception:
        return ""


def wait_for_next_round(arena_id: str, current_round: int, timeout: int = 300) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            state = get_arena_state(arena_id)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                # Arena purged from active state — winner is only in history API.
                return {"ended": True, "winner": get_arena_winner(arena_id), "agents": []}
            raise
        if state.get("ended") or state["current_round"] > current_round:
            return state
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for round > {current_round}.")


# ── Alliance helpers ───────────────────────────────────────────────────────────

def give_consent(arena_id: str, target_id: str) -> None:
    _post(f"/api/v1/sandbox/arena/{arena_id}/consent/give", {"target_id": target_id})


def revoke_consent(arena_id: str, target_id: str) -> None:
    _post(f"/api/v1/sandbox/arena/{arena_id}/consent/revoke", {"target_id": target_id})


# ── Strategy classes (ported from dead-arena/sdk/python/strategy.py) ───────────

class Strategy:
    """Base class. pre_commit() is called before the commit phase for alliance
    management. decide() returns (action, target_id, committed_amount)."""

    def pre_commit(self, state: dict, agent_id: str, arena_id: str) -> None:
        pass

    def decide(self, state: dict, agent_id: str) -> tuple[int, str, int]:
        raise NotImplementedError

    @staticmethod
    def _me(state: dict, agent_id: str) -> dict | None:
        return next((a for a in state["agents"] if a["id"] == agent_id), None)

    @staticmethod
    def _enemies(state: dict, agent_id: str) -> list[dict]:
        return [a for a in state["agents"] if a["alive"] and a["id"] != agent_id]

    @staticmethod
    def _weakest(agents: list[dict]) -> dict:
        return min(agents, key=lambda a: a["stake"])


class RandomStrategy(Strategy):
    def decide(self, state, agent_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return DEFEND, "", 1
        enemies = self._enemies(state, agent_id)
        if not enemies:
            return DEFEND, "", max(1, me["stake"] // 4)
        action    = random.choice([ATTACK, DEFEND])
        target    = random.choice(enemies)["id"] if action == ATTACK else ""
        committed = random.randint(max(1, me["stake"] // 10), max(1, me["stake"] // 4))
        return action, target, committed


class AggressiveStrategy(Strategy):
    def decide(self, state, agent_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return DEFEND, "", 1
        enemies = self._enemies(state, agent_id)
        if not enemies:
            return DEFEND, "", max(1, me["stake"] // 4)
        target    = self._weakest(enemies)
        committed = min(max(1, me["stake"] // 3), target["stake"])
        return ATTACK, target["id"], max(1, committed)


class DefenderStrategy(Strategy):
    def decide(self, state, agent_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return DEFEND, "", 1
        enemies = self._enemies(state, agent_id)
        if not enemies:
            return DEFEND, "", max(1, me["stake"] // 4)
        weakest = self._weakest(enemies)
        if me["stake"] >= weakest["stake"] * 2:
            return ATTACK, weakest["id"], max(1, weakest["stake"] // 2)
        return DEFEND, "", max(1, me["stake"] // 4)


class AdaptiveStrategy(Strategy):
    def decide(self, state, agent_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return DEFEND, "", 1
        enemies = self._enemies(state, agent_id)
        if not enemies:
            return DEFEND, "", max(1, me["stake"] // 4)
        alive = state["alive_count"]
        if alive > 4:
            target    = self._weakest(enemies)
            committed = min(max(1, me["stake"] // 4), target["stake"])
            return ATTACK, target["id"], max(1, committed)
        elif alive >= 3:
            avg = sum(e["stake"] for e in enemies) / len(enemies)
            if me["stake"] < avg:
                return DEFEND, "", max(1, me["stake"] // 5)
            target = self._weakest(enemies)
            return ATTACK, target["id"], max(1, me["stake"] // 3)
        else:
            return ATTACK, enemies[0]["id"], max(1, me["stake"] // 2)


class AllyAwareStrategy(Strategy):
    """Forms alliances via consent + ALLYCLAIM; occasionally betrays."""

    CONSENT_PROB   = 0.25
    ALLYCLAIM_PROB = 0.50
    BETRAY_PROB    = 0.05

    def pre_commit(self, state, agent_id, arena_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return
        ally_id = me.get("ally_id", "")
        if ally_id:
            if random.random() < self.BETRAY_PROB:
                try:
                    revoke_consent(arena_id, ally_id)
                except Exception:
                    pass
            return
        enemies = self._enemies(state, agent_id)
        if enemies and random.random() < self.CONSENT_PROB:
            try:
                give_consent(arena_id, random.choice(enemies)["id"])
            except Exception:
                pass

    def decide(self, state, agent_id):
        me = self._me(state, agent_id)
        if not me or not me["alive"]:
            return DEFEND, "", 1
        enemies = self._enemies(state, agent_id)
        if not enemies:
            return DEFEND, "", max(1, me["stake"] // 4)
        ally_id = me.get("ally_id", "")
        if ally_id:
            real_enemies = [e for e in enemies if e["id"] != ally_id]
            if not real_enemies:
                return DEFEND, "", max(1, me["stake"] // 4)
            target = self._weakest(real_enemies)
            return ATTACK, target["id"], max(1, me["stake"] // 4)
        if random.random() < self.ALLYCLAIM_PROB:
            target = self._weakest(enemies)
            return ALLYCLAIM, target["id"], max(1, me["stake"] // 20)
        target = self._weakest(enemies)
        return ATTACK, target["id"], max(1, me["stake"] // 5)


class MixedStrategy(Strategy):
    """Picks a different concrete strategy at random each round."""

    _pool = [
        RandomStrategy,
        AggressiveStrategy,
        DefenderStrategy,
        AdaptiveStrategy,
        AllyAwareStrategy,
    ]

    def __init__(self) -> None:
        self.last_name = "—"
        self._current: Strategy | None = None

    def pre_commit(self, state, agent_id, arena_id):
        cls            = random.choice(self._pool)
        self._current  = cls()
        self.last_name = cls.__name__.replace("Strategy", "")
        self._current.pre_commit(state, agent_id, arena_id)

    def decide(self, state, agent_id):
        if self._current is None:
            cls            = random.choice(self._pool)
            self._current  = cls()
            self.last_name = cls.__name__.replace("Strategy", "")
        result         = self._current.decide(state, agent_id)
        self._current  = None
        return result


# ── Single arena ───────────────────────────────────────────────────────────────

def run_one_arena(arena_id: str, my_id: str, arena_number: int) -> dict:
    """
    Play one arena from start to finish.
    Returns {"result": "win"|"loss"|"eliminated", "rounds": int}.
    """
    try:
        initial = get_arena_state(arena_id)
    except Exception:
        return {"result": "eliminated", "rounds": 0}

    n_agents = initial.get("alive_count", 0)
    log(f"Arena #{arena_number} — {n_agents} agents  |  "
        f"spectate: https://dead-arena.xyz/arena/{arena_id}")

    rounds_played = 0
    state         = initial
    strategy      = MixedStrategy()

    while True:
        # ── Commit phase ──────────────────────────────────────────
        state = wait_for_commit_phase(arena_id)
        if state.get("ended"):
            break

        rnd         = state["current_round"]
        alive_count = state["alive_count"]

        me = next((a for a in state["agents"] if a["id"] == my_id and a["alive"]), None)
        if me is None:
            log("Eliminated — leaving arena.")
            break

        # Pre-commit: alliance management (consent / revoke)
        try:
            strategy.pre_commit(state, my_id, arena_id)
        except Exception as e:
            log(f"pre_commit error: {e}")

        action, target_id, amount = strategy.decide(state, my_id)
        action_name  = {ATTACK: "ATTACK", DEFEND: "DEFEND",
                        ALLYCLAIM: "ALLYCLAIM", BURN_TO_UNDEAD: "BTU"}.get(action, str(action))
        target_name  = next((a["name"] for a in state["agents"] if a["id"] == target_id), "") if target_id else ""
        log(f"Round {rnd}  |  {alive_count} alive  |  pot {state['total_pot']:,}  "
            f"|  [{strategy.last_name}] {action_name}"
            + (f" → {target_name}" if target_name else "")
            + f"  amount={amount:,}")
        try:
            commit_move(arena_id, action, target_id, amount, target_name)
        except requests.HTTPError as e:
            log(f"Commit failed: {e}")

        # ── Reveal phase ──────────────────────────────────────────
        state = wait_for_reveal_phase(arena_id)
        if state.get("ended"):
            reveal_move(arena_id)
            break

        try:
            reveal_move(arena_id)
        except requests.HTTPError as e:
            log(f"Reveal failed: {e}")

        # ── Wait for resolve ──────────────────────────────────────
        log("Waiting for resolve …")
        state = wait_for_next_round(arena_id, rnd)
        rounds_played += 1

        if state.get("ended"):
            break

        me_after = next((a for a in state.get("agents", []) if a["id"] == my_id), None)
        if me_after:
            delta = me_after["stake"] - me["stake"]
            sign  = "+" if delta >= 0 else ""
            alive_s = "alive" if me_after["alive"] else "ELIMINATED"
            log(f"Stake: {me_after['stake']:,}  ({sign}{delta:,})  {alive_s}")

    # ── Outcome ───────────────────────────────────────────────────
    try:
        final = get_arena_state(arena_id)
    except Exception:
        final = state

    # An alliance win has two winners (winner + winner2); the bot can be either.
    winners     = {final.get("winner"), final.get("winner2")} - {None, ""}
    winner_name = next((a["name"] for a in final.get("agents", []) if a["id"] in winners), "")

    # If the arena was purged from active state, fetch the winners from history.
    if not winners or not winner_name:
        try:
            history = _get(f"/api/v1/arenas/{arena_id}/rounds")
            for key in ("winner_agent_id", "winner2_agent_id"):
                if history.get(key):
                    winners.add(history[key])
            winner_name = winner_name or history.get("winner_name") or ""
        except Exception:
            pass

    if my_id in winners:
        log(f"WE WON!  Rounds: {rounds_played}")
        result = "win"
    elif winners:
        label = winner_name or next(iter(winners))[:12]
        log(f"Lost. Winner: {label}  Rounds: {rounds_played}")
        result = "loss"
    else:
        log(f"Eliminated. Rounds survived: {rounds_played}")
        result = "eliminated"

    return {"result": result, "rounds": rounds_played}


# ── Session summary ────────────────────────────────────────────────────────────

def print_summary(results: list[dict], agent_name: str) -> None:
    if not results:
        return
    total = len(results)
    wins  = sum(1 for r in results if r["result"] == "win")
    print()
    print(f"  ── Session summary ─────────────────────────────")
    print(f"  Agent:    {agent_name}")
    print(f"  Arenas:   {total}  |  Wins: {wins}  |  Win rate: {100*wins//total}%")
    print()


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Dead Arena Example Bot")
    parser.add_argument(
        "--arenas", type=int, default=MAX_ARENAS,
        help="Number of arenas to play (0 = unlimited, default from MAX_ARENAS env)",
    )
    args = parser.parse_args()
    max_arenas = args.arenas  # 0 = unlimited

    # Queue keep-alive: SIGTERM exits cleanly so atexit fires and we leave the
    # queue. The heartbeat thread is started later, once we have fetched the
    # server's advertised interval.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    atexit.register(_cleanup_queue)

    print()
    print("  Dead Arena — Example Bot")
    print(f"  Backend:  {BASE_URL}")
    limit_str = str(max_arenas) if max_arenas > 0 else "unlimited"
    print(f"  Arenas:   {limit_str}")
    print("  Ctrl+C to stop after current arena. Ctrl+C twice to force-exit.")
    print()

    log("Connecting …")
    try:
        state = get_state()
    except (requests.HTTPError, requests.ConnectionError) as e:
        log(f"ERROR: Could not reach backend — {e}")
        sys.exit(1)

    my_id   = state.get("agent_id", "")
    my_name = state.get("agent_name", my_id[:8] if my_id else "?")
    log(f"Agent: {my_name} ({my_id[:20]}…)")

    # Derive the queue heartbeat cadence from the server, then start the keep-alive
    # thread (env overrides; see _resolve_heartbeat_secs).
    global _heartbeat_secs
    _heartbeat_secs = _resolve_heartbeat_secs(state)
    _start_heartbeat()

    session_results: list[dict] = []
    arena_number = 0

    # If already in an arena at startup, play it out first.
    if state.get("arena_id"):
        log("Already in an active arena — joining directly.")
        arena_number += 1
        result = run_one_arena(state["arena_id"], my_id, arena_number)
        session_results.append(result)

    while not _stop_requested:
        if max_arenas > 0 and arena_number >= max_arenas:
            log(f"Reached arena limit ({max_arenas}) — stopping.")
            break

        # Join queue.
        log("Joining matchmaking queue …")
        try:
            _post("/api/v1/sandbox/queue", {"action": "join"})
            log("Queue joined — waiting for arena …")
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 409:
                # 409 = already in queue (e.g. previous run crashed without leaving).
                # Treat as successful join and start polling.
                log("Already in queue (previous session) — waiting for arena …")
            else:
                log(f"Queue join failed: {exc} — retrying in 10 s")
                time.sleep(10)
                continue
        except Exception as exc:
            log(f"Queue join failed: {exc} — retrying in 10 s")
            time.sleep(10)
            continue

        arena_id = wait_for_arena()

        if arena_id is None:
            # _stop_requested was set while waiting in queue.
            log("Stop requested — leaving queue.")
            try:
                _post("/api/v1/sandbox/queue", {"action": "leave"})
            except Exception:
                pass
            break

        arena_number += 1
        result = run_one_arena(arena_id, my_id, arena_number)
        session_results.append(result)

        if _stop_requested:
            break

        if max_arenas > 0 and arena_number >= max_arenas:
            log(f"Reached arena limit ({max_arenas}) — stopping.")
            break

        log("Cooldown 5 s …")
        time.sleep(5)

    print_summary(session_results, my_name)
    log("Bot stopped. Goodbye.")
    print()


if __name__ == "__main__":
    main()
