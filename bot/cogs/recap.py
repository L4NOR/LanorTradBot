"""
Le récap du dimanche — toutes les sorties de la semaine
=========================================================
Chaque dimanche à 18 h (heure de Paris), un message dans #nouveaux-chapitres
reprend les chapitres sortis depuis le récap précédent, série par série, avec
un lien vers chacun. Pour ceux qui ont raté une annonce. Aucun ping.

D'où viennent les sorties : du site. Toutes les 15 min, le cog relit la liste
des chapitres (déjà chargée par SiteSync, aucune requête en plus) et note
l'heure à laquelle chaque nouveau chapitre apparaît. Deux chapitres mis en
ligne d'un coup comptent bien pour deux, alors que l'annonce automatique ne
publie que le dernier.

Chaque fois qu'il en note, il le dit au reste du bot : événement
`nouveaux_chapitres` ([(série, numéro), …], données du site). Les MP de
sortie (cog mp_sorties) s'en servent. C'est pourquoi ce journal tourne même
si RECAP_ENABLED est à False : ce réglage ne coupe que le message du dimanche.

Au tout premier passage, le cog mémorise le catalogue sans rien noter, et
reprend les sorties des 7 derniers jours dans l'historique de /sorties : le
premier récap n'est donc pas vide.

Semaine sans sortie : pas de message.

  /recap  (staff) — aperçu du prochain récap ; `publier: True` le poste tout
                    de suite, à la place de celui de dimanche.

Réglages : RECAP_* dans config.py. Données : data/recap.json (inclus dans la
sauvegarde hebdo).
"""
import datetime
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot import site as sitelib
from bot.cogs.lectures import url_chapitre
from bot.config import (
    GUILD_ID, CHANNELS, MANGAS, ONESHOTS, SITE, COLOR_NEUTRAL,
    RECAP_ENABLED, RECAP_CHANNEL, RECAP_JOUR, RECAP_HEURE,
)
from bot.embeds import brand_embed
from bot.incidents import protege
from bot.storage import JSONStore

log = logging.getLogger("lanortrad.recap")

GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None

try:
    from zoneinfo import ZoneInfo
    FUSEAU = ZoneInfo("Europe/Paris")
except Exception:                                  # pragma: no cover
    FUSEAU = datetime.timezone(datetime.timedelta(hours=1))

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre"]

# Le premier récap remonte d'une semaine ; les suivants partent du précédent,
# sans jamais remonter plus loin que ça (bot éteint plusieurs dimanches).
PREMIER_RECAP_JOURS = 7
FENETRE_MAX_JOURS = 14
# Le journal des parutions n'a pas besoin de remonter plus loin.
JOURNAL_JOURS = 35
# Au-delà, une série s'affiche en « ch. 1 → ch. 12 (12 chapitres) ».
PAR_SERIE_MAX = 6
# Une description d'embed tient 4096 caractères : on garde de la marge.
DESCRIPTION_MAX = 3900

PIED = ("📌 Un chapitre de retard ? `/marque_page` retient où tu t'es arrêté, "
        "`/mes_lectures` te dit ce qu'il te reste.")


# ═══════════════════════════════════════════════════════
# Outils purs (testés dans tests/test_recap.py)
# ═══════════════════════════════════════════════════════

def heure_de_paris() -> datetime.datetime:
    return datetime.datetime.now(FUSEAU)


def semaine(moment: datetime.datetime) -> str:
    """« 2026-S49 » : un récap par semaine, pas plus."""
    annee, numero, _ = moment.isocalendar()
    return f"{annee}-S{numero:02d}"


def date_fr(moment) -> str:
    """« dimanche 6 décembre », « mardi 1er décembre »."""
    jour = "1er" if moment.day == 1 else str(moment.day)
    return f"{JOURS[moment.weekday()]} {jour} {MOIS[moment.month - 1]}"


def emoji_de(series_id: str) -> str:
    cle = sitelib.normalize(series_id)
    for info in MANGAS.values():
        if sitelib.normalize(info["name"]) == cle:
            return info["emoji"]
    for nom, emoji in ONESHOTS:
        if sitelib.normalize(nom) == cle:
            return emoji
    return "📖"


def serie_du_site(data, nom):
    """L'identifiant de série du site qui porte ce nom, ou None."""
    cle = sitelib.normalize(nom or "")
    for series in data.series:
        if cle in (sitelib.normalize(series["id"]),
                   sitelib.normalize(series.get("title") or "")):
            return series["id"]
    return None


def nouveaux_chapitres(vus: dict, data) -> list:
    """Les chapitres du site absents de `vus`, du plus ancien au plus récent.

    `vus` ({série: [numéros]}) est complété au passage. On n'y retire jamais
    rien : une série qui disparaît du site le temps d'une lecture ratée ne
    fera pas « ressortir » tous ses chapitres à son retour.
    """
    nouveaux = []
    for series in data.series:
        sid = series["id"]
        nums = [str(c.get("num")) for c in data.chapters.get(sid) or []]
        deja = vus.setdefault(sid, [])
        connus = set(deja)
        for num in reversed(nums):             # le site liste du plus récent
            if num not in connus:
                nouveaux.append((sid, num))
                deja.append(num)
                connus.add(num)
    return nouveaux


def composer_recap(guild, data, entrees: list, debut, fin):
    """(embed, vue) du récap, ou (None, None) s'il n'y a rien à annoncer.

    `entrees` : [{"serie", "num", "ts"}] tirées du journal. Un chapitre retiré
    du site depuis n'est pas annoncé.
    """
    par_serie = {}
    for entree in entrees:
        series = data.get_series(entree.get("serie"))
        if series is None:
            continue
        ordre = [str(c.get("num")) for c in data.chapters.get(series["id"]) or []]
        num = str(entree.get("num"))
        if num in ordre:
            par_serie.setdefault(series["id"], (series, ordre, set()))[2].add(num)
    if not par_serie:
        return None, None

    blocs = []
    for series, ordre, nums in par_serie.values():
        # ordre du site (du plus récent) renversé : du plus ancien au plus récent
        blocs.append((series, sorted(nums, key=lambda n: -ordre.index(n))))
    blocs.sort(key=lambda b: (-len(b[1]), (b[0].get("title") or b[0]["id"]).lower()))
    total = sum(len(nums) for _, nums in blocs)

    tete = (f"Du {date_fr(debut)} au {date_fr(fin)} : **{total}** "
            f"chapitre{'s' if total > 1 else ''} sur **{len(blocs)}** "
            f"série{'s' if len(blocs) > 1 else ''}.")
    lignes, place = [], DESCRIPTION_MAX - len(tete) - len(PIED) - 120
    for i, (series, nums) in enumerate(blocs):
        titre = series.get("title") or series["id"]

        def lien(n, sid=series["id"]):
            return f"[ch. {n}]({url_chapitre(data.base_url, sid, n)})"

        if len(nums) > PAR_SERIE_MAX:
            chapitres = f"{lien(nums[0])} → {lien(nums[-1])} ({len(nums)} chapitres)"
        else:
            chapitres = " · ".join(lien(n) for n in nums)
        ligne = f"{emoji_de(series['id'])} **{titre}** — {chapitres}"
        if len(ligne) + 1 > place:
            reste = len(blocs) - i
            lignes.append(f"*… et {reste} autre{'s' if reste > 1 else ''} "
                          f"série{'s' if reste > 1 else ''} : voir `/sorties`.*")
            break
        lignes.append(ligne)
        place -= len(ligne) + 1

    embed = brand_embed(
        guild,
        title="📚 Les sorties de la semaine",
        description=f"{tete}\n\n" + "\n".join(lignes) + f"\n\n{PIED}",
        color=COLOR_NEUTRAL,
    )
    couverture = data.cover_url(blocs[0][0])
    if couverture:
        embed.set_thumbnail(url=couverture)

    vue = discord.ui.View()
    vue.add_item(discord.ui.Button(label="Le planning des sorties", emoji="📅",
                                   url=SITE["planning"]))
    return embed, vue


# ═══════════════════════════════════════════════════════
# Le cog
# ═══════════════════════════════════════════════════════

class Recap(commands.Cog):
    """Le récap des sorties, chaque dimanche."""

    def __init__(self, bot):
        self.bot = bot
        self._store = JSONStore("recap.json", default={
            "initialise": False, "vus": {}, "journal": [],
            "dernier_ts": None, "derniere_semaine": None,
        })

    async def cog_load(self):
        # Toujours lancé : le journal sert aussi aux MP de sortie.
        self.tour.start()

    async def cog_unload(self):
        self.tour.cancel()

    # ─── Le site ───
    def _site_en_cache(self):
        sync = self.bot.get_cog("SiteSync")
        return sync.data if sync is not None else None

    async def _site(self):
        sync = self.bot.get_cog("SiteSync")
        if sync is None:
            return None
        if sync.data is None:
            await sync.refresh()
        return sync.data

    # ─── Le journal des parutions ───
    def _reprise(self, data, maintenant_ts: int) -> list:
        """Les sorties FR des 7 derniers jours, d'après l'historique de /sorties."""
        release = self.bot.get_cog("Release")
        if release is None:
            return []
        entrees = []
        for item in release.recent(maintenant_ts - PREMIER_RECAP_JOURS * 86400):
            if item.get("lang") != "fr":
                continue
            sid = serie_du_site(data, item.get("name"))
            num = str(item.get("chapter"))
            if sid and num in [str(c.get("num")) for c in data.chapters.get(sid) or []]:
                entrees.append({"serie": sid, "num": num, "ts": int(item.get("ts", 0))})
        return entrees

    def noter(self, data, maintenant_ts: int = None) -> list:
        """Note les chapitres apparus sur le site et les annonce au reste du bot.

        Retourne la liste [(série, numéro), …], du plus ancien au plus récent.
        """
        maintenant_ts = int(maintenant_ts or time.time())
        vus = self._store.get("vus") or {}
        nouveaux = nouveaux_chapitres(vus, data)
        self._store["vus"] = vus

        journal = self._store.get("journal") or []
        if not self._store.get("initialise"):
            # Premier passage : tout le catalogue est « déjà là ».
            ajouts = self._reprise(data, maintenant_ts)
            self._store["initialise"] = True
            nouveaux = []
        else:
            ajouts = [{"serie": sid, "num": num, "ts": maintenant_ts}
                      for sid, num in nouveaux]
        presents = {(e.get("serie"), str(e.get("num"))) for e in journal}
        for entree in ajouts:
            if (entree["serie"], entree["num"]) not in presents:
                journal.append(entree)
                presents.add((entree["serie"], entree["num"]))
        limite = maintenant_ts - JOURNAL_JOURS * 86400
        self._store["journal"] = [e for e in journal if e.get("ts", 0) >= limite]
        self._store.save()
        if nouveaux:
            log.info("%d chapitre(s) noté(s) pour le récap.", len(nouveaux))
            # → on_nouveaux_chapitres(nouveaux, data) dans les autres cogs
            self.bot.dispatch("nouveaux_chapitres", list(nouveaux), data)
        return nouveaux

    def fenetre(self, maintenant: datetime.datetime):
        """(début, fin) de la période que couvre le récap."""
        plancher = maintenant - datetime.timedelta(days=FENETRE_MAX_JOURS)
        dernier = self._store.get("dernier_ts")
        if dernier:
            debut = max(datetime.datetime.fromtimestamp(dernier, FUSEAU), plancher)
        else:
            debut = maintenant - datetime.timedelta(days=PREMIER_RECAP_JOURS)
        return debut, maintenant

    def entrees(self, debut, fin) -> list:
        bas, haut = debut.timestamp(), fin.timestamp()
        return [e for e in self._store.get("journal") or []
                if bas < e.get("ts", 0) <= haut]

    # ─── La publication ───
    def doit_publier(self, maintenant: datetime.datetime) -> bool:
        return (maintenant.weekday() == RECAP_JOUR
                and maintenant.hour >= RECAP_HEURE
                and self._store.get("derniere_semaine") != semaine(maintenant))

    def _marquer(self, maintenant: datetime.datetime):
        self._store["derniere_semaine"] = semaine(maintenant)
        self._store["dernier_ts"] = int(maintenant.timestamp())
        self._store.save()

    def _salon(self, guild):
        salon_id = CHANNELS.get(RECAP_CHANNEL)
        salon = guild.get_channel(salon_id) if (guild and salon_id) else None
        if salon is None:
            raise RuntimeError(
                f"Salon du récap introuvable : CHANNELS['{RECAP_CHANNEL}'] "
                "(réglage RECAP_CHANNEL dans config.py).")
        return salon

    async def publier(self, guild, data, maintenant):
        """Poste le récap. Retourne le salon, ou None s'il n'y avait rien à dire."""
        debut, fin = self.fenetre(maintenant)
        embed, vue = composer_recap(guild, data, self.entrees(debut, fin), debut, fin)
        if embed is None:
            return None
        salon = self._salon(guild)
        aucune = discord.AllowedMentions.none()
        if isinstance(salon, discord.ForumChannel):
            await salon.create_thread(name=embed.title, embed=embed, view=vue,
                                      allowed_mentions=aucune)
        else:
            await salon.send(embed=embed, view=vue, allowed_mentions=aucune)
        return salon

    async def passage(self, maintenant: datetime.datetime = None):
        """Un tour de boucle : noter ce qui est sorti, publier si c'est l'heure."""
        data = self._site_en_cache()
        if data is None:
            return
        maintenant = maintenant or heure_de_paris()
        self.noter(data, int(maintenant.timestamp()))
        if not RECAP_ENABLED or not self.doit_publier(maintenant):
            return
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        salon = await self.publier(guild, data, maintenant)
        # Rien à annoncer compte aussi : on ne retente pas à chaque tour.
        self._marquer(maintenant)
        if salon is None:
            log.info("Récap du dimanche : aucune sortie cette semaine, rien posté.")
        else:
            log.info("Récap du dimanche posté dans #%s.", salon)

    @tasks.loop(minutes=15)
    @protege("récap du dimanche")
    async def tour(self):
        await self.passage()

    @tour.before_loop
    async def _avant_tour(self):
        await self.bot.wait_until_ready()

    # ─── /recap ───
    @app_commands.command(
        name="recap",
        description="Aperçu du récap des sorties du dimanche (ou le poster tout de suite)")
    @app_commands.describe(
        publier="True = le poster maintenant, à la place de celui de dimanche")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.guilds(GUILD)
    async def recap(self, interaction: discord.Interaction, publier: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await self._site()
        if data is None:
            await interaction.followup.send(
                "❌ Le site est injoignable pour le moment.", ephemeral=True)
            return
        maintenant = heure_de_paris()
        self.noter(data, int(maintenant.timestamp()))

        if publier:
            try:
                salon = await self.publier(interaction.guild, data, maintenant)
            except RuntimeError as e:
                await interaction.followup.send(f"❌ {e}", ephemeral=True)
                return
            except discord.Forbidden:
                await interaction.followup.send(
                    "❌ Je n'ai pas le droit d'écrire dans le salon du récap.",
                    ephemeral=True)
                return
            if salon is None:
                await interaction.followup.send(
                    "📭 Rien de sorti depuis le dernier récap : rien à publier.",
                    ephemeral=True)
                return
            self._marquer(maintenant)
            await interaction.followup.send(
                f"✅ Récap publié dans {salon.mention}. Celui de dimanche "
                "ne repassera pas cette semaine.", ephemeral=True)
            return

        debut, fin = self.fenetre(maintenant)
        embed, vue = composer_recap(interaction.guild, data,
                                    self.entrees(debut, fin), debut, fin)
        salon_id = CHANNELS.get(RECAP_CHANNEL)
        ou = f"<#{salon_id}>" if salon_id else f"`{RECAP_CHANNEL}` (salon introuvable)"
        if self._store.get("derniere_semaine") == semaine(maintenant):
            quand = "Celui de cette semaine est déjà parti ; le prochain"
        else:
            quand = "Il"
        quand += f" partira {JOURS[RECAP_JOUR]} à {RECAP_HEURE} h dans {ou}"
        if embed is None:
            await interaction.followup.send(
                f"📭 Rien de sorti depuis le {date_fr(debut)}. {quand}, "
                "s'il y a des sorties d'ici là.", ephemeral=True)
            return
        await interaction.followup.send(
            f"👀 **Aperçu**, visible de toi seul. {quand}.",
            embed=embed, view=vue, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Recap(bot))
