import asyncio
import signal
import sys

from browser import BrowserManager, compute_proxy_timeouts, mask_proxy
from config import ConfigError, get_log_path, load_config, parse_accounts
from logger_setup import setup_logger
from proxy_manager import assign_auto_proxies, get_local_ip
from scheduler import VoteScheduler, AccountVoters
from stats import VoteStats
from voters import SITES, build_voters, site_settings


def print_banner(accounts: list[dict], headless: bool, sites_config: dict,
                 local_ip: str | None = None):
    """Affiche la bannière de démarrage."""
    mode = "headless" if headless else "visible"

    lines = [
        "",
        "══════════════════════════════════════════",
        "     Minecraft Auto-Voter v1.1",
        "     Serveur: SurvivalWorld",
        f"     Comptes: {len(accounts)}",
        "══════════════════════════════════════════",
    ]

    # Afficher les comptes
    lines.append("  Comptes actifs:")
    for acc in accounts:
        pseudo = acc["pseudo"]
        proxy = acc.get("proxy")
        if proxy == "auto":
            lines.append(f"  [OK] {pseudo} (proxy: auto - ProxyScrape)")
        elif proxy:
            proxy_display = mask_proxy(proxy)
            latency = acc.get("_proxy_latency")
            proxy_ip = acc.get("_proxy_ip")
            parts = [f"proxy: {proxy_display}"]
            if proxy_ip:
                parts.append(f"IP: {proxy_ip}")
            if latency:
                parts.append(f"~{latency:.0f}ms")
            lines.append(f"  [OK] {pseudo} ({', '.join(parts)})")
        else:
            if local_ip:
                lines.append(f"  [OK] {pseudo} (IP locale: {local_ip})")
            else:
                lines.append(f"  [OK] {pseudo} (IP locale)")

    lines.append("══════════════════════════════════════════")
    lines.append("  Sites actifs:")

    for site in SITES:
        settings = site_settings(sites_config, site)
        if settings["enabled"]:
            lines.append(f"  [OK] {site.label} ({settings['interval_minutes']}min)")
        else:
            lines.append(f"  [--] {site.label} (desactive)")

    lines.append("══════════════════════════════════════════")
    lines.append(f"  Mode: {mode}")
    lines.append("  Votes lances...")
    lines.append("══════════════════════════════════════════")
    lines.append("")

    print("\n".join(lines))


async def main():
    # Charger la config
    try:
        config = load_config()
    except ConfigError as e:
        print(f"ERREUR: {e}")
        sys.exit(1)

    accounts = parse_accounts(config)
    if not accounts:
        print("ERREUR: Remplacez 'CHANGE_ME' par votre pseudo Minecraft dans config.yaml")
        sys.exit(1)

    headless = config.get("headless", True)
    slow_mo = config.get("slow_mo", 0)
    sites_config = config.get("sites") or {}

    # Setup logging
    logger = setup_logger(
        log_level=config.get("log_level", "INFO"),
        log_file=get_log_path(config),
    )

    # Détecter l'IP locale (utile pour rejeter les proxies transparents)
    local_ip = await get_local_ip()

    # Résoudre les proxies automatiques (proxy: "auto")
    has_auto = any(acc.get("proxy") == "auto" for acc in accounts)
    if has_auto:
        print("Recherche de proxies automatiques (ProxyScrape)...")
        accounts = await assign_auto_proxies(accounts)

    # Bannière (après résolution des proxies pour afficher les IPs réelles)
    print_banner(accounts, headless, sites_config, local_ip=local_ip)

    # Construire les groupes de voters par compte
    account_groups = []
    for acc in accounts:
        pseudo = acc["pseudo"]
        proxy = acc.get("proxy")
        is_auto = bool(acc.get("_proxy_auto"))
        latency = acc.get("_proxy_latency", 0) or 0
        voters = build_voters(pseudo, sites_config, proxy=proxy)
        # Timeouts adaptatifs basés sur la latence mesurée du proxy
        if proxy:
            _, factor = compute_proxy_timeouts(latency)
            for v in voters:
                v.timeout_factor = factor
            logger.info(
                "[%s] timeout_factor=%.1f (latence proxy: %.0fms)",
                pseudo, factor, latency,
            )
        if voters:
            account_groups.append(AccountVoters(
                pseudo=pseudo, proxy=proxy, voters=voters,
                is_auto_proxy=is_auto, proxy_latency_ms=latency,
            ))

    if not account_groups:
        logger.error("Aucun site de vote actif ! Vérifiez config.yaml")
        sys.exit(1)

    total_voters = sum(len(ag.voters) for ag in account_groups)
    logger.info(
        "Démarrage avec %d compte(s) et %d tâche(s) de vote",
        len(account_groups), total_voters,
    )

    # Navigateur
    browser = BrowserManager(headless=headless, slow_mo=slow_mo)
    try:
        await browser.start()
    except Exception as e:
        logger.error("Chromium ne démarre pas : %s", e)
        logger.error("S'il n'est pas installé, lancez : playwright install chromium")
        await browser.close()
        sys.exit(1)

    # Créer un contexte isolé par compte (avec proxy si configuré)
    for ag in account_groups:
        await browser.create_context(
            ag.pseudo, ag.proxy, latency_ms=ag.proxy_latency_ms,
        )

    # Scheduler
    scheduler = VoteScheduler(browser, account_groups, stats=VoteStats())

    # Gestion CTRL+C (cross-platform)
    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def handle_signal():
        logger.info("Arrêt demandé (CTRL+C)...")
        shutdown_event.set()

    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, handle_signal)
    else:
        # Windows: add_signal_handler is not supported, use signal.signal instead
        def _win_handler(signum, frame):
            loop.call_soon_threadsafe(shutdown_event.set)
        signal.signal(signal.SIGINT, _win_handler)
        signal.signal(signal.SIGTERM, _win_handler)

    # Lancer le scheduler en parallèle avec l'attente du signal
    scheduler_task = asyncio.create_task(scheduler.start())
    shutdown_task = asyncio.create_task(shutdown_event.wait())

    # Le scheduler ne s'arrête de lui-même que sur erreur, ou si tous les sites demandent un captcha
    await asyncio.wait({scheduler_task, shutdown_task}, return_when=asyncio.FIRST_COMPLETED)
    if not shutdown_event.is_set():
        logger.error("Les boucles de vote se sont arrêtées")
    shutdown_task.cancel()

    # Nettoyage
    logger.info("Nettoyage en cours...")
    await scheduler.stop()
    await browser.close()
    logger.info("Programme terminé proprement.")


if __name__ == "__main__":
    asyncio.run(main())
