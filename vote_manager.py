"""Pont entre Flask et le système de vote async.

Gère le cycle de vie du voting (start/stop) dans un thread en arrière-plan
et expose l'état en temps réel pour l'interface web.
"""

import asyncio
import logging
import threading
from datetime import datetime

from browser import BrowserManager, mask_proxy
from config import get_log_path, load_config, parse_accounts
from logger_setup import setup_logger
from proxy_manager import assign_auto_proxies, get_local_ip
from scheduler import AccountVoters, VoteScheduler
from stats import VoteStats
from voters import build_voters

logger = logging.getLogger("auto-voter")

# Temps laissé au navigateur pour se fermer proprement
STOP_TIMEOUT = 15


class VoteManager:
    """Gère le processus de vote en arrière-plan, expose l'état pour Flask."""

    def __init__(self, stats: VoteStats | None = None):
        self.stats = stats or VoteStats()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._stopping = False
        self._account_groups: list[AccountVoters] = []
        self._start_time: datetime | None = None
        self._error: str | None = None

    @property
    def is_running(self) -> bool:
        """Vrai dès le clic sur Démarrer, jusqu'à la fermeture complète du navigateur."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def state(self) -> str:
        """stopped, starting (recherche des proxies, lancement de Chromium), running ou stopping."""
        if not self.is_running:
            return "stopped"
        if self._stopping:
            return "stopping"
        return "running" if self._start_time else "starting"

    def get_status(self) -> dict:
        """Retourne l'état complet pour le dashboard."""
        accounts_status = []
        for ag in self._account_groups:
            for voter in ag.voters:
                last_error = voter.last_error
                accounts_status.append({
                    "pseudo": ag.pseudo,
                    "proxy": mask_proxy(ag.proxy) if ag.proxy else None,
                    "is_auto_proxy": ag.is_auto_proxy,
                    "site": voter.name,
                    "status": voter.status,
                    "vote_count": voter.vote_count,
                    "votes_today": self.stats.today(ag.pseudo, voter.name),
                    "votes_total": self.stats.total(ag.pseudo, voter.name),
                    "consecutive_failures": voter.consecutive_failures,
                    "last_vote_time": _format_time(voter.last_vote_time, "%H:%M:%S"),
                    # Les erreurs de Playwright font plusieurs lignes, la première suffit
                    "last_error": last_error.splitlines()[0] if last_error else None,
                    "next_vote_available": _format_time(voter.next_vote_available, "%H:%M"),
                    "next_run": _format_time(voter.next_run, "%H:%M"),
                    "next_run_ms": int(voter.next_run.timestamp() * 1000) if voter.next_run else None,
                })

        return {
            "running": self.is_running,
            "state": self.state,
            "error": self._error,
            "start_time": _format_time(self._start_time, "%d/%m %H:%M"),
            "votes_session": sum(entry["vote_count"] for entry in accounts_status),
            "votes_today": sum(entry["votes_today"] for entry in accounts_status),
            "votes_total": sum(entry["votes_total"] for entry in accounts_status),
            "total_failures": sum(entry["consecutive_failures"] for entry in accounts_status),
            "accounts": accounts_status,
            "num_accounts": len(self._account_groups),
        }

    def start(self) -> bool:
        """Démarre le voting en arrière-plan. False s'il tourne déjà."""
        with self._lock:
            if self.is_running:
                return False
            self._error = None
            self._stopping = False
            self._start_time = None
            self._account_groups = []
            self._loop = asyncio.new_event_loop()
            self._stop_event = asyncio.Event()
            self._thread = threading.Thread(target=self._run_voting_loop, daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        """Arrête le voting. False si le navigateur met trop de temps à se fermer."""
        with self._lock:
            if not self.is_running:
                return True
            self._stopping = True
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except RuntimeError:
                pass  # La boucle vient de se terminer d'elle-même
            self._thread.join(timeout=STOP_TIMEOUT)
            return not self._thread.is_alive()

    def _run_voting_loop(self):
        """Exécute la boucle de vote dans un thread dédié."""
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._run_until_stopped())
        except Exception as e:
            logger.error("Erreur dans le thread de voting: %s", e)
            self._error = str(e).strip() or type(e).__name__
        finally:
            self._account_groups = []
            self._start_time = None
            self._loop.close()

    async def _run_until_stopped(self):
        """Vote jusqu'à la demande d'arrêt, même si elle arrive pendant le démarrage."""
        voting = asyncio.create_task(self._async_voting())
        stop = asyncio.create_task(self._stop_event.wait())
        await asyncio.wait({voting, stop}, return_when=asyncio.FIRST_COMPLETED)
        stop.cancel()
        if not voting.done():
            logger.info("Arrêt du voting...")
            voting.cancel()
        try:
            await voting
        except asyncio.CancelledError:
            logger.info("Voting arrêté proprement")

    async def _async_voting(self):
        """Coeur async du voting."""
        config = load_config()
        setup_logger(
            log_level=config.get("log_level", "INFO"),
            log_file=get_log_path(config),
        )

        accounts = parse_accounts(config)
        if not accounts:
            raise RuntimeError("Aucun compte valide : ajoutez votre pseudo dans l'onglet Comptes.")

        sites_config = config.get("sites") or {}

        # Détecter l'IP locale
        await get_local_ip()

        # Résoudre les proxies auto
        if any(acc.get("proxy") == "auto" for acc in accounts):
            logger.info("Recherche de proxies automatiques (ProxyScrape)...")
            accounts = await assign_auto_proxies(accounts)

        # Construire les groupes
        account_groups = []
        for acc in accounts:
            pseudo = acc["pseudo"]
            proxy = acc.get("proxy")
            voters = build_voters(pseudo, sites_config, proxy=proxy)
            if proxy:
                for v in voters:
                    v.timeout_factor = 2.0
            if voters:
                account_groups.append(AccountVoters(
                    pseudo=pseudo, proxy=proxy, voters=voters,
                    is_auto_proxy=bool(acc.get("_proxy_auto")),
                ))

        if not account_groups:
            raise RuntimeError("Aucun site de vote actif : activez-en un dans l'onglet Configuration.")

        browser = BrowserManager(
            headless=config.get("headless", True), slow_mo=config.get("slow_mo", 0),
        )
        scheduler = VoteScheduler(browser, account_groups, stats=self.stats)
        try:
            try:
                await browser.start()
            except Exception as e:
                raise RuntimeError(
                    "Chromium ne démarre pas. S'il n'est pas installé, lancez "
                    f"« playwright install chromium ». Détail : {str(e).strip().splitlines()[0]}"
                ) from e
            for ag in account_groups:
                await browser.create_context(ag.pseudo, ag.proxy)

            logger.info(
                "Voting démarré: %d compte(s), %d tâche(s)",
                len(account_groups),
                sum(len(ag.voters) for ag in account_groups),
            )
            self._account_groups = account_groups
            self._start_time = datetime.now()
            await scheduler.start()
            if all(voter.blocked for ag in account_groups for voter in ag.voters):
                raise RuntimeError("Tous les sites actifs demandent un captcha : aucun vote automatique possible.")
            raise RuntimeError("Les boucles de vote se sont arrêtées, voir les logs.")
        finally:
            await scheduler.stop()
            await browser.close()


def _format_time(moment: datetime | None, fmt: str) -> str | None:
    return moment.strftime(fmt) if moment else None
