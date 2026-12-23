# Inventaire live dashboard

From the repository root, use Python 3.11+ with the standard library.

```powershell
python -B dashboard/server.py
```

Open [127.0.0.1:8765](http://127.0.0.1:8765/). Stop with Ctrl+C. Its settings are in `~/.boxbox/dashboard.env`: copy `dashboard.env.example` there and fill it in. The token needs read access to work items, builds and the agent pool. Only the fixed WIQL SELECT uses POST. No external scripts, fonts or analytics.

## What it shows

Grafana opens the Boxbox dashboard. **System links** opens the Boards list, app pipeline, individual Grafana panels, Prometheus targets and alerts, and the four architecture diagrams if `DOCS_URL` is set.

- Click a ticket for agent replies, estimated costs and pipeline links. Replay compresses recorded state changes into 4.5-second steps and keeps the actual timestamps. It triggers no work.
- **Highlights** prioritizes open requests, then rule enforcement and questions. Only marked replies from the team's agent account count. Its id is `AGENT_ACCOUNT_ID`. Update it if the account changes.
- Slots follow the agent's reservations, including paused and failed requests. Online reflects the last agent state, overridden by a fresh local health probe if available. This is not an Azure resource audit. Running cost is estimated at USD 0.094/hour for the current cycle. Original comments retain their own prices.
- The browser reads a local snapshot every 4 seconds. Boards, builds, runners and agent metrics refresh independently after 9, 12, 25 and 6 seconds respectively. Errors keep the previous in-memory data with a warning. A cold start needs connectivity. The local agent endpoint cannot establish the other laptop's role. Grafana and Prometheus links need the existing local forwards.

## DORA

Choose a rolling period in local time. Click a metric for its evidence. Early tests count.

| Metric | Calculation |
|---|---|
| Frequency | Successful `deploy` runs of the app pipeline finished in the period. Short windows show actual counts. Seven days shows a daily average. |
| Ticket to URL | Mean from creation to first public frontend URL in an agent delivery comment, matched by ticket, app and successful deploy run. Excludes placeholder IPs and counts each ticket once. |
| Change failure rate | Failed deploys divided by succeeded plus failed deploys. Retries count. |
| Recovery | Mean from first repair notice to confirmed return to health on the ticket. Standalone repair runs show pipeline duration only. |

Run offline tests with `python -B -m unittest discover -s dashboard -v`.
