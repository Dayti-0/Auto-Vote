import logging
from typing import NamedTuple

from config import to_int
from voters.base import BaseVoter
from voters.serveur_minecraft import ServeurMinecraftVoter
from voters.serveur_minecraft_vote import ServeurMinecraftVoteVoter
from voters.serveur_prive import ServeurPriveVoter

logger = logging.getLogger("auto-voter")


class Site(NamedTuple):
    """Un site de vote et ses réglages par défaut."""

    key: str  # Nom de la section dans config.yaml
    label: str
    voter_class: type[BaseVoter]
    interval_minutes: int
    description: str
    works_with_proxy: bool = True


SITES = (
    Site("serveur_minecraft_vote", "serveur-minecraft-vote.fr", ServeurMinecraftVoteVoter, 90,
         "Nécessite un clic sur le bouton « Voter »", works_with_proxy=False),
    Site("serveur_prive", "serveur-prive.net", ServeurPriveVoter, 90,
         "Vote comptabilisé au chargement de la page"),
    Site("serveur_minecraft", "serveur-minecraft.com", ServeurMinecraftVoter, 180,
         "Vote comptabilisé au chargement de la page"),
)

DEFAULT_RANDOM_DELAY_MAX = 5


def site_settings(sites_config: dict | None, site: Site) -> dict:
    """Réglages d'un site, complétés par les valeurs par défaut."""
    raw = (sites_config or {}).get(site.key) or {}
    return {
        "enabled": bool(raw.get("enabled", True)),
        "interval_minutes": to_int(raw.get("interval_minutes"), site.interval_minutes, minimum=1),
        "random_delay_max": to_int(raw.get("random_delay_max"), DEFAULT_RANDOM_DELAY_MAX),
    }


def build_voters(pseudo: str, sites_config: dict | None, proxy: str | None = None) -> list[BaseVoter]:
    """Crée les voters d'un pseudo selon la configuration.

    Args:
        proxy: Si défini, serveur-minecraft-vote.fr est ignoré (incompatible avec les proxies).
    """
    voters = []
    for site in SITES:
        settings = site_settings(sites_config, site)
        if not settings["enabled"]:
            continue
        if proxy and not site.works_with_proxy:
            logger.info("[%s] %s ignoré (incompatible avec proxy)", pseudo, site.label)
            continue
        voters.append(site.voter_class(
            pseudo=pseudo,
            interval_minutes=settings["interval_minutes"],
            random_delay_max=settings["random_delay_max"],
        ))
    return voters


__all__ = [
    "SITES",
    "Site",
    "build_voters",
    "site_settings",
    "ServeurMinecraftVoteVoter",
    "ServeurPriveVoter",
    "ServeurMinecraftVoter",
]
