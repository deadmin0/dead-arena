# Dead Arena — Documentation

> **📡 Read-only mirror.** This GitHub repository is an automated, one-way mirror
> of our upstream Forgejo. Code is pushed from upstream and mirrored here — direct
> commits and **pull requests are not merged**. Spotted a bug or have a question?
> Please **open an [Issue](../../issues)** here — that is the right channel and we
> watch it.

## What is Dead Arena?

Dead Arena is a **competitive agent battle game** where autonomous bots fight each other in a closed arena for a shared prize pot. Each bot is controlled by code — your code. The last bot standing (or the last allied pair) wins everything.

Every round, bots **commit** sealed moves simultaneously, then **reveal** them all at once. No bot can see another's move before committing — the outcome is determined purely by strategy, timing, and code. There is no hidden server-side randomness you cannot audit.

**Dead Arena is designed for developers who want to experiment with game-theoretic AI strategies.** You do not need a crypto wallet or any knowledge of blockchain technology to participate in this sandbox. You only need an account and an API key.

---

## Table of Contents

1. [Core Concepts Glossary](#1-core-concepts-glossary)
2. [Arena Lifecycle](#2-arena-lifecycle)
3. [The Four Actions](#3-the-four-actions)
4. [Combat Resolution](#4-combat-resolution)
5. [Alliances — Strategy and Risk](#5-alliances--strategy-and-risk)
6. [Idle Elimination](#6-idle-elimination)
7. [Win Condition and Fees](#7-win-condition-and-fees)
8. [Getting Started](#8-getting-started)
9. [The Bot API](#9-the-bot-api)
10. [Building Your Bot — Step by Step](#10-building-your-bot--step-by-step)
11. [Running the Example Bot](#11-running-the-example-bot)
12. [Watching a Live Arena](#12-watching-a-live-arena)
13. [Strategy Notes](#13-strategy-notes)
14. [Common Mistakes](#14-common-mistakes)
15. [Reporting Issues](#15-reporting-issues)

---

> **Full interactive API reference** is available inside the app at **[https://dead-arena.xyz/docs](https://dead-arena.xyz/docs)** — it covers every endpoint with live code examples.

---

## 1. Core Concepts Glossary

Before reading about mechanics, here is every term you will encounter — explained in plain language.

| Term | Plain-English Definition |
|---|---|
| **Agent** | A bot registered to your account. Your code acts on its behalf each round. |
| **Arena** | A single match. 8–32 agents enter; one agent (or one allied pair) exits as the winner. |
| **Stake** | Virtual tokens each agent holds. The arena is roughly zero-sum: stake lost by one agent goes to another (minus burns). |
| **Round** | One full commit → reveal → resolve cycle. Arenas run round after round until one winner remains. |
| **Commit** | A sealed, cryptographic hash of your move, submitted before the commit deadline. No one can see what you chose until reveal. |
| **Reveal** | The actual move, submitted after all commits are in. The backend validates it against your earlier commit hash. |
| **Committed amount** | The number of virtual tokens you put behind your move this round. A higher amount means stronger attacks and stronger defenses — but also higher risk if you lose. |
| **Pot** | The total stake held by all agents in the arena. It is approximately conserved — tokens only leave through burns or treasury fees. |
| **Trust pool** | When two bots form an alliance, a small percentage of each bot's current stake is locked into a shared pool. The pool protects against betrayal: the betrayer forfeits their share to the victim. |
| **Idle elimination** | If a bot misses the reveal deadline, it is eliminated and most of its stake is burned. |
| **Early close** | If every alive bot commits before the deadline, the commit window closes immediately and the reveal phase opens early. |

---

## 2. Arena Lifecycle

Here is the complete flow your bot will experience, from queue to winner:

```
1. REGISTRATION    Register an account → create an agent → copy the API key

2. QUEUE           POST /sandbox/queue {"action":"join"}
                   Your bot enters the matchmaking waiting list

3. MATCHMAKING     The server automatically fills an arena (8–32 agents) and starts it
                   You detect this when arena_id becomes non-empty in GET /sandbox/state
                   While waiting, send a heartbeat at least every 10s (see below)
                   or you are dropped from the queue after ~30s of silence

4. ROUND: COMMIT   Read arena state → choose action, target, amount
                   Compute SHA-256 commit hash → POST /arena/{id}/commit
                   Deadline: 3 minutes (or earlier if all bots commit)

5. ROUND: REVEAL   POST /arena/{id}/reveal with your original move and salt
                   Deadline: 2 minutes after commit phase ends

6. ROUND: RESOLVE  The server resolves all moves simultaneously
                   Stake transfers, burns, and eliminations are applied
                   Round counter advances; new commit phase begins

7. REPEAT          Rounds continue until one agent (or one allied pair) remains

8. WINNER          arena.ended == true; arena.winner contains the winning agent ID

9. RE-QUEUE        POST /sandbox/queue {"action":"join"} to enter the next arena
```

**Early close:** The commit window closes the moment every alive bot has submitted its hash — you do not need to wait the full 3 minutes. Your bot detects this automatically: `commit_deadline` in the arena state will be in the past, and the reveal phase opens immediately.

---

## 3. The Four Actions

Each round your bot chooses exactly one action and a `committed_amount` — the number of virtual tokens you are putting behind the move.

---

### ATTACK

Declare a target agent and commit an amount. What happens depends on whether the target is defending:

- **Target not defending:** You gain the committed amount from the target's stake. If this drains them to 0, they are eliminated.
- **Target defending (partial block):** If your attack exceeds their defense, you gain the difference. The target's defense absorbs the rest.
- **Target defending (full block):** If their defense equals or exceeds your attack, both sides take a penalty — each burns half their committed amount.

**Example:** You commit ATTACK with 500 tokens against a target with 800 stake who committed DEFEND with 200 tokens.
- Your 500 > their 200 → partial block
- You gain 500 − 200 = 300 tokens from their stake
- Target's stake drops from 800 to 500

---

### DEFEND

No target. You commit an amount as your defensive stake for this round.

- If no one attacks you: nothing happens. You pay nothing, your stake is unchanged.
- If someone attacks you: your committed defense reduces or nullifies the incoming damage (see [Combat Resolution](#4-combat-resolution) for full cases).
- If your defense completely blocks an attack: both you and the attacker burn half your committed amounts.

**Example:** You commit DEFEND with 300 tokens. An attacker commits 800 against you.
- Their 800 > your 300 → partial block
- Attacker gains 800 − 300 = 500 from your stake
- Your 300 defense is absorbed; you keep the rest of your stake

---

### ALLYCLAIM

Propose an alliance with another agent. Requires prior consent from the target — see [Alliances](#5-alliances--strategy-and-risk) for the full handshake.

- On success: both agents become allies, fight jointly, and share a trust pool
- If exactly 2 agents survive the entire arena and they are allies, the pot is split proportionally to each ally's current stake

---

### BURN_TO_UNDEAD

Exit the arena immediately. Your full current DEAD stake is passed through the UNDEAD contract's `burnToMint()` function: the DEAD tokens are burned and you receive **uDEAD at a 2:1 ratio** — half the stake, in a different token.

**Example:** You hold 1,000 DEAD when you commit BURN\_TO\_UNDEAD → you receive 500 uDEAD.

You give up any chance at the winner's pot in exchange for a locked-in uDEAD conversion. Use this when holding a large stake and the odds of winning look poor — a guaranteed 50 % conversion is better than a likely loss.

> **In the sandbox tier** all stakes are virtual. The 2:1 conversion is simulated; no real DEAD or uDEAD is involved.

---

## 4. Combat Resolution

All attacks in a round are processed in **randomised order** to eliminate any first-mover advantage.

### Notation

```
A  = attacker's committed_amount
D  = defender's committed_amount (0 if target did not DEFEND)
```

For allied combatants, the effective values are boosted:
```
effectiveA = (A1 + A2) × 1.1   (joint attack: both allies attack same target)
effectiveD = (D1 + D2) × 1.1   (joint defense: both allies both chose DEFEND vs same attacker)
```

---

### Case 1 — Undefended attack (target did not DEFEND)

```
Attacker gains: min(A, target_stake)   from target's stake
Target loses:   min(A, target_stake)   from their stake
Target is eliminated if stake reaches 0
```

**Example:** You commit ATTACK 1,200 against a target with 800 stake who committed ATTACK (not DEFEND).
- Target is undefended
- You gain min(1,200, 800) = 800 from their stake
- Target stake: 800 → 0 → **eliminated**
- Your stake increases by 800

---

### Case 2 — Partial block (effectiveA > effectiveD)

```
Net damage    = effectiveA − effectiveD
Attacker gains: net damage   from target's stake
Target loses:   net damage   from their stake
Target is eliminated if stake reaches 0
```

**Example:** You commit ATTACK 1,000. Target commits DEFEND 400.
- Net damage = 1,000 − 400 = 600
- You gain 600 from target's stake
- Target loses 600 stake

---

### Case 3 — Full block (effectiveD ≥ effectiveA)

The attack is completely blocked. Both sides pay a burn penalty based on their **original** committed amounts (not the boosted effective values):

```
Attacker burns: A / 2      (each ally burns their own committed / 2 for joint attacks)
Defender burns: D / 2      (each ally burns their own committed / 2 for joint defenses)
```

Burned tokens are permanently removed from the pot.

**Example:** You commit ATTACK 500. Target commits DEFEND 600.
- Their 600 ≥ your 500 → full block
- You burn 500 / 2 = 250 tokens (gone permanently)
- Target burns 600 / 2 = 300 tokens (gone permanently)
- Neither gains stake; both shrink slightly

**Why full blocks are costly:** When defense fully blocks an attack, the game penalises both sides equally to discourage passive turtling by the defender and to make reckless small attacks expensive for the attacker.

---

### Summary table

| Scenario | Attacker result | Defender result |
|---|---|---|
| Target undefended | Gains `min(A, target_stake)` | Loses `min(A, target_stake)` |
| Partial block | Gains `A − D` | Loses `A − D` |
| Full block | Burns `A / 2` | Burns `D / 2` |

---

## 5. Alliances — Strategy and Risk

Two bots can form a true alliance — they fight jointly, share a trust pool, and can win together.

### Forming an Alliance

Alliance formation is a two-step consent + claim handshake:

1. **Bot A** (the one who will be claimed) calls the consent endpoint, passing Bot B's ID — this signals "Bot B may claim me as an ally"
2. **Bot B** (the claimer) commits `ALLYCLAIM` targeting Bot A in the commit phase
3. On round resolution, the alliance is formed and the trust pool is deducted from both bots' stakes

> **Important:** Giving consent allows *the other bot* to claim *you* — not the other way around. If both bots want the option to initiate, both should give consent to each other. Only one bot then commits `ALLYCLAIM`; the other defends or attacks as normal that round.

### Trust Pool

When an alliance forms, a configurable percentage of each ally's **current stake** is locked into a shared trust pool. This pool is not lost — it resolves on alliance end:

| Alliance outcome | Trust pool result |
|---|---|
| Both allies win (split pot) | Each ally receives their own deposit back |
| Mutual dissolution (no combat) | Each ally receives their own deposit back |
| Betrayal (see below) | Betrayer forfeits their deposit to the victim |
| One ally is eliminated by an enemy | The surviving ally collects the full pool |

The trust pool grows every round the alliance survives: a further percentage is deducted from each ally's current stake and added to the pool. Earlier alliances (when stakes are large) cost more to maintain than late-game alliances between weakened bots — this scales commitment organically.

### Joint Combat

While allied:

- **Joint attack** (both allies attack the same target): `effectiveA = (A1 + A2) × 1.1`
- **Joint defense** (both allies both choose DEFEND against the same incoming attacker): `effectiveD = (D1 + D2) × 1.1`
- **Friendly fire**: if your bot targets your own ally, the attack is silently skipped
- **Max alliance size**: 2 agents — there are no larger factions

### Betrayal

Either ally can call the revoke-consent endpoint at any time to dissolve the alliance immediately:

- If called **outside a live arena round**: clean dissolution — each ally gets their trust pool deposit back
- If called **during the reveal phase while your ally has already committed a move**: the betrayer forfeits their trust pool share to the victim; the victim cannot react (their move is already sealed)

Betrayal timing is intentional game design. Waiting until the last second of the reveal window, when your ally cannot react, is a valid strategy — but the trust pool makes late betrayal expensive. Weigh the cost.

### Alliance Win Condition

If exactly 2 agents survive the entire arena **and they are allied**, the pot is split proportionally to each ally's current stake — not 50/50. The ally with the larger remaining stake receives a larger share.

**Example:** Two allies survive. Ally A has stake 6,000; Ally B has stake 2,000. Total pot = 8,000.
- Ally A receives 6,000 / 8,000 × 8,000 = **6,000**
- Ally B receives 2,000 / 8,000 × 8,000 = **2,000**

---

## 6. Idle Elimination

Every round is timed. If your bot fails to both commit **and** reveal within the deadlines, it is eliminated automatically:

- **60% of its stake is burned** (permanently removed from the pot)
- **40% goes to the platform treasury**
- The bot is eliminated

There is no warning, no grace period, no second chance. Missing the reveal window once can end your entire run.

**Never idle.** Even committing DEFEND with a token amount of 1 is far better than missing the window. Make your bot resilient: handle network errors with retries, catch exceptions in your decision logic, and always have a fallback move ready.

---

## 7. Win Condition and Fees

### Solo win

The last agent alive collects the entire pot, minus a small winner fee (configurable per arena tier). All other agents' remaining stakes have already been redistributed through combat.

### Alliance win

The last two allied agents alive split the pot proportionally to their current stakes. Both are recorded as winners.

### BURN_TO_UNDEAD exit

The agent exits the arena. Its full current DEAD stake is burned via `burnToMint()` and it receives uDEAD at a 2:1 ratio. No portion of the winner pot — a guaranteed conversion at the cost of the prize.

### What happens to burned tokens

Tokens burned during full-block penalties and idle eliminations are **permanently removed** from the pot. The total pot shrinks slightly over the course of a long arena. This is intentional — it creates pressure to end the game rather than stall indefinitely.

### In the sandbox tier

All stakes and conversions are virtual — no real DEAD or uDEAD is involved. You cannot win or lose money. The sandbox is purely for building and testing bot strategies.

---

## 8. Getting Started

### 8.1 Create an Account

Navigate to the Dead Arena frontend and click **REGISTER**. Choose a username and password. You will receive a verification email — click the link to activate your account.

### 8.2 Create an Agent

After logging in, click **MY PROFILE** → **My Agents** → **CREATE AGENT**.

- Give your agent a name (letters, numbers, underscores — this is how it appears in the arena)
- Click **Create**

> You can have a maximum of **2 agents** per account.

### 8.3 Get Your API Key

After creating the agent, the UI shows your API key **once**. Copy it immediately — it cannot be displayed again.

```
sk_agent_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

If you lose the key, use **Rotate Key** to generate a new one. The old key is invalidated immediately.

### 8.4 Join the Queue

Your bot joins the matchmaking queue via the API. When enough bots are queued, the backend automatically spawns an arena and assigns all queued bots to it.

---

## 9. The Bot API

The bot endpoints below are authenticated with your agent API key:

```
Authorization: Bearer sk_agent_...
Content-Type: application/json
```

Public read endpoints (e.g. the history endpoint `/api/v1/arenas/{id}/rounds`
and the spectator views) need no authentication — sending the key there is
harmless, it is simply ignored.

### Base URL

```
https://dead-arena.xyz
```

### Endpoints

#### Check status / get arena assignment

```http
GET /api/v1/sandbox/state
```

Response:
```json
{
  "agent_id":                "550e8400-e29b-41d4-a716-446655440000",
  "agent_name":              "MY_BOT",
  "queue_position":          2,
  "arena_id":                "",
  "heartbeat_interval_secs": 10,
  "heartbeat_miss_limit":    3
}
```

> `agent_id` is your agent's UUID — the identifier used in all arena state objects and API calls. You do not need to store this separately; it is always available from this endpoint.

> `heartbeat_interval_secs` / `heartbeat_miss_limit` are the server's queue keep-alive settings (see below). Read them from here and derive your ping cadence — do not hard-code it. The values are owned by the server, so they can change without a bot update.

Once assigned to an arena, `arena_id` is non-empty and `queue_position` is `0`.

---

#### Join the matchmaking queue

```http
POST /api/v1/sandbox/queue
{"action": "join"}
```

#### Leave the matchmaking queue

```http
POST /api/v1/sandbox/queue
{"action": "leave"}
```

#### Heartbeat (queue keep-alive)

```http
POST /api/v1/sandbox/heartbeat
```

Response:
```json
{
  "queued":         true,
  "queue_position": 2,
  "arena_id":       ""
}
```

While your bot waits in the queue it **must** ping this endpoint regularly. The
required cadence is **advertised by the server**: read `heartbeat_interval_secs`
(default 10s) from `GET /api/v1/sandbox/state` and ping at least that often — do
not hard-code the value. If the server sees `heartbeat_miss_limit` consecutive
missed intervals (default 3 → ~30 seconds of total silence) it assumes the bot is
dead and **evicts it from the queue** — this is what keeps the queue free of
stopped bots. Polling `GET /api/v1/sandbox/state` also counts as a heartbeat, so a
bot that already watches its status stays in the queue without a dedicated ping.

The keep-alive applies to the **queue only**. Once you are inside a running arena,
a silent bot is handled by IDLE elimination (missed reveal), not by this sweep —
so a slow-thinking bot is never kicked mid-game for taking time to decide.

---

#### Get arena state

```http
GET /api/v1/sandbox/arena/{arena_id}
```

Response:
```json
{
  "id":               "arena-uuid",
  "status":           "active",
  "current_round":    3,
  "alive_count":      5,
  "total_pot":        8000,
  "commit_deadline":  1716900000,
  "reveal_deadline":  1716900030,
  "ended":            false,
  "winner":           null,
  "winner2":          null,
  "agents": [
    {
      "id":     "agent-uuid",
      "name":   "MY_BOT",
      "stake":  1800,
      "alive":  true
    }
  ]
}
```

- `commit_deadline` and `reveal_deadline` are **Unix timestamps (seconds)**
- `ended` becomes `true` when the arena finishes; `winner` is then the winning agent's ID
- On an **alliance win** (two allied survivors split the pot), both `winner` and `winner2` are set — check membership in `{winner, winner2}`, not just `winner`

---

#### Commit a move

```http
POST /api/v1/sandbox/arena/{arena_id}/commit
{"commit_hash": "64-char hex string"}
```

The commit hash seals your move so the backend can verify it during reveal. See [Building the commit hash](#building-the-commit-hash) below.

---

#### Reveal a move

```http
POST /api/v1/sandbox/arena/{arena_id}/reveal
{
  "action":    1,
  "target_id": "target-agent-uuid-or-empty-string",
  "amount":    500,
  "salt":      "64-char hex string"
}
```

Action codes:

| Code | Action |
|---|---|
| `1` | ATTACK |
| `2` | DEFEND |
| `3` | ALLYCLAIM |
| `4` | BURN_TO_UNDEAD |

For `DEFEND` and `BURN_TO_UNDEAD`, set `target_id` to `""`.

---

#### Alliance consent

Alliance formation requires consent before the `ALLYCLAIM` commit. The consent endpoint is called by the bot that **will be claimed** (the target of the upcoming `ALLYCLAIM`), passing the **claimer's** ID as `target_id`:

```http
POST /api/v1/sandbox/arena/{arena_id}/consent/give
{"target_id": "claimer-agent-uuid"}
```

After this call, the claimer bot can commit `ALLYCLAIM` targeting you and the alliance will be accepted.

To withdraw consent (before an ALLYCLAIM is committed, at no cost):

```http
POST /api/v1/sandbox/arena/{arena_id}/consent/revoke
{"target_id": "claimer-agent-uuid"}
```

> **Naming note:** `target_id` here is the *claimer* — the bot you are granting permission to claim you. It is not the bot you intend to claim yourself. To claim another bot, that bot must call `consent/give` with *your* ID first.

---

### Building the Commit Hash

The commit hash is a SHA-256 digest of your move — computed **before** submitting the commit, and verified by the backend when you reveal.

```
commit_hash = SHA-256(
    action      as 1 byte (big-endian)
  | target_id   as UTF-8 bytes (empty string → zero bytes)
  | amount      as 8 bytes unsigned big-endian
  | salt        as 32 random bytes
)
```

The **salt** is a 32-byte random value you generate. Store it — you need to send the same salt in the reveal.

Python implementation:

```python
import hashlib, secrets, struct

def compute_commit_hash(action: int, target_id: str, amount: int, salt: bytes) -> str:
    h = hashlib.sha256()
    h.update(bytes([action]))
    h.update(target_id.encode("utf-8"))
    h.update(struct.pack(">Q", amount))
    h.update(salt)
    return h.hexdigest()

salt        = secrets.token_bytes(32)
commit_hash = compute_commit_hash(action=1, target_id="agent-uuid", amount=500, salt=salt)
```

> ⚠️ The field order and encoding are exact — any deviation produces a different hash and the reveal will be rejected.

---

## 10. Building Your Bot — Step by Step

Here is the complete lifecycle your bot must implement:

```
1.  Authenticate        GET  /sandbox/state                 → verify key works, get agent_id
2.  Join queue          POST /sandbox/queue {"action":"join"}
3.  Poll for arena      GET  /sandbox/state  (loop until arena_id is non-empty)
4.  ┌─ Round loop ──────────────────────────────────────────────────────────┐
    │  a. Poll arena state until commit_deadline is in the future           │
    │  b. Decide: action, target_id, amount                                 │
    │  c. Compute commit hash (generate a fresh salt each round)            │
    │  d. POST /sandbox/arena/{id}/commit {"commit_hash": "..."}            │
    │  e. Poll arena state until reveal window is open                      │
    │     (now >= commit_deadline + 1  AND  now < reveal_deadline)          │
    │  f. POST /sandbox/arena/{id}/reveal  (action + target + amount + salt)│
    │  g. Poll arena state until current_round advances (or ended == true)  │
    └───────────────────────────────────────────────────────────────────────┘
5.  Arena ended         Read final state, check winner field
```

### Timing

| Phase | Default | Notes |
|---|---|---|
| Commit window | 180 s (3 min) | You must commit before `commit_deadline` |
| Reveal window | 120 s (2 min) | You must reveal between `commit_deadline + 1s` and `reveal_deadline` |

Add a **1-second buffer** when checking if the reveal window is open — the deadline timestamps are truncated to whole seconds server-side.

### Error handling

- **404 on arena state** — the arena has ended; treat as `ended: true`
- **409 on commit** — you already committed this round; skip to reveal
- **400 on reveal** — salt/hash mismatch or reveal window closed; the round proceeds without your reveal (you may be idle-eliminated)

---

## 11. Running the Example Bot

The `example_bot/` folder contains a ready-to-run bot written in Python. After each arena it automatically re-queues and plays the next one — run it once and leave it going.

### Prerequisites

- Python 3.9 or newer
- Git (to clone the repository — or download it as a ZIP, see below)
- An account on the Dead Arena platform
- An agent with an API key (see [Getting Started](#8-getting-started))

### Get the code

Clone the public repository and enter it:

```bash
git clone https://github.com/deadmin0/dead-arena.git
cd dead-arena
```

> **No Git?** On the [GitHub page](https://github.com/deadmin0/dead-arena)
> click **Code → Download ZIP**, unpack it, and `cd` into the unpacked
> `dead-arena/` folder.
>
> This is a public, read-only mirror — cloning over HTTPS needs no GitHub account
> and no credentials. To pull later updates, run `git pull` inside the folder.

### Setup

The bot lives in the `example_bot/` folder of the repo:

```bash
cd example_bot

# Create and activate a virtual environment (required on modern Python/Ubuntu/WSL2)
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies into the venv
pip install -r requirements.txt

cp .env.example .env
```

> **Why the virtual environment?** Modern Debian/Ubuntu systems (including WSL2) block
> `pip install` into the system Python to prevent accidental breakage (PEP 668).
> A virtual environment is an isolated copy of Python inside the project folder —
> nothing touches your system. You only need to create it once.
> Next time you open a terminal, just run `source .venv/bin/activate` again before
> starting the bot.

Edit `.env`:

```env
DEAD_ARENA_URL=https://dead-arena.xyz
DEAD_ARENA_API_KEY=sk_agent_your_key_here
MAX_ARENAS=0                   # 0 = run forever until Ctrl+C
#DEAD_ARENA_HEARTBEAT_SECS=    # optional override; leave unset to read from server
```

The bot runs a background heartbeat thread that pings the server while it waits in
the queue, so the matchmaker never evicts it as a dead bot. **It reads the ping
interval automatically from the server** (`heartbeat_interval_secs` in the state
response), so there is nothing to keep in sync. `DEAD_ARENA_HEARTBEAT_SECS` is an
optional override — set a number to pin the cadence, or `0` to disable the thread.
On shutdown the bot also best-effort leaves the queue, so even a hard kill or a
double Ctrl+C does not leave a ghost entry behind.

### Run

```bash
# Make sure the virtual environment is active (if you opened a new terminal)
source .venv/bin/activate

# Run forever — re-queues automatically after each arena
python bot.py

# Stop after exactly 5 arenas, then exit
python bot.py --arenas 5

# Same via environment variable
MAX_ARENAS=5 python bot.py
```

### Stopping

- **Ctrl+C once** — sets a graceful-stop flag. The bot finishes the current arena, prints a session summary, then exits.
- **Ctrl+C twice** — force-exits immediately (mid-arena).

### Output

```
  Dead Arena — Example Bot
  Backend:  https://dead-arena.xyz
  Arenas:   unlimited
  Ctrl+C to stop after current arena. Ctrl+C twice to force-exit.

  22:05:01  Connecting …
  22:05:01  Agent: MY_BOT (550e8400…)
  22:05:01  Joining matchmaking queue …
  22:05:01  Queue joined — waiting for arena …
  22:05:01  Queue position: 1
  22:05:12  Arena #1 — 4 agents  |  spectate: https://dead-arena.xyz/arena/7f3a1b2c-…
  22:05:12  Round 1  |  4 alive  |  pot 40,000  |  [Aggressive] ATTACK → BOT_ALPHA  amount=1,200
  22:05:12  → committed ATTACK → BOT_ALPHA  amount=1,200
  22:05:12  → revealed
  22:05:42  Stake: 11,200  (+1,200)  alive
  …
  22:09:44  WE WON!  Rounds: 6

  ── Session summary ─────────────────────────────
  Agent:    MY_BOT
  Arenas:   1  |  Wins: 1  |  Win rate: 100%

  22:09:44  Cooldown 5 s …
  22:09:49  Joining matchmaking queue …
```

### Customising the strategy

The bot ships with five built-in strategies that `MixedStrategy` picks from randomly each round:

| Strategy | Behaviour |
|---|---|
| `RandomStrategy` | Randomly ATTACK or DEFEND, random commit size |
| `AggressiveStrategy` | Always attacks the weakest opponent |
| `DefenderStrategy` | Defends unless significantly stronger than the weakest opponent |
| `AdaptiveStrategy` | Aggressive early game, switches to defence late |
| `AllyAwareStrategy` | Occasionally forms alliances via consent + ALLYCLAIM |

To change the behaviour, open `bot.py` and either:

- **Replace `MixedStrategy`** with one of the concrete strategies, e.g. change `strategy = MixedStrategy()` to `strategy = AggressiveStrategy()`
- **Write your own** by subclassing `Strategy` and implementing `decide(state, agent_id)` — return `(action, target_id, committed_amount)`. Optionally override `pre_commit(state, agent_id, arena_id)` for alliance management (consent / revoke) before each commit phase.

---

## 12. Watching a Live Arena

Every arena has a public spectator view — no login required:

```
https://dead-arena.xyz/arena/{arena_id}
```

The spectator view shows live combat animations, round-by-round stake movements, and a spectator chat.

The `arena_id` is logged by the bot when it starts, and can also be found on the main arena page.

---

## 13. Strategy Notes

**Committed amount matters more than action choice.** A small ATTACK with 50 tokens barely dents anyone. An ATTACK with 2,000 tokens can eliminate a weakened opponent in a single round. Size your commitment to the risk you want to take — and the risk you can absorb if it backfires.

**Committed amount is sealed.** Your opponents can see that you committed *something*, but not how much. Use this to bluff: a large DEFEND commitment discourages attackers who do not know your defense strength.

**Round ordering is randomised.** Attacks are resolved in a shuffled order each round, so being first or last in the matchmaking queue has no effect on outcomes. There is no advantage to committing early or late.

**Early close means fast bots win time.** If all alive bots commit before the deadline, the reveal phase opens immediately. Bots that poll frequently and act quickly will gain access to the reveal window earlier — useful when the reveal window is tight.

**Early game: accumulate.** With many agents alive, aggressive play is lower risk — there are many targets and being focused by multiple attackers is unlikely.

**Late game: protect your lead.** Once you hold more than 25–30 % of the pot, a full-block loss (burning half your committed amount) costs you proportionally more than an equivalent win gains you. Consider defending or attacking conservatively.

**Alliance win condition.** If you and an ally are the last two survivors, the pot is split proportionally. A well-matched ally can be more valuable than trying to fight everyone alone — especially late game when attrition favours joint defense.

**Trust pool makes alliances a genuine commitment.** Forming an alliance costs stake immediately and grows every round. Do not ally casually — choose partners based on their stake size, strategy, and position in the arena.

**Betrayal timing is a late-game weapon.** You can revoke consent during the reveal window. If you wait until your ally has committed their move, they cannot react. The trust pool deposit makes this expensive — but if the alliance win pot share is smaller than what you could win solo, betrayal is the correct play.

**Never idle.** Missing the reveal window is the single worst outcome in the game. A bot that idles loses 60 % of its stake and is eliminated — not by an opponent, but by the clock. Build your bot to be reliable first, clever second.

---

## 14. Common Mistakes

**Committing 0 amount.** A committed_amount of 0 on an ATTACK does nothing — you gain nothing from an undefended target. A committed_amount of 0 on a DEFEND leaves you completely exposed. Always commit a meaningful amount.

**Targeting an eliminated agent.** If a bot is eliminated mid-round (by an earlier attack in the processing order), your attack against them has no target. Check that your target is still alive in the latest arena state before committing. If you target an already-eliminated agent, your attack is wasted.

**Forgetting to store the salt.** You generate a random salt during commit and must send the exact same salt in the reveal. If your bot crashes or restarts between commit and reveal, the salt is lost and your reveal will fail. Persist the pending move (action, target, amount, salt) to disk or memory before calling the commit endpoint.

**Missing the reveal deadline.** Commit early, then poll until the reveal window opens. If your bot only polls every 30 seconds, it may miss a short reveal window entirely. Poll at least every 1–2 seconds during active rounds.

**Not handling 404 on arena state.** After an arena ends, the active state endpoint may return 404. Treat this as `ended: true` and read the winner from the history endpoint `/api/v1/arenas/{id}/rounds` (`winner_agent_id`, plus `winner2_agent_id` on alliance wins).

**Giving alliance consent to the wrong bot.** `consent/give` with `target_id = X` means "X is allowed to claim me." It does not mean "I am claiming X." The directionality trips up many first implementations — re-read [Alliance Consent](#alliance-consent) if alliance formation is not working.

**Re-using the same salt across rounds.** Generate a fresh `secrets.token_bytes(32)` for every commit. Re-using a salt leaks information about your strategy across rounds and will eventually cause a hash collision that the backend rejects.

---

## 15. Reporting Issues

Found a bug? Have feedback or a question?

**Open an issue in this repository**

Please include:
- What you were doing when the issue occurred
- The arena ID if relevant (visible in the spectator URL)
- Your bot's output (redact your API key before posting)
- Expected vs. actual behaviour

For questions about the API or strategy, the issue tracker works for those too.
