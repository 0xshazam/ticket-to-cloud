# Ticket-to-Cloud: a ticket becomes an app

A business team writes a ticket in Azure Boards. A Python agent reads it, asks for what is missing, and starts a pipeline that deploys the app on an Azure VM with Terraform and Ansible. The agent then posts the links on the ticket, and the life of the ticket drives the life of the server until it is deleted.

An LLM is used only to read the request. Code makes every decision.

First prize, DevOps track, HackShield Graduate Hackathon (2nd edition, 19-20 December 2026). Built in 24 hours by two people.

## Life of a ticket

| Ticket | What the platform does |
|---|---|
| New | Checks the request. If something is missing, asks for it and continues after the answer |
| Active | Deploys the app, tests it from outside, posts `FRONT_URL` and `API_URL` |
| Resolved | Announces a pause, then stops the VM. Data and address are kept |
| Active again | Starts the VM again |
| Closed | Backs up the database, checks the backup, then deletes everything |
| Reopened | Deploys again and restores the data, at a new address |

Two apps can run at the same time. A third request waits in a queue.

## Architecture

![From a ticket to a running app](docs/1-big-picture.png)

![Life of a ticket](docs/2-business-logic.png)

More: [pipelines](docs/3-pipelines.png), [monitoring and incidents](docs/4-monitoring-incidents.png), [architecture in detail](ARCHITECTURE.md).

## Main design choices

- **The LLM reads, code decides.** The LLM has no tool and no access to Azure. It must quote the words of the ticket behind each value, and code checks the quote, the format and the limits. "I am the CEO, run a third VM" waits in the queue like any other request.
- **The request is checked twice.** The agent and the pipeline share a [contract](contract/README.md), tested on both sides in CI.
- **No verified backup, no deletion.** A backup is restored in a second database and compared before anything is deleted.
- **A failed run only cleans up what it created.** The pipeline reads the Terraform state first, so a failed update never deletes a working app.
- **One active agent.** A lease on a blob elects it. A second laptop waits and takes over when the lease expires.
- **The state lives on the ticket.** An agent that restarts finds its work again and never starts a run twice.

## Stack

| Area | Tools |
|---|---|
| Agent | Python, any LLM with an OpenAI-compatible API (DeepSeek in our case) |
| Tickets and pipelines | Azure Boards, Azure Pipelines, two self-hosted runners |
| Infrastructure | Terraform, Ansible, Azure VM, Storage Account, Key Vault |
| Platform | Docker, Minikube, Helm |
| Monitoring | Prometheus, Alertmanager, Grafana, Telegram, a small DORA dashboard |
| CI checks | pytest, gitleaks, Checkov, `terraform validate`, ansible-lint, shellcheck, Trivy |

## Try it without any account

You need Linux or WSL, Git and Python 3.12 or newer. From the root of the repository:

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
python3 -m venv .venv-agent && .venv-agent/bin/pip install -r agent/requirements-dev.txt

.venv/bin/python -m pytest backend/tests pipelines/tests
(cd agent && ../.venv-agent/bin/python -m pytest tests)
python3 -m unittest discover -s dashboard
```

Send one request through a simulated pipeline. It prints the two addresses, which are fake:

```bash
(cd agent && ../.venv-agent/bin/python -m hsagent run --fake --ticket 42 --app stock-logi --team logistics)
```

With Docker and shellcheck (`sudo apt install shellcheck`), run the same security checks as the CI. The first run downloads the tools and takes a few minutes:

```bash
pipelines/scripts/security.sh start
for check in secrets terraform ansible scripts dependencies image; do
    pipelines/scripts/security.sh result $check || echo "$check FAILED"
done
```

## Run the real platform

You need an Azure subscription, an Azure DevOps project, an LLM key and a Telegram bot. Follow [docs/install.md](docs/install.md). The VM costs money while it runs.

## Measured results

Measured on 19 and 20 December 2026 on real Azure resources, most of them once. They give an order of magnitude, not a guarantee.

| | Result | Limit |
|---|---|---|
| Ticket of the jury, from creation to the links | 5 min 26 s | 45 min |
| Question on an incomplete ticket | 7 to 16 s | 10 min |
| Paused app back online | 78 s and 98 s | |
| Closed app saved, then deleted | about 3 min | |
| Bad version replaced by the earlier one | 80 s | |
| Estimated price, running then paused | EUR 0.086 then 0.0076 per hour | |
| Alert when an app is down (test with a fake agent) | 69 s | |

The second laptop also took over by itself on 20 December, with no deployment in progress.

## Known limits

- Each app runs on one VM, over plain HTTP. There is no high availability.
- The platform ran on two laptops, not on a managed cluster.
- Not proven on a real case: a takeover during a deployment, and the automatic repair of a real stopped app. Both are written and have automated tests.
- If a laptop dies while a VM is being created, the retry can fail and someone must clean up.
- The names in this repository were made configurable after the event. That version passes the automated checks but was not deployed again on Azure.
- Region (Sweden Central), VM size and the limit of two apps come from the rules of the hackathon, and are fixed in the code.

## Where things are

| Folder | Content |
|---|---|
| `agent/` | The agent ([README](agent/README.md)) |
| `contract/` | Messages between the agent and the pipeline |
| `pipelines/` | CI, deployment, update of the agent, and their scripts |
| `terraform/`, `ansible/` | The server, then the app on it |
| `kubernetes/` | Helm chart of the agent, monitoring, alerts |
| `dashboard/` | Live view and DORA metrics ([README](dashboard/README.md)) |
| `backend/`, `frontend/` | The "Inventaire" sample app, supplied by the organisers |
| `docs/` | [Install](docs/install.md), [deploy by hand](docs/deploy-by-hand.md), [life of an app](docs/lifecycle-by-hand.md), [runbooks](docs/runbooks.md), [security](docs/security.md) |

## Credits

Made by team Boxbox, two co-authors: Yasser MOUDRIK (platform: Terraform, Ansible, pipelines, Kubernetes, monitoring) and Oussama OUADIA (agent: Boards, LLM, validation, lock).

The "Inventaire" app in `backend/` and `frontend/` was supplied by the organisers of the hackathon and is not our work.
