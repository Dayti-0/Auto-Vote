from datetime import datetime, timedelta

from stats import DAYS_KEPT, VoteStats


def test_compteurs_conserves(tmp_path):
    chemin = str(tmp_path / "data" / "votes.json")
    stats = VoteStats(chemin)
    stats.record_vote("Nix", "site", datetime.now() - timedelta(days=1))
    stats.record_vote("Nix", "site")
    relu = VoteStats(chemin)
    assert relu.total("Nix", "site") == 2
    assert relu.today("Nix", "site") == 1
    assert relu.total("Autre", "site") == relu.today("Nix", "autre") == 0


def test_vieux_jours_retires_mais_total_garde(tmp_path):
    stats = VoteStats(str(tmp_path / "votes.json"))
    stats.record_vote("Nix", "site", datetime.now() - timedelta(days=DAYS_KEPT))
    stats.record_vote("Nix", "site")
    assert len(stats._data["Nix"]["site"]["days"]) == 1
    assert stats.total("Nix", "site") == 2


def test_fichier_abime_mis_de_cote(tmp_path):
    chemin = tmp_path / "votes.json"
    chemin.write_text("{abîmé", encoding="utf-8")
    stats = VoteStats(str(chemin))
    assert stats.total("Nix", "site") == 0
    assert (tmp_path / "votes.json.illisible").read_text(encoding="utf-8") == "{abîmé"
