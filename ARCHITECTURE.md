# Architecture

The idea: the life of the ticket is the life of the VM, so a team only pays while its ticket is open.

Diagrams: [big picture](docs/1-big-picture.png), [life of a ticket](docs/2-business-logic.png), [pipelines](docs/3-pipelines.png), [monitoring and incidents](docs/4-monitoring-incidents.png). Source: [architecture.drawio](docs/architecture.drawio).

## Constraints of the hackathon

| Constraint | Consequence |
|---|---|
| One region (Sweden Central) and one VM size, 4 vCPU in total | Two apps at most, a third request waits in a queue |
| No AKS, container registry, load balancer or managed database | The agent and the monitoring run in Minikube on two laptops, each app on one VM |
| Question in 10 min, links in 45 min | Every step has a time limit, and an attempt plus one retry fits in 45 min |
| Nobody touches the platform during the test | Every path ends by itself: deployed, waiting for an answer, queued, or failed with an explanation |

## Pieces

| Piece | Role |
|---|---|
| Agent (`agent/`) | Watches Boards, reads tickets with the LLM, checks the values, starts the pipeline, replies |
| App pipeline (`pipelines/app.yml`) | One job with one action: deploy, stop, start, repair or destroy |
| Runners | Azure Pipelines agents on Linux, one per laptop, outside Kubernetes. They run Terraform and Ansible |
| Storage Account | Terraform states, backups, and the lock of the active agent, in three containers |
| Key Vault | Database password and SSH key of each app |
| Monitoring | Prometheus reads the agent, Alertmanager sends to Telegram, Grafana shows |

## Flow of a request

1. The agent finds a new ticket. It checks Boards every 15 seconds.
2. The LLM gets the text as untrusted data, with personal data and secrets masked. It returns `app_name`, `region` and `team`, each with the words of the ticket that justify it.
3. Code checks that the words are in the ticket, then the name, the region, duplicates and manipulation attempts.
4. Something is missing: one comment asks for everything at once.
5. No free slot: the ticket is queued with its position.
6. The pipeline checks the request again. Terraform creates the VM, Ansible installs the app, and a test creates, reads, changes and deletes an item from outside.
7. The agent posts the links, or explains the failure. Only the agent retries, once.

## Decisions

| Question | Decision | Why |
|---|---|---|
| What can the LLM do? | Read text, nothing else | A malicious ticket cannot trigger an action through it |
| LLM down? | Simple rules read `Name:`, `Region:` and `Team:` lines, otherwise the agent asks | Nothing is guessed |
| Does the agent have Azure rights? | No, only a pass for the container of the lock, 7 days at most | It reads text from strangers, so it holds as little power as possible |
| Where is the progress of a ticket? | In the agent's own comments, checked against its account | A restart loses nothing, and a fake tag or comment changes nothing |
| When is a backup trusted? | After a restore in a second database, a comparison, and a second read from Azure | A file that exists is not a backup that works |
| When may a failed run delete an app? | Only if this very run created it | A failed update must not delete a working app |
| What does `repair` do? | Ansible again on the same VM, never Terraform | Terraform could replace a lost VM with an empty one, and the data loss would look like a success |
| One Terraform state for all apps? | One per app | Deleting an app cannot touch another one |
| A lock left by a dead run? | The next run releases it, only if no other run works on the app | A Terraform lock never expires. A network cut during our tests caused this |
| Why Minikube, if Docker restarts a crashed agent? | Kubernetes also restarts a frozen agent, and refuses a version that never becomes ready | In our test, Docker saw the frozen agent and did not restart it |
| Two agents at once? | Lease of 60 s on a blob, renewed every 15 s. An agent that cannot renew stops acting after 40 s | Two agents would answer the same ticket twice |
| Does CI hold the Azure secret? | Never | CI runs the code of any pull request |
| `terraform plan` in CI? | No, `fmt` and `validate` | Each ticket creates a new app, so the plan would always say "create everything" |

## When something breaks

| Failure | Reaction | How far it was tested |
|---|---|---|
| Agent crashes or freezes | Kubernetes restarts it | Real agent code with fake keys: 16 s and 157 s |
| Bad version of the agent | Never becomes ready, the old one stays | Same conditions |
| Active laptop lost | The other agent takes the lease | Lock alone on Azure: 61 s. Real takeover seen once, not during a deployment |
| New version of an app fails its test | The earlier version is installed again | Real pipeline: 80 s, data untouched |
| New app fails its test | It is deleted | Real pipeline |
| Storage unreachable during a deletion | Nothing is deleted, the app starts again | Real VM |
| App stops answering | Two repairs at most, then an incident ticket | Automated tests. By hand on a real VM: 65 s |

## Monitoring and incidents

The agent exposes its own state and the `/health` of each app. Four alerts go to Telegram: agent silent, other laptop took over, app down, no link after 30 minutes. The agent also opens one incident ticket per problem, with a link to its [runbook](docs/runbooks.md), and closes it when the problem ends.
