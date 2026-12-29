"""
Ce que voient les lecteurs
===========================
Dans #suivi-fabrication, un chapitre qui avance : jamais un nom, jamais une
note interne, jamais une échéance.

Un message (et un ping) quand une étape s'ouvre pour la première fois.
Entre deux, le même message se réécrit : la jauge monte sans réveiller
personne. Un renvoi interne ne se voit pas d'ici.
"""
import logging

import discord

from bot.atelier import chaine, vues
from bot.config import (
    CHANNELS, ROLES, ATELIER_SUIVI_PUBLIC, ATELIER_SUIVI_CHANNEL,
    ATELIER_SUIVI_CHANNEL_REPLI, ATELIER_SUIVI_ROLE, ATELIER_SUIVI_ETAPES,
    ATELIER_SUIVI_EDITE,
)
from bot.site import STEP_INFO

log = logging.getLogger("lanortrad.atelier")


def visibles(fiche) -> list:
    """Les étapes dont on parle aux lecteurs en ce moment."""
    en_ce_moment = [chaine.DERNIERE] if fiche.get("termine") \
        else chaine.ouvertes(fiche)
    return [e for e in en_ce_moment if e in ATELIER_SUIVI_ETAPES]


def texte(fiche, montrees) -> str:
    titre = f"{chaine.nom_serie(fiche['manga'])} **ch. {fiche['chapitre']}**"
    if fiche.get("sortie"):
        url = fiche["sortie"].get("url")
        return f"🚀 {titre} est **sorti** !" + (f"\n→ {url}" if url else "")
    if fiche.get("termine"):
        return f"🎉 {titre} est **bouclé**. Il ne reste plus qu'à le mettre en ligne."

    faites = fiche.get("etapes") or {}

    def avancee(etape):
        return "✅ terminé" if etape in faites else vues.jauge(fiche, etape)

    if len(montrees) == 1:
        etape = montrees[0]
        lignes = [f"{chaine.emoji(etape)} {titre} passe en "
                  f"**{STEP_INFO[etape][1]}**.", f"*{STEP_INFO[etape][3]}*"]
        if avancee(etape):
            lignes.append(avancee(etape))
    else:
        noms = chaine.enumerer(f"**{STEP_INFO[e][1]}**" for e in montrees)
        lignes = [f"{titre} avance sur plusieurs fronts : {noms}."]
        lignes += [f"{chaine.emoji(e)} {STEP_INFO[e][1]}"
                   + (f" — {avancee(e)}" if avancee(e) else "")
                   for e in montrees]
    restantes = sum(1 for e in chaine.TRAVAIL if e not in faites)
    lignes.append("→ dernière ligne droite." if restantes <= 1
                  else f"→ encore {restantes} étapes avant la sortie.")
    return "\n".join(lignes)


class Suivi:
    """La part du cog qui parle aux lecteurs."""

    def _salon_suivi(self, guild):
        for cle in (ATELIER_SUIVI_CHANNEL, ATELIER_SUIVI_CHANNEL_REPLI):
            salon = guild.get_channel(CHANNELS.get(cle) or 0)
            if salon is not None:
                return salon
        return None

    async def suivi_public(self, guild, fiche, *, maj=False):
        """Annonce une étape qui s'ouvre, ou réécrit le dernier message.

        `maj` : seul l'avancement a bougé, ne jamais poster.
        """
        montrables = visibles(fiche)
        if not ATELIER_SUIVI_PUBLIC or not montrables:
            return
        annonces = fiche.setdefault("annonces", [])
        nouvelles = [e for e in montrables if e not in annonces]

        if maj or not nouvelles:
            suivi = fiche.get("suivi") or {}
            montrees = suivi.get("etapes") or []
            # Si le dernier message parle d'autre chose (une étape rouverte
            # par un renvoi), on ne le fait pas mentir.
            if montrees and set(montrables) <= set(montrees):
                await self.reecrire_suivi(guild, fiche, texte(fiche, montrees))
            return

        salon = self._salon_suivi(guild)
        if salon is None:
            return
        role = guild.get_role(ROLES.get(ATELIER_SUIVI_ROLE) or 0)
        try:
            message = await salon.send(
                (f"{role.mention}\n" if role else "") + texte(fiche, montrables),
                allowed_mentions=discord.AllowedMentions(roles=True))
        except discord.HTTPException as e:
            return log.warning("Suivi public %s non envoye : %s", fiche["cle"], e)
        fiche["suivi"] = {"salon": salon.id, "message": message.id,
                          "etapes": montrables}
        annonces.extend(nouvelles)
        self.sauver()

    async def reecrire_suivi(self, guild, fiche, corps):
        suivi = fiche.get("suivi") or {}
        if not ATELIER_SUIVI_EDITE or not suivi.get("message"):
            return
        salon = guild.get_channel(suivi.get("salon") or 0)
        if salon is None:
            return
        role = guild.get_role(ROLES.get(ATELIER_SUIVI_ROLE) or 0)
        try:
            await salon.get_partial_message(suivi["message"]).edit(
                content=(f"{role.mention}\n" if role else "") + corps,
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            log.debug("Suivi public %s non reecrit : %s", fiche["cle"], e)


