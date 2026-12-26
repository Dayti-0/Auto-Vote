# Auto-Vote

Vote automatiquement pour le serveur Minecraft **SurvivalWorld** sur trois sites, chacun avec son propre minuteur :

| Site | Intervalle |
|---|---|
| serveur-minecraft-vote.fr | 1 h 30 |
| serveur-prive.net | 1 h 30 |
| serveur-minecraft.com | 3 h |

Les votes passent par la page https://survivalworld.fr/vote. Avant de l'utiliser, vérifie que le serveur et les sites de vote acceptent les votes automatiques.

## Installation

Il faut Python 3.11 ou plus récent.

```bash
git clone https://github.com/Dayti-0/Auto-Vote.git
cd Auto-Vote
pip install -r requirements.txt
playwright install chromium
```

## Utilisation

**Avec l'interface web** : double-clique sur `start_web.bat` (ou `python web_app.py`), puis ouvre http://127.0.0.1:5000.

1. Onglet **Comptes** : ajoute ton pseudo Minecraft.
2. Onglet **Dashboard** : clique sur **Démarrer**.

Le tableau de bord montre le temps restant avant le prochain vote, les votes du jour et le total depuis le début. Les compteurs sont gardés dans `data/votes.json`, même après un redémarrage.

**En console** : remplace `CHANGE_ME` par ton pseudo dans `config.yaml`, puis double-clique sur `start.bat` (ou `python main.py`). CTRL+C pour arrêter.

Ne lance pas les deux en même temps.

## Réglages (`config.yaml`)

| Réglage | Rôle |
|---|---|
| `accounts` | Liste des comptes : `pseudo`, et `proxy` (`null` = ta connexion) |
| `headless` | `true` = navigateur invisible, `false` = visible, pour voir ce qui se passe |
| `slow_mo` | Pause en millisecondes entre deux actions (0 en temps normal) |
| `sites` | Pour chaque site : `enabled`, `interval_minutes`, `random_delay_max` |
| `log_level`, `log_file` | Détail et emplacement des logs |
| `web` | Facultatif : `host` et `port` de l'interface web (127.0.0.1 et 5000 par défaut) |

Enregistrer depuis l'interface web réécrit `config.yaml` sans ses commentaires.

L'interface n'est visible que depuis ton ordinateur. Mettre `host: "0.0.0.0"` l'ouvre à tout ton réseau, **sans mot de passe** : à éviter, sauf chez toi et si tu fais confiance à tous les appareils connectés.

## En cas de problème

- **« Chromium ne démarre pas »** : lance `playwright install chromium`.
- **« Lien de vote introuvable »** : la page de vote a sans doute changé. Mets `headless: false` pour regarder.
- **« Pas de confirmation du vote »** : survivalworld.fr n'a pas affiché sa popup. Regarde les captures `logs/echec_<site>_*.png`, elles montrent les deux pages au moment de l'échec.
- **« Abandonné »** : le site demande un captcha, donc le vote automatique y est impossible. Le programme n'y retourne pas avant le prochain démarrage et continue avec les autres. Pour ne plus l'essayer du tout, désactive-le dans **Configuration**. serveur-minecraft-vote.fr est dans ce cas depuis décembre 2026.
- **« Cooldown »** n'est pas une erreur : le site demande d'attendre, le vote repart tout seul ensuite.
- Le détail est dans l'onglet **Logs** ou dans `logs/votes.log`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Les tests utilisent un faux site : aucun vote réel n'est envoyé.
