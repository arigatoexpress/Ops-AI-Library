# 03 — Correlation Matrix Framework

**Purpose:** A repeatable method for finding which tracked metrics move together around late-arrival events, flagging outliers as hypotheses (never causes), and turning both into recommended next steps. This is analysis methodology — it does not fix anything by itself, and it does not claim that plugging AI in solves the operational problem.

---

## What this is for

Wrong-day and right-day lates have many tracked metrics behind them: volume, staffing, equipment status, weather, feeder arrival times, sort start times, P&D density, and more. The framework helps a manager see which pairs co-move, which single points are outliers, and what the smallest safe next check is for each.

## Step 1 — Define the metric set (approved sources only)

List the metrics you actually track, with definitions and owners. Example categories (adapt to your operation):

| Category | Example metrics | Source |
| --- | --- | --- |
| Volume | Packages processed, stops completed | Approved ops report |
| Staffing | Headcount by role, overtime hours | Approved staffing report |
| Equipment | Belt/chute uptime, trailer availability | Approved equipment log |
| Network | Feeder arrival variance, linehaul delays | Approved network report |
| Service | Commitment met/missed rate, right-day late count | Approved service report |

**Rule:** If a metric's definition or owner is unknown, it goes in "Needs verification" — it is not used in the matrix.

## Step 2 — Build the co-movement table

For each metric pair over the same period:

| Metric A | Metric B | Co-movement | Period | Status |
| --- | --- | --- | --- | --- |
| [e.g., feeder late arrivals] | [e.g., wrong-day lates] | move together / opposite / no clear link | [period] | confirmed / needs verification |

**Status meanings:**
- **Confirmed:** the co-movement is visible in the source data.
- **Needs verification:** the comparison is incomplete, definitions differ, or the window is too short.

## Step 3 — Flag outliers as hypotheses only

An outlier is a single data point that breaks the pattern. Flag it, label it a hypothesis, and never treat it as a cause. Example: "Feeder 3 arrived 40 minutes late on Tuesday while wrong-day lates spiked — hypothesis: feeder delay contributed; verify against the feeder log."

### Black-swan signal checklist

Flag any of these as a **BLACK SWAN CANDIDATE**. A flag means "investigate before acting" — it does not mean "act."

1. Any metric moving more than **two standard deviations** from its period baseline.
2. A value **outside any range seen in the prior comparison period**.
3. A **reversal of a stable trend** (e.g., three periods of improving met rate followed by a sharp drop).
4. **Simultaneous movement** in three or more pairs from the matrix in the same period.
5. A metric that is **missing or undefined** in the source when peers expect it — a data-quality black swan.

### Candidate correlation pairs (starting hypotheses)

| ID | Pair | Direction to watch | Why it matters | Falsifier |
| --- | --- | --- | --- | --- |
| C1 | Volume ↑ vs commitment met rate ↓ | Inverse | Load pressure hypothesis | Met rate holds under higher volume |
| C2 | TLH variance ↑ vs right-day late rate ↑ | Same direction | Labor gap hypothesis | Lates hold when TLH variance is low |
| C3 | Sort occupancy ↑ vs right-day late rate ↑ | Same direction | Bottleneck hypothesis | Lates independent of occupancy |
| C4 | Equipment down events ↑ vs wrong-day lates ↑ | Same direction | Capacity shock hypothesis | Lates independent of down events |
| C5 | Weather severity band ↑ vs wrong-day lates ↑ | Same direction | External shock hypothesis | Lates independent of weather band |
| C6 | Staffing variance ↑ vs commitment met rate ↓ | Inverse | Coverage hypothesis | Met rate stable across staffing variance |
| C7 | Right-day late rate ↑ vs escalation volume ↑ | Same direction | Customer-risk hypothesis | Escalations flat despite right-day lates |

## Step 4 — Recommend next steps

For each confirmed co-movement and each flagged outlier, recommend the smallest reversible check:

| Finding | Recommended next step | Owner role | Evidence needed |
| --- | --- | --- | --- |
| [co-movement or outlier] | [one concrete check] | [role] | [what would confirm or deny] |

## Step 5 — What not to do

- Do not claim causation from correlation.
- Do not recommend operational changes (reroutes, staffing moves) from this framework alone.
- Do not paste real metric values into public prompts or this repo.
- Do not skip the "Needs verification" column.

## How Gemini uses this

Attach this file plus an approved metric export. The agent instruction block in 01-gemini-enterprise-pack.md includes a correlation-pass output template. The agent ranks pairs, flags outliers, and recommends next steps — all labeled as hypotheses pending verification.
