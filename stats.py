"""Compteurs de votes conservés d'un lancement à l'autre (data/votes.json)."""

import json
import logging
import os
import threading
from datetime import datetime, timedelta

from config import BASE_DIR, atomic_write

logger = logging.getLogger("auto-voter")

STATS_PATH = os.path.join(BASE_DIR, "data", "votes.json")
# Nombre de jours de détail gardés (le total, lui, n'est jamais remis à zéro)
DAYS_KEPT = 30


class VoteStats:
    """Compte les votes réussis par pseudo, par site et par jour."""

    def __init__(self, path: str | None = None):
        self.path = path or STATS_PATH
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("contenu inattendu")
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            backup = f"{self.path}.illisible"
            logger.warning("Compteurs de votes illisibles (%s), copie gardée dans %s", e, backup)
            try:
                os.replace(self.path, backup)
            except OSError:
                pass
            return {}

    def record_vote(self, pseudo: str, site: str, when: datetime | None = None):
        """Ajoute un vote réussi et enregistre le fichier."""
        when = when or datetime.now()
        with self._lock:
            entry = self._data.setdefault(pseudo, {}).setdefault(site, {})
            entry["total"] = entry.get("total", 0) + 1
            entry["last_vote"] = when.isoformat(timespec="seconds")
            days = entry.setdefault("days", {})
            day = when.date().isoformat()
            days[day] = days.get(day, 0) + 1
            oldest = (when.date() - timedelta(days=DAYS_KEPT - 1)).isoformat()
            entry["days"] = {d: n for d, n in days.items() if d >= oldest}
            try:
                atomic_write(self.path, json.dumps(self._data, ensure_ascii=False, indent=2))
            except OSError as e:
                logger.warning("Compteurs de votes non enregistrés : %s", e)

    def total(self, pseudo: str, site: str) -> int:
        """Nombre de votes réussis depuis le début."""
        with self._lock:
            return self._data.get(pseudo, {}).get(site, {}).get("total", 0)

    def today(self, pseudo: str, site: str) -> int:
        """Nombre de votes réussis aujourd'hui."""
        day = datetime.now().date().isoformat()
        with self._lock:
            return self._data.get(pseudo, {}).get(site, {}).get("days", {}).get(day, 0)
