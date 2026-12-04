"""
MP de sortie — un message privé quand un chapitre sort
========================================================
  /mp_sorties oui|non — recevoir (ou plus) un MP à chaque sortie dans les
                        séries où tu as un marque-page

Sur demande seulement : personne ne reçoit de MP sans avoir tapé
`/mp_sorties oui`. À ce moment-là, le bot envoie un premier MP pour vérifier
qu'il peut écrire ; si les MP du lecteur sont fermés, il le lui dit et
n'active rien.

Qui est prévenu de quoi : chaque abonné, pour les séries de ses
marque-pages (cog lectures). Le MP dit ce qui vient de sortir et, si le
lecteur a pris du retard, combien il lui en reste ; le bouton mène au
prochain chapitre à lire. Un seul MP par fournée, même pour plusieurs séries.

Quand : à l'événement `nouveaux_chapitres` du cog recap, qui relit le site
toutes les 15 min.

Un MP refusé 3 fois de suite (MP fermés, plus de serveur en commun) :
l'abonnement s'arrête tout seul.

Données : data/mp_sorties.json (inclus dans la sauvegarde hebdo).
"""
import asyncio
import datetime
import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.cogs.lectures import a_lire, url_chapitre, _court
from bot.cogs.recap import emoji_de
from bot.config import GUILD_ID, COLOR_NEUTRAL
from bot.embeds import brand_embed
from bot.incidents import signaler
from bot.storage import JSONStore

log = logging.getLogger("lanortrad.mp")

GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None

# Refus de suite avant d'arrêter l'abonnement.
ECHECS_MAX = 3
# Entre deux MP, pour rester loin des limites de Discord.
PAUSE_ENTRE_MP = 1.0
BOUTONS_MAX = 5
LIGNES_MAX = 10
# Au-delà, « 5 chapitres sont sortis, du ch. 250 au ch. 254 ».
PAR_SERIE_MAX = 3

PIED = "Tu reçois ce MP car tu as activé /mp_sorties · /mp_sorties non pour arrêter"

MP_FERMES = (
    "❌ Je n'arrive pas à t'écrire en MP. Autorise les messages privés de ce "
    "serveur (clic sur le nom du serveur → **Paramètres de confidentialité** → "
    "**Messages privés**), puis relance `/mp_sorties oui`.")


# ═══════════════════════════════════════════════════════
# Outils purs (testés dans tests/test_mp_sorties.py)
# ═══════════════════════════════════════════════════════

def sortis(nums: list) -> str:
    """« le ch. 250 est sorti », « les ch. 250 et 251 sont sortis »…"""
    if len(nums) == 1:
        return f"le ch. {nums[0]} est sorti"
    if len(nums) <= PAR_SERIE_MAX:
        return f"les ch. {', '.join(nums[:-1])} et {nums[-1]} sont sortis"
    return f"{len(nums)} chapitres sont sortis, du ch. {nums[0]} au ch. {nums[-1]}"


def message_mp(data, marques: dict, par_serie: dict):
    """(embed, vue) du MP pour un lecteur, ou (None, None) s'il n'est pas concerné.

    `marques` : ses marque-pages ({série: {"chapitre": …}}).
    `par_serie` : ce qui vient de sortir ({série: [numéros, du plus ancien]}).
    """
    lignes, boutons, premiere, total = [], [], None, 0
    for sid, nums in par_serie.items():
        marque = marques.get(sid)
        series = data.get_series(sid) if marque else None
        if series is None:
            continue
        arret = str(marque.get("chapitre"))
        reste = a_lire(data.chapters.get(series["id"]) or [], arret)
        if reste == []:
            continue                    # déjà lu : marque-page avancé entre-temps
        titre = series.get("title") or series["id"]
        ligne = f"{emoji_de(series['id'])} **{titre}** : {sortis(nums)}."
        if reste is not None and len(reste) > len(nums):
            ligne += (f"\n╰ Ton marque-page est au ch. {arret} : il t'en reste "
                      f"**{len(reste)}**.")
        suivant = reste[0]["num"] if reste else nums[0]
        lignes.append(ligne)
        boutons.append(discord.ui.Button(
            label=_court(f"{titre} · ch. {suivant}", 80), emoji="▶️",
            url=url_chapitre(data.base_url, series["id"], suivant)))
        premiere = premiere or series
        total += len(nums)
    if not lignes:
        return None, None

    if len(lignes) > LIGNES_MAX:
        lignes = lignes[:LIGNES_MAX] + [f"*… et {len(lignes) - LIGNES_MAX} autre(s).*"]
    embed = brand_embed(
        None,
        title="🔔 Nouveau chapitre" if total == 1 else "🔔 Nouveaux chapitres",
        description="\n\n".join(lignes),
        color=data.accent(premiere, COLOR_NEUTRAL),
    )
    couverture = data.cover_url(premiere)
    if couverture:
        embed.set_thumbnail(url=couverture)
    embed.set_footer(text=PIED)

    vue = discord.ui.View()
    for bouton in boutons[:BOUTONS_MAX]:
        vue.add_item(bouton)
    return embed, vue


def confirmation() -> discord.Embed:
    embed = brand_embed(
        None,
        title="🔔 MP de sortie activés",
        description=(
            "Je t'écrirai ici dès qu'un chapitre sort dans une série où tu as "
            "un marque-page, avec un bouton vers le chapitre à lire.\n\n"
            "Pour arrêter : `/mp_sorties non` sur le serveur."),
        color=COLOR_NEUTRAL,
    )
    return embed


# ═══════════════════════════════════════════════════════
# Le cog
# ═══════════════════════════════════════════════════════

class MPSorties(commands.Cog):
    """Un MP aux lecteurs qui l'ont demandé, quand leurs séries avancent."""

    def __init__(self, bot):
        self.bot = bot
        self._store = JSONStore("mp_sorties.json", default={"abonnes": {}})

    # ─── Abonnements ───
    def abonne(self, user_id) -> bool:
        return str(user_id) in self._store.get("abonnes", {})

    def _abonner(self, user_id):
        self._store.setdefault("abonnes", {})[str(user_id)] = {
            "depuis": datetime.date.today().isoformat(), "echecs": 0}
        self._store.save()

    def _desabonner(self, user_id) -> bool:
        abonnes = self._store.get("abonnes", {})
        if str(user_id) not in abonnes:
            return False
        del abonnes[str(user_id)]
        self._store.save()
        return True

    def _marques(self, user_id) -> dict:
        lectures = self.bot.get_cog("Lectures")
        return lectures.marques(user_id) if lectures is not None else {}

    # ─── Envoi ───
    async def _destinataire(self, user_id):
        user = self.bot.get_user(int(user_id))
        if user is None:
            try:
                user = await self.bot.fetch_user(int(user_id))
            except discord.HTTPException:
                return None
        return user

    def _echec(self, user_id):
        fiche = self._store.get("abonnes", {}).get(str(user_id))
        if fiche is None:
            return
        fiche["echecs"] = fiche.get("echecs", 0) + 1
        if fiche["echecs"] >= ECHECS_MAX:
            del self._store["abonnes"][str(user_id)]
            log.info("MP de sortie arrêtés pour %s : %d refus de suite.",
                     user_id, ECHECS_MAX)
        self._store.save()

    async def _envoyer(self, user_id, embed, vue) -> bool:
        user = await self._destinataire(user_id)
        if user is None:
            self._echec(user_id)
            return False
        try:
            await user.send(embed=embed, view=vue)
        except (discord.Forbidden, discord.NotFound):
            self._echec(user_id)
            return False
        except discord.HTTPException as e:
            log.warning("MP de sortie KO pour %s : %s", user_id, e)
            return False
        fiche = self._store.get("abonnes", {}).get(str(user_id))
        if fiche and fiche.get("echecs"):
            fiche["echecs"] = 0
            self._store.save()
        return True

    async def prevenir(self, nouveaux: list, data) -> int:
        """Écrit aux abonnés concernés. Retourne le nombre de MP partis."""
        par_serie = {}
        for sid, num in nouveaux:
            par_serie.setdefault(sid, []).append(str(num))
        envoyes = 0
        for user_id in list(self._store.get("abonnes", {})):
            embed, vue = message_mp(data, self._marques(user_id), par_serie)
            if embed is None:
                continue
            if await self._envoyer(user_id, embed, vue):
                envoyes += 1
            await asyncio.sleep(PAUSE_ENTRE_MP)
        if envoyes:
            log.info("%d MP de sortie envoyé(s).", envoyes)
        return envoyes

    @commands.Cog.listener()
    async def on_nouveaux_chapitres(self, nouveaux, data):
        try:
            await self.prevenir(nouveaux, data)
        except Exception as e:                         # noqa: BLE001
            log.exception("MP de sortie interrompus")
            await signaler(self.bot, "MP de sortie", e)

    # ─── /mp_sorties ───
    @app_commands.command(
        name="mp_sorties",
        description="Recevoir un MP quand un chapitre sort dans une de tes séries")
    @app_commands.describe(etat="oui = un MP à chaque sortie · non = plus de MP")
    @app_commands.choices(etat=[
        app_commands.Choice(name="oui, préviens-moi en MP", value="oui"),
        app_commands.Choice(name="non, plus de MP", value="non"),
    ])
    @app_commands.guilds(GUILD)
    async def mp_sorties(self, interaction: discord.Interaction,
                         etat: app_commands.Choice[str]):
        user_id = interaction.user.id
        if etat.value == "non":
            if self._desabonner(user_id):
                texte = ("🔕 C'est arrêté : plus de MP de sortie. "
                         "`/mp_sorties oui` pour les remettre.")
            else:
                texte = "🔕 Tu ne recevais pas de MP de sortie : rien à arrêter."
            await interaction.response.send_message(texte, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await interaction.user.send(embed=confirmation())
        except discord.HTTPException:
            await interaction.followup.send(MP_FERMES, ephemeral=True)
            return
        self._abonner(user_id)

        series = list(self._marques(user_id))
        if series:
            noms = ", ".join(f"**{s}**" for s in series[:10])
            if len(series) > 10:
                noms += f" et {len(series) - 10} autre(s)"
            texte = (f"🔔 C'est activé, je viens de t'écrire en MP pour vérifier. "
                     f"Tu seras prévenu pour : {noms}.\n"
                     "Pour une autre série, pose-lui un marque-page avec `/marque_page`.")
        else:
            texte = ("🔔 C'est activé, je viens de t'écrire en MP pour vérifier.\n"
                     "Mais tu n'as encore aucun marque-page : pose-en un avec "
                     "`/marque_page`, c'est lui qui dit quelles séries te concernent.")
        await interaction.followup.send(texte, ephemeral=True)


async def setup(bot):
    await bot.add_cog(MPSorties(bot))
