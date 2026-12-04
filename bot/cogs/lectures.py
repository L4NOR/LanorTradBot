"""
Marque-pages — où chaque lecteur s'est arrêté
===============================================
  /marque_page <série> [chapitre]  — retenir où tu t'es arrêté
                                     (sans chapitre : le dernier sorti, tu es à jour)
  /mes_lectures                    — ce qu'il te reste à lire, série par série,
                                     avec un bouton vers le chapitre suivant
  /marque_page_retirer <série>     — oublier une série

Le site reste la source de vérité : la liste des chapitres vient de
chapters.js (lu par le cog SiteSync), dans l'ordre du site. Un chapitre
bonus comme 58.5 tombe donc à sa place. Le bot ne garde que le numéro où
chacun s'est arrêté, dans data/marque_pages.json (inclus dans la
sauvegarde hebdo).

Les boutons mènent droit au chapitre, à l'adresse que le site construit
lui-même : /manga/<slug>/chapitre-<n>/ (js/core.js · urlChapter).
"""
import datetime
import re
import unicodedata
from urllib.parse import quote

import discord
from discord import app_commands
from discord.ext import commands

from bot import site as sitelib
from bot.config import GUILD_ID, COLOR_NEUTRAL
from bot.embeds import brand_embed
from bot.storage import JSONStore

GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None

# Au-delà, /mes_lectures résume au lieu de déborder de l'embed.
LIGNES_MAX = 20
# Une rangée de boutons-liens tient 5 boutons.
BOUTONS_MAX = 5

SITE_INJOIGNABLE = ("❌ Le site est injoignable pour le moment. "
                    "Réessaie dans quelques minutes.")


# ═══════════════════════════════════════════════════════
# Outils purs (testés dans tests/test_lectures.py)
# ═══════════════════════════════════════════════════════

def slugify(texte) -> str:
    """Même règle que le site (js/core.js · slugify) : « Tougen Anki » → tougen-anki."""
    texte = unicodedata.normalize("NFD", str(texte or ""))
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = re.sub(r"[^A-Za-z0-9]+", "-", texte)
    return re.sub(r"-{2,}", "-", texte).strip("-").lower()


def url_chapitre(base_url: str, series_id: str, num) -> str:
    """L'adresse d'un chapitre sur le site."""
    return (f"{base_url.rstrip('/')}/manga/{slugify(series_id)}"
            f"/chapitre-{quote(str(num), safe='')}/")


def _nombre(num):
    try:
        return float(str(num).replace(",", "."))
    except (TypeError, ValueError):
        return None


def trouver_chapitre(chapitres: list, saisie):
    """Le numéro du site qui correspond à ce que le lecteur a tapé, ou None.

    Accepte « 245 », « ch. 245 », « chapitre 245 », « 58,5 » ou « 0245 ».
    """
    texte = re.sub(r"^\s*(chapitre|chap|ch)\.?\s*", "", str(saisie or ""),
                   flags=re.IGNORECASE).strip().replace(",", ".")
    nums = [str(c.get("num")) for c in chapitres]
    if texte in nums:
        return texte
    valeur = _nombre(texte)
    if valeur is None:
        return None
    for num in nums:
        if _nombre(num) == valeur:
            return num
    return None


def a_lire(chapitres: list, arret):
    """Les chapitres sortis après `arret`, du plus ancien au plus récent.

    `chapitres` est la liste du site, du plus récent au plus ancien. On se
    fie d'abord à la position dans cette liste ; si le chapitre n'y est plus
    (renuméroté, retiré), on compare les numéros. None si on ne sait pas.
    """
    nums = [str(c.get("num")) for c in chapitres]
    if str(arret) in nums:
        return list(reversed(chapitres[:nums.index(str(arret))]))
    seuil = _nombre(arret)
    if seuil is None:
        return None
    apres = []
    for c in chapitres:
        valeur = _nombre(c.get("num"))
        if valeur is not None and valeur > seuil:
            apres.append(c)
    return list(reversed(apres))


def _court(texte: str, limite: int) -> str:
    return texte if len(texte) <= limite else texte[:limite - 1] + "…"


# ═══════════════════════════════════════════════════════
# Le cog
# ═══════════════════════════════════════════════════════

class Lectures(commands.Cog):
    """Marque-pages des lecteurs."""

    def __init__(self, bot):
        self.bot = bot
        self._store = JSONStore("marque_pages.json", default={"lecteurs": {}})

    # ─── Données ───
    def marques(self, user_id) -> dict:
        """{série: {"chapitre": "245", "le": "2026-12-04"}} pour ce lecteur."""
        return self._store.get("lecteurs", {}).get(str(user_id), {})

    def _poser(self, user_id, series_id: str, num: str):
        lecteurs = self._store.setdefault("lecteurs", {})
        lecteurs.setdefault(str(user_id), {})[series_id] = {
            "chapitre": num,
            "le": datetime.date.today().isoformat(),
        }
        self._store.save()

    def _retirer(self, user_id, series_id: str) -> bool:
        lecteur = self._store.get("lecteurs", {}).get(str(user_id))
        if not lecteur or series_id not in lecteur:
            return False
        del lecteur[series_id]
        if not lecteur:
            del self._store["lecteurs"][str(user_id)]
        self._store.save()
        return True

    def _site_en_cache(self):
        sync = self.bot.get_cog("SiteSync")
        return sync.data if sync is not None else None

    async def _site(self):
        """Les données du site ; on les recharge si le bot vient de démarrer."""
        sync = self.bot.get_cog("SiteSync")
        if sync is None:
            return None
        if sync.data is None:
            await sync.refresh()
        return sync.data

    # ─── Rendu ───
    def _carte(self, guild, data, series: dict, num: str, reste: list):
        """La réponse à /marque_page : où tu en es, et le bouton qui suit."""
        titre = series.get("title") or series["id"]
        if reste:
            etat = (f"📖 Il t'en reste **{len(reste)}** : "
                    + (f"ch. {reste[0]['num']}" if len(reste) == 1
                       else f"du ch. {reste[0]['num']} au ch. {reste[-1]['num']}")
                    + ".")
        else:
            etat = "✅ Tu es à jour."
        embed = brand_embed(
            guild,
            title="📌 Marque-page posé",
            description=f"**{titre}** · arrêté au **ch. {num}**\n{etat}",
            color=data.accent(series, COLOR_NEUTRAL),
        )
        couverture = data.cover_url(series)
        if couverture:
            embed.set_thumbnail(url=couverture)
        embed.set_footer(text="/mes_lectures : toutes tes séries · "
                              "/mp_sorties : un MP à chaque sortie")

        vue = discord.ui.View()
        if reste:
            vue.add_item(discord.ui.Button(
                label=f"Lire le ch. {reste[0]['num']}", emoji="▶️",
                url=url_chapitre(data.base_url, series["id"], reste[0]["num"])))
        else:
            vue.add_item(discord.ui.Button(
                label="La fiche de la série", emoji="📚",
                url=data.series_url(series)))
        return embed, vue

    def bilan(self, guild, data, marques: dict):
        """La réponse à /mes_lectures."""
        lignes = []          # (ordre, -à lire, texte, bouton)
        total = 0
        for series_id, marque in marques.items():
            num = str(marque.get("chapitre"))
            series = data.get_series(series_id)
            if series is None:
                lignes.append((2, 0, f"❔ **{series_id}** · ch. {num} — "
                                     "la série n'est plus au catalogue", None))
                continue
            titre = series.get("title") or series["id"]
            reste = a_lire(data.chapters.get(series["id"]) or [], num)
            if reste is None:
                lignes.append((2, 0, f"❔ **{titre}** · ch. {num} — "
                                     "ce chapitre n'est plus sur le site", None))
            elif reste:
                total += len(reste)
                pluriel = "s" if len(reste) > 1 else ""
                bouton = discord.ui.Button(
                    label=_court(f"{titre} · ch. {reste[0]['num']}", 80),
                    emoji="▶️",
                    url=url_chapitre(data.base_url, series["id"], reste[0]["num"]))
                lignes.append((0, -len(reste),
                               f"📖 **{titre}** · **{len(reste)}** chapitre{pluriel} "
                               f"à lire — arrêté au ch. {num}", bouton))
            else:
                lignes.append((1, 0, f"✅ **{titre}** · à jour (ch. {num})", None))

        lignes.sort(key=lambda l: (l[0], l[1]))
        textes = [l[2] for l in lignes[:LIGNES_MAX]]
        if len(lignes) > LIGNES_MAX:
            textes.append(f"*… et {len(lignes) - LIGNES_MAX} autre(s).*")

        if total:
            entete = (f"**{total}** chapitre{'s' if total > 1 else ''} à lire "
                      f"sur {sum(1 for l in lignes if l[0] == 0)} série(s).")
        else:
            entete = "Tu es à jour partout. 🎉"

        embed = brand_embed(
            guild,
            title="📚 Tes lectures",
            description=entete + "\n\n" + "\n".join(textes),
            color=COLOR_NEUTRAL,
        )
        embed.set_footer(text="Un chapitre lu ? /marque_page pour avancer ton marque-page "
                              "· /mp_sorties pour être prévenu en MP")

        vue = discord.ui.View()
        for _, _, _, bouton in lignes:
            if bouton is not None and len(vue.children) < BOUTONS_MAX:
                vue.add_item(bouton)
        return embed, vue

    # ─── Commandes ───
    @app_commands.command(name="marque_page",
                          description="Retenir où tu t'es arrêté dans une série")
    @app_commands.describe(
        serie="La série",
        chapitre="Le dernier chapitre que tu as lu (vide : le dernier sorti)")
    @app_commands.guilds(GUILD)
    async def marque_page(self, interaction: discord.Interaction,
                          serie: str, chapitre: str = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await self._site()
        if data is None:
            await interaction.followup.send(SITE_INJOIGNABLE, ephemeral=True)
            return

        series = data.get_series(serie)
        if series is None:
            await interaction.followup.send(
                f"❌ Série inconnue : « {serie} ». Choisis-la dans la liste "
                "qui s'affiche quand tu tapes son nom.", ephemeral=True)
            return
        titre = series.get("title") or series["id"]
        chapitres = data.chapters.get(series["id"]) or []
        if not chapitres:
            await interaction.followup.send(
                f"📭 Aucun chapitre de **{titre}** n'est encore en ligne.",
                ephemeral=True)
            return

        if chapitre:
            num = trouver_chapitre(chapitres, chapitre)
            if num is None:
                await interaction.followup.send(
                    f"❌ Le chapitre « {chapitre} » de **{titre}** n'est pas en "
                    f"ligne. Ceux du site vont du ch. {chapitres[-1]['num']} "
                    f"au ch. {chapitres[0]['num']}.", ephemeral=True)
                return
        else:
            num = str(chapitres[0]["num"])

        self._poser(interaction.user.id, series["id"], num)
        embed, vue = self._carte(interaction.guild, data, series, num,
                                 a_lire(chapitres, num) or [])
        await interaction.followup.send(embed=embed, view=vue, ephemeral=True)

    @app_commands.command(name="mes_lectures",
                          description="Ce qu'il te reste à lire, série par série")
    @app_commands.guilds(GUILD)
    async def mes_lectures(self, interaction: discord.Interaction):
        marques = self.marques(interaction.user.id)
        if not marques:
            await interaction.response.send_message(
                "📭 Aucun marque-page pour l'instant.\n"
                "Pose le premier avec `/marque_page` : choisis la série, puis "
                "le dernier chapitre que tu as lu.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await self._site()
        if data is None:
            await interaction.followup.send(SITE_INJOIGNABLE, ephemeral=True)
            return
        embed, vue = self.bilan(interaction.guild, data, marques)
        await interaction.followup.send(embed=embed, view=vue, ephemeral=True)

    @app_commands.command(name="marque_page_retirer",
                          description="Oublier une série de tes lectures")
    @app_commands.describe(serie="La série à retirer")
    @app_commands.guilds(GUILD)
    async def marque_page_retirer(self, interaction: discord.Interaction, serie: str):
        marques = self.marques(interaction.user.id)
        # La saisie peut être le titre ou l'identifiant : on retrouve la clé.
        cle = next((k for k in marques
                    if sitelib.normalize(k) == sitelib.normalize(serie)), None)
        if cle is None or not self._retirer(interaction.user.id, cle):
            await interaction.response.send_message(
                f"❔ Pas de marque-page pour « {serie} ».", ephemeral=True)
            return
        await interaction.response.send_message(
            f"🗑️ Marque-page retiré : **{cle}**.", ephemeral=True)

    # ─── Suggestions pendant la frappe ───
    @marque_page.autocomplete("serie")
    async def _auto_serie(self, interaction: discord.Interaction, current: str):
        data = self._site_en_cache()
        if data is None:
            return []
        cherche = sitelib.normalize(current)
        return [
            app_commands.Choice(name=_court(s.get("title") or s["id"], 100),
                                value=s["id"])
            for s in data.series
            if data.chapters.get(s["id"])
            and (cherche in sitelib.normalize(s["id"])
                 or cherche in sitelib.normalize(s.get("title")))
        ][:25]

    @marque_page.autocomplete("chapitre")
    async def _auto_chapitre(self, interaction: discord.Interaction, current: str):
        data = self._site_en_cache()
        serie = getattr(interaction.namespace, "serie", None)
        series = data.get_series(serie) if data and serie else None
        if series is None:
            return []
        chapitres = data.chapters.get(series["id"]) or []
        tape = str(current or "").strip().replace(",", ".")
        choix = []
        for i, c in enumerate(chapitres):
            num = str(c.get("num"))
            if tape and tape not in num:
                continue
            nom = f"Ch. {num}" + (" (le dernier sorti)" if i == 0 else "")
            choix.append(app_commands.Choice(name=nom, value=num))
            if len(choix) == 25:
                break
        return choix

    @marque_page_retirer.autocomplete("serie")
    async def _auto_retirer(self, interaction: discord.Interaction, current: str):
        cherche = sitelib.normalize(current)
        return [
            app_commands.Choice(name=_court(f"{cle} (ch. {m.get('chapitre')})", 100),
                                value=cle)
            for cle, m in self.marques(interaction.user.id).items()
            if cherche in sitelib.normalize(cle)
        ][:25]


async def setup(bot):
    await bot.add_cog(Lectures(bot))
