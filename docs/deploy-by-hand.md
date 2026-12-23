# Deploy one app by hand

The pipeline uses the same script. Everything runs on Linux (or WSL).

**Run every command from the root of the repository.**

## Once per laptop

1. Tools: Terraform 1.11 or newer, Ansible with the collection `community.postgresql`, Python 3, curl, Git.
2. Azure login: copy `azure.env.example` to `~/.boxbox/azure.env`, fill it in, then `chmod 600 ~/.boxbox/azure.env`.
3. Check that the file is complete. This prints the names of empty values, never the values, so it must print nothing:

   ```bash
   grep -E '^[A-Z_]+=$' ~/.boxbox/azure.env
   ```

## Deploy, test, delete

```bash
export REQ_APP_NAME=stock-test REQ_TICKET_ID=1 REQ_TEAM=logistique

pipelines/scripts/app.sh terraform   # network and VM, about 1 min 35
pipelines/scripts/app.sh ansible     # database, API, website, about 2 min 10
pipelines/scripts/app.sh test        # website, health, and one item created, read, changed, deleted
pipelines/scripts/app.sh address     # public IP: open http://<ip> in a browser, then add an item with the form

pipelines/scripts/app.sh destroy     # when finished: only 2 VMs can exist
```

Each step can be started again without risk: what is already right is not changed.

## Where things are

| What | Where |
|---|---|
| Terraform state of the app | Storage Account, container `tfstate`, file `apps/<app>.tfstate` |
| Database password and SSH key | Key Vault, secrets `<app>-db-password` and `<app>-ssh-key` |
| API on the VM | Service `inventaire`, logs: `journalctl -u inventaire` |

`terraform/foundation` creates the Storage Account and the Key Vault. Run it once ([install guide](install.md)) and never destroy it.
