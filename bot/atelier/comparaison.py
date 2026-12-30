"""
L'avant/après du Q-check
=========================
Le bot ne stocke aucune page : elles sont là où on les a déposées (le fil
du chapitre, ou un autre avec `/avant_apres`), et Discord les garde même
quand le fil est fermé. On va les relire à la demande et on les compare.

La première ouverture compare tout le chapitre (quelques secondes) ; le
résultat est retenu sur la fiche, les suivantes sont immédiates.
"""
import asyncio
import collections
import logging
from typing import NamedTuple

import discord

from bot.atelier import pages

log = logging.getLogger("lanortrad.atelier")

# Des pages de manga décodées pèsent lourd : pas plus de deux paires à la
# fois en mémoire.
EN_MEME_TEMPS = 2
IMAGES_GARDEES = 16


class Planche(NamedTuple):
    """Une page du chapitre, telle qu'on l'a reçue avant et après."""
    avant: dict                 # None : pas envoyée
    apres: dict                 # None : pas envoyée
    part: float = None          # ce qui a changé ; None : pas comparable

    @property
    def corrigee(self) -> bool:
        return bool(self.part)


class Dessin(NamedTuple):
    image: bytes
    corrections: int
    totale: bool                # toute la page a changé


def rendre(octets_avant, octets_apres, mode) -> Dessin:
    """L'image d'une page. Bloquant.

    `mode` : « p » la page entière, « z » un zoom sur les corrections. En
    majuscule, sans les carrés.
    """
    # Importé ici : sans Pillow, l'atelier tourne et seul l'avant/après manque.
    from bot.atelier import image
    avant, apres = (o and image.ouvrir(o) for o in (octets_avant, octets_apres))
    if avant is None or apres is None:
        return Dessin(image.cote_a_cote(avant, apres), 0, False)
    ecart, cadres = image.ecart(avant, apres), mode.islower()
    if ecart.totale or ecart.identique:
        dessin = image.cote_a_cote(avant, apres)
    elif mode.lower() == "z":
        dessin = image.zooms(avant, apres, ecart.zones, cadres)
    else:
        dessin = image.cote_a_cote(avant, apres, ecart.zones if cadres else ())
    return Dessin(dessin, len(ecart.zones), ecart.totale)


def mesurer(octets_avant, octets_apres) -> float:
    """La part de la page qui a changé, 0 si rien. Bloquant."""
    from bot.atelier import image
    ecart = image.ecart(image.ouvrir(octets_avant), image.ouvrir(octets_apres))
    return 0.0 if ecart.identique else round(ecart.part, 4)


class Comparaison:
    """La part du cog qui compare un chapitre avant et après le Q-check."""

    _images = None              # dernières images dessinées
    _relectures = None          # un verrou par fil en cours de relecture

    async def _lieu(self, guild, fil, lot, lieux):
        """Le salon où une page a été déposée, ou None s'il a disparu."""
        ailleurs = lot.get("s")
        if not ailleurs:
            return fil
        if ailleurs not in lieux:
            lieux[ailleurs] = (guild.get_thread(ailleurs)
                               or guild.get_channel(ailleurs)
                               or await guild.fetch_channel(ailleurs))
        return lieux[ailleurs]

    async def _telecharger(self, guild, fil, lots, messages=None, lieux=None):
        """{id de pièce jointe: octets}. Ce qui a disparu manque, sans erreur."""
        messages = {} if messages is None else messages
        lieux = {} if lieux is None else lieux
        octets = {}
        for lot in lots:
            try:
                if lot["m"] not in messages:
                    lieu = await self._lieu(guild, fil, lot, lieux)
                    if lieu is None:
                        continue
                    messages[lot["m"]] = await lieu.fetch_message(lot["m"])
                piece = discord.utils.get(messages[lot["m"]].attachments,
                                          id=lot["a"])
                if piece is not None:
                    octets[lot["a"]] = await piece.read()
            except discord.HTTPException as e:
                log.info("Page %s illisible : %s", lot["n"], e)
        return octets

    async def comparer(self, guild, fiche) -> list:
        """Toutes les pages envoyées : [Planche], dans l'ordre de lecture."""
        fil = await self.fil(guild, fiche)
        if fil is not None:
            await self.relire_fil(fil, fiche)
        planches = pages.planches(fiche)
        ecarts = fiche.setdefault("ecarts", {})
        a_mesurer = [p for p in planches if all(p) and _cle(p) not in ecarts]

        if a_mesurer:
            messages, lieux = {}, {}
            porte = asyncio.Semaphore(EN_MEME_TEMPS)

            async def une(paire):
                async with porte:
                    lu = await self._telecharger(guild, fil, paire,
                                                 messages, lieux)
                    if len(lu) < 2:
                        return
                    try:
                        ecarts[_cle(paire)] = await asyncio.to_thread(
                            mesurer, *(lu[x["a"]] for x in paire))
                    except (OSError, ValueError) as e:     # image abîmée
                        log.info("Page %s non comparee : %s", paire[1]["n"], e)

            await asyncio.gather(*(une(p) for p in a_mesurer))
            self.sauver()

        return [Planche(*p, ecarts.get(_cle(p))) for p in planches]

    async def dessiner(self, guild, fiche, planche, mode) -> Dessin:
        """L'image d'une page, avant et après. Lève LookupError si introuvable."""
        paire = planche[:2]
        if self._images is None:
            self._images = collections.OrderedDict()
        cle = (_cle(paire), mode)
        if cle in self._images:
            self._images.move_to_end(cle)
            return self._images[cle]
        fil = await self.fil(guild, fiche)
        envoyees = [x for x in paire if x]
        lu = await self._telecharger(guild, fil, envoyees)
        if len(lu) < len(envoyees):
            raise LookupError("page introuvable dans le fil")
        dessin = await asyncio.to_thread(
            rendre, *(x and lu[x["a"]] for x in paire), mode)
        self._images[cle] = dessin
        while len(self._images) > IMAGES_GARDEES:
            self._images.popitem(last=False)
        return dessin

    # ─────────────────────────────────────────────
    # Les fiches d'avant la refonte
    # ─────────────────────────────────────────────
    async def relire_fil(self, fil, fiche, avant=None):
        """Retrouve dans le fil les pages d'une ancienne fiche, une fois.

        Avant la refonte, le bot comptait les pages sans retenir lesquelles.
        Elles sont toujours dans le fil : on les range d'après leur date.
        """
        if not fiche.get("a_relire"):
            return
        if self._relectures is None:
            self._relectures = collections.defaultdict(asyncio.Lock)
        async with self._relectures[fil.id]:
            if not fiche.get("a_relire"):
                return
            async for message in fil.history(limit=800, oldest_first=True,
                                             before=avant):
                fichiers = images_de(message)
                if message.author.bot or not fichiers:
                    continue
                le = message.created_at.timestamp()
                etape, noms = pages.dater(fiche, le), [n for _, n in fichiers]
                pages.ajouter(fiche, message.id, fichiers,
                              pages.ranger(fiche, etape, noms, quand=le)
                              if etape == "qcheck" else [etape] * len(noms),
                              message.author.id, le)
            fiche.pop("a_relire", None)
            self.sauver()
        self._relectures.pop(fil.id, None)


def _cle(paire) -> str:
    return "-".join(str(x["a"]) if x else "" for x in paire)


def images_de(message) -> list:
    """[(id, nom)] des images jointes à un message."""
    return [(p.id, p.filename) for p in message.attachments
            if pages.extension(p.filename) in pages.EXTENSIONS]
