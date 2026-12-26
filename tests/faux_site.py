"""Faux survivalworld.fr et faux sites de vote, servis à Chromium sans aucun accès réseau.

Toutes les requêtes du navigateur passent par `brancher` : une adresse inconnue est
refusée, donc un test ne peut jamais voter pour de vrai.
"""

from urllib.parse import urlparse

LIENS = {
    "serveur-minecraft-vote.fr": "https://serveur-minecraft-vote.fr/serveurs/survivalworld.229/vote?pseudo=Testeur",
    "serveur-prive.net": "https://serveur-prive.net/minecraft/survivalworld/vote",
    "serveur-minecraft.com": "https://serveur-minecraft.com/4224",
}

PAGE_VOTE = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><body>
<form id="connexion"><input type="text" name="pseudo"><button type="submit">Continuer</button></form>
<div id="liens" style="display:none">%(liens)s</div>
<script>
document.getElementById('connexion').addEventListener('submit', function (e) {
    e.preventDefault();
    window.pseudoSaisi = this.pseudo.value;
    this.style.display = 'none';
    document.getElementById('liens').style.display = 'block';
});
document.querySelectorAll('#liens a').forEach(function (a) {
    a.addEventListener('click', function () {
        if (!%(popup)s) { return; }
        var attente = setInterval(async function () {
            if ((await (await fetch('/etat')).text()) !== 'vote') { return; }
            clearInterval(attente);
            var b = document.createElement('button');
            b.textContent = 'Fermer';
            b.onclick = function () { window.popupFermee = true; b.remove(); };
            document.body.appendChild(b);
        }, 50);
    });
});
</script></body></html>"""

# Le vote n'est compté que si l'onglet reste ouvert assez longtemps
SCRIPT_COMPTE_TARD = "<script>setTimeout(function () { fetch('/compte'); }, 500);</script>"

PAGE_EXTERNE = """<!DOCTYPE html><html lang="fr"><meta charset="utf-8"><body>
<input id="pseudo" value=""><button id="vote-action">Voter</button>
<div class="toast-container" style="display:none">%(toast)s</div>
<script>
document.getElementById('vote-action').onclick = function () {
    document.querySelector('.toast-container').style.display = 'block';
};
</script></body></html>"""


class FauxSite:
    """Réglages du faux site et journal des adresses demandées."""

    def __init__(self, liens=None, attributs="", popup=True, toast="Félicitations, merci pour ton vote !",
                 externe_bloque=False, externe_fige=False, compte_tard=False, ajout_externe=""):
        self.liens = LIENS if liens is None else liens
        self.attributs = attributs
        self.popup = popup
        self.toast = toast
        self.externe_bloque = externe_bloque
        self.externe_fige = externe_fige
        self.compte_tard = compte_tard
        self.ajout_externe = ajout_externe
        self.vote_compte = False
        self.visites: list[str] = []
        self.refusees: list[str] = []

    async def brancher(self, context):
        await context.route("**/*", self._repondre)

    async def _repondre(self, route):
        adresse = route.request.url
        hote = urlparse(adresse).hostname or ""
        if hote == "survivalworld.fr" and adresse.endswith("/etat"):
            corps = "vote" if self.vote_compte else "attente"
        elif hote in LIENS and adresse.endswith("/compte"):
            self.vote_compte = True
            corps = ""
        elif hote == "survivalworld.fr":
            self.visites.append(adresse)
            liens = "".join(
                f'<p><a target="_blank" href="{url}" {self.attributs}>Voter {nom}</a></p>'
                for nom, url in self.liens.items()
            )
            corps = PAGE_VOTE % {"liens": liens, "popup": "true" if self.popup else "false"}
        elif hote in LIENS:
            self.visites.append(adresse)
            if self.externe_bloque:
                await route.abort()
                return
            if adresse.endswith("/fige.js"):
                return  # Requête laissée sans réponse
            corps = PAGE_EXTERNE % {"toast": self.toast} + self.ajout_externe
            if self.compte_tard:
                corps += SCRIPT_COMPTE_TARD
            else:
                self.vote_compte = True
            if self.externe_fige:
                corps = '<script src="/fige.js"></script>' + corps
        else:
            self.refusees.append(adresse)
            await route.abort()
            return
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=corps)
