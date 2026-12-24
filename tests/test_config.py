import logging

import pytest

import config
from browser import _find_chromium_executable, _parse_proxy, mask_proxy
from logger_setup import setup_logger
from voters import SITES, build_voters, site_settings


def ecrire(tmp_path, texte, encoding="utf-8"):
    chemin = tmp_path / "config.yaml"
    chemin.write_text(texte, encoding=encoding)
    return str(chemin)


def test_config_absente_ou_illisible(tmp_path):
    with pytest.raises(config.ConfigError, match="introuvable"):
        config.load_config(str(tmp_path / "absent.yaml"))
    with pytest.raises(config.ConfigError, match="illisible"):
        config.load_config(ecrire(tmp_path, "accounts: [1, 2"))
    with pytest.raises(config.ConfigError):
        config.load_config(ecrire(tmp_path, "- juste\n- une liste"))


def test_config_vide_ou_du_bloc_notes(tmp_path):
    assert config.load_config(ecrire(tmp_path, "")) == {}
    assert config.load_config(ecrire(tmp_path, "headless: false", "utf-8-sig")) == {"headless": False}


def test_enregistrer_puis_relire(tmp_path):
    chemin = str(tmp_path / "config.yaml")
    contenu = {"accounts": [{"pseudo": "Éloïse", "proxy": None}], "web": {"port": 5001}}
    config.save_config(contenu, chemin)
    assert config.load_config(chemin) == contenu
    assert [f.name for f in tmp_path.iterdir()] == ["config.yaml"]


@pytest.mark.parametrize("contenu, pseudos", [
    ({"accounts": [{"pseudo": "A"}, {"pseudo": "CHANGE_ME"}, {"pseudo": 12345}]}, ["A", "12345"]),
    ({"pseudo": "Ancien"}, ["Ancien"]),
    ({"pseudo": "CHANGE_ME"}, []),
    ({"accounts": None}, []),
    ({"accounts": ["texte", {"proxy": "auto"}, {"pseudo": "  "}]}, []),
    ({}, []),
])
def test_comptes(contenu, pseudos):
    assert [acc["pseudo"] for acc in config.parse_accounts(contenu)] == pseudos


def test_reglages_des_sites():
    prive = next(site for site in SITES if site.key == "serveur_prive")
    assert site_settings({"serveur_prive": {"interval_minutes": 0}}, prive)["interval_minutes"] == 1
    assert site_settings({"serveur_prive": {"interval_minutes": "abc"}}, prive)["interval_minutes"] == 90
    assert site_settings(None, prive) == {"enabled": True, "interval_minutes": 90, "random_delay_max": 5}


def test_sites_actifs():
    noms = [v.name for v in build_voters("A", {})]
    assert noms == ["serveur-minecraft-vote.fr", "serveur-prive.net", "serveur-minecraft.com"]
    assert [v.interval_minutes for v in build_voters("A", {})] == [90, 90, 180]
    assert [v.name for v in build_voters("A", {}, proxy="http://1.2.3.4:80")] == noms[1:]
    assert [v.name for v in build_voters("A", {"serveur_prive": {"enabled": False}})] == [noms[0], noms[2]]


@pytest.mark.parametrize("proxy, masque", [
    ("http://1.2.3.4:80", "http://1.2.3.4:80"),
    ("http://nix:secret@1.2.3.4:80", "http://nix:***@1.2.3.4:80"),
    ("socks5://nix:se@cr:et@hote:1080", "socks5://nix:***@hote:1080"),
    ("nix:secret@hote:80", "nix:***@hote:80"),
])
def test_mot_de_passe_du_proxy_masque(proxy, masque):
    assert mask_proxy(proxy) == masque


def test_identifiants_du_proxy():
    assert _parse_proxy("socks5://hote:1080") == {"server": "socks5://hote:1080"}
    assert _parse_proxy("http://nix:se@cr:et@hote:80") == {
        "server": "http://hote:80", "username": "nix", "password": "se@cr:et",
    }


def test_chromium_le_plus_recent(tmp_path, monkeypatch):
    for version in ("999", "1200"):
        dossier = tmp_path / f"chromium-{version}" / "chrome-linux64"
        dossier.mkdir(parents=True)
        (dossier / "chrome").touch()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    assert "chromium-1200" in _find_chromium_executable()


def test_pas_de_couleurs_dans_le_fichier_de_logs(tmp_path):
    logger = logging.getLogger("auto-voter")
    anciens, logger.handlers = logger.handlers, []
    try:
        chemin = tmp_path / "logs" / "votes.log"
        setup_logger("INFO", str(chemin)).info("bonjour")
        texte = chemin.read_text(encoding="utf-8")
        assert "[INFO]" in texte and "\033" not in texte
        assert setup_logger("ERROR", str(chemin)).level == logging.ERROR
        assert len(logger.handlers) == 2
    finally:
        for handler in logger.handlers:
            handler.close()
        logger.handlers = anciens
        logger.setLevel(logging.NOTSET)
