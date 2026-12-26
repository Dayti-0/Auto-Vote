"""Planificateur et cycle de vie, avec un faux navigateur (aucune page ouverte)."""

import asyncio
import threading
import time
from datetime import datetime, timedelta

import pytest

import vote_manager
from scheduler import AccountVoters, VoteScheduler
from stats import VoteStats
from vote_manager import VoteManager
from voters.base import BaseVoter
from voters.serveur_minecraft_vote import parse_wait_time


class FauxVoter(BaseVoter):
    def __init__(self, resultats, name="site"):
        super().__init__(name, "Nix", "motif", 90, 0)
        self.resultats = list(resultats)

    async def vote(self, page):
        resultat = self.resultats.pop(0)
        if resultat == "ok":
            self.record_success()
            return True
        self.needs_human = resultat == "captcha"
        if resultat == "cooldown":
            self.record_cooldown(datetime.now() + timedelta(minutes=30))
        else:
            self.record_failure(resultat)
        return False

    async def _handle_external_vote(self, page):
        raise NotImplementedError


class FaussePage:
    def is_closed(self):
        return False

    async def close(self):
        pass


class FauxNavigateur:
    def __init__(self, *_args, **_kwargs):
        self.is_running = True
        self.redemarrages = 0
        self.contextes = []
        self.panne_page = None

    async def start(self):
        pass

    async def close(self):
        self.is_running = False

    async def restart(self):
        await asyncio.sleep(0)
        self.redemarrages += 1
        self.is_running = True

    async def create_context(self, pseudo, proxy=None, latency_ms=0):
        self.contextes.append(pseudo)

    async def restart_context(self, pseudo, proxy=None, latency_ms=0):
        self.contextes.append(pseudo)

    async def new_page(self, pseudo):
        if self.panne_page:
            raise RuntimeError(self.panne_page)
        return FaussePage()


def executer(voter, navigateur=None, stats=None):
    async def scenario():
        compte = AccountVoters("Nix", None, [voter])
        planificateur = VoteScheduler(navigateur or FauxNavigateur(), [compte], stats=stats)
        await planificateur._execute_vote(compte, voter)

    asyncio.run(scenario())


def test_seuls_les_votes_reussis_sont_comptes(tmp_path):
    stats = VoteStats(str(tmp_path / "votes.json"))
    voter = FauxVoter(["ok", "cooldown", "panne"])
    etats = []
    for _ in range(3):
        executer(voter, stats=stats)
        etats.append(voter.status)
    assert etats == ["ok", "cooldown", "error"]
    assert stats.total("Nix", "site") == 1


def test_un_echec_ne_change_pas_l_heure_du_dernier_vote():
    voter = FauxVoter(["panne"])
    executer(voter)
    assert voter.last_vote_time is None


def test_un_cooldown_efface_l_erreur_precedente():
    voter = FauxVoter(["panne", "cooldown"])
    executer(voter)
    executer(voter)
    assert voter.last_error is None and voter.consecutive_failures == 0


def test_onglet_impossible_a_ouvrir_visible_dans_l_interface():
    navigateur = FauxNavigateur()
    navigateur.panne_page = "contexte fermé"
    voter = FauxVoter([])
    executer(voter, navigateur)
    assert voter.status == "error" and "contexte fermé" in voter.last_error
    assert navigateur.contextes == ["Nix"]


def test_un_seul_redemarrage_pour_plusieurs_comptes():
    async def scenario():
        navigateur = FauxNavigateur()
        navigateur.is_running = False
        voters = [FauxVoter(["ok"]), FauxVoter(["ok"])]
        comptes = [AccountVoters(p, None, [v]) for p, v in zip(("A", "B"), voters)]
        planificateur = VoteScheduler(navigateur, comptes)
        await asyncio.gather(*[
            planificateur._execute_vote(c, v) for c, v in zip(comptes, voters)
        ])
        return navigateur.redemarrages

    assert asyncio.run(scenario()) == 1


def boucler(voter, monkeypatch, essais):
    """Fait tourner la boucle d'un site sans attendre, `essais` votes au plus."""
    async def scenario():
        async def sans_attendre(_secondes):
            if not voter.resultats:
                raise asyncio.CancelledError

        monkeypatch.setattr("scheduler.asyncio.sleep", sans_attendre)
        compte = AccountVoters("Nix", None, [voter])
        try:
            await VoteScheduler(FauxNavigateur(), [compte])._vote_loop(compte, voter)
        except asyncio.CancelledError:
            pass
        return essais - len(voter.resultats)

    return asyncio.run(scenario())


def test_site_a_captcha_abandonne(monkeypatch):
    voter = FauxVoter(["captcha", "ok"])
    assert boucler(voter, monkeypatch, 2) == 1
    assert voter.status == "blocked"
    assert voter.next_run is None and voter.consecutive_failures == 0


def test_captcha_passager_apres_un_vote_reussi(monkeypatch):
    voter = FauxVoter(["ok", "captcha", "ok"])
    assert boucler(voter, monkeypatch, 3) == 3
    assert voter.vote_count == 2 and voter.status == "ok"


def test_delai_avant_le_prochain_vote():
    voter = FauxVoter([])
    assert VoteScheduler._compute_smart_delay(voter) == 90 * 60
    voter.record_cooldown(datetime.now() + timedelta(minutes=30))
    assert 30 * 60 + 55 <= VoteScheduler._compute_smart_delay(voter) <= 33 * 60
    voter.record_cooldown(datetime.now() - timedelta(minutes=1))
    assert VoteScheduler._compute_smart_delay(voter) == 90 * 60


@pytest.mark.parametrize("texte, minutes", [
    ("Vous devez attendre 1 heure 20 minutes", 80),
    ("Attendre 1h20", 80),
    ("Attendre 1h20min", 80),
    ("Attendre encore 45 min.", 45),
    ("Vous devez attendre", None),
    ("3 sites, 2 mois", None),
])
def test_temps_d_attente(texte, minutes):
    attendu = None if minutes is None else timedelta(minutes=minutes)
    assert parse_wait_time(texte) == attendu


# ─── VoteManager ──────────────────────────────────────────────────────

@pytest.fixture
def manager(tmp_path, monkeypatch):
    async def pas_d_ip():
        return None

    monkeypatch.setattr(vote_manager, "BrowserManager", FauxNavigateur)
    monkeypatch.setattr(vote_manager, "get_local_ip", pas_d_ip)
    monkeypatch.setattr(vote_manager, "setup_logger", lambda **_: None)
    monkeypatch.setattr(vote_manager, "load_config", lambda: {"accounts": [{"pseudo": "Nix"}]})
    monkeypatch.setattr(
        vote_manager, "build_voters", lambda *_args, **_kwargs: [FauxVoter(["ok"])],
    )
    manager = VoteManager(stats=VoteStats(str(tmp_path / "votes.json")))
    yield manager
    manager.stop()


def attendre(condition, secondes=5):
    fin = time.monotonic() + secondes
    while not condition():
        assert time.monotonic() < fin, "délai dépassé"
        time.sleep(0.01)


def test_demarrer_puis_arreter(manager):
    assert manager.start() is True
    assert manager.start() is False
    attendre(lambda: manager.get_status()["votes_session"] == 1)
    attendre(lambda: manager.get_status()["accounts"][0]["next_run_ms"])
    statut = manager.get_status()
    assert statut["state"] == "running"
    assert statut["votes_total"] == statut["votes_today"] == 1
    assert manager.stop() is True
    assert manager.state == "stopped"
    assert manager.get_status()["error"] is None


def test_arreter_pendant_le_demarrage(manager, monkeypatch):
    bloque = threading.Event()

    async def tres_lent():
        bloque.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(vote_manager, "get_local_ip", tres_lent)
    manager.start()
    assert bloque.wait(5)
    assert manager.state == "starting"
    debut = time.monotonic()
    assert manager.stop() is True
    assert time.monotonic() - debut < 5


def test_echec_du_navigateur_affiche(manager, monkeypatch):
    async def absent(_self):
        raise RuntimeError("Executable doesn't exist\nligne 2")

    monkeypatch.setattr(FauxNavigateur, "start", absent)
    manager.start()
    attendre(lambda: not manager.is_running)
    erreur = manager.get_status()["error"]
    assert "playwright install chromium" in erreur and "ligne 2" not in erreur


def test_tous_les_sites_ont_un_captcha(manager, monkeypatch):
    monkeypatch.setattr(
        vote_manager, "build_voters", lambda *_args, **_kwargs: [FauxVoter(["captcha"])],
    )
    manager.start()
    attendre(lambda: not manager.is_running)
    assert "captcha" in manager.get_status()["error"]


def test_aucun_compte_affiche(manager, monkeypatch):
    monkeypatch.setattr(vote_manager, "load_config", dict)
    manager.start()
    attendre(lambda: not manager.is_running)
    assert "Aucun compte" in manager.get_status()["error"]
