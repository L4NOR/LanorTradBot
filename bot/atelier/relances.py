"""
Les rappels
============
Un chapitre s'endort de deux façons.

**Quelqu'un l'a pris et le temps passe.** Un MP la veille, un autre quand
c'est en retard, puis l'étape se libère toute seule. Les boutons « C'est
fini », « plus de temps » et « je rends » sont dans le MP : rien à chercher.

**Personne ne le prend.** Le métier est rappelé dans le fil, puis le staff.

Aucun nom n'est cité dans un salon public. Les délais sont dans
`bot/config.py`.
"""
import logging
import time

import discord
from discord.ext import tasks

from bot.atelier import chaine, vues
from bot.atelier.droits import role_du_metier, tient
from bot.config import (
    CHANNELS, GUILD_ID, ATELIER_LIBERATION, ATELIER_LIBERATION_JOURS,
    ATELIER_RALLONGE_JOURS, ATELIER_RALLONGE_MAX, ATELIER_RAPPEL_LIBRE_JOURS,
    ATELIER_RAPPEL_LIBRE_MAX, ATELIER_RAPPEL_RETARD_JOURS, ATELIER_RELANCE,
    ATELIER_RELANCE_INTERVALLE, ATELIER_RELANCE_JOURS, ATELIER_RELANCE_MAX,
    ATELIER_STAFF_CHANNEL,
)
from bot.incidents import protege

log = logging.getLogger("lanortrad.atelier")


class Relances:
    """La part du cog qui rappelle les chapitres endormis."""

    @tasks.loop(hours=ATELIER_RELANCE_INTERVALLE)
    @protege("relances de l'atelier")
    async def relance(self):
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None or not ATELIER_RELANCE:
            return
        for fiche in self.en_cours():
            for etape in chaine.ouvertes(fiche):
                try:
                    membre = tient(guild, fiche, etape)
                    if membre is not None:
                        await self._suivre_prise(guild, fiche, etape, membre)
                    else:
                        await self._suivre_libre(guild, fiche, etape)
                except Exception:                      # noqa: BLE001
                    log.exception("Atelier : rappel de %s (%s) impossible",
                                  fiche.get("cle"), etape)

    @relance.before_loop
    async def _avant_relance(self):
        await self.bot.wait_until_ready()

    # ─────────────────────────────────────────────
    # Prise, et le temps passe
    # ─────────────────────────────────────────────
    async def _suivre_prise(self, guild, fiche, etape, membre):
        poste = fiche["postes"][etape]
        reste = chaine.reste(fiche, etape)
        if reste is None:
            return await self._sans_echeance(fiche, etape, membre)
        if ATELIER_LIBERATION and reste <= -ATELIER_LIBERATION_JOURS:
            return await self._liberer(guild, fiche, etape, membre)

        rappel = ("retard" if reste <= -ATELIER_RAPPEL_RETARD_JOURS
                  else "veille" if 0 < reste <= 1 else None)
        if rappel is None or rappel in poste.setdefault("rappels", []):
            return
        # Noté avant l'envoi : des MP fermés ne doivent pas faire réessayer
        # à chaque passage.
        poste["rappels"].append(rappel)
        self.sauver()

        quoi = f"{chaine.LE[etape]} de {chaine.titre(fiche)}"
        fin = vues.quand(poste["echeance"])
        if rappel == "veille":
            texte = f"⏳ **{chaine.maj(quoi)}** est à rendre {fin}."
        else:
            marge = ATELIER_LIBERATION_JOURS + reste
            texte = (f"👋 **{chaine.maj(quoi)}** était à rendre {fin}. "
                     "Tu en es où ?"
                     + (f"\n-# Sans nouvelle, l'étape redeviendra libre d'ici "
                        f"{marge:.0f} jours. Tu pourras toujours la reprendre."
                        if ATELIER_LIBERATION else ""))
        await self._mp(membre, fiche, etape, texte)
        if rappel == "retard":
            await self._prevenir_staff(
                guild, fiche, f"{quoi}, pris par {membre.mention}, a "
                              f"{abs(reste):.0f} jours de retard. "
                              "La personne vient d'être prévenue en privé.")

    async def _sans_echeance(self, fiche, etape, membre):
        """Pas de date sur cette étape : un petit rappel, deux au plus."""
        poste = fiche["postes"][etape]
        dernier = poste.get("relance_le") or poste.get("pris_le") or time.time()
        if (poste.get("relances", 0) >= ATELIER_RELANCE_MAX
                or time.time() - dernier < ATELIER_RELANCE_JOURS * chaine.JOUR):
            return
        poste["relances"] = poste.get("relances", 0) + 1
        poste["relance_le"] = time.time()
        self.sauver()
        await self._mp(membre, fiche, etape,
                       f"👋 Tu as pris **{chaine.LE[etape]} de "
                       f"{chaine.titre(fiche)}** {vues.quand(poste['pris_le'])}. "
                       "Toujours dessus ? Alors rien à faire.")

    async def _mp(self, membre, fiche, etape, texte):
        cle, poste = fiche["cle"], chaine.poste(fiche, etape)
        boutons = [vues.bouton("fini", etape, cle, "C'est fini", "✅",
                               discord.ButtonStyle.success)]
        if poste.get("echeance") and \
                poste.get("rallonges", 0) < ATELIER_RALLONGE_MAX:
            boutons.append(vues.bouton(
                "temps", etape, cle, f"{ATELIER_RALLONGE_JOURS} jours de plus", "⏰"))
        boutons += [vues.bouton("rendre", etape, cle, "Je rends", "↩️"),
                    vues.lien("La fiche", vues.lien_fiche(fiche))]
        try:
            await membre.send(view=vues.message(texte, *boutons))
        except discord.HTTPException:
            log.info("Atelier : MP impossible pour %s", membre)

    async def _liberer(self, guild, fiche, etape, membre):
        chaine.rendre(fiche, etape)
        self.sauver()
        log.info("Atelier : %s (%s) libere (etait a %s)", fiche["cle"], etape, membre)
        try:
            await membre.send(view=vues.message(
                f"↩️ **{chaine.titre(fiche)}** : {chaine.LE[etape]} est de "
                "nouveau libre. Ce n'est pas un reproche, juste pour que la "
                "suite avance.",
                vues.bouton("prendre", etape, fiche["cle"], "Je le reprends", "🙋"),
                vues.lien("La fiche", vues.lien_fiche(fiche))))
        except discord.HTTPException:
            log.info("Atelier : MP impossible pour %s", membre)
        await self.reecrire(guild, fiche)
        await self._rappeler_metier(guild, fiche, etape, "est de nouveau libre")

    # ─────────────────────────────────────────────
    # Personne dessus
    # ─────────────────────────────────────────────
    async def _suivre_libre(self, guild, fiche, etape):
        poste = fiche["postes"][etape]
        depuis = (time.time() - (poste.get("libre_le") or time.time())) / chaine.JOUR
        if not poste.get("libre_le"):   # preneur parti du serveur
            poste["libre_le"] = time.time()
            return self.sauver()
        if not ATELIER_RAPPEL_LIBRE_JOURS or depuis < ATELIER_RAPPEL_LIBRE_JOURS:
            return
        if poste.get("rappels_libre", 0) >= ATELIER_RAPPEL_LIBRE_MAX:
            if not poste.get("staff_prevenu"):
                poste["staff_prevenu"] = True
                self.sauver()
                await self._prevenir_staff(
                    guild, fiche, f"{chaine.LE[etape]} de {chaine.titre(fiche)} "
                                  "ne trouve personne.")
            return
        poste["rappels_libre"] = poste.get("rappels_libre", 0) + 1
        poste["libre_le"] = time.time()
        self.sauver()
        await self._rappeler_metier(guild, fiche, etape, "attend toujours quelqu'un")

    async def _rappeler_metier(self, guild, fiche, etape, etat):
        role = role_du_metier(guild, etape)
        qui = f"{role.mention} — " if role else ""
        await self.dire_dans_le_fil(
            guild, fiche,
            f"{qui}{chaine.emoji(etape)} {chaine.LE[etape]} de "
            f"**{chaine.titre(fiche)}** {etat}.",
            vues.bouton("prendre", etape, fiche["cle"], "Je prends", "🙋",
                        discord.ButtonStyle.primary))

    async def _prevenir_staff(self, guild, fiche, texte):
        salon = guild.get_channel(CHANNELS.get(ATELIER_STAFF_CHANNEL) or 0)
        if salon is None:
            return
        try:
            await salon.send(f"⚠️ {chaine.maj(texte)}\n"
                             f"{vues.lien_fiche(fiche)}",
                             allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            log.warning("Alerte staff %s non envoyee : %s", fiche["cle"], e)
