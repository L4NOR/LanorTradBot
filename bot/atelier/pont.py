"""
Le pont vers le site
=====================
Fabrique `js/data/atelier.js` à partir des fiches et des chapitres d'avance
(`bot/siteexport.py`), et l'écrit dans le dépôt du site si le `.env` donne
de quoi (`SITE_REPO`, `SITE_REPO_TOKEN`).
"""
import base64

import aiohttp

from bot import siteexport
from bot import site as sitelib
from bot.config import (
    MANGAS, SITE_REPO, SITE_REPO_BRANCH, SITE_REPO_TOKEN, SITE_URL,
)


def configure() -> bool:
    return bool(SITE_REPO and SITE_REPO_TOKEN)


class Pont:
    """La part du cog qui parle au site."""

    def _noms_site(self) -> dict:
        """clé de MANGAS → identifiant exact de la série sur le site.

        On demande au site plutôt que de supposer : une clé inventée
        créerait une entrée fantôme qu'il n'afficherait jamais.
        """
        data = getattr(self.bot.get_cog("SiteSync"), "data", None)
        noms = {}
        for cle, info in MANGAS.items():
            if cle == "oneshot":
                continue                # le site ne suit que les séries
            serie = data.get_series(info["name"]) if data else None
            if data is None:
                noms[cle] = info["name"]
            elif serie is not None:
                noms[cle] = serie.get("id") or info["name"]
        return noms

    async def _en_ligne(self) -> str:
        """Le fichier tel qu'il est publié en ce moment."""
        url = f"{SITE_URL.rstrip('/')}/{siteexport.CHEMIN}"
        delai = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=delai) as session:
            async with session.get(url) as reponse:
                reponse.raise_for_status()
                return await reponse.text()

    async def preparer_site(self) -> tuple:
        """(nouveau contenu, contenu en ligne, résumé lisible)."""
        brut = await self._en_ligne()
        actuel = sitelib.parse_js_literal(brut, siteexport.VARIABLE)
        noms = self._noms_site()
        entrees, remarques = siteexport.entrees_depuis_fiches(
            self.toutes_les_fiches(), noms)
        depuis_stock, notes = siteexport.entrees_depuis_stock(
            self.stock(), noms, deja=entrees)
        entrees.update(depuis_stock)
        fusion, changements = siteexport.fusionner(actuel, entrees)
        resume = "\n".join(changements) or "*rien à signaler*"
        if remarques or notes:
            resume += "\n\n" + "\n".join(remarques + notes)
        return (siteexport.rendre(fusion, siteexport.entete(brut)), brut,
                resume[:3500])

    async def envoyer_site(self, contenu: str, auteur) -> str:
        """Écrit le fichier dans le dépôt du site. Rend le lien du commit."""
        entetes = {
            "Authorization": f"Bearer {SITE_REPO_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "LanorTradBot",
        }
        url = (f"https://api.github.com/repos/{SITE_REPO}"
               f"/contents/{siteexport.CHEMIN}")
        delai = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(headers=entetes, timeout=delai) as session:
            async with session.get(url, params={"ref": SITE_REPO_BRANCH}) as r:
                if r.status != 200:
                    raise RuntimeError(f"lecture : HTTP {r.status} — "
                                       f"{(await r.text())[:200]}")
                sha = (await r.json()).get("sha")
            async with session.put(url, json={
                "message": f"atelier : mise a jour depuis Discord ({auteur})",
                "content": base64.b64encode(contenu.encode("utf-8")).decode("ascii"),
                "sha": sha, "branch": SITE_REPO_BRANCH,
            }) as r:
                if r.status not in (200, 201):
                    raise RuntimeError(f"écriture : HTTP {r.status} — "
                                       f"{(await r.text())[:200]}")
                return (await r.json())["commit"]["html_url"]
