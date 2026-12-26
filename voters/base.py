import logging
import os
import time
from abc import ABC, abstractmethod
from datetime import datetime

from browser import human_delay
from config import BASE_DIR

logger = logging.getLogger("auto-voter")

SURVIVALWORLD_VOTE_URL = "https://survivalworld.fr/vote"

# Captures d'écran du dernier échec de chaque site
CAPTURES_DIR = os.path.join(BASE_DIR, "logs")

# Attente de la confirmation : d'abord onglet externe ouvert, puis une fois refermé
CONFIRMATION_OPEN_MS = 20000
CONFIRMATION_CLOSED_MS = 15000

# Page d'attente Cloudflare, ou captcha visible dans la page de vote
_ANTI_BOT_JS = """() => {
    if (document.querySelector('[name="cf-turnstile-response"]')) { return true; }
    if (window._cf_chl_opt || /^(just a moment|un instant)/i.test(document.title)) { return true; }
    const captchas = '.cf-turnstile, .g-recaptcha, .h-captcha, iframe[src*="challenges.cloudflare.com"], '
        + 'iframe[src*="recaptcha"][src*="anchor"], iframe[src*="hcaptcha.com"]';
    return [...document.querySelectorAll(captchas)].some(e => e.getClientRects().length > 0);
}"""


class VoteError(Exception):
    """Le vote n'a pas pu aboutir, pour une raison connue."""


class BaseVoter(ABC):
    """Classe abstraite pour les voters. Passe par survivalworld.fr/vote."""

    def __init__(self, name: str, pseudo: str, link_pattern: str,
                 interval_minutes: int, random_delay_max: int):
        self.name = name
        self.pseudo = pseudo
        self.link_pattern = link_pattern  # Pattern pour trouver le lien de vote sur survivalworld.fr
        self.interval_minutes = interval_minutes
        self.random_delay_max = random_delay_max
        self.last_vote_time: datetime | None = None  # Dernier vote réussi
        self.vote_count: int = 0
        self.consecutive_failures: int = 0
        self.next_vote_available: datetime | None = None
        self.last_error: str | None = None
        # Tenus par le scheduler, pour l'affichage
        self.next_run: datetime | None = None
        self.voting: bool = False
        # Le dernier essai est tombé sur un captcha
        self.needs_human: bool = False
        # Multiplicateur de timeouts (2.0 pour les comptes via proxy)
        self.timeout_factor: float = 1.0

    @property
    def log_prefix(self) -> str:
        """Préfixe pour les logs : [pseudo][site]."""
        return f"[{self.pseudo}][{self.name}]"

    @property
    def status(self) -> str:
        """État affiché dans l'interface : voting, blocked, error, cooldown, ok ou waiting."""
        if self.voting:
            return "voting"
        if self.blocked:
            return "blocked"
        if self.last_error:
            return "error"
        if self.next_vote_available and self.next_vote_available > datetime.now():
            return "cooldown"
        if self.vote_count > 0:
            return "ok"
        return "waiting"

    @property
    def blocked(self) -> bool:
        """Captcha sur un site où aucun vote n'a réussi depuis le démarrage : inutile d'insister.

        Si un vote y a déjà réussi, le captcha est sans doute passager.
        """
        return self.needs_human and self.vote_count == 0

    # Sous-classes peuvent mettre quick_close = True si charger la page externe suffit pour voter
    quick_close = False

    async def _handle_cookie_consent(self, page) -> bool:
        """Gère la popup de consentement cookies (CMP) si elle apparaît.

        Essaie plusieurs sélecteurs courants pour les CMP (Quantcast, Didomi, etc.)
        ainsi que les boutons directs sur la page et dans les iframes.
        Retourne True si une popup a été trouvée et acceptée.
        """
        # Sélecteurs pour le bouton "Autoriser" / "Accepter" sur la page principale
        main_page_selectors = [
            "button:has-text('Autoriser')",
            "a:has-text('Autoriser')",
            "button:has-text('Accepter')",
            "button:has-text('Tout accepter')",
            "button:has-text('Accept all')",
            "button:has-text('Consent')",
            # CMP Didomi
            "#didomi-notice-agree-button",
            # CMP Quantcast / autres
            "button.css-47sehv",  # Quantcast "Autoriser" button
            "[aria-label='Autoriser']",
            "[aria-label='Accepter']",
        ]

        # 1. Essayer les boutons sur la page principale
        for selector in main_page_selectors:
            try:
                btn = page.locator(selector).first
                if await btn.is_visible():
                    await human_delay(0.2, 0.5)
                    await btn.click()
                    logger.debug("%s Popup cookies acceptée via: %s", self.log_prefix, selector)
                    await human_delay(0.3, 0.5)
                    return True
            except Exception:
                continue

        # 2. Essayer dans les iframes (les CMP utilisent souvent un iframe)
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            for selector in main_page_selectors:
                try:
                    btn = frame.locator(selector).first
                    if await btn.is_visible():
                        await human_delay(0.2, 0.5)
                        await btn.click()
                        logger.debug(
                            "%s Popup cookies acceptée dans iframe via: %s",
                            self.log_prefix, selector,
                        )
                        await human_delay(0.3, 0.5)
                        return True
                except Exception:
                    continue

        return False

    async def vote(self, page) -> bool:
        """Effectue le vote en passant par survivalworld.fr/vote."""
        self.next_vote_available = None
        self.needs_human = False
        try:
            await self._open_vote_page(page)
            vote_link = await self._find_vote_link(page)

            force_click = False
            if await vote_link.evaluate("el => el.classList.contains('disabled')"):
                enabled_link = await self._wait_for_enabled_link(page)
                if enabled_link:
                    vote_link = enabled_link
                else:
                    available_at = await self._read_cooldown_end(vote_link)
                    if available_at:
                        self.record_cooldown(available_at)
                        return False
                    # data-vote-time absent ou expiré — tenter un clic forcé
                    logger.warning(
                        "%s Bouton marqué désactivé, tentative de clic forcé",
                        self.log_prefix,
                    )
                    force_click = True

            # Cliquer sur le lien de vote (ouvre un nouvel onglet)
            async with page.context.expect_page() as new_page_info:
                await vote_link.click(force=force_click)
            new_page = await new_page_info.value
            await new_page.wait_for_load_state("domcontentloaded")

            if self.quick_close:
                # Garder l'onglet ouvert : le vote peut n'être compté qu'après les scripts de la page.
                # NE PAS actualiser survivalworld.fr, sinon le vote n'est pas pris en compte.
                logger.debug("%s Page externe chargée, attente de la confirmation", self.log_prefix)
                if not await self._close_confirmation(page, CONFIRMATION_OPEN_MS):
                    problem = await self._diagnose(page, new_page)
                    await new_page.close()
                    if not await self._close_confirmation(page, CONFIRMATION_CLOSED_MS):
                        raise VoteError(problem or "Pas de confirmation du vote sur survivalworld.fr")
            else:
                await human_delay(0.3, 0.6)
                logger.debug("%s Gestion du vote sur le site externe...", self.log_prefix)
                success = await self._handle_external_vote(new_page)
                problem = None
                if not success and not self.next_vote_available:
                    problem = await self._diagnose(page, new_page)
                if not new_page.is_closed():
                    await new_page.close()
                # Sans réponse claire du site externe, seule la popup de survivalworld.fr fait foi
                unsure = not success and not problem and not self.next_vote_available
                confirmed = await self._close_confirmation(page, CONFIRMATION_CLOSED_MS if unsure else 5000)
                if not success and not (unsure and confirmed):
                    if self.next_vote_available:
                        return False  # Cooldown annoncé par le site externe
                    raise VoteError(problem or "Échec du vote sur le site externe")
                if not confirmed:
                    logger.warning(
                        "%s Vote envoyé, mais survivalworld.fr ne l'a pas confirmé : vérifie en jeu",
                        self.log_prefix,
                    )

            self.record_success()
            return True

        except Exception as e:
            self.record_failure(str(e))
            return False
        finally:
            await self._close_other_pages(page)

    async def _open_vote_page(self, page):
        """Ouvre survivalworld.fr/vote, accepte les cookies et saisit le pseudo."""
        logger.debug("%s Navigation vers %s", self.log_prefix, SURVIVALWORLD_VOTE_URL)
        await page.goto(SURVIVALWORLD_VOTE_URL, wait_until="domcontentloaded")
        await human_delay(0.3, 0.8)

        # Attendre un peu que le CMP se charge (ils sont souvent asynchrones)
        await page.wait_for_timeout(int(1500 * self.timeout_factor))
        if not await self._handle_cookie_consent(page):
            logger.debug("%s Pas de popup de cookies détectée", self.log_prefix)

        # Entrer le pseudo si le champ est visible (pas connecté)
        try:
            pseudo_input = page.locator("input[type='text']").first
            if await pseudo_input.is_visible():
                await pseudo_input.click()
                await pseudo_input.fill(self.pseudo)
                await human_delay(0.2, 0.4)

                continuer_btn = page.locator(
                    "button:has-text('Continuer'), "
                    "input[type='submit'][value*='ontinuer'], "
                    "a:has-text('Continuer')"
                ).first
                await continuer_btn.click()
                logger.debug("%s Pseudo '%s' saisi et Continuer cliqué", self.log_prefix, self.pseudo)
                await human_delay(0.5, 1.0)

                # La popup cookies peut apparaître après le clic sur Continuer
                await self._handle_cookie_consent(page)
            else:
                logger.debug("%s Champ pseudo non visible, session active", self.log_prefix)
        except Exception as e:
            logger.debug("%s Saisie du pseudo impossible, session peut-être active: %s", self.log_prefix, e)

        await page.wait_for_load_state("domcontentloaded")
        await human_delay(0.3, 0.6)

    async def _find_vote_link(self, page):
        """Trouve le lien de vote correspondant par pattern d'URL."""
        vote_link = page.locator(f"a[href*='{self.link_pattern}']").first
        try:
            await vote_link.wait_for(state="visible", timeout=int(10000 * self.timeout_factor))
        except Exception:
            raise VoteError(f"Lien de vote introuvable (pattern: {self.link_pattern})") from None
        logger.debug("%s Lien de vote trouvé, vérification du cooldown...", self.log_prefix)
        await human_delay(0.3, 0.6)
        return vote_link

    async def _wait_for_enabled_link(self, page):
        """Attend que le JS active le bouton (le cooldown peut expirer pendant le chargement)."""
        enabled_link = page.locator(f"a[href*='{self.link_pattern}']:not(.disabled)").first
        try:
            await enabled_link.wait_for(state="visible", timeout=int(10000 * self.timeout_factor))
        except Exception:
            return None
        logger.debug("%s Bouton de vote activé après attente", self.log_prefix)
        return enabled_link

    @staticmethod
    async def _read_cooldown_end(vote_link) -> datetime | None:
        """Lit la fin du cooldown dans data-vote-time (None si absente ou déjà passée)."""
        try:
            vote_time_ms = int(await vote_link.get_attribute("data-vote-time") or "")
        except ValueError:
            return None
        if vote_time_ms <= time.time() * 1000:
            return None
        return datetime.fromtimestamp(vote_time_ms / 1000)

    async def _close_confirmation(self, page, timeout_ms: int) -> bool:
        """Attend et ferme la popup de confirmation de survivalworld.fr. False si elle ne vient pas."""
        try:
            fermer_btn = page.locator("button:has-text('Fermer'), a:has-text('Fermer')").first
            await fermer_btn.wait_for(state="visible", timeout=int(timeout_ms * self.timeout_factor))
            await human_delay(0.3, 0.6)
            await fermer_btn.click()
            logger.debug("%s Popup de confirmation fermée", self.log_prefix)
            return True
        except Exception:
            logger.debug("%s Pas de popup de confirmation détectée", self.log_prefix)
            return False

    @staticmethod
    async def _has_anti_bot(page) -> bool:
        """True si la page affiche un captcha ou une vérification Cloudflare."""
        # Le cadre Cloudflare est souvent caché aux scripts de la page, mais visible ici
        if any("challenges.cloudflare.com" in frame.url for frame in page.frames):
            return True
        return await page.evaluate(_ANTI_BOT_JS)

    async def _diagnose(self, page, external_page) -> str | None:
        """Enregistre ce qu'affichent les deux pages. Retourne la cause de l'échec si elle est connue."""
        for label, tab in (("survivalworld", page), ("site_externe", external_page)):
            path = os.path.join(CAPTURES_DIR, f"echec_{self.name}_{label}.png")
            try:
                os.makedirs(CAPTURES_DIR, exist_ok=True)
                await tab.screenshot(path=path, timeout=5000)
            except Exception as e:
                logger.debug("%s Capture d'écran impossible: %s", self.log_prefix, e)

        try:
            title = await external_page.title()
            anti_bot = await self._has_anti_bot(external_page)
        except Exception as e:
            logger.debug("%s Page externe illisible: %s", self.log_prefix, e)
            return None
        logger.warning(
            "%s Pas de confirmation. Page externe : « %s ». Captures : logs/echec_%s_*.png",
            self.log_prefix, title, self.name,
        )
        if anti_bot:
            self.needs_human = True
            return "Vérification anti-robot : vote automatique impossible"
        return None

    @staticmethod
    async def _close_other_pages(page):
        """Ferme les onglets ouverts pendant le vote, même après une erreur."""
        for other in page.context.pages:
            if other is not page:
                try:
                    await other.close()
                except Exception:
                    pass

    @abstractmethod
    async def _handle_external_vote(self, page) -> bool:
        """Gère le vote sur le site externe (nouvel onglet). Retourne True si succès.

        Si le site annonce un temps d'attente, appeler record_cooldown() et retourner False.
        """
        pass

    def record_success(self):
        """Enregistre un vote réussi."""
        self.vote_count += 1
        self.needs_human = False
        self.consecutive_failures = 0
        self.last_vote_time = datetime.now()
        self.last_error = None
        logger.info(
            "%s Vote #%d réussi",
            self.log_prefix, self.vote_count,
        )

    def record_cooldown(self, available_at: datetime):
        """Enregistre un cooldown : comportement normal, pas un échec."""
        self.next_vote_available = available_at
        self.consecutive_failures = 0
        self.last_error = None
        remaining_min = (available_at - datetime.now()).total_seconds() / 60
        logger.info(
            "%s Vote en cooldown, disponible dans %.0f min (à %s)",
            self.log_prefix, remaining_min, available_at.strftime("%H:%M"),
        )

    def record_failure(self, error: str):
        """Enregistre un échec de vote."""
        self.consecutive_failures += 1
        self.next_vote_available = None
        self.last_error = error
        if self.consecutive_failures >= 3:
            logger.warning(
                "%s %d échecs consécutifs ! Dernière erreur: %s",
                self.log_prefix, self.consecutive_failures, error,
            )
        else:
            logger.error(
                "%s Échec du vote (%s)",
                self.log_prefix, error,
            )
