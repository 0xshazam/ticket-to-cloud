# Install the platform

From nothing to a working platform: the shared Azure resources, the pipelines, the runner, the agent, the monitoring and the alerts. Follow the steps in order.

**Not tested end to end:** we ran this platform with our own names, in an Azure and an Azure DevOps prepared by the organisers. Steps 3 and 5 describe that setup for a new account, and were not replayed on one.

**You need:** Linux, or Windows with WSL (Ubuntu). At least **3 GB of free memory** (`free -h`, column "available") and 15 GB of disk. The platform itself uses about 1.7 GB, without the agent.

**Run every command in Linux (or WSL), from the root of the repository.**

**On Windows**, WSL keeps the memory of old downloads. Write this in `C:\Users\<you>\.wslconfig`, then run `wsl --shutdown` once:

```ini
[wsl2]
memory=6GB

[experimental]
autoMemoryReclaim=dropCache
```

```
 ticket in Azure Boards --> AI agent (Minikube) --> pipeline --> runner --> app on an Azure VM
                                 |
                     Prometheus --> Alertmanager --> Telegram
                          \--> Grafana
```

## 1. Accounts

| You need | With |
|---|---|
| An Azure resource group in Sweden Central | A Service Principal that has these roles on it: Contributor, Key Vault Secrets Officer, Storage Blob Data Contributor |
| Quota in Azure | 2 vCPU of the size `Standard_D2als_v6` for each app, 4 for two apps |
| An Azure DevOps project with Boards (process Agile, for the state Resolved) | This repository pushed to its Azure Repos, branch `main` |
| An LLM | Any provider with an OpenAI-compatible API |
| Telegram | An account, to create a bot |

One app costs about EUR 0.086 per hour while it runs. The size, the region and the limit of two apps are in `terraform/app/`, `agent/hsagent/` and `contract/`.

## 2. Tools and settings

| Tool | Version | How |
|---|---|---|
| Git, Python 3, curl | Any recent one | `sudo apt install git python3 python3-venv curl` |
| Docker | 24 or newer | Linux: [Docker Engine](https://docs.docker.com/engine/install/), and your user in the group `docker`. Windows: Docker Desktop, with **Settings > Resources > WSL integration** on |
| Terraform | 1.11 or newer | [Official page](https://developer.hashicorp.com/terraform/install) |
| Ansible | 2.16 or newer | `pipx install ansible-core`, then `ansible-galaxy collection install -r ansible/requirements.yml` |
| Minikube | 1.37 | Below |

```bash
curl -fLO https://github.com/kubernetes/minikube/releases/download/v1.37.0/minikube-linux-amd64
curl -fsSL https://github.com/kubernetes/minikube/releases/download/v1.37.0/minikube-linux-amd64.sha256; echo; sha256sum minikube-linux-amd64
mkdir -p ~/.local/bin && install -m 755 minikube-linux-amd64 ~/.local/bin/minikube && rm minikube-linux-amd64
```

The two fingerprints must be the same. Helm and kubectl are not needed: Terraform and Minikube bring their own.

All settings are in `~/.boxbox`, outside Git. Type the secrets yourself, and never send them in a chat.

```bash
mkdir -p ~/.boxbox && chmod 700 ~/.boxbox
cp -n azure.env.example ~/.boxbox/azure.env
cp -n agent/.env.example ~/.boxbox/agent.env
cp -n telegram.env.example ~/.boxbox/telegram.env
echo 'LAPTOP=my-laptop' > ~/.boxbox/platform.env
chmod 600 ~/.boxbox/*.env
```

| File | What to write | Where to find it |
|---|---|---|
| `azure.env` | The four `ARM_` values | The Service Principal |
| `azure.env` | `RESOURCE_GROUP`, `STORAGE_ACCOUNT`, `KEY_VAULT` | The resource group exists. Choose the two other names: they must be unique in all Azure |
| `agent.env` | `AZDO_ORG_URL`, `AZDO_PROJECT` | The address of your Azure DevOps |
| `agent.env` | `RUNBOOK_URL` | Optional: the address of `docs/runbooks.md` in your repository |
| `agent.env` | `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL` | The LLM provider |
| `agent.env` | `AZDO_PAT` | Azure DevOps, **User settings > Personal access tokens**: Work Items (read, write), Build (read, execute) |
| `telegram.env` | `TELEGRAM_BOT_TOKEN` | `/newbot` in a chat with `@BotFather` |
| `telegram.env` | `TELEGRAM_CHAT_ID` | Step 4 |
| `platform.env` | `LAPTOP`: the name shown in the alerts | Your choice, without spaces |

**A second laptop must use a token of the same Azure DevOps account as the first one.** An agent only trusts the tickets handled by its own account.

## 3. Shared Azure resources, once

This creates the Storage Account and the Key Vault. The Storage Account cannot hold its own Terraform state before it exists, so the first run uses a local state and then moves it.

```bash
set -a; . ~/.boxbox/azure.env; set +a
export TF_VAR_resource_group_name=$RESOURCE_GROUP TF_VAR_storage_account_name=$STORAGE_ACCOUNT TF_VAR_key_vault_name=$KEY_VAULT
cd terraform/foundation
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
terraform init && terraform apply
rm backend_override.tf
terraform init -migrate-state -backend-config="storage_account_name=$STORAGE_ACCOUNT"
rm terraform.tfstate*
cd ../..
```

Delete the local state only after Terraform says that the migration succeeded. Never destroy these resources: they hold the backups.

**Check:** `pipelines/scripts/app.sh` can deploy one app by hand, see [deploy by hand](deploy-by-hand.md). Delete it afterwards.

## 4. Telegram group

Create a group, add your bot, and send `/start@name_of_your_bot` in it. Then read the number of the group (it starts with `-`) and write it in `telegram.env`:

```bash
(. ~/.boxbox/telegram.env; curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getUpdates") | grep -o '"chat":{"id":-[0-9]*' | sort -u
```

**Check:** this must print `Ready`. Otherwise it names what is missing, never a value.

```bash
pipelines/scripts/platform.sh check
```

## 5. Pipelines and runner

In Azure DevOps:

1. **Pipelines > Library**: a variable group `boxbox-azure` with the seven values of `azure.env`. Mark `ARM_CLIENT_SECRET` as secret.
2. **Pipelines > Environments**: create `apps` and `apps-maintenance`, empty.
3. **Project settings > Agent pools**: a self-hosted pool `boxbox-runners`.
4. **Pipelines > New pipeline**: one for each file `pipelines/ci.yml`, `app.yml` and `agent.yml`, named `ci`, `app` and `agent`. The first run asks for a permission on the group, the pool and the environments.
5. Optional, in the pipeline `ci`: the secret variables `OPENAI_API_KEY` (with `OPENAI_BASE_URL` and `OPENAI_MODEL`) and `INFRACOST_API_KEY`. Without them, these two checks are skipped.

Then the runner: **Agent pools > boxbox-runners > New agent > Linux**. Follow the page, with a token limited to Agent Pools (read, manage) that you revoke just after. Then install it as a service: `sudo ./svc.sh install $USER && sudo ./svc.sh start`.

To update the agent of this laptop with each version, add the name of the runner to `laptops` in `pipelines/agent.yml`.

**Check:** the runner is green (online) in the pool.

## 6. Start the platform

```bash
pipelines/scripts/platform.sh up       # Minikube, Prometheus, Alertmanager, Grafana
pipelines/scripts/platform.sh status   # every pod must be Running
pipelines/scripts/platform.sh open     # prints the address of Grafana
```

The agent is installed but **off**. The first start downloads about 2 GB.

## 7. Start the agent

The lock makes sure that only one agent works, whatever the number of laptops. Its access key is valid 7 days at most.

```bash
python3 -m venv ~/.boxbox/venv && ~/.boxbox/venv/bin/pip install -q requests
~/.boxbox/venv/bin/python agent/scripts/lock_url.py   # writes LOCK_URL in agent.env
pipelines/scripts/platform.sh agent on
pipelines/scripts/platform.sh status                  # shows who holds the lock
```

**Never start an agent without the lock when another one runs.** The script refuses it on this laptop, but it cannot see an old agent on another one.

**Check:** create an Issue in Boards with "Deploy the app stock-test for the team logistique in Sweden Central". The agent answers in less than a minute, and the two addresses arrive a few minutes later. Close the ticket to delete everything.

## Every day

| I want to | Command |
|---|---|
| Start again after a reboot | `platform.sh up` |
| Turn this agent off, the other one takes over | `platform.sh agent off` |
| Update the agent on every laptop | Push a version tag that is in `main` |
| Read the logs of the agent | `KUBECONFIG=~/.boxbox/kubeconfig minikube -p boxbox kubectl -- -n agent logs deploy/agent` |
| Free the memory | `platform.sh down` |
| Remove everything | `platform.sh delete` |

## When it does not work

| Message | Reason | Action |
|---|---|---|
| `Docker does not answer` | Docker is off | Start Docker, then try again |
| `Missing: agent.env:...` | An empty setting | Fill it in, then try again |
| `An agent already runs in Docker here` | The old way to run the agent | `docker rm -f hsagent`, then `platform.sh agent on` |
| A pod is `OOMKilled`, or the laptop is slow | Not enough memory | Close programs |
| The agent never becomes ready | A wrong key | Read its logs. The previous version comes back alone |
| An alert arrived | | [Runbooks](runbooks.md) |
