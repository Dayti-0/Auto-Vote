"""Lecture et écriture de config.yaml, communes à main.py et à l'interface web."""

import logging
import os

import yaml

logger = logging.getLogger("auto-voter")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.yaml")
DEFAULT_LOG_FILE = "logs/votes.log"
PLACEHOLDER_PSEUDO = "CHANGE_ME"


class ConfigError(Exception):
    """config.yaml est absent ou illisible."""


def load_config(path: str | None = None) -> dict:
    """Charge la configuration depuis le fichier YAML."""
    path = path or CONFIG_PATH
    try:
        # utf-8-sig : le Bloc-notes de Windows ajoute parfois une marque au début du fichier
        with open(path, "r", encoding="utf-8-sig") as f:
            config = yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError(f"Fichier introuvable : {path}") from None
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ConfigError(f"config.yaml est illisible : {e}") from e
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ConfigError("config.yaml doit contenir des réglages de la forme 'nom: valeur'")
    return config


def save_config(config: dict, path: str | None = None):
    """Enregistre la configuration (les commentaires du fichier ne sont pas conservés)."""
    text = yaml.safe_dump(config, default_flow_style=False, allow_unicode=True, sort_keys=False)
    atomic_write(path or CONFIG_PATH, text)


def atomic_write(path: str, text: str):
    """Écrit un fichier d'un seul coup : une coupure en pleine écriture ne l'abîme pas."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp_path, path)


def parse_accounts(config: dict) -> list[dict]:
    """Retourne les comptes utilisables (ancien format 'pseudo' ou nouvelle liste 'accounts')."""
    raw = config.get("accounts")
    if not isinstance(raw, list) or not raw:
        raw = [{"pseudo": config.get("pseudo"), "proxy": None}]

    accounts = []
    for acc in raw:
        if not isinstance(acc, dict) or acc.get("pseudo") is None:
            continue
        # Un pseudo fait de chiffres est lu comme un nombre par YAML
        pseudo = str(acc["pseudo"]).strip()
        if not pseudo or pseudo == PLACEHOLDER_PSEUDO:
            continue
        accounts.append({**acc, "pseudo": pseudo})
    return accounts


def get_log_path(config: dict) -> str:
    """Chemin complet du fichier de logs, quel que soit le dossier de lancement."""
    return os.path.join(BASE_DIR, config.get("log_file") or DEFAULT_LOG_FILE)


def to_int(value, default: int, minimum: int = 0) -> int:
    """Convertit une valeur de configuration en entier, avec un minimum."""
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default
