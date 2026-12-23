# Security: what protects us

## Before the code enters `main`

Every pull request goes through these checks. One serious finding blocks the merge.

| Check | What it looks for |
|---|---|
| gitleaks | A secret anywhere in the history of the repository, even if it was removed later |
| Terraform validate, Checkov | Broken code, and unsafe settings such as a firewall open to everyone |
| ansible-lint | Mistakes in the installation of the servers |
| shellcheck | Mistakes in our scripts |
| Trivy | Known flaws in the libraries and in the image of the agent, when a fix exists |

- The checks run on a machine of Microsoft that has **no Azure secret**. A bad pull request finds nothing to steal there.
- Each tool is chosen by its **fingerprint**, not by its version name. In March 2026, attackers published a fake version of Trivy under its real name.

## On each server

| Protection | How we know that it works |
|---|---|
| SSH with a key only, never for `root`, only from the laptop that is working | Read on the running server at each deployment |
| Only ports 22 and 80 are open, in the Azure firewall and again inside the server | Read on the running server at each deployment |
| An address is banned for one hour after 5 wrong SSH logins | fail2ban |
| Security updates are installed every day | unattended-upgrades |
| The API runs without any right on the system, and the database only answers on the server itself | Service settings, and the list of open ports |

If one of the first two is missing, the deployment fails: an unprotected server is never given to a team.

## When a new version is bad

The version that worked is noted before each update. If the new one fails its test, the pipeline installs the earlier one again, with the data untouched, and tests it. The run stays red, so we know. A rollback only accepts a version from our own history.

## Findings that we accept

The reason is written next to the setting in the Terraform code (`checkov:skip`). In short:

| Finding | Why we accept it |
|---|---|
| The website is open on port 80, with a public address | The rules of the hackathon asked for an `http://` address open to everyone |
| Storage and Key Vault can be reached from the Internet | Our laptops change address, and a private network is not possible for us. A role is needed, and the storage account keys are turned off |
| The secrets have no expiry date | They are deleted with the app. An expiry date would break a running app |
| No purge protection on the Key Vault | It can never be turned off again. A deleted secret is already kept 7 days |
| One copy region, no own encryption key, no read logs | Cost. Files are already encrypted by Microsoft, and deleted files are kept 7 days |
