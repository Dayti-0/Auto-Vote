"""Interface web Flask pour gérer le Minecraft Auto-Voter."""

import os
import re
import secrets
import sys
import threading
import webbrowser
from collections import deque

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

from browser import mask_proxy
from config import (
    PLACEHOLDER_PSEUDO,
    ConfigError,
    get_log_path,
    load_config,
    save_config,
    to_int,
)
from logger_setup import setup_logger
from vote_manager import VoteManager
from voters import SITES, site_settings

app = Flask(__name__)
app.secret_key = os.urandom(24)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Instance globale du gestionnaire de votes
manager = VoteManager()

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
LOG_LINES_SHOWN = 200

_ANSI_CODES = re.compile(r"\033\[[\d;]*m")
_PSEUDO = re.compile(r"[\w.\-]([\w.\- ]{0,30}[\w.\-])?")
_PROXY_URL = re.compile(r"(https?|socks4|socks5)://\S+:\d+/?", re.IGNORECASE)


# ─── Sécurité ─────────────────────────────────────────────────────────

@app.before_request
def refuse_foreign_requests():
    """Bloque les actions envoyées par une autre page ouverte dans le navigateur."""
    if app.config.get("LOCAL_ONLY", True):
        # Un site malveillant peut faire pointer son propre nom vers cet ordinateur
        host = re.sub(r":\d+$", "", request.host)
        if host not in LOCAL_HOSTS:
            abort(403)
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        received = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(expected.encode(), received.encode()):
            flash("Page expirée : l'action n'a pas été faite, recommence.", "warning")
            return redirect(url_for("dashboard"))


@app.context_processor
def inject_csrf_token():
    def csrf_token() -> str:
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        return session["csrf_token"]

    return {"csrf_token": csrf_token}


@app.errorhandler(ConfigError)
def show_config_error(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": str(error)}), 500
    return render_template("error.html", message=str(error)), 500


# ─── Dashboard ────────────────────────────────────────────────────────

@app.route("/")
def dashboard():
    return render_template("dashboard.html", status=manager.get_status())


@app.route("/api/status")
def api_status():
    """Endpoint JSON pour le refresh AJAX du dashboard."""
    return jsonify(manager.get_status())


# ─── Gestion des comptes ─────────────────────────────────────────────

def _read_account_form(account_list: list[dict], index: int | None = None) -> dict:
    """Lit et vérifie le formulaire d'un compte. Lève ValueError avec le message à afficher.

    Args:
        index: Position du compte modifié, None pour un ajout.
    """
    pseudo = request.form.get("pseudo", "").strip()
    proxy = request.form.get("proxy", "").strip()

    if not pseudo:
        raise ValueError("Le pseudo est obligatoire.")
    if pseudo == PLACEHOLDER_PSEUDO:
        raise ValueError(f"Le pseudo ne peut pas être '{PLACEHOLDER_PSEUDO}'.")
    if not _PSEUDO.fullmatch(pseudo):
        raise ValueError("Pseudo invalide : lettres, chiffres, _ . - et espaces, 32 caractères au plus.")
    for i, acc in enumerate(account_list):
        if i != index and str(acc.get("pseudo")) == pseudo:
            raise ValueError(f"Le pseudo '{pseudo}' existe déjà.")

    # Le mot de passe du proxy n'est jamais envoyé à la page : s'il est resté masqué, garder l'ancien
    old_proxy = account_list[index].get("proxy") if index is not None else None
    if old_proxy and proxy == mask_proxy(old_proxy):
        return {"pseudo": pseudo, "proxy": old_proxy}

    if proxy.lower() in ("", "null", "none"):
        return {"pseudo": pseudo, "proxy": None}
    if proxy.lower() == "auto":
        return {"pseudo": pseudo, "proxy": "auto"}
    if not _PROXY_URL.fullmatch(proxy):
        raise ValueError("Proxy invalide : laisse vide, ou écris auto, http://ip:port ou socks5://ip:port.")
    return {"pseudo": pseudo, "proxy": proxy}


def _load_accounts() -> tuple[dict, list[dict]]:
    config = load_config()
    accounts = [acc for acc in config.get("accounts") or [] if isinstance(acc, dict)]
    return config, accounts


@app.route("/accounts")
def accounts():
    _, account_list = _load_accounts()
    shown = [
        {"pseudo": acc.get("pseudo"), "proxy": mask_proxy(acc["proxy"]) if acc.get("proxy") else None}
        for acc in account_list
    ]
    return render_template("accounts.html", accounts=shown, running=manager.is_running,
                           placeholder_pseudo=PLACEHOLDER_PSEUDO)


@app.route("/accounts/add", methods=["POST"])
def add_account():
    config, account_list = _load_accounts()
    try:
        account = _read_account_form(account_list)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("accounts"))

    # Le premier vrai compte remplace la ligne d'exemple du fichier d'origine
    account_list = [acc for acc in account_list if acc.get("pseudo") != PLACEHOLDER_PSEUDO]
    account_list.append(account)
    config["accounts"] = account_list
    save_config(config)

    flash(f"Compte '{account['pseudo']}' ajouté.", "success")
    return redirect(url_for("accounts"))


@app.route("/accounts/edit/<int:index>", methods=["POST"])
def edit_account(index):
    config, account_list = _load_accounts()
    if index >= len(account_list):
        flash("Compte introuvable.", "error")
        return redirect(url_for("accounts"))

    try:
        account = _read_account_form(account_list, index)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("accounts"))

    account_list[index] = {**account_list[index], **account}
    config["accounts"] = account_list
    save_config(config)

    flash(f"Compte '{account['pseudo']}' modifié.", "success")
    return redirect(url_for("accounts"))


@app.route("/accounts/delete/<int:index>", methods=["POST"])
def delete_account(index):
    config, account_list = _load_accounts()
    if index >= len(account_list):
        flash("Compte introuvable.", "error")
        return redirect(url_for("accounts"))

    # La liste a pu changer dans un autre onglet : ne supprimer que le compte affiché
    if str(account_list[index].get("pseudo")) != request.form.get("pseudo"):
        flash("La liste a changé entre-temps, rien n'a été supprimé.", "warning")
        return redirect(url_for("accounts"))

    removed = account_list.pop(index)
    config["accounts"] = account_list
    save_config(config)

    flash(f"Compte '{removed.get('pseudo', '?')}' supprimé.", "success")
    return redirect(url_for("accounts"))


# ─── Configuration des sites ─────────────────────────────────────────

@app.route("/settings")
def settings():
    config = load_config()
    sites = [(site, site_settings(config.get("sites"), site)) for site in SITES]
    return render_template("settings.html", config=config, sites=sites,
                           log_levels=LOG_LEVELS, running=manager.is_running)


@app.route("/settings/save", methods=["POST"])
def save_settings():
    config = load_config()

    # Paramètres navigateur
    config["headless"] = request.form.get("headless") == "on"
    config["slow_mo"] = to_int(request.form.get("slow_mo"), 0)
    log_level = request.form.get("log_level")
    config["log_level"] = log_level if log_level in LOG_LEVELS else "INFO"

    # Configuration des sites (une valeur vide ou illisible garde l'ancienne)
    sites = config.get("sites") or {}
    for site in SITES:
        current = site_settings(sites, site)
        sites[site.key] = {
            **(sites.get(site.key) or {}),
            "enabled": request.form.get(f"{site.key}_enabled") == "on",
            "interval_minutes": to_int(
                request.form.get(f"{site.key}_interval"), current["interval_minutes"], minimum=1,
            ),
            "random_delay_max": to_int(
                request.form.get(f"{site.key}_delay"), current["random_delay_max"],
            ),
        }

    config["sites"] = sites
    save_config(config)

    flash("Configuration sauvegardée.", "success")
    return redirect(url_for("settings"))


# ─── Logs ─────────────────────────────────────────────────────────────

def read_log_tail() -> list[str]:
    """Les dernières lignes du fichier de logs, sans codes couleur."""
    try:
        with open(get_log_path(load_config()), "r", encoding="utf-8", errors="replace") as f:
            return [_ANSI_CODES.sub("", line) for line in deque(f, maxlen=LOG_LINES_SHOWN)]
    except FileNotFoundError:
        return []


@app.route("/logs")
def logs():
    return render_template("logs.html", log_lines=read_log_tail())


@app.route("/api/logs")
def api_logs():
    """Endpoint JSON pour le refresh AJAX des logs."""
    return jsonify({"lines": read_log_tail()})


# ─── Contrôle du voting ──────────────────────────────────────────────

@app.route("/voting/start", methods=["POST"])
def start_voting():
    if manager.start():
        flash("Voting démarré.", "success")
    else:
        flash("Le voting est déjà en cours.", "warning")
    return redirect(url_for("dashboard"))


@app.route("/voting/stop", methods=["POST"])
def stop_voting():
    if not manager.is_running:
        flash("Le voting n'est pas en cours.", "warning")
    elif manager.stop():
        flash("Voting arrêté.", "success")
    else:
        flash("Arrêt en cours, le navigateur met du temps à se fermer.", "warning")
    return redirect(url_for("dashboard"))


# ─── Main ─────────────────────────────────────────────────────────────

def main():
    try:
        config = load_config()
    except ConfigError as e:
        sys.exit(f"ERREUR: {e}")

    logger = setup_logger(config.get("log_level", "INFO"), get_log_path(config))
    web = config.get("web") or {}
    host = str(web.get("host") or DEFAULT_HOST)
    port = to_int(web.get("port"), DEFAULT_PORT, minimum=1)

    app.config["LOCAL_ONLY"] = host in LOCAL_HOSTS
    if not app.config["LOCAL_ONLY"]:
        logger.warning(
            "Interface ouverte au réseau (web.host = %s) : toute personne connectée peut la "
            "commander, il n'y a pas de mot de passe.", host,
        )

    address = f"http://{DEFAULT_HOST if host == '0.0.0.0' else host}:{port}"
    print(f"Interface web : {address} (CTRL+C pour quitter)")
    if "--ouvrir" in sys.argv[1:]:
        threading.Timer(1, webbrowser.open, args=(address,)).start()

    try:
        app.run(host=host, port=port, debug=False)
    finally:
        manager.stop()


if __name__ == "__main__":
    main()
