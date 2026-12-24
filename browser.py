import asyncio
import logging
import os
import random

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

logger = logging.getLogger("auto-voter")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)


def _find_chromium_executable() -> str | None:
    """Cherche une version de Chromium déjà téléchargée par Playwright (la plus récente)."""
    cache_dirs = [
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""),
        os.path.expanduser("~/.cache/ms-playwright"),  # Linux
        os.path.expanduser("~/AppData/Local/ms-playwright"),  # Windows
    ]
    executables = ("chrome-linux64/chrome", "chrome-linux/chrome",
                   "chrome-win64/chrome.exe", "chrome-win/chrome.exe")
    for cache_dir in cache_dirs:
        if not os.path.isdir(cache_dir):
            continue
        versions = [d.removeprefix("chromium-") for d in os.listdir(cache_dir)
                    if d.startswith("chromium-")]
        for version in sorted((v for v in versions if v.isdigit()), key=int, reverse=True):
            for executable in executables:
                exe = os.path.join(cache_dir, f"chromium-{version}", *executable.split("/"))
                if os.path.isfile(exe):
                    return exe
    return None


def compute_proxy_timeouts(latency_ms: float) -> tuple[int, float]:
    """Calcule les timeouts adaptatifs basés sur la latence mesurée du proxy.

    La latence mesurée correspond à un aller-retour complet (connexion + fetch).
    Une page réelle nécessite plusieurs aller-retours (HTML, CSS, JS, etc.)
    donc on multiplie par un facteur pour couvrir le chargement complet.

    Returns:
        (navigation_timeout_ms, timeout_factor)
    """
    if latency_ms <= 0:
        # Pas de mesure disponible : valeurs par défaut pour proxy
        return 30_000, 2.0
    # Navigation timeout : latence × 6 (couvre multi-requêtes + parsing)
    # Min 30s, max 120s
    nav_timeout = min(120_000, max(30_000, int(latency_ms * 6)))
    # Facteur multiplicateur pour les attentes d'éléments (waits internes)
    # Min 2.0, max 5.0
    factor = min(5.0, max(2.0, latency_ms / 3000))
    return nav_timeout, factor


class BrowserManager:
    """Gère une instance unique du navigateur Playwright avec plusieurs contextes (un par compte)."""

    def __init__(self, headless: bool = True, slow_mo: int = 0):
        self.headless = headless
        self.slow_mo = slow_mo
        self._playwright = None
        self._browser: Browser | None = None
        self._contexts: dict[str, BrowserContext] = {}  # pseudo -> context
        self._proxy_pseudos: set[str] = set()  # pseudos utilisant un proxy
        self._proxy_latencies: dict[str, float] = {}  # pseudo -> latency_ms

    async def start(self):
        """Lance le navigateur Chromium."""
        logger.info("Lancement du navigateur Chromium (headless=%s)", self.headless)
        self._playwright = await async_playwright().start()

        launch_kwargs = {
            "headless": self.headless,
            "slow_mo": self.slow_mo,
        }
        # Utiliser un exécutable Chromium déjà installé si la version par défaut est absente
        if not os.path.isfile(self._playwright.chromium.executable_path):
            exe = _find_chromium_executable()
            if exe:
                launch_kwargs["executable_path"] = exe
                logger.debug("Utilisation de Chromium: %s", exe)

        self._browser = await self._playwright.chromium.launch(**launch_kwargs)
        logger.debug("Navigateur lancé avec succès")

    async def create_context(self, pseudo: str, proxy: str | None = None,
                             latency_ms: float = 0) -> BrowserContext:
        """Crée un contexte navigateur isolé pour un compte, avec proxy optionnel.

        Args:
            latency_ms: Latence mesurée du proxy en ms. Utilisée pour calculer
                        des timeouts adaptatifs (plus le proxy est lent, plus on attend).
        """
        if not self._browser:
            await self.start()

        context_kwargs = {
            "user_agent": USER_AGENT,
            "viewport": {"width": 1920, "height": 1080},
            "locale": "fr-FR",
        }

        if proxy:
            context_kwargs["proxy"] = _parse_proxy(proxy)
            self._proxy_pseudos.add(pseudo)
            if latency_ms > 0:
                self._proxy_latencies[pseudo] = latency_ms
            nav_timeout, _ = compute_proxy_timeouts(
                self._proxy_latencies.get(pseudo, 0)
            )
            logger.info(
                "[%s] Contexte créé avec proxy: %s (timeout adapté: %ds pour ~%.0fms de latence)",
                pseudo, mask_proxy(proxy), nav_timeout // 1000,
                self._proxy_latencies.get(pseudo, 0),
            )
        else:
            self._proxy_pseudos.discard(pseudo)
            self._proxy_latencies.pop(pseudo, None)
            nav_timeout = 15000
            logger.info("[%s] Contexte créé sans proxy (IP locale)", pseudo)

        context = await self._browser.new_context(**context_kwargs)
        context.set_default_timeout(nav_timeout)
        context.set_default_navigation_timeout(nav_timeout)

        self._contexts[pseudo] = context
        return context

    async def new_page(self, pseudo: str) -> Page:
        """Ouvre un nouvel onglet dans le contexte du compte donné."""
        context = self._contexts.get(pseudo)
        if not context:
            raise RuntimeError(f"Aucun contexte navigateur pour le pseudo '{pseudo}'")
        return await context.new_page()

    async def check_ip(self, pseudo: str) -> str | None:
        """Vérifie l'IP visible du contexte d'un compte via ipify.

        Retourne l'IP en texte ou None en cas d'erreur.
        """
        page = None
        try:
            page = await self.new_page(pseudo)
            if pseudo in self._proxy_pseudos:
                ip_timeout, _ = compute_proxy_timeouts(
                    self._proxy_latencies.get(pseudo, 0)
                )
            else:
                ip_timeout = 15000
            await page.goto(
                "https://api.ipify.org",
                wait_until="domcontentloaded",
                timeout=ip_timeout,
            )
            ip_text = (await page.inner_text("body")).strip()
            return ip_text
        except Exception as e:
            logger.debug("[%s] Impossible de vérifier l'IP: %s", pseudo, e)
            return None
        finally:
            if page and not page.is_closed():
                try:
                    await page.close()
                except Exception:
                    pass

    async def close(self):
        """Ferme le navigateur proprement."""
        logger.info("Fermeture du navigateur")
        for context in self._contexts.values():
            try:
                await context.close()
            except Exception:
                pass
        self._contexts.clear()
        # Un navigateur planté peut refuser de se fermer : continuer quand même
        if self._browser:
            try:
                await self._browser.close()
            except Exception as e:
                logger.debug("Fermeture du navigateur: %s", e)
            self._browser = None
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception as e:
                logger.debug("Arrêt de Playwright: %s", e)
            self._playwright = None

    async def restart(self):
        """Redémarre le navigateur en cas de crash."""
        logger.warning("Redémarrage du navigateur...")
        await self.close()
        await self.start()
        # Note : les contextes doivent être recréés par l'appelant

    async def restart_context(self, pseudo: str, proxy: str | None = None,
                              latency_ms: float = 0):
        """Recrée le contexte d'un compte après un crash."""
        old_ctx = self._contexts.pop(pseudo, None)
        if old_ctx:
            try:
                await old_ctx.close()
            except Exception:
                pass
        await self.create_context(pseudo, proxy, latency_ms=latency_ms)

    @property
    def is_running(self) -> bool:
        return self._browser is not None and self._browser.is_connected()


def _split_proxy(proxy_str: str) -> tuple[str, str, str]:
    """Découpe scheme://user:pass@host:port en (scheme, "user:pass" ou "", host:port).

    Le dernier @ sépare les identifiants de l'hôte : un mot de passe peut en contenir un.
    """
    scheme, sep, rest = proxy_str.partition("://")
    if not sep:
        scheme, rest = "", proxy_str
    auth, _, host = rest.rpartition("@")
    return scheme, auth, host


def _parse_proxy(proxy_str: str) -> dict:
    """Parse une chaîne proxy en dict Playwright.

    Formats supportés :
      - http://ip:port
      - http://user:pass@ip:port
      - socks5://ip:port
      - socks5://user:pass@ip:port
    """
    scheme, auth, host = _split_proxy(proxy_str)
    if not auth:
        return {"server": proxy_str}
    result = {"server": f"{scheme}://{host}" if scheme else host}
    user, sep, password = auth.partition(":")
    result["username"] = user
    if sep:
        result["password"] = password
    return result


def mask_proxy(proxy_str: str) -> str:
    """Masque le mot de passe dans une chaîne proxy, pour les logs et l'interface."""
    scheme, auth, host = _split_proxy(proxy_str)
    if not auth:
        return proxy_str
    prefix = f"{scheme}://" if scheme else ""
    return f"{prefix}{auth.partition(':')[0]}:***@{host}"


async def human_delay(min_sec: float = 1.0, max_sec: float = 3.0):
    """Attend un délai aléatoire pour simuler un comportement humain."""
    delay = random.uniform(min_sec, max_sec)
    logger.debug("Délai humain: %.1fs", delay)
    await asyncio.sleep(delay)
