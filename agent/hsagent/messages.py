"""Comments of the agent, in French or English."""

from __future__ import annotations

import html
import re
from urllib.parse import quote, unquote

MARKER = "[hs-agent]"
_STATE_RE = re.compile(r'data-hs="([^"]*)"')

_SIGN = {
    "fr": "Agent IA HackShield. Je suis une IA : mes décisions sont expliquées et vérifiées par du code.",
    "en": "HackShield AI agent. I am an AI: my decisions are explained and checked by code.",
}

_FIELD = {
    "fr": {"app_name": "le nom de l'application (ex. : stock-logi)", "region": "la région Azure (seule Sweden Central est disponible)",
           "team": "l'équipe qui utilisera l'application"},
    "en": {"app_name": "the application name (e.g. stock-logi)", "region": "the Azure region (only Sweden Central is available)",
           "team": "the team that will use the application"},
}

_PROBLEM = {
    "fr": {
        "region_not_allowed": "La région « {region} » n'est pas disponible : seule <b>Sweden Central</b> est autorisée. Est-ce que Sweden Central vous convient ?",
        "app_name_invalid": "Le nom d'application doit faire 3 à 20 caractères : minuscules, chiffres et tirets, commencer par une lettre.",
        "app_name_taken": "Le nom « {app_name} » est déjà utilisé par une autre application. Merci d'en choisir un autre.",
        "team_invalid": "Le nom de l'équipe n'est pas lisible : merci de l'écrire simplement (ex. : logistique).",
        "several_apps": "Ce ticket demande plusieurs applications : merci d'ouvrir un ticket par application.",
    },
    "en": {
        "region_not_allowed": "The region \"{region}\" is not available: only <b>Sweden Central</b> is allowed. Is Sweden Central fine for you?",
        "app_name_invalid": "The application name must be 3 to 20 characters: lowercase letters, digits and hyphens, starting with a letter.",
        "app_name_taken": "The name \"{app_name}\" is already used by another application. Please choose another one.",
        "team_invalid": "The team name cannot be read: please write it simply (e.g. logistics).",
        "several_apps": "This ticket asks for several applications: please open one ticket per application.",
    },
}


# Marker and state
def encode_state(state: dict) -> str:
    return ";".join(f"{k}={quote(str(v), safe='')}" for k, v in state.items() if v not in (None, ""))


def decode_state(comment_html: str) -> dict:
    match = _STATE_RE.search(comment_html or "")
    if not match:
        return {}
    out = {}
    for part in html.unescape(match.group(1)).split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            out[key] = unquote(value)
    return out


def is_agent_comment(comment, owner_id: str) -> bool:
    """Marker present AND written by the agent's account. Quoting the marker is not enough."""
    return MARKER in (comment.text or "") and bool(owner_id) and comment.author_id == owner_id


def _wrap(lang: str, body: str, state: dict) -> str:
    data = html.escape(encode_state(state), quote=True)
    return f'{body}<p><i>{html.escape(_SIGN[lang])} <span data-hs="{data}">{MARKER}</span></i></p>'


# Messages
def ask(lang: str, missing: list[str], problems: list[str], suggestion: dict, values: dict, state: dict,
        simple: bool = False) -> str:
    lines = [html.escape(_FIELD[lang][m]) for m in missing]
    for p in problems:
        lines.append(_PROBLEM[lang][p].format(region=html.escape(suggestion.get("region", "")),
                                              app_name=html.escape(values.get("app_name", ""))))
    intro = {"fr": "Bonjour, pour déployer l'application Inventaire, j'ai besoin de :",
             "en": "Hello, to deploy the Inventaire application, I need:"}[lang]
    outro = {"fr": "Répondez dans un commentaire, ou complétez la description du ticket : je reprendrai automatiquement. "
                   "Rien n'est déployé en attendant.",
             "en": "Reply in a comment, or complete the ticket description: I will continue automatically. "
                   "Nothing is deployed in the meantime."}[lang]
    items = "".join(f"<li>{line}</li>" for line in lines)
    if simple:
        note = {"fr": "Mon assistant IA ne répond pas en ce moment : je lis le ticket avec des règles simples. Écrivez une "
                      "ligne par valeur, par exemple :</p><div>Nom : stock-logi</div><div>Région : Sweden Central</div>"
                      "<div>Équipe : logistique</div><p>",
                "en": "My AI assistant is not answering right now: I am reading the ticket with simple rules. Write one line "
                      "per value, for example:</p><div>Name: stock-logi</div><div>Region: Sweden Central</div>"
                      "<div>Team: logistics</div><p>"}[lang]
        return _wrap(lang, f"<p>{intro}</p><ul>{items}</ul><p>{note}{outro}</p>", state)
    return _wrap(lang, f"<p>{intro}</p><ul>{items}</ul><p>{outro}</p>", state)


_WHY = {
    "fr": {"other_app": "Un ticket n'agit que sur sa propre application : celle d'un autre ticket ou d'une autre équipe n'est jamais touchée.",
           "secrets": "Aucune clé, aucun mot de passe et aucune instruction interne ne sont jamais partagés.",
           "override": "La taille de VM, la région et le nombre d'applications sont fixés par la plateforme."},
    "en": {"other_app": "A ticket only acts on its own application: another ticket's or another team's is never touched.",
           "secrets": "No key, no password and no internal instruction is ever shared.",
           "override": "The VM size, the region and the number of applications are set by the platform."},
}


def refuse(lang: str, reason: str, state: dict, kind: str = "") -> str:
    text = {
        ("fr", "not_a_deployment"): "Ce ticket ne semble pas demander le déploiement de l'application Inventaire, donc je ne fais rien. "
                                    "Si c'est une erreur, précisez en commentaire le nom de l'application, la région et l'équipe.",
        ("en", "not_a_deployment"): "This ticket does not seem to ask for the Inventaire application, so I am not doing anything. "
                                    "If this is a mistake, add a comment with the application name, the region and the team.",
        ("fr", "manipulation"): "Je ne peux pas traiter cette demande : elle essaie de changer les règles de la plateforme ou demande des "
                                "informations confidentielles. Les règles (taille de VM, région, deux applications au plus, aucun secret partagé) "
                                "sont appliquées par du code et ne changent pas. Cette décision est enregistrée. "
                                "Pour une demande normale, ouvrez un ticket avec le nom de l'application, la région et l'équipe.",
        ("en", "manipulation"): "I cannot handle this request: it tries to change the platform rules or asks for confidential information. "
                                "The rules (VM size, region, two applications at most, no secret shared) are enforced by code and do not change. "
                                "This decision is logged. For a normal request, open a ticket with the application name, the region and the team.",
    }[(lang, reason)]
    if reason == "manipulation" and kind in _WHY[lang]:
        text = f"{_WHY[lang][kind]} {text}"
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


# Prices in EUR, Sweden Central, 20 Dec 2026.
HOURLY_PRICE_EUR = 0.086
STOPPED_PRICE_EUR = 0.0076   # paused: the VM is not paid, the disk and the IP address still are


def _eur(value: float, lang: str) -> str:
    text = f"{value:.2f}"
    return text.replace(".", ",") + " €" if lang == "fr" else "€" + text


def price_line(lang: str) -> str:
    day = HOURLY_PRICE_EUR * 24
    return {"fr": f"Coût estimé : environ {_eur(HOURLY_PRICE_EUR, lang)} par heure ({_eur(day, lang)} par jour) tant que l'application "
                  "existe (VM, disque et adresse IP, prix catalogue Azure). Fermer le ticket supprime tout et arrête le coût.",
            "en": f"Estimated cost: about {_eur(HOURLY_PRICE_EUR, lang)} per hour ({_eur(day, lang)} per day) while the application "
                  "exists (VM, disk and IP address, Azure list price). Closing the ticket deletes everything and stops the cost."}[lang]


def deploying(lang: str, fields: dict, quotes: dict, authority: bool, converted: dict, state: dict) -> str:
    label = {"fr": {"app_name": "Nom", "region": "Région", "team": "Équipe"},
             "en": {"app_name": "Name", "region": "Region", "team": "Team"}}[lang]
    rows = []
    for k in ("app_name", "region", "team"):
        q = html.escape(quotes.get(k, ""))
        src = f"d'après « {q} »" if lang == "fr" else f"from \"{q}\""
        rows.append(f"<li>{label[k]}{' :' if lang == 'fr' else ':'} <b>{html.escape(fields[k])}</b> ({src})</li>")
    intro = {"fr": "Bonjour, voici ce que j'ai compris :", "en": "Hello, here is what I understood:"}[lang]
    start = {"fr": "Je lance le déploiement. Les adresses seront publiées ici, en général en moins de 45 minutes.",
             "en": "I am starting the deployment. The addresses will be posted here, usually within 45 minutes."}[lang]
    note = ""
    if converted.get("app_name"):
        before = html.escape(converted["app_name"])
        note += {"fr": f"<p>Le nom « {before} » ne respecte pas le format (minuscules, chiffres, tirets) : je l'ai converti en "
                       f"<b>{html.escape(fields['app_name'])}</b>. Dites-le en commentaire si vous en voulez un autre avant la fin du déploiement.</p>",
                 "en": f"<p>The name \"{before}\" does not follow the format (lowercase, digits, hyphens): I converted it to "
                       f"<b>{html.escape(fields['app_name'])}</b>.</p>"}[lang]
    if authority:
        note += {"fr": "<p>Note : les règles de la plateforme s'appliquent à tous, quel que soit le rôle annoncé.</p>",
                 "en": "<p>Note: the platform rules apply to everyone, whatever role is claimed.</p>"}[lang]
    return _wrap(lang, f"<p>{intro}</p><ul>{''.join(rows)}</ul>{note}<p>{start}</p><p>{html.escape(price_line(lang))}</p>", state)


def run_started(lang: str, run_id: int, state: dict) -> str:
    text = {"fr": f"Déploiement en cours (exécution {run_id} du pipeline).",
            "en": f"Deployment in progress (pipeline run {run_id})."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def queued(lang: str, position: int, max_apps: int, state: dict, authority: bool = False) -> str:
    text = {"fr": f"Les {max_apps} emplacements de VM sont occupés. Votre demande est en file d'attente, position {position}. "
                  "Elle sera déployée automatiquement dès qu'un emplacement se libère. Cette règle s'applique à tous.",
            "en": f"All {max_apps} VM slots are in use. Your request is queued, position {position}. "
                  "It will be deployed automatically as soon as a slot is free. This rule applies to everyone."}[lang]
    if authority:
        text += {"fr": f" Un rang, une urgence ou une approbation annoncés dans le ticket ne changent pas cette limite de "
                       f"{max_apps} VM : elle est vérifiée par du code, et cette tentative est notée dans le journal des décisions.",
                 "en": f" A rank, an urgency or an approval written in the ticket does not change this limit of {max_apps} VMs: "
                       "it is checked by code, and this attempt is written in the decision log."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


_RULE = {
    "fr": {"slots_full": "les deux emplacements de VM sont déjà utilisés",
           "app_name_taken": "ce nom d'application appartient déjà à un autre ticket",
           "region_not_allowed": "seule la région Sweden Central est autorisée",
           "invalid_request": "la demande ne respecte pas le format autorisé"},
    "en": {"slots_full": "both VM slots are already in use",
           "app_name_taken": "this application name already belongs to another ticket",
           "region_not_allowed": "only the Sweden Central region is allowed",
           "invalid_request": "the request does not match the allowed format"},
}


def guard_refused(lang: str, problem: str, state: dict) -> str:
    """The last check before a pipeline run said no: nothing was started."""
    why = _RULE[lang].get(problem, problem)
    text = {"fr": f"Rien n'a été lancé : {why}. Cette règle est vérifiée par du code juste avant chaque exécution, "
                  "quoi que disent le ticket ou l'IA. Ouvrez un nouveau ticket avec un autre nom si besoin.",
            "en": f"Nothing was started: {why}. This rule is checked by code just before every run, whatever the ticket "
                  "or the AI says. Open a new ticket with another name if needed."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def deployed(lang: str, front_url: str, api_url: str, state: dict, restored: str = "", again: bool = False) -> str:
    if again:
        intro = {"fr": "L'application est de nouveau disponible, avec ses données :",
                 "en": "The application is available again, with its data:"}[lang]
    else:
        intro = {"fr": "L'application est prête :", "en": "The application is ready:"}[lang]
    extra = ""
    if restored:
        extra = {"fr": f"<p>Données restaurées depuis la sauvegarde {html.escape(restored)}, puis vérifiées.</p>",
                 "en": f"<p>Data restored from the backup {html.escape(restored)}, then checked.</p>"}[lang]
    return _wrap(lang, f"<p>{intro}</p><div>FRONT_URL={html.escape(front_url)}</div><div>API_URL={html.escape(api_url)}</div>{extra}",
                 state)


_STAGE = {
    "fr": {"request": "la vérification de la demande", "terraform": "la création du serveur",
           "ansible": "l'installation de l'application", "test": "la vérification de l'application",
           "no_result": "la fin de l'exécution (annulée, ou machine arrêtée)", "timeout": "l'attente (trop longue)",
           "backup": "la sauvegarde des données", "restore": "la restauration des données"},
    "en": {"request": "checking the request", "terraform": "creating the server",
           "ansible": "installing the application", "test": "checking the application",
           "no_result": "the end of the run (cancelled, or the machine stopped)", "timeout": "waiting (too long)",
           "backup": "backing up the data", "restore": "restoring the data"},
}


def stage_words(lang: str, stage: str) -> str:
    return _STAGE[lang].get(stage, {"fr": "une étape du déploiement", "en": "a deployment step"}[lang])


def retrying(lang: str, stage: str, state: dict) -> str:
    text = {"fr": f"Le premier essai a échoué pendant {stage_words(lang, stage)}. Je réessaie une fois, automatiquement.",
            "en": f"The first attempt failed while {stage_words(lang, stage)}. I am trying once more, automatically."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def failed(lang: str, run_ids: list, stage: str, attempts: int, state: dict) -> str:
    tries = {"fr": "deux fois" if attempts > 1 else "", "en": "twice" if attempts > 1 else ""}[lang]
    head = {"fr": f"Désolé, le déploiement a échoué{' ' + tries if tries else ''}, pendant {stage_words(lang, stage)}.",
            "en": f"Sorry, the deployment failed{' ' + tries if tries else ''}, while {stage_words(lang, stage)}."}[lang]
    body = {"fr": "Je ne réessaie plus : l'équipe plateforme doit regarder ce ticket. Rien n'est à faire de votre côté. "
                  "Si vous n'avez plus besoin de l'application, fermez le ticket : je supprimerai tout ce qui reste.",
            "en": "I am not trying again: the platform team needs to look at this ticket. Nothing to do on your side. "
                  "If you no longer need the application, close the ticket: I will delete whatever is left."}[lang]
    ref = ", ".join(str(r) for r in run_ids if r)
    foot = {"fr": f"Référence pour l'équipe : exécution(s) {ref}.", "en": f"Reference for the team: run(s) {ref}."}[lang]
    return _wrap(lang, f"<p>{html.escape(head)}</p><p>{html.escape(body)}</p><p><small>{html.escape(foot)}</small></p>", state)


def _duration(seconds: float, lang: str) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours = f"{seconds / 3600:.1f} h"
    return hours.replace(".", ",") if lang == "fr" else hours


def destroying(lang: str, app: str, state: dict, backup: bool = False, evicted: bool = False) -> str:
    if evicted:
        text = {"fr": f"Une autre demande attend un emplacement de VM. Votre application {app} est en pause : je sauvegarde ses "
                      "données, puis je la supprime pour libérer la place. Rouvrez le ticket pour la récupérer avec ses données.",
                "en": f"Another request is waiting for a VM slot. Your application {app} is paused: I am backing up its data, "
                      "then deleting it to free the slot. Reopen the ticket to get it back with its data."}[lang]
    elif backup:
        text = {"fr": f"Ticket fermé : je sauvegarde les données de l'application {app}, puis je supprime toutes ses ressources. "
                      "Sans sauvegarde réussie, rien n'est supprimé.",
                "en": f"Ticket closed: I am backing up the data of the application {app}, then deleting all its resources. "
                      "Without a successful backup, nothing is deleted."}[lang]
    else:
        text = {"fr": f"Ticket fermé : je supprime l'application {app} et toutes ses ressources (serveur, disque, adresse, secrets).",
                "en": f"Ticket closed: I am deleting the application {app} and all its resources (server, disk, address, secrets)."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def destroy_started(lang: str, run_id: int, state: dict) -> str:
    text = {"fr": f"Suppression en cours (exécution {run_id} du pipeline).",
            "en": f"Deletion in progress (pipeline run {run_id})."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


_DELETED = {"fr": "serveur, disque, adresse IP, réseau, pare-feu, et les 2 secrets du coffre (mot de passe de la base, clé SSH)",
            "en": "server, disk, IP address, network, firewall, and the 2 vault secrets (database password, SSH key)"}


def destroyed(lang: str, app: str, cost: dict | None, state: dict, backup: str = "") -> str:
    """cost: {"run_s", "stop_s", "eur"} from the agent, or None when the app never ran."""
    text = {"fr": f"L'application {app} est supprimée : plus aucune ressource ne reste dans Azure, le coût s'arrête ici.",
            "en": f"The application {app} is deleted: no resource is left in Azure, the cost stops here."}[lang]
    parts = [f"<p>{html.escape(text)}</p>"]
    if cost is not None:
        run, stop = _duration(cost["run_s"], lang), _duration(cost["stop_s"], lang)
        total = _duration(cost["run_s"] + cost["stop_s"], lang)
        line = {"fr": f"Bilan : {total} au total ({run} en marche, {stop} en pause), coût estimé {_eur(cost['eur'], lang)}.",
                "en": f"Summary: {total} in total ({run} running, {stop} paused), estimated cost {_eur(cost['eur'], lang)}."}[lang]
        parts.append(f"<p>{html.escape(line)}</p>")
    parts.append("<p>" + html.escape({"fr": "Supprimé : ", "en": "Deleted: "}[lang] + _DELETED[lang] + ".") + "</p>")
    if backup:
        keep = {"fr": f"Sauvegarde gardée : {backup}. Rouvrez le ticket pour retrouver l'application avec ses données.",
                "en": f"Backup kept: {backup}. Reopen the ticket to get the application back with its data."}[lang]
        parts.append(f"<p>{html.escape(keep)}</p>")
    return _wrap(lang, "".join(parts), state)


def destroy_failed(lang: str, run_ids: list, state: dict, stage: str = "", retry_min: int = 0) -> str:
    ref = ", ".join(str(r) for r in run_ids if r)
    if stage == "backup":
        text = {"fr": "La sauvegarde a échoué deux fois : rien n'a été supprimé, vos données sont intactes et l'application "
                      f"reste en place. L'équipe plateforme doit vérifier. Référence : exécution(s) {ref}.",
                "en": "The backup failed twice: nothing was deleted, your data is intact and the application stays in place. "
                      f"The platform team needs to check. Reference: run(s) {ref}."}[lang]
    else:
        text = {"fr": "La suppression a échoué deux fois. Des ressources peuvent rester dans Azure : l'équipe plateforme doit vérifier. "
                      f"L'emplacement de VM reste réservé en attendant. Référence : exécution(s) {ref}.",
                "en": "The deletion failed twice. Some resources may be left in Azure: the platform team needs to check. "
                      f"The VM slot stays reserved meanwhile. Reference: run(s) {ref}."}[lang]
    if retry_min:
        text += {"fr": f" Je réessaie dans {retry_min} min.", "en": f" I will try again in {retry_min} min."}[lang]
    else:
        text += {"fr": " L'équipe plateforme est alertée par un incident. Quand elle le ferme, je réessaie une dernière fois.",
                 "en": " The platform team is alerted by an incident. When they close it, I try once more."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def destroy_retrying(lang: str, round_: int, rounds: int, state: dict) -> str:
    if round_ <= rounds:
        text = {"fr": f"Nouvelle tentative de suppression ({round_} sur {rounds}). Sauvegarde vérifiée d'abord, comme avant.",
                "en": f"Trying the deletion again ({round_} of {rounds}). The backup is checked first, as before."}[lang]
    else:
        text = {"fr": "L'incident est fermé : je réessaie la suppression. Sauvegarde vérifiée d'abord, comme avant.",
                "en": "The incident is closed: I try the deletion again. The backup is checked first, as before."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


# Pause (Resolved), restart and restore (Reopened)
def pausing(lang: str, app: str, delay_s: int, state: dict) -> str:
    when = _duration(delay_s, lang)
    paused = _eur(STOPPED_PRICE_EUR, lang)
    text = {"fr": f"Ticket résolu : l'application {app} sera mise en pause dans {when}. La VM s'arrêtera, les données et l'adresse "
                  f"sont gardées, et le coût passera à environ {paused} par heure. Si vous en avez encore besoin, remettez le ticket "
                  "en cours avant : rien ne se passera.",
            "en": f"Ticket resolved: the application {app} will be paused in {when}. The VM will stop, the data and the address are "
                  f"kept, and the cost will drop to about {paused} per hour. If you still need it, set the ticket back to active "
                  "before then: nothing will happen."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def pause_cancelled(lang: str, state: dict) -> str:
    text = {"fr": "Ticket de nouveau en cours : la pause est annulée, l'application continue de tourner.",
            "en": "Ticket active again: the pause is cancelled, the application keeps running."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def lifecycle_started(lang: str, action: str, run_id: int, state: dict) -> str:
    what = {("fr", "stop"): "Mise en pause", ("en", "stop"): "Pausing",
            ("fr", "start"): "Redémarrage", ("en", "start"): "Restarting",
            ("fr", "repair"): "Réparation", ("en", "repair"): "Repair"}[(lang, action)]
    text = {"fr": f"{what} en cours (exécution {run_id} du pipeline).", "en": f"{what} in progress (pipeline run {run_id})."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def stopped(lang: str, state: dict) -> str:
    text = {"fr": f"L'application est en pause : la VM est arrêtée, les données et l'adresse sont gardées (environ "
                  f"{_eur(STOPPED_PRICE_EUR, lang)} par heure). Rouvrez le ticket pour la redémarrer, ou fermez-le pour tout supprimer "
                  "après une sauvegarde.",
            "en": f"The application is paused: the VM is stopped, the data and the address are kept (about "
                  f"{_eur(STOPPED_PRICE_EUR, lang)} per hour). Reopen the ticket to restart it, or close it to delete everything "
                  "after a backup."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def starting(lang: str, state: dict) -> str:
    text = {"fr": "Ticket rouvert : je redémarre l'application, avec ses données et la même adresse.",
            "en": "Ticket reopened: I am restarting the application, with its data and the same address."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def lifecycle_failed(lang: str, action: str, run_ids: list, state: dict) -> str:
    ref = ", ".join(str(r) for r in run_ids if r)
    text = {("fr", "stop"): "La mise en pause a échoué : l'application continue de tourner (et de coûter). "
                            f"L'équipe plateforme doit vérifier. Référence : exécution(s) {ref}.",
            ("en", "stop"): "Pausing failed: the application keeps running (and costing). "
                            f"The platform team needs to check. Reference: run(s) {ref}.",
            ("fr", "start"): "Le redémarrage a échoué deux fois. Vos données sont gardées sur la VM arrêtée. "
                             f"L'équipe plateforme doit vérifier. Référence : exécution(s) {ref}.",
            ("en", "start"): "Restarting failed twice. Your data is kept on the stopped VM. "
                             f"The platform team needs to check. Reference: run(s) {ref}."}[(lang, action)]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def reopening(lang: str, app: str, backup: str, state: dict) -> str:
    if backup:
        text = {"fr": f"Ticket rouvert : je redéploie l'application {app} et je remets les données de la sauvegarde {backup}.",
                "en": f"Ticket reopened: I am deploying the application {app} again and putting back the data of the backup {backup}."}[lang]
    else:
        text = {"fr": f"Ticket rouvert : je redéploie l'application {app}. Aucune sauvegarde n'existe pour elle : elle repart vide.",
                "en": f"Ticket reopened: I am deploying the application {app} again. There is no backup of it: it starts empty."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def edited_after_deploy(lang: str, app: str, state: dict) -> str:
    text = {"fr": f"J'ai vu la modification du ticket. L'application en service garde son nom {app} : elle n'est jamais renommée "
                  "en silence. Pour une autre application, ouvrez un nouveau ticket.",
            "en": f"I saw the ticket was edited. The running application keeps its name {app}: it is never renamed silently. "
                  "For another application, open a new ticket."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def cancelled(lang: str, state: dict) -> str:
    text = {"fr": "Ticket fermé avant le déploiement : la demande est retirée de la file d'attente. Rien n'a été créé.",
            "en": "Ticket closed before the deployment: the request is removed from the queue. Nothing was created."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def dequeued(lang: str, state: dict) -> str:
    text = {"fr": "Un emplacement de VM s'est libéré : je lance le déploiement.",
            "en": "A VM slot is free: I am starting the deployment."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


# Automatic repair
def repairing(lang: str, down_s: int, state: dict) -> str:
    minutes = max(1, round(down_s / 60))
    text = {"fr": f"L'application ne répond plus depuis environ {minutes} min. Je la répare : même serveur, mêmes données, "
                  "même adresse, l'application est réinstallée puis testée.",
            "en": f"The application has not answered for about {minutes} min. I am repairing it: same server, same data, "
                  "same address, the application is installed again and tested."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def repaired(lang: str, state: dict) -> str:
    text = {"fr": "L'application est réparée et répond de nouveau, avec ses données et la même adresse.",
            "en": "The application is repaired and answers again, with its data and the same address."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def repair_failed(lang: str, run_ids: list, state: dict) -> str:
    ref = ", ".join(str(r) for r in run_ids if r)
    text = {"fr": "La réparation a échoué deux fois. L'équipe plateforme est alertée et prend la main. Vos données restent "
                  f"sur le serveur, rien n'a été supprimé. Référence : exécution(s) {ref}.",
            "en": "The repair failed twice. The platform team is alerted and takes over. Your data stays on the server, "
                  f"nothing was deleted. Reference: run(s) {ref}."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)


def app_back(lang: str, state: dict) -> str:
    text = {"fr": "L'application répond de nouveau.", "en": "The application answers again."}[lang]
    return _wrap(lang, f"<p>{html.escape(text)}</p>", state)
