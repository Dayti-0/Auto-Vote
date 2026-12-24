import re

import pytest
import yaml

import config
import web_app


@pytest.fixture
def fichier(tmp_path, monkeypatch):
    chemin = tmp_path / "config.yaml"
    chemin.write_text(yaml.safe_dump({
        "accounts": [
            {"pseudo": "Nix", "proxy": None},
            {"pseudo": "Autre", "proxy": "http://nix:secret@hote:80"},
        ],
        "log_file": str(tmp_path / "votes.log"),
        "sites": {"serveur_prive": {"enabled": True, "interval_minutes": 95, "random_delay_max": 2}},
        "web": {"port": 5001},
    }), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", str(chemin))
    return chemin


@pytest.fixture
def client(fichier):
    return web_app.app.test_client()


def poster(client, adresse, **champs):
    page = client.get("/accounts").get_data(as_text=True)
    champs["csrf_token"] = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    return client.post(adresse, data=champs, follow_redirects=True).get_data(as_text=True)


def comptes(fichier):
    return yaml.safe_load(fichier.read_text(encoding="utf-8"))["accounts"]


@pytest.mark.parametrize("adresse", ["/", "/accounts", "/settings", "/logs", "/api/status", "/api/logs"])
def test_pages(client, adresse):
    assert client.get(adresse).status_code == 200


def test_action_sans_jeton_refusee(client, fichier):
    reponse = client.post("/accounts/delete/0", data={"pseudo": "Nix"}, follow_redirects=True)
    assert "Page expirée" in reponse.get_data(as_text=True)
    assert len(comptes(fichier)) == 2


def test_autre_nom_de_machine_refuse(client):
    assert client.get("/", headers={"Host": "site-malveillant.example"}).status_code == 403
    assert client.get("/", headers={"Host": "localhost:5000"}).status_code == 200


def test_mot_de_passe_du_proxy_jamais_envoye(client, fichier):
    assert "secret" not in client.get("/accounts").get_data(as_text=True)
    poster(client, "/accounts/edit/1", pseudo="Renomme", proxy="http://nix:***@hote:80")
    assert comptes(fichier)[1] == {"pseudo": "Renomme", "proxy": "http://nix:secret@hote:80"}


@pytest.mark.parametrize("saisi, garde", [
    ("", None), ("null", None), ("AUTO", "auto"), ("socks5://1.2.3.4:1080", "socks5://1.2.3.4:1080"),
])
def test_ajouter_un_compte(client, fichier, saisi, garde):
    poster(client, "/accounts/add", pseudo="Nouveau", proxy=saisi)
    assert comptes(fichier)[-1] == {"pseudo": "Nouveau", "proxy": garde}


@pytest.mark.parametrize("pseudo, proxy, message", [
    ("", "", "obligatoire"), ("CHANGE_ME", "", "ne peut pas"), ("Nix", "", "existe déjà"),
    ("<script>", "", "invalide"), ("Bon", "n'importe quoi", "Proxy invalide"),
])
def test_saisie_refusee(client, fichier, pseudo, proxy, message):
    page = poster(client, "/accounts/add", pseudo=pseudo, proxy=proxy)
    assert message in page
    assert len(comptes(fichier)) == 2


def test_le_premier_compte_remplace_l_exemple(client, fichier):
    fichier.write_text("accounts:\n- pseudo: CHANGE_ME\n  proxy: null\n", encoding="utf-8")
    poster(client, "/accounts/add", pseudo="Nix", proxy="")
    assert comptes(fichier) == [{"pseudo": "Nix", "proxy": None}]


def test_supprimer_seulement_le_compte_affiche(client, fichier):
    poster(client, "/accounts/delete/0", pseudo="Autre")
    assert len(comptes(fichier)) == 2
    poster(client, "/accounts/delete/0", pseudo="Nix")
    assert [c["pseudo"] for c in comptes(fichier)] == ["Autre"]


def test_reglages_vides_gardent_les_anciens(client, fichier):
    poster(client, "/settings/save", headless="on", slow_mo="", log_level="PIRATE",
           serveur_prive_enabled="on", serveur_prive_interval="", serveur_prive_delay="-4",
           serveur_minecraft_interval="abc")
    contenu = yaml.safe_load(fichier.read_text(encoding="utf-8"))
    assert contenu["log_level"] == "INFO" and contenu["slow_mo"] == 0
    assert contenu["sites"]["serveur_prive"] == {
        "enabled": True, "interval_minutes": 95, "random_delay_max": 0,
    }
    assert contenu["sites"]["serveur_minecraft"]["interval_minutes"] == 180
    assert contenu["web"] == {"port": 5001}


def test_config_illisible_expliquee(client, fichier):
    fichier.write_text("accounts: [", encoding="utf-8")
    reponse = client.get("/accounts")
    assert reponse.status_code == 500
    assert "Corrige config.yaml" in reponse.get_data(as_text=True)


def test_logs_sans_codes_couleur(client, tmp_path):
    lignes = [f"[\033[32mINFO\033[0m] ligne {i}\n" for i in range(300)]
    (tmp_path / "votes.log").write_text("".join(lignes), encoding="utf-8")
    recues = client.get("/api/logs").get_json()["lines"]
    assert len(recues) == 200
    assert recues[-1] == "[INFO] ligne 299\n"
