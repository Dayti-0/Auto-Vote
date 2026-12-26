"""Parcours de vote complets dans un vrai Chromium, face au faux site (aucun vrai vote)."""

import asyncio
import time
from datetime import datetime

import pytest

import voters.base
import voters.serveur_minecraft_vote
from browser import BrowserManager
from faux_site import FauxSite
from voters import ServeurMinecraftVoter, ServeurMinecraftVoteVoter, ServeurPriveVoter

# Chromium ouvre parfois une connexion d'avance vers l'adresse visitée, même quand la requête
# est interceptée : ce relais fermé l'empêche de joindre les vrais sites.
RELAIS_FERME = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def captures(monkeypatch, tmp_path):
    monkeypatch.setattr(voters.base, "CAPTURES_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def sans_pause(monkeypatch):
    async def pause_courte(*_args):
        await asyncio.sleep(0.01)

    monkeypatch.setattr(voters.base, "human_delay", pause_courte)
    monkeypatch.setattr(voters.serveur_minecraft_vote, "human_delay", pause_courte)


def voter_une_fois(voter, site: FauxSite):
    """Lance un vote sur le faux site. Retourne (succès, onglets restés ouverts)."""

    async def scenario():
        navigateur = BrowserManager(headless=True)
        try:
            await navigateur.start()
        except Exception as erreur:
            pytest.skip(f"Chromium indisponible : {erreur}")
        try:
            contexte = await navigateur.create_context(voter.pseudo, RELAIS_FERME)
            contexte.set_default_timeout(3000)
            contexte.set_default_navigation_timeout(3000)
            await site.brancher(contexte)
            page = await navigateur.new_page(voter.pseudo)
            succes = await voter.vote(page)
            return succes, [p for p in contexte.pages if p is not page]
        finally:
            await navigateur.close()

    voter.timeout_factor = 0.1
    return asyncio.run(scenario())


@pytest.mark.parametrize("classe", [ServeurPriveVoter, ServeurMinecraftVoter, ServeurMinecraftVoteVoter])
def test_vote_reussi(classe):
    site = FauxSite()
    voter = classe("Testeur")
    succes, onglets = voter_une_fois(voter, site)
    assert succes is True
    assert voter.vote_count == 1
    assert voter.last_error is None
    assert onglets == []
    assert len(site.visites) == 2


def test_cooldown_affiche_par_survivalworld():
    fin = int(time.time() * 1000) + 45 * 60 * 1000
    site = FauxSite(attributs=f'class="disabled" data-vote-time="{fin}"')
    voter = ServeurPriveVoter("Testeur")
    succes, _ = voter_une_fois(voter, site)
    assert succes is False
    assert voter.consecutive_failures == 0
    assert voter.next_vote_available == datetime.fromtimestamp(fin / 1000)
    assert len(site.visites) == 1


def test_lien_introuvable():
    voter = ServeurPriveVoter("Testeur")
    succes, _ = voter_une_fois(voter, FauxSite(liens={}))
    assert succes is False
    assert voter.consecutive_failures == 1
    assert "introuvable" in voter.last_error


def test_pas_de_confirmation(captures):
    voter = ServeurPriveVoter("Testeur")
    succes, onglets = voter_une_fois(voter, FauxSite(popup=False))
    assert succes is False
    assert voter.consecutive_failures == 1
    assert "Pas de confirmation" in voter.last_error
    assert onglets == []
    assert sorted(f.name for f in captures.iterdir()) == [
        "echec_serveur-prive.net_site_externe.png",
        "echec_serveur-prive.net_survivalworld.png",
    ]


@pytest.mark.parametrize("classe", [ServeurPriveVoter, ServeurMinecraftVoter])
def test_vote_compte_apres_le_chargement(classe):
    """Fermer l'onglet externe dès le chargement ferait perdre ce vote."""
    voter = classe("Testeur")
    succes, onglets = voter_une_fois(voter, FauxSite(compte_tard=True))
    assert succes is True
    assert onglets == []


@pytest.mark.parametrize("ajout", [
    "<script>document.title = 'Just a moment...';</script>",
    '<div class="cf-turnstile">Vérifiez que vous êtes humain</div>',
    '<div><input type="hidden" name="cf-turnstile-response"></div>',
])
@pytest.mark.parametrize("classe", [ServeurPriveVoter, ServeurMinecraftVoteVoter])
def test_verification_anti_robot_signalee(classe, ajout):
    voter = classe("Testeur")
    succes, _ = voter_une_fois(voter, FauxSite(popup=False, ajout_externe=ajout))
    assert succes is False
    assert voter.vote_count == 0
    assert "anti-robot" in voter.last_error
    assert voter.status == "blocked"


@pytest.mark.parametrize("popup", [True, False])
def test_sans_reponse_du_site_externe_survivalworld_decide(popup):
    """Un « merci » quelque part dans la page ne prouve pas que le vote a compté."""
    voter = ServeurMinecraftVoteVoter("Testeur")
    succes, _ = voter_une_fois(voter, FauxSite(toast="", popup=popup, ajout_externe="<p>Merci de voter</p>"))
    assert succes is popup
    assert voter.vote_count == int(popup)


def test_clic_non_confirme_par_survivalworld(caplog):
    voter = ServeurMinecraftVoteVoter("Testeur")
    succes, _ = voter_une_fois(voter, FauxSite(popup=False))
    assert succes is True
    assert "ne l'a pas confirmé" in caplog.text


def test_onglet_ferme_meme_si_le_site_externe_ne_repond_pas():
    voter = ServeurPriveVoter("Testeur")
    succes, onglets = voter_une_fois(voter, FauxSite(externe_bloque=True, popup=False))
    assert succes is False
    assert onglets == []


def test_attente_annoncee_par_le_site_externe():
    voter = ServeurMinecraftVoteVoter("Testeur")
    succes, onglets = voter_une_fois(voter, FauxSite(toast="Vous devez attendre 1 heure 20 minutes"))
    assert succes is False
    assert voter.consecutive_failures == 0
    attente = (voter.next_vote_available - datetime.now()).total_seconds()
    assert 78 * 60 < attente <= 80 * 60
    assert onglets == []


def test_page_externe_figee():
    """La page ne finit jamais de charger : échec, mais aucun onglet ne reste ouvert."""
    voter = ServeurPriveVoter("Testeur")
    succes, onglets = voter_une_fois(voter, FauxSite(externe_fige=True))
    assert succes is False
    assert voter.consecutive_failures == 1
    assert onglets == []
