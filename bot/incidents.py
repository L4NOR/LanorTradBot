"""
Signaler une erreur au staff
==============================
Une erreur imprévue part dans les logs pm2, que personne ne lit au
quotidien. Ce module la pose aussi dans #bot-logs, avec où elle s'est
produite, qui l'a déclenchée et la fin de la trace.

Trois sources l'utilisent :
  • les commandes slash        (cogs/errors.py)
  • les boutons et formulaires (cogs/errors.py)
  • les boucles automatiques   (`@protege`, ci-dessous)

Pour ne pas inonder le salon, une même erreur au même endroit n'est
signalée qu'une fois par heure. Elle reste dans les logs à chaque fois.
"""
import functools
import logging
import time
import traceback

import discord

from bot.config import GUILD_ID, CHANNELS, COLOR_ERROR

log = logging.getLogger("lanortrad.incidents")

# Une même erreur (lieu + type) n'est reposée dans le salon qu'après ce délai.
RAPPEL_SECONDES = 3600
SALONS = ("bot_logs", "staff_chat")

_derniers: dict = {}


def _salon(bot):
    guild = bot.get_guild(GUILD_ID) if bot else None
    if guild is None:
        return None
    for cle in SALONS:
        ch_id = CHANNELS.get(cle)
        salon = guild.get_channel(ch_id) if ch_id else None
        if salon is not None:
            return salon
    return None


def _fin_de_trace(erreur: BaseException, limite: int = 900) -> str:
    lignes = traceback.format_exception(type(erreur), erreur, erreur.__traceback__)
    texte = "".join(lignes).strip()
    return texte if len(texte) <= limite else "…" + texte[-limite:]


def deja_signale(lieu: str, erreur: BaseException) -> bool:
    """Vrai si cette erreur a déjà été posée dans le salon il y a moins d'une heure."""
    cle = (lieu, type(erreur).__name__)
    maintenant = time.monotonic()
    precedent = _derniers.get(cle)
    if precedent is not None and maintenant - precedent < RAPPEL_SECONDES:
        return True
    _derniers[cle] = maintenant
    return False


async def signaler(bot, lieu: str, erreur: BaseException, *, qui=None) -> bool:
    """Pose l'erreur dans #bot-logs. Rend True si le message est parti.

    Ne lève jamais : signaler une erreur ne doit pas en créer une autre.
    """
    try:
        if deja_signale(lieu, erreur):
            return False
        salon = _salon(bot)
        if salon is None:
            return False

        embed = discord.Embed(
            title=f"⚠️ Erreur · {lieu}"[:256],
            description=f"`{type(erreur).__name__}: {erreur}`"[:1000],
            color=COLOR_ERROR,
        )
        if qui is not None:
            embed.add_field(name="Déclenchée par",
                            value=f"{qui.mention} · `{qui}`"[:1024], inline=False)
        embed.add_field(name="Fin de la trace",
                        value=f"```py\n{_fin_de_trace(erreur)}\n```", inline=False)
        embed.set_footer(text="Trace complète : pm2 logs LanorTradBot · "
                              "une même erreur n'est reposée ici qu'une fois par heure")
        await salon.send(embed=embed,
                         allowed_mentions=discord.AllowedMentions.none())
        return True
    except Exception:
        log.exception("Impossible de signaler l'erreur « %s » dans le salon", lieu)
        return False


def protege(nom: str):
    """Garde une boucle `tasks.loop` en vie quoi qu'il arrive.

    Avec discord.py, une erreur non rattrapée dans une boucle l'arrête pour
    de bon, sans arrêter le bot : il reste en ligne mais ne fait plus son
    travail (plus de sorties annoncées, plus de relances) jusqu'au prochain
    redémarrage. Ici, l'erreur est loggée et signalée, et la boucle repart
    au tour suivant.

    À placer SOUS `@tasks.loop(...)` :

        @tasks.loop(minutes=15)
        @protege("synchro du site")
        async def sync(self): ...

    La méthode doit appartenir à un cog qui a un attribut `bot`.
    """
    def decorer(coro):
        @functools.wraps(coro)
        async def enveloppe(self, *args, **kwargs):
            try:
                return await coro(self, *args, **kwargs)
            except Exception as erreur:
                log.exception("Boucle « %s » : erreur, elle repartira au tour suivant", nom)
                await signaler(getattr(self, "bot", None), f"boucle {nom}", erreur)
        return enveloppe
    return decorer
