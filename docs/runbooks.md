# Runbooks

What to do when an alert arrives on Telegram or an incident ticket is opened. Each title is the target of a link: never rename it.

| Alert | Severity | Runbook |
|---|---|---|
| App down | 2 | [app-down](#app-down) |
| Deployment failed twice, or no URL after 30 min | 3 | [deployment-failed](#deployment-failed) |
| LLM unavailable | 2 | [llm-down](#llm-down) |
| Deletion failed 3 times | 2 | [deletion-failed](#deletion-failed) |
| Agent silent, or the other laptop took over | 1 | [laptop-lost](#laptop-lost) |

**First, always:** write on the incident ticket "I take it", with your name. One person acts, the other one watches.

## app-down

**What the user sees:** the website or the API does not answer.

**What the platform does alone:** after about 1 minute, the agent repairs the app, twice at most. An incident ticket means that both repairs failed. (Not proven on a real stopped app.)

1. Open `http://<address>/health`. If it answers, the app is back: the agent closes the incident.
2. In the Azure portal, check that the VM is running. If it was stopped by hand, start it.
3. Read the last `repair` run in the pipeline `app`. The failed step says what is wrong.
4. Repair by hand, from the root of the repository: `pipelines/scripts/lifecycle.sh repair` (see [life of an app](lifecycle-by-hand.md)).
5. Still down: close the ticket, then reopen it. The data is saved first, then comes back on a new VM with a new address. Without a good backup, nothing is deleted.

## deployment-failed

**What the user sees:** a comment says that the deployment failed, or no URL arrives.

**What the platform does alone:** one second attempt, then a cleanup if the app was new.

1. Open the run written in the comment, and read the first red step.
2. Follow the step:

   | Red step | Usual reason | Action |
   |---|---|---|
   | Only one run per app | Another run works on the same app | Wait for its end |
   | Terraform creates the VM | Two VMs already exist, or Azure refused | Delete an unused app, then try again |
   | Ansible installs the app | The network dropped, or a package server is down | Try again |
   | Test from outside | The app started but does not work | Read its logs: `journalctl -u inventaire` on the VM |

3. No step is running: check that a runner is online in **Project settings > Agent pools > boxbox-runners**.
4. Try again: close the ticket, wait for the comment that says it is deleted, then reopen it. Editing a failed ticket does nothing.
5. Less than 15 minutes left before the 45 minutes promised: tell the user on the ticket.

## llm-down

**What the user sees:** nothing if the ticket is complete. Otherwise, questions in a simpler format.

**What the platform does alone:** simple rules in the code replace the LLM. Nothing is guessed.

1. On the laptop of the active agent, test the LLM: `python -m hsagent check` inside the agent.
2. `refused` or HTTP 401: the key is wrong or expired. Put a new one in `~/.boxbox/agent.env`, then restart the agent.
3. HTTP 402 or 429: no credit left, or too many requests. Wait, or add credit.
4. No answer: the provider is down. Leave the simple rules on, and read the new tickets yourself.

The incident closes alone at the next answer of the LLM.

## deletion-failed

**What the user sees:** the ticket is closed, and a comment says that the deletion failed.

**What the platform does alone:** the agent tries again 10 minutes later, 3 times in all. The backup comes first each time: without a good backup, nothing is deleted. The VM slot stays reserved until a deletion succeeds, so no third VM can start. An incident ticket means that the 3 tries failed.

1. Open the runs written on the incident, and read the first red step.
2. Follow the step:

   | Red step | Usual reason | Action |
   |---|---|---|
   | Backup | The VM is stopped or broken, or the Storage Account did not answer | Start the VM in the Azure portal, check that `/health` answers. The data is still on the VM |
   | Only one run per app | Another run works on the same app | Wait for its end |
   | Terraform deletes | Azure refused or was slow, or a lock was left by a dead run | Wait a few minutes. The next run releases a lock left by a dead run |

3. Delete by hand only if the backup is saved: `pipelines/scripts/lifecycle.sh destroy` (see [life of an app](lifecycle-by-hand.md)). Never `REQ_BACKUP=false` on an app that has worked, unless its owner agrees that the data can be lost.
4. Close the incident ticket. The agent then tries once more: if it works, the VM slot is free and the ticket gets its cost summary. If not, a new incident opens.

Do not reopen the ticket to try again: reopening brings the app back.

## laptop-lost

**What the user sees:** nothing. The other agent takes over in about a minute. (Not tested during a deployment.)

**What the platform does alone:** the lock expires, the other agent takes it, finds the runs in progress and continues.

1. Check who is active: `pipelines/scripts/platform.sh status` on the laptop that is still alive.
2. Check the tickets in progress. A run that was on the lost laptop fails after a few minutes, then the agent starts it once again.
3. Only one laptop is left, so there is no backup any more: plug it in, and turn its sleep mode off.
4. Bring the lost laptop back: start Docker, then `pipelines/scripts/platform.sh up`. Its agent waits, and takes nothing from the active one.

If **both** agents are silent, new tickets wait but nothing is lost: every state is on the tickets. The apps already deployed keep running.

## Expiry dates

A token that expires looks like a failure. Check this list regularly.

| Secret | Where | Expires | How to renew |
|---|---|---|---|
| Access key of the lock (`LOCK_URL`) | `~/.boxbox/agent.env` on each laptop | 7 days at most after its creation | `python3 agent/scripts/lock_url.py`, then restart the agent |
| Azure DevOps token of each agent | `~/.boxbox/agent.env` | Azure DevOps, **User settings > Personal access tokens** | Create a new one with the same rights: Work Items (read, write), Build (read, execute) |
| Service Principal | Pipeline variables and `~/.boxbox/azure.env` | Microsoft Entra ID, **App registrations** | Create a new secret, then change both places |
| LLM key, Telegram token | `~/.boxbox/agent.env`, `~/.boxbox/telegram.env` | No date | Revoke it at the provider if it leaks |
