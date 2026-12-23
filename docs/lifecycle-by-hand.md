# Life of an app after its deployment

Same rule as [deploy by hand](deploy-by-hand.md): the pipeline and our hands use the same script. Run it from the root of the repository.

```bash
export REQ_APP_NAME=stock-test REQ_TICKET_ID=1

pipelines/scripts/lifecycle.sh backup    # save the database, the app stops answering for a few seconds
pipelines/scripts/lifecycle.sh stop      # the VM is not paid for any more, data and address are kept
pipelines/scripts/lifecycle.sh start     # start it again and test the app
pipelines/scripts/lifecycle.sh repair    # install the app again on the same VM, and test it
pipelines/scripts/lifecycle.sh destroy   # backup first, then delete everything
```

`REQ_BACKUP=false` before `destroy` deletes **without** a backup. Only for an app that never worked.

Bring a deleted app back, after `app.sh terraform` and `app.sh ansible`:

```bash
export REQ_RESTORE_FROM=$(pipelines/scripts/lifecycle.sh latest)
pipelines/scripts/lifecycle.sh restore
```

## What protects the data

| Rule | How |
|---|---|
| No backup, no deletion | Unless the request says `backup: false`, `destroy` stops at the first error, and the app starts again |
| A backup is tested before we trust it | It is restored in a second database on the VM and compared, then read again from Azure |
| Data is really back | Same number of items and same fingerprint of all rows, before and after |
| Nothing is overwritten | `restore` refuses a database that already holds other data |
| A ticket only acts on its own app | The tag `ticket` of the VM is compared with the request, and the backup file carries both names |
| A lost VM is not hidden | `repair` and `start` never create a new empty VM |

Backups are in the Storage Account, container `backups`, named `<app>_<ticket>_<date>.dump`. The last 3 of each app are kept.

## Update the agent

Push a version tag that is in `main`. `pipelines/agent.yml` builds the image on each laptop, then replaces the agent **only where one already runs**. If the new one is not healthy, the previous one comes back.

First start on a laptop, by hand: settings in `~/.boxbox/agent.env` (`chmod 600`), container named `hsagent`.
