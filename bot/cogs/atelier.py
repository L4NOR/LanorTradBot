"""
Atelier — la fabrication des chapitres
========================================
Un chapitre, une fiche. Une étape, une ligne. Une ligne, un bouton.

  /a_faire       ce qui t'attend, et tout ce qui est en cours
  /chapitre      ouvrir un chapitre, ou retrouver sa fiche
  /avant_apres   comparer un chapitre avant et après le Q-check
  /atelier_site  (staff) reporter l'avancement sur le site

Le parcours, vu de quelqu'un de l'équipe :

  1. le bot le prévient dans le fil du chapitre : « à toi » ;
  2. il glisse ses pages dans ce fil, le bot les compte ;
  3. il clique sur « C'est fini », la personne suivante est prévenue.

Ce qui sert rarement (rendre une étape, plus de temps, corriger la
fiche…) est derrière « ⋯ Autre chose », qui ne montre à chacun que ce
qu'il peut faire.

Le détail vit dans `bot/atelier/`. Ici : les commandes, les données
(`data/atelier.json`) et l'aiguillage des boutons.
"""
import asyncio
import collections
import datetime
import io
import logging
import os
import shutil
import time

import discord
from discord import app_commands, ui
from discord.ext import commands

from bot import stock as stocklib
from bot.atelier import chaine, formulaires, pages, vues
from bot.atelier import suivi as suivilib
from bot.atelier.comparaison import Comparaison, images_de
from bot.atelier.droits import (
    du_metier, est_equipe, est_staff, peut, role_du_metier, tient,
)
from bot.atelier.pont import Pont, configure as site_configure
from bot.atelier.relances import Relances
from bot.atelier.suivi import Suivi
from bot.cogs.errors import MESSAGE_INTERNE, _repondre
from bot.config import (
    ATELIER_CHANNEL, ATELIER_FIL, ATELIER_FIL_ARCHIVE, ATELIER_RALLONGE_JOURS,
    ATELIER_RALLONGE_MAX, ATELIER_RELANCE, CHANNELS, COLOR_SUCCESS,
    COLOR_WARNING, GUILD_ID, MANGAS, SERVER_KEY, SITE_URL, manga_url,
)
from bot.incidents import signaler
from bot.storage import JSONStore

log = logging.getLogger("lanortrad.atelier")

GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None
Style = discord.ButtonStyle

SERIES = [app_commands.Choice(name=f"{m['emoji']} {m['name']}", value=cle)
          for cle, m in MANGAS.items()]

# Version du fichier de données. 2 = la refonte (une ligne, un bouton).
VERSION = 2

# Au-delà, autant de fils et de mentions d'un coup noieraient tout le monde.
AJOUT_MAX = 10

# De l'avancement à noter une seule fois, au prochain démarrage :
#   nom unique → (série, du, au, dernière étape faite)
# Une ligne déjà passée ne sert plus à rien et peut être retirée.
A_NOTER = {
    "2026-12-30 tougen 260-262": ("tougen-anki", 260, 262, "edit"),
}

# Des chapitres à faire sortir de la sauvegarde, une seule fois :
#   nom unique → {série: on garde à partir de ce chapitre}
A_RETIRER = {
    "2026-12-30 anciens chapitres": {
        "tougen-anki": 257, "tokyo-underworld": 59, "catenaccio": 93},
}

# Après « Mettre l'avant », le temps pour envoyer les pages. Chaque envoi
# repart pour autant.
POSE_DUREE = 30 * 60

PAS_EQUIPE = ("🔒 C'est réservé à l'équipe. On recrute, d'ailleurs : "
              f"{SITE_URL}/equipe")


class Atelier(Suivi, Relances, Comparaison, Pont, commands.Cog):
    """Suivi de la fabrication, étape par étape."""

    def __init__(self, bot):
        self.bot = bot
        self._store = JSONStore("atelier.json", default={
            "version": VERSION, "fiches": {}, "messages": {}, "fils": {},
            "stock": {}})
        # Un dépôt à la fois par fil : vingt pages arrivent en deux messages
        # presque simultanés, et c'est un seul dépôt.
        self._depots = collections.defaultdict(asyncio.Lock)
        self._migrer()
        if SERVER_KEY == "prod":
            self._noter(A_NOTER)
            self._retirer_anciens(A_RETIRER)

    async def cog_load(self):
        if ATELIER_RELANCE:
            self.relance.start()
        self._demarrage = asyncio.create_task(self._au_demarrage())

    def cog_unload(self):
        self.relance.cancel()
        self._demarrage.cancel()

    # ═══════════════════════════════════════════════
    # Les données
    # ═══════════════════════════════════════════════

    def sauver(self):
        self._store.save()

    def toutes_les_fiches(self) -> list:
        return list(self._store.get("fiches", {}).values())

    def fiche_par_cle(self, cle):
        return self._store.get("fiches", {}).get(cle)

    def fiche(self, manga, chapitre):
        """La fiche d'un chapitre ; « 142 » et « 142.0 » sont le même."""
        exacte = self.fiche_par_cle(chaine.cle_de(manga, chapitre))
        if exacte is not None:
            return exacte
        try:
            n = stocklib.num(chapitre)
        except ValueError:
            return None
        for fiche in self.toutes_les_fiches():
            try:
                if fiche.get("manga") == manga \
                        and stocklib.num(fiche.get("chapitre")) == n:
                    return fiche
            except ValueError:
                continue
        return None

    def en_cours(self) -> list:
        return sorted((f for f in self.toutes_les_fiches()
                       if not f.get("termine")),
                      key=lambda f: f.get("ouvert_le", 0))

    def ouvertes(self, fiche) -> list:
        """Les étapes en cours d'une fiche (pour le statut du bot)."""
        return chaine.ouvertes(fiche)

    def stock(self, manga=None):
        """Les chapitres d'avance : {série: plages}, ou les plages d'une."""
        tout = self._store.setdefault("stock", {})
        return tout if manga is None else tout.get(manga, [])

    def _retirer_stock(self, manga, du, au):
        restant = stocklib.retirer(self.stock(manga), du, au)
        if restant:
            self.stock()[manga] = restant
        else:
            self.stock().pop(manga, None)

    def _migrer(self):
        """Passe les fiches d'avant la refonte au nouveau format, sur place.

        Une copie du fichier est gardée à côté. Les messages Discord, eux,
        sont redessinés une fois le bot connecté.
        """
        if self._store.get("version", 1) >= VERSION:
            return
        fiches = self.toutes_les_fiches()
        if fiches:
            copie = os.path.join(os.path.dirname(self._store.path),
                                 "atelier.avant-refonte.json")
            shutil.copyfile(self._store.path, copie)
        for fiche in fiches:
            fiche.pop("image", None)
            fiche["a_redessiner"] = True
            if fiche.get("fil"):
                fiche["a_relire"] = True
            if any(r.get("de") in ("qcheck", "sortie")
                   for r in fiche.get("retours") or []):
                fiche["qcheck_vu"] = True
            if fiche.get("sortie"):
                fiche["qcheck_vu"] = True
                fiche["postes"] = {}
            else:
                chaine.recalculer(fiche)
        self._store["version"] = VERSION
        self.sauver()
        log.info("Atelier : %d fiche(s) reprises dans le nouveau format",
                 len(fiches))

    def _noter(self, lignes):
        """Reporte l'avancement demandé, une seule fois par ligne."""
        notees = self._store.setdefault("notees", [])
        for nom, (manga, du, au, fait) in lignes.items():
            if nom in notees:
                continue
            par = chaine.titulaire({"manga": manga}, fait)
            for fiche, _ in self._avancer_fiches(manga, [(du, au)], fait, par):
                fiche["a_redessiner"] = True
            self._poser_avance(manga, [(du, au)], fait, par)
            notees.append(nom)
            self.sauver()
            log.info("Atelier : note « %s » reportee", nom)

    def _retirer_anciens(self, lignes):
        """Retire les vieux chapitres demandés, une seule fois par ligne.

        Une copie du fichier est gardée à côté. Sur Discord, les fils et
        leurs pages ne bougent pas.
        """
        notees = self._store.setdefault("notees", [])
        for nom, limites in lignes.items():
            if nom in notees:
                continue
            if os.path.exists(self._store.path):
                shutil.copyfile(self._store.path, os.path.join(
                    os.path.dirname(self._store.path),
                    "atelier.avant-menage.json"))
            partis = []
            for fiche in self.toutes_les_fiches():
                limite = limites.get(fiche.get("manga"))
                try:
                    ancien = limite and stocklib.num(fiche["chapitre"]) < limite
                except ValueError:
                    continue
                if ancien:
                    self._oublier(fiche)
                    partis.append(fiche["cle"])
            for manga, limite in limites.items():
                self._retirer_stock(manga, 0, limite - stocklib.PAS)
            notees.append(nom)
            self.sauver()
            log.info("Atelier : menage « %s », %d fiche(s) : %s", nom,
                     len(partis), ", ".join(partis) or "aucune")

    def _oublier(self, fiche):
        """La fiche quitte les données. Son message et son fil restent."""
        for index, valeur in (("messages", fiche.get("message")),
                              ("fils", fiche.get("fil"))):
            self._store.get(index, {}).pop(str(valeur), None)
        self._store["fiches"].pop(fiche["cle"], None)

    def _avancer_fiches(self, manga, segments, fait, par) -> list:
        """Avance les fiches de ces chapitres. [(fiche, étapes ouvertes)]."""
        avancees = []
        for fiche in self.toutes_les_fiches():
            if fiche.get("manga") != manga or fiche.get("sortie") or not fait:
                continue
            try:
                n = stocklib.num(fiche["chapitre"])
            except ValueError:
                continue
            if any(de <= n <= a for de, a in segments) \
                    and fait not in fiche["etapes"]:
                avancees.append((fiche, chaine.avancer(fiche, fait, par)))
        return avancees

    def _poser_avance(self, manga, segments, fait, par):
        """Met des chapitres d'avance, sauf ceux qui ont une fiche ou sont sortis."""
        for de, a in segments:
            self.stock()[manga] = stocklib.poser(self.stock(manga), stocklib.plage(
                de, a, fait, le=time.time(), par=par))
        for fiche in self.toutes_les_fiches():
            if fiche.get("manga") == manga:
                self._oter_du_stock(manga, fiche["chapitre"])
        for n in self._publies(manga):
            self._oter_du_stock(manga, n)
        self.sauver()

    def _oter_du_stock(self, manga, chapitre) -> bool:
        if stocklib.contient(self.stock(manga), chapitre) is None:
            return False
        n = stocklib.num(chapitre)
        self._retirer_stock(manga, n, n)
        return True

    # ═══════════════════════════════════════════════
    # Le site fait foi : en ligne, c'est sorti
    # ═══════════════════════════════════════════════

    def _publies(self, manga) -> dict:
        """{numéro: date} des chapitres de la série déjà en ligne."""
        data = getattr(self.bot.get_cog("SiteSync"), "data", None)
        return data.published(MANGAS[manga]["name"]) if data else {}

    def _est_publie(self, manga, chapitre) -> bool:
        try:
            return stocklib.num(chapitre) in self._publies(manga)
        except ValueError:
            return False

    async def fermer_les_sorties(self):
        """Ferme les fiches des chapitres en ligne. Appelé à chaque synchro.

        `/release` ne suffit pas : un chapitre peut être mis directement sur
        le site, ou arriver avec deux autres le même jour.
        """
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        for manga in MANGAS:
            publies = self._publies(manga)
            if any([self._oter_du_stock(manga, n) for n in publies]):
                self.sauver()
            for fiche in self.toutes_les_fiches():
                if fiche.get("manga") != manga or fiche.get("sortie") \
                        or fiche.get("reprise") \
                        or not self._est_publie(manga, fiche["chapitre"]):
                    continue
                date = publies[stocklib.num(fiche["chapitre"])]
                try:
                    le = datetime.datetime.fromisoformat(date).timestamp()
                except (TypeError, ValueError):
                    le = None
                await self.cloturer(guild, manga, fiche["chapitre"],
                                    url=manga_url(manga), le=le)
                await asyncio.sleep(1)                  # sans brusquer Discord

    async def _au_demarrage(self):
        """Redessine ce qui doit l'être et confie les étapes sans personne."""
        await self.bot.wait_until_ready()
        # Le site donne les couvertures : on lui laisse le temps d'arriver.
        await asyncio.sleep(20)
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        try:
            for fiche in self.toutes_les_fiches():
                confiees = self._confier(guild, fiche)
                if confiees or fiche.get("a_redessiner"):
                    await self.reecrire(guild, fiche)
                    await asyncio.sleep(1.5)            # sans brusquer Discord
                if confiees:
                    await self._prevenir(guild, fiche, list(confiees))
        except Exception:                              # noqa: BLE001
            log.exception("Atelier : démarrage incomplet")

    # ═══════════════════════════════════════════════
    # Discord : salon, fil, fiche
    # ═══════════════════════════════════════════════

    def _membre(self, interaction):
        """Le membre du serveur derrière un clic, même fait en MP."""
        guild = interaction.guild or self.bot.get_guild(GUILD_ID)
        return guild, (guild.get_member(interaction.user.id) if guild else None)

    def _couverture(self, manga):
        data = getattr(self.bot.get_cog("SiteSync"), "data", None)
        serie = data.get_series(MANGAS.get(manga, {}).get("name", "")) \
            if data else None
        return (data.cover_url(serie, 480) or None) if serie else None

    def _vue(self, guild, fiche):
        return vues.fiche_vue(guild, fiche, self._couverture(fiche.get("manga")))

    async def reecrire(self, guild, fiche):
        """Redessine la fiche là où elle est postée."""
        salon = guild.get_channel(fiche.get("salon") or 0)
        if salon is None or not fiche.get("message"):
            fiche.pop("a_redessiner", None)
            return
        # Un message d'avant la refonte porte un embed et des images :
        # Discord exige de les vider pour passer au nouvel affichage.
        vider = ({"content": None, "embeds": [], "attachments": []}
                 if fiche.get("a_redessiner") else {})
        try:
            await salon.get_partial_message(fiche["message"]).edit(
                view=self._vue(guild, fiche), **vider,
                allowed_mentions=discord.AllowedMentions.none())
        except discord.NotFound:
            log.info("Fiche %s : son message n'existe plus", fiche["cle"])
        except discord.HTTPException as e:
            return log.warning("Fiche %s non reecrite : %s", fiche["cle"], e)
        if fiche.pop("a_redessiner", None):
            self.sauver()

    async def fil(self, guild, fiche):
        """Le fil de la fiche, même archivé."""
        if not fiche.get("fil"):
            return None
        fil = guild.get_thread(fiche["fil"])
        if fil is None:
            try:
                fil = await guild.fetch_channel(fiche["fil"])
            except discord.HTTPException:
                return None
        return fil if isinstance(fil, discord.Thread) else None

    async def dire_dans_le_fil(self, guild, fiche, texte, *boutons):
        """Un message dans le fil du chapitre (à défaut, dans le salon)."""
        cible = await self.fil(guild, fiche) \
            or guild.get_channel(fiche.get("salon") or 0)
        if cible is None:
            return
        vue = ui.View(timeout=None)
        for b in boutons:
            vue.add_item(b)
        try:
            await cible.send(texte, view=vue if boutons else None,
                             allowed_mentions=discord.AllowedMentions(
                                 users=True, roles=True))
        except discord.HTTPException as e:
            log.warning("Fil de %s : message non envoye : %s", fiche["cle"], e)

    def _confier(self, guild, fiche) -> dict:
        """Donne chaque étape libre à son titulaire. Rend {étape: membre}.

        Sauf s'il l'a déjà rendue : le métier prend alors le relais.
        """
        confiees = {}
        for etape in chaine.ouvertes(fiche):
            poste = chaine.poste(fiche, etape)
            qui = chaine.titulaire(fiche, etape)
            membre = guild.get_member(qui) if qui else None
            if (membre is None or poste.get("pris_par")
                    or qui in (poste.get("rendu_par") or [])):
                continue
            chaine.attribuer(fiche, etape, qui)
            confiees[etape] = membre
        if confiees:
            self.sauver()
        return confiees

    async def _prevenir(self, guild, fiche, etapes):
        """« À toi » — à la personne dessus, sinon à son métier."""
        for etape in etapes:
            membre = tient(guild, fiche, etape)
            detail = vues.echeance(fiche, etape)
            boutons = [vues.bouton_etape(guild, fiche, etape)]
            consigne = "Glisse tes pages ici, puis clique."
            if etape == "qcheck":
                boutons.append(vues.bouton("voir", "", fiche["cle"],
                                           "Avant / après", "🔍"))
                consigne = ("Glisse ici les pages que tu corriges, avec le même "
                            "nom de fichier, puis clique.")
            quoi = f"{chaine.emoji(etape)} **{chaine.LE[etape]}** de " \
                   f"**{chaine.titre(fiche)}**"
            if membre is not None:
                texte = f"{membre.mention} — à toi : {quoi}" \
                        + (f", {detail}." if detail else ".") \
                        + f"\n-# {consigne}"
            else:
                role = role_du_metier(guild, etape)
                texte = (f"{role.mention} — " if role else "") \
                    + f"qui prend {quoi} ?"
            note = self._note_avant(fiche, etape)
            await self.dire_dans_le_fil(guild, fiche, texte + note, *boutons)

    @staticmethod
    def _note_avant(fiche, etape) -> str:
        """Le mot laissé par l'étape d'avant : c'est ici qu'il sert."""
        notes = []
        for avant in chaine.prealables(etape):
            note = ((fiche.get("etapes") or {}).get(avant) or {}).get("note")
            if note:
                notes.append(f"\n> {chaine.NOMS[avant]} : {vues.couper(note, 400)}")
        return "".join(notes)

    # ═══════════════════════════════════════════════
    # L'aiguillage des boutons
    # ═══════════════════════════════════════════════

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type is not discord.InteractionType.component:
            return
        identifiant = (interaction.data or {}).get("custom_id") or ""
        if identifiant.startswith("lanortrad:atelier_"):
            return await self._ancien_bouton(interaction)
        if not identifiant.startswith(vues.PREFIXE + ":"):
            return
        _, action, arg, cle = identifiant.split(":", 3)
        try:
            await self._aiguiller(interaction, action, arg, cle)
        except Exception as erreur:                    # noqa: BLE001
            log.exception("Atelier : bouton %s", identifiant)
            await signaler(self.bot, f"atelier · {action}", erreur,
                           qui=interaction.user)
            await _repondre(interaction, MESSAGE_INTERNE)

    async def _ancien_bouton(self, interaction):
        """Un clic sur une fiche pas encore redessinée."""
        cle = self._store.get("messages", {}).get(str(interaction.message.id))
        fiche = self.fiche_par_cle(cle)
        await self._dire(interaction, "🔄 L'atelier a changé : la fiche se met "
                                      "à jour, reclique dans un instant."
                         if fiche else "❌ Cette fiche n'existe plus.")
        if fiche:
            fiche["a_redessiner"] = True
            await self.reecrire(interaction.guild, fiche)

    async def _aiguiller(self, interaction, action, arg, cle):
        guild, membre = self._membre(interaction)
        if membre is None or not est_equipe(membre):
            return await self._dire(interaction, PAS_EQUIPE)

        if action == "onglet":
            return await interaction.response.edit_message(
                view=self._onglet(guild, membre, arg))
        if action in ("ajouter", "avance"):
            return await interaction.response.send_modal(formulaires.Ajouter(
                en_cours=action == "ajouter" and arg != "avance"))
        if action == "avance-retirer":
            if not est_staff(membre):
                return await self._dire(interaction, "🔒 C'est réservé au staff.")
            return await interaction.response.send_modal(
                formulaires.AvanceRetirer(list(self.stock())))
        if action == "site":
            return await self._envoyer_au_site(interaction, membre)

        if action == "ouvrir-pages":
            return await self._ouvrir_pour_pages(interaction, guild, membre, cle)

        if action == "choisir":         # le menu de « Tout l'atelier »
            cle = interaction.data["values"][0]
        fiche = self.fiche_par_cle(cle)
        if fiche is None:
            return await self._dire(interaction, "❌ Cette fiche n'existe plus.")

        if action == "choisir":
            return await interaction.response.send_message(
                view=self._vue(guild, fiche), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        if action == "choix":           # le menu « ⋯ » : la valeur dit quoi
            action, _, arg = interaction.data["values"][0].partition(":")

        if action in ("prendre", "saisir"):
            await self._prendre(interaction, guild, membre, fiche, arg,
                                depuis_liste=action == "saisir")
        elif action == "fini":
            await self._ouvrir_fini(interaction, guild, membre, fiche, arg)
        elif action in ("rendre", "temps", "compter"):
            await self._sur_mon_etape(interaction, guild, membre, fiche,
                                      action, arg)
        elif action == "renvoyer":
            await self._ouvrir_renvoi(interaction, membre, fiche)
        elif action == "autre":
            options = vues.autres_actions(membre, fiche)
            if not options:
                return await self._dire(interaction, "Rien d'autre à faire ici.")
            await interaction.response.send_message(
                view=vues.menu_autre(membre, fiche), ephemeral=True,
                content=f"**{chaine.titre(fiche)}**")
        elif action == "date":
            await interaction.response.send_modal(formulaires.Date(fiche))
        elif action == "total":
            await interaction.response.send_modal(formulaires.Total(fiche))
        elif action == "replacer":
            if not est_staff(membre):
                return await self._dire(interaction, "🔒 C'est réservé au staff.")
            await interaction.response.send_modal(formulaires.Replacer(fiche))
        elif action in ("supprimer", "supprimer-oui"):
            await self._supprimer(interaction, guild, membre, fiche,
                                  confirme=action == "supprimer-oui")
        elif action == "voir":
            await self.montrer_comparaison(interaction, guild, fiche)
        elif action == "panneau":
            await interaction.response.send_message(
                view=vues.pages_vue(fiche, suivante=self._suivante(fiche)),
                ephemeral=True)
        elif action == "poser":
            await self._poser(interaction, guild, membre, fiche, arg)
        elif action == "page":
            await self._tourner(interaction, guild, fiche, int(arg[:-1]), arg[-1])
        elif action == "aller":
            await self._tourner(interaction, guild, fiche,
                                int(interaction.data["values"][0]), arg)
        elif action == "ranger":
            await self._proposer_rangement(interaction, fiche, arg)
        elif action == "ranger-en":
            await self._reranger(interaction, guild, fiche, arg)

    @staticmethod
    async def _dire(interaction, texte, **options):
        """Une réponse que seule la personne voit."""
        if interaction.response.is_done():
            await interaction.followup.send(texte, ephemeral=True, **options)
        else:
            await interaction.response.send_message(texte, ephemeral=True, **options)

    async def fiche_modifiee(self, interaction, fiche, texte=None):
        """Après une action : on enregistre, on redessine, on répond."""
        self.sauver()
        guild = interaction.guild or self.bot.get_guild(GUILD_ID)
        message = interaction.message
        if message is not None and message.id == fiche.get("message") \
                and not interaction.response.is_done():
            await interaction.response.edit_message(view=self._vue(guild, fiche))
            if texte:
                await self._dire(interaction, texte)
            return
        if texte:
            await self._dire(interaction, texte)
        elif not interaction.response.is_done():
            await interaction.response.defer()
        await self.reecrire(guild, fiche)

    # ═══════════════════════════════════════════════
    # Prendre, finir, rendre
    # ═══════════════════════════════════════════════

    def _obstacle(self, guild, membre, fiche, etape):
        """Pourquoi cette personne ne peut pas agir sur l'étape, ou None."""
        if etape not in chaine.ouvertes(fiche):
            fait = (fiche.get("etapes") or {}).get(etape)
            if fait or fiche.get("termine"):
                return f"✅ {chaine.maj(chaine.LE[etape])}, c'est déjà fait."
            attend = chaine.enumerer(
                chaine.LE[e] for e in chaine.manque(fiche, etape))
            return f"⏳ Pas encore : il manque {attend}."
        if not peut(membre, etape, fiche):
            return f"🔒 {chaine.maj(chaine.LE[etape])}, c'est un autre métier."
        autre = tient(guild, fiche, etape)
        if autre is not None and autre != membre and not est_staff(membre):
            return f"🙋 {autre.display_name} est déjà dessus."
        return None

    async def _prendre(self, interaction, guild, membre, fiche, etape,
                       *, depuis_liste=False):
        autre = tient(guild, fiche, etape)
        obstacle = self._obstacle(guild, membre, fiche, etape)
        if obstacle is None and autre is not None:
            obstacle = ("🙋 Tu es déjà dessus." if autre == membre
                        else f"🙋 {autre.display_name} est déjà dessus.")
        if obstacle:
            return await self._dire(interaction, obstacle)

        chaine.attribuer(fiche, etape, membre.id)
        self.sauver()
        log.info("Atelier : %s (%s) pris par %s", fiche["cle"], etape, membre)
        if depuis_liste:
            await interaction.response.edit_message(
                view=self._onglet(guild, membre, "moi"))
            return await self.reecrire(guild, fiche)
        detail = vues.echeance(fiche, etape)
        await self.fiche_modifiee(
            interaction, fiche, f"🙋 C'est à toi : **{chaine.LE[etape]}** de "
            f"**{chaine.titre(fiche)}**" + (f", {detail}." if detail else "."))

    async def _ouvrir_fini(self, interaction, guild, membre, fiche, etape):
        obstacle = self._obstacle(guild, membre, fiche, etape)
        if obstacle:
            return await self._dire(interaction, obstacle)
        await interaction.response.send_modal(formulaires.Fini(fiche, etape))

    async def faire_fini(self, interaction, fiche, etape, *, note, lien):
        guild, membre = self._membre(interaction)
        obstacle = self._obstacle(guild, membre, fiche, etape)
        if obstacle:                    # la fiche a bougé pendant la saisie
            return await self._dire(interaction, obstacle)

        nouvelles = chaine.finir(fiche, etape, membre.id, note=note, lien=lien)
        self._confier(guild, fiche)
        log.info("Atelier : %s — %s fini par %s", fiche["cle"], etape, membre)

        if fiche["termine"]:
            suite = "le chapitre est **prêt à sortir** 🎉"
        elif nouvelles:
            suite = "la suite est prévenue"
        else:
            attend = chaine.enumerer(
                chaine.LE[e] for e in chaine.ouvertes(fiche))
            suite = f"on attend encore {attend}"
        await self.fiche_modifiee(
            interaction, fiche, f"✅ **{chaine.NOMS[etape]}** fini, {suite}.")

        if fiche["termine"]:
            boutons = []
            if pages.version(fiche, "qcheck"):
                boutons.append(vues.bouton("voir", "", fiche["cle"],
                                           "Avant / après", "🔍"))
            await self.dire_dans_le_fil(
                guild, fiche, f"🎉 **{chaine.titre(fiche)}** est prêt à sortir. "
                              "`/release` le publie et ferme la fiche."
                + self._note_avant(fiche, chaine.DERNIERE), *boutons)
        else:
            await self._prevenir(guild, fiche, nouvelles)
        await self.suivi_public(guild, fiche)

    async def _sur_mon_etape(self, interaction, guild, membre, fiche, action, etape):
        """Rendre, demander du temps, dire où on en est."""
        qui = chaine.preneur(fiche, etape)
        if etape not in chaine.ouvertes(fiche) or not qui:
            return await self._dire(interaction, "ℹ️ Personne n'est sur cette étape.")
        if qui != membre.id and (action == "temps" or not est_staff(membre)):
            return await self._dire(interaction, "🔒 C'est à la personne qui "
                                                 "est dessus de le faire.")
        if action == "compter":
            return await interaction.response.send_modal(
                formulaires.Compter(fiche, etape))

        if action == "rendre":
            chaine.rendre(fiche, etape)
            log.info("Atelier : %s (%s) rendu par %s", fiche["cle"], etape, membre)
            await self.fiche_modifiee(
                interaction, fiche, f"↩️ {chaine.maj(chaine.LE[etape])} est de "
                                    "nouveau libre.")
            return await self._prevenir(guild, fiche, [etape])

        poste = chaine.poste(fiche, etape)
        if not poste.get("echeance"):
            return await self._dire(interaction, "ℹ️ Pas de date sur cette "
                                                 "étape : prends ton temps.")
        if poste.get("rallonges", 0) >= ATELIER_RALLONGE_MAX:
            return await self._dire(
                interaction, f"⚠️ C'est déjà repoussé {ATELIER_RALLONGE_MAX} "
                             "fois. Le mieux est de rendre l'étape, tu pourras "
                             "la reprendre.")
        chaine.rallonger(fiche, etape)
        await self.fiche_modifiee(
            interaction, fiche, f"⏰ {ATELIER_RALLONGE_JOURS} jours de plus : à "
            f"rendre {vues.quand(chaine.poste(fiche, etape)['echeance'])}.")

    async def faire_compte(self, interaction, fiche, etape, faites, total):
        if etape not in chaine.ouvertes(fiche):
            return await self._dire(interaction, "✅ Cette étape est déjà finie.")
        if total:
            fiche["pages"] = total
        fiche.setdefault("avancement", {})[etape] = faites
        await self.fiche_modifiee(
            interaction, fiche, f"📄 C'est noté : {vues.jauge(fiche, etape) or '0'}")
        guild = interaction.guild or self.bot.get_guild(GUILD_ID)
        await self.suivi_public(guild, fiche, maj=True)

    # ═══════════════════════════════════════════════
    # Renvoyer, corriger, supprimer
    # ═══════════════════════════════════════════════

    async def _ouvrir_renvoi(self, interaction, membre, fiche):
        de = vues.renvoi_par(membre, fiche)
        if fiche.get("sortie"):
            return await self._dire(interaction, "🚀 Ce chapitre est déjà sorti.")
        if de is None:
            return await self._dire(
                interaction, "🔒 Renvoyer, c'est à la personne dont c'est le tour.")
        cibles = [e for e in chaine.TRAVAIL
                  if e in fiche["etapes"] and e != de]
        await interaction.response.send_modal(
            formulaires.Renvoi(fiche, cibles, de))

    async def faire_renvoi(self, interaction, fiche, cible, motif, de):
        guild, membre = self._membre(interaction)
        if cible not in (fiche.get("etapes") or {}) or fiche.get("sortie") \
                or vues.renvoi_par(membre, fiche) is None:
            return await self._dire(interaction, "⚠️ La fiche a bougé entre-temps.")

        auteur, _ = chaine.renvoyer(fiche, cible, membre.id, motif, de=de)
        # C'est son travail, elle sait où chercher : la personne qui avait
        # fait l'étape la reprend. Si elle est partie, le titulaire.
        repreneur = guild.get_member(auteur or 0)
        if repreneur is not None and peut(repreneur, cible, fiche):
            chaine.attribuer(fiche, cible, repreneur.id)
        self._confier(guild, fiche)
        repreneur = tient(guild, fiche, cible)
        log.info("Atelier : %s renvoye au %s par %s", fiche["cle"], cible, membre)
        await self.fiche_modifiee(
            interaction, fiche, f"🔁 {chaine.maj(chaine.LE[cible])} est à "
            "reprendre, " + (f"{repreneur.display_name} est prévenu·e."
                             if repreneur else "le métier est prévenu."))

        role = role_du_metier(guild, cible)
        qui = repreneur.mention if repreneur else role.mention if role else ""
        detail = vues.echeance(fiche, cible)
        await self.dire_dans_le_fil(
            guild, fiche,
            f"🔁 {qui} — {chaine.LE[cible]} est à reprendre :\n> "
            + motif.replace("\n", "\n> ")
            + "\n-# Glisse ici les pages corrigées (même nom de fichier), puis "
              "clique." + (f" {chaine.maj(detail)}." if detail else ""),
            vues.bouton_etape(guild, fiche, cible))

    async def faire_replacement(self, interaction, fiche, etape):
        guild, membre = self._membre(interaction)
        if not est_staff(membre):
            return await self._dire(interaction, "🔒 C'est réservé au staff.")
        rouverte = bool(fiche.get("sortie"))
        chaine.replacer(fiche, etape, membre.id)
        if self._est_publie(fiche["manga"], fiche["chapitre"]):
            fiche["reprise"] = True     # sinon la synchro la refermerait
        self._confier(guild, fiche)
        log.info("Atelier : %s remis a %s par %s", fiche["cle"], etape, membre)
        await self.fiche_modifiee(
            interaction, fiche, "🔧 C'est corrigé : " + (
                "prêt à sortir." if fiche["termine"] else "à faire, "
                + chaine.enumerer(chaine.LE[e] for e in chaine.ouvertes(fiche))
                + "."))
        fil = await self.fil(guild, fiche) if rouverte else None
        if fil is not None:
            try:
                await fil.edit(archived=False, locked=False)
            except discord.HTTPException as e:
                log.info("Fil de %s non rouvert : %s", fiche["cle"], e)

    async def _supprimer(self, interaction, guild, membre, fiche, *, confirme):
        ouvreur = ((fiche.get("etapes") or {}).get("pages") or {}).get("par")
        if ouvreur != membre.id and not est_staff(membre):
            return await self._dire(interaction, "🔒 C'est réservé au staff et à "
                                                 "la personne qui a ouvert la fiche.")
        if not confirme:
            vue = ui.View(timeout=None)
            vue.add_item(vues.bouton("supprimer-oui", "", fiche["cle"],
                                     "Supprimer la fiche", "🗑️", Style.danger))
            return await self._dire(
                interaction, f"Supprimer la fiche de **{chaine.titre(fiche)}** ? "
                             "Le fil et ses pages restent, mais le bot oublie "
                             "le chapitre, avant/après compris.", view=vue)

        self._oublier(fiche)
        self.sauver()
        log.info("Atelier : %s supprime par %s", fiche["cle"], membre)
        await interaction.response.edit_message(
            content=f"🗑️ **{chaine.titre(fiche)}** a quitté l'atelier.", view=None)
        salon = guild.get_channel(fiche.get("salon") or 0)
        if salon is not None and fiche.get("message"):
            try:
                await salon.get_partial_message(fiche["message"]).delete()
            except discord.HTTPException:
                pass

    # ═══════════════════════════════════════════════
    # Les pages déposées dans le fil
    # ═══════════════════════════════════════════════

    def _etape_du_depot(self, guild, membre, fiche):
        """À quelle étape appartiennent les pages que cette personne dépose ?"""
        if fiche.get("termine"):
            return "qcheck"             # une correction de dernière minute
        en_cours = chaine.ouvertes(fiche)
        # Une trad est un texte : entre le clean et la trad, des images
        # sont celles du clean.
        en_cours.sort(key=lambda e: e == "trad")
        for test in (lambda e: chaine.preneur(fiche, e) == membre.id,
                     lambda e: du_metier(membre, e, fiche)):
            for etape in en_cours:
                if test(etape):
                    return etape
        if du_metier(membre, "pages", fiche):
            return "pages"
        return en_cours[0] if len(en_cours) == 1 else None

    @staticmethod
    def _editeur(fiche):
        """Qui a fait l'edit, même si un renvoi l'a rouvert depuis."""
        edit = (fiche.get("etapes") or {}).get("edit")
        if edit:
            return edit.get("par")
        return next((r.get("auteur") for r in reversed(fiche.get("retours") or [])
                     if r.get("vers") == "edit"), chaine.preneur(fiche, "edit"))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if (message.author.bot or not message.attachments
                or not isinstance(message.author, discord.Member)):
            return
        fiche, version = self._destination(message.channel, message.author)
        if fiche is None:
            return
        fichiers = images_de(message)
        if not fichiers:
            if any(pages.extension(p.filename) in pages.ARCHIVES
                   for p in message.attachments):
                await message.reply(
                    "📦 Je ne sais pas ouvrir les archives. Pour que je compte "
                    "les pages (et pour l'avant/après), glisse les images, dix "
                    "par message.", mention_author=False)
            return

        async with self._depots[message.channel.id]:
            await self._recevoir(message, fiche, fichiers, version)

    def _destination(self, salon, membre) -> tuple:
        """(fiche, version choisie ou None) des pages qui arrivent ici.

        « Mettre l'avant » passe d'abord : la personne vient de dire ce
        qu'elle envoie, où qu'elle soit. Sinon, le fil dit le chapitre.
        """
        pose = self._store.get("poses", {}).get(f"{salon.id}:{membre.id}")
        if pose and pose["fin"] > time.time():
            fiche = self.fiche_par_cle(pose["cle"])
            if fiche is not None:
                return fiche, pose["e"]
        fiche = self.fiche_par_cle(
            self._store.get("fils", {}).get(str(salon.id)))
        if fiche is None or fiche.get("sortie"):
            return None, None
        return fiche, None

    def _retenir_pose(self, salon, membre, fiche, version):
        """Les prochaines images de `membre` ici sont cette version."""
        maintenant = time.time()
        poses = {k: p for k, p in self._store.get("poses", {}).items()
                 if p["fin"] > maintenant}
        poses[f"{salon.id}:{membre.id}"] = {
            "cle": fiche["cle"], "e": version, "fin": maintenant + POSE_DUREE}
        self._store["poses"] = poses
        self.sauver()

    async def _poser(self, interaction, guild, membre, fiche, version):
        """« Mettre l'avant » / « Mettre l'après »."""
        ici = interaction.channel
        lieu = ici if isinstance(ici, discord.Thread) \
            else await self.fil(guild, fiche)
        if lieu is None or (lieu is not ici and fiche.get("sortie")):
            return await self._dire(
                interaction, "Ouvre un fil où tu veux, et relance `/avant_apres` "
                             "dedans : tu y enverras les pages.")
        if lieu is ici:
            droits = interaction.app_permissions
            if not (droits.view_channel and droits.read_message_history
                    and droits.send_messages_in_threads):
                return await self._dire(
                    interaction, "❌ Je n'ai pas le droit de lire ou d'écrire "
                                 "dans ce fil. `/perms_salons` règle les droits.")
            try:
                await lieu.join()       # sinon un fil privé reste muet
            except discord.HTTPException as e:
                log.info("Fil %s non rejoint : %s", lieu.id, e)
        self._retenir_pose(lieu, membre, fiche, version)

        nb = len(pages.version(fiche, version))
        texte = (f"📤 **{vues.VERSIONS[version]} · {chaine.titre(fiche)}**\n"
                 f"Envoie maintenant les images "
                 f"{'ici' if lieu is ici else f'dans <#{lieu.id}>'}, dix par "
                 "message. Je te réponds dès qu'elles arrivent.\n-# ")
        texte += ("Ce sont les pages de l'edit, avant toute correction."
                  if version == "edit" else
                  "Tout le chapitre, ou seulement les pages corrigées : je trouve "
                  "ce qui a changé. Garde les mêmes noms de fichier.")
        if nb:
            texte += (f"\n-# J'en ai déjà {nb} : une page du même nom remplace "
                      "l'ancienne.")
        await self._dire(interaction, texte)

    def _suivante(self, fiche):
        """La fiche du chapitre d'après, s'il est encore dans l'atelier."""
        try:
            n = int(stocklib.num(fiche["chapitre"])) + 1
        except ValueError:
            return None
        suivante = self.fiche(fiche["manga"], n)
        return suivante if suivante and not suivante.get("sortie") else None

    async def _recevoir(self, message, fiche, fichiers, version=None):
        """Range les pages d'un message, et le dit."""
        guild, membre = message.guild, message.author
        if message.channel.id == fiche.get("fil"):
            await self.relire_fil(message.channel, fiche, avant=message)
        if version:
            etape, etapes = version, [version] * len(fichiers)
            self._retenir_pose(message.channel, membre, fiche, version)
            if version == "qcheck":
                fiche["qcheck_vu"] = True
        else:
            etape = self._etape_du_depot(guild, membre, fiche)
            # Sans indice, on demande plutôt que de deviner.
            etapes = pages.ranger(
                fiche, etape or "pages", [n for _, n in fichiers],
                corrige=(self._editeur(fiche) != membre.id
                         and du_metier(membre, "qcheck", fiche)))
        pages.ajouter(fiche, message.id, fichiers, etapes, membre.id,
                      message.created_at.timestamp(), message.channel.id)

        # Déposer ses pages, c'est être dessus.
        if (etape in chaine.ouvertes(fiche)
                and tient(guild, fiche, etape) is None
                and du_metier(membre, etape, fiche)):
            chaine.attribuer(fiche, etape, membre.id)
        self.sauver()
        await self._accuser(message, guild, membre, fiche, etapes,
                            sur=bool(etape), version=version)
        await self.reecrire(guild, fiche)
        if not fiche.get("sortie"):
            await self.suivi_public(guild, fiche, maj=True)

    async def _accuser(self, message, guild, membre, fiche, etapes, *, sur,
                       version=None):
        """« 📥 Edit : 20/20 » — un seul message, réécrit tant que ça continue."""
        rangees = [e for e in chaine.ETAPES if e in etapes]
        dernier = fiche.get("accuse") or {}
        suite = (dernier.get("etapes") == rangees and dernier.get("par") == membre.id
                 and dernier.get("salon", fiche.get("fil")) == message.channel.id
                 and time.time() - dernier.get("le", 0) < pages.MEME_DEPOT)
        premier = min(dernier["premier"], message.id) if suite else message.id

        if not sur:
            contenu = "📥 Bien reçu, mais ces pages sont pour quelle étape ?"
            vue = self._vue_rangement(fiche, f"{premier}-{message.id}")
        else:
            contenu, vue = self._texte_depot(guild, membre, fiche, rangees,
                                             f"{premier}-{message.id}", version)
        fil = message.channel
        try:
            if suite:
                # Supprimé puis reposté : il reste sous les dernières pages.
                await fil.get_partial_message(dernier["message"]).delete()
        except discord.HTTPException:
            pass
        try:
            accuse = await fil.send(contenu, view=vue,
                                    allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            return log.warning("Accuse de %s non envoye : %s", fiche["cle"], e)
        fiche["accuse"] = {"message": accuse.id, "premier": premier,
                           "salon": fil.id,
                           "etapes": rangees, "par": membre.id, "le": time.time()}
        self.sauver()

    def _texte_depot(self, guild, membre, fiche, rangees, lot, version=None):
        """`version` : « avant » ou « après », si la personne l'a choisie."""
        lignes = []
        for etape in rangees:
            if version:
                # Son fil peut servir à plusieurs chapitres : on dit lequel.
                n = len(pages.version(fiche, version))
                lignes.append(f"📥 **{vues.VERSIONS[version]} · "
                              f"{chaine.titre(fiche)}** : {n} "
                              f"page{'s' if n > 1 else ''}")
            elif etape == "qcheck":
                n = len(pages.version(fiche, "qcheck"))
                lignes.append(f"🔍 **Pages corrigées** : {n}. L'avant/après "
                              "est à jour.")
            else:
                suffixe = " (version d'avant Q-check)" if (
                    etape == "edit" and fiche.get("qcheck_vu")) else ""
                lignes.append(f"📥 **{chaine.NOMS[etape]}**{suffixe} : "
                              f"{vues.jauge(fiche, etape)}")
        vue = ui.View(timeout=None)
        a_finir = next((e for e in chaine.ouvertes(fiche)
                        if chaine.preneur(fiche, e) == membre.id
                        and (e in rangees or rangees == ["qcheck"])), None)
        total = pages.total(fiche)
        if a_finir and (rangees == ["qcheck"] or not total
                        or pages.fait(fiche, a_finir) >= total):
            vue.add_item(vues.bouton("fini", a_finir, fiche["cle"],
                                     "C'est fini", "✅", Style.success))
        manque = [e for e in vues.VERSIONS if not pages.version(fiche, e)]
        if version and manque:
            vue.add_item(vues.bouton_mettre(fiche, manque[0]))
        elif "qcheck" in rangees or version:
            vue.add_item(vues.bouton("voir", "", fiche["cle"],
                                     "Avant / après", "🔍"))
        suivante = self._suivante(fiche) if version else None
        if suivante is not None:
            vue.add_item(vues.bouton_suivant(suivante))
        vue.add_item(vues.bouton("ranger", lot, fiche["cle"],
                                 "Ce n'est pas la bonne étape"))
        return "\n".join(lignes), vue

    @staticmethod
    def _vue_rangement(fiche, lot):
        """Un menu pour dire de quelle étape sont des pages."""
        libelles = {"edit": "Edit — la version d'avant Q-check",
                    "qcheck": "Q-check — des pages corrigées"}
        vue = ui.View(timeout=None)
        vue.add_item(ui.Select(
            custom_id=f"{vues.PREFIXE}:ranger-en:{lot}:{fiche['cle']}",
            placeholder="Ces pages, c'est…",
            options=[discord.SelectOption(
                value=e, emoji=chaine.emoji(e),
                label=libelles.get(e, chaine.NOMS[e])) for e in chaine.TRAVAIL]
            + [discord.SelectOption(value="rien", emoji="🚫",
                                    label="Rien de tout ça : ne les compte pas")]))
        return vue

    async def _proposer_rangement(self, interaction, fiche, lot):
        await interaction.response.edit_message(
            content="📥 Ces pages sont pour quelle étape ?",
            view=self._vue_rangement(fiche, lot))

    async def _reranger(self, interaction, guild, fiche, lot):
        premier, dernier = (int(x) for x in lot.split("-"))
        etape = interaction.data["values"][0]
        pages.reclasser(fiche, premier, dernier,
                        None if etape == "rien" else etape)
        fiche.pop("accuse", None)       # le prochain dépôt repart de zéro
        self.sauver()
        if etape == "rien":
            contenu, vue = "🚫 D'accord, ces pages ne comptent pas.", None
        else:
            _, membre = self._membre(interaction)
            contenu, vue = self._texte_depot(guild, membre, fiche, [etape], lot)
        await interaction.response.edit_message(content=contenu, view=vue)
        await self.reecrire(guild, fiche)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        """Des pages supprimées ne comptent plus, où qu'elles aient été."""
        for fiche in self.toutes_les_fiches():
            if pages.oublier(fiche, payload.message_id):
                self.sauver()
                guild = self.bot.get_guild(GUILD_ID)
                if guild is not None:
                    await self.reecrire(guild, fiche)
                return

    # ═══════════════════════════════════════════════
    # L'avant/après
    # ═══════════════════════════════════════════════

    async def montrer_comparaison(self, interaction, guild, fiche):
        await interaction.response.defer(ephemeral=True, thinking=True)
        resultat = await self.comparer(guild, fiche)
        if not resultat.changees:
            return await interaction.followup.send(
                view=vues.pages_vue(fiche, self._rien_a_comparer(fiche, resultat),
                                    self._suivante(fiche)), ephemeral=True)
        vue, fichier = await self._page_comparee(guild, fiche, resultat, 0, "z")
        await interaction.followup.send(
            view=vue, **({"file": fichier} if fichier else {}), ephemeral=True)

    async def _tourner(self, interaction, guild, fiche, index, mode):
        await interaction.response.defer()
        resultat = await self.comparer(guild, fiche)
        if not resultat.changees:
            return await self._dire(interaction, self._rien_a_comparer(fiche, resultat))
        index = max(0, min(index, len(resultat.changees) - 1))
        vue, fichier = await self._page_comparee(guild, fiche, resultat, index, mode)
        await interaction.edit_original_response(
            view=vue, attachments=[fichier] if fichier else [])

    async def _page_comparee(self, guild, fiche, resultat, index, mode):
        paire = resultat.changees[index]
        try:
            image, nb, totale = await self.dessiner(guild, fiche, paire, mode)
        except (LookupError, OSError, ValueError):
            return vues.message(
                f"❌ {pages.nom_page(fiche, paire[0])} n'est plus dans le fil.",
                vues.bouton("page", f"{index + 1}{mode}", fiche["cle"],
                            "Page suivante", "▶️",
                            actif=index + 1 < len(resultat.changees))), None
        return (vues.comparaison_vue(fiche, resultat, index, mode, nb, totale),
                discord.File(io.BytesIO(image), filename=vues.IMAGE))

    @staticmethod
    def _rien_a_comparer(fiche, resultat) -> str:
        """Pourquoi il n'y a rien à montrer, et ce qu'il faut faire."""
        avant, apres = (pages.version(fiche, e) for e in vues.VERSIONS)
        if not avant and not apres:
            return "Il me faut les deux versions pour comparer."
        if not avant:
            return ("Il me manque l'avant : les pages de l'edit, telles "
                    "qu'elles étaient avant les corrections.")
        if not apres:
            return ("Aucune page corrigée pour l'instant. Seules celles que le "
                    "Q-check a changées suffisent, avec le même nom de fichier.")
        if resultat.seules:
            noms = ", ".join(f"`{vues.couper(x['n'], 60)}`"
                             for x in resultat.seules[:5])
            return (f"Je n'arrive pas à relier {noms} aux pages d'avant. Garde "
                    "le même nom de fichier (ou au moins le même numéro de "
                    "page) et renvoie-les.")
        if resultat.illisibles:
            return ("Je ne retrouve plus ces pages : le message ou le fil a été "
                    "supprimé. Renvoie-les.")
        return (f"Aucune différence : les {resultat.identiques} page(s) d'après "
                "sont identiques à celles d'avant.")

    # ═══════════════════════════════════════════════
    # Ouvrir et fermer une fiche
    # ═══════════════════════════════════════════════

    def _salon(self, guild):
        for cle in (ATELIER_CHANNEL, "raws_archive", "workshop_chat"):
            salon = guild.get_channel(CHANNELS.get(cle) or 0)
            if salon is not None:
                return salon
        return None

    async def ouvrir_fiche(self, interaction, manga, chapitre, total, *, note, lien):
        guild, membre = self._membre(interaction)
        existante = self.fiche(manga, chapitre)
        if existante is not None:
            return await self._dire(
                interaction, f"Ce chapitre a déjà sa fiche : {existante.get('url')}")
        salon = self._salon(guild)
        if salon is None:
            return await self._dire(
                interaction, "❌ Je ne trouve pas le salon de l'atelier. Il "
                             "s'appelle `pages-raws` d'habitude.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            fiche = await self._creer_fiche(guild, membre, salon, manga, chapitre,
                                            total, note=note, lien=lien)
        except discord.HTTPException as e:
            return await self._dire(interaction, self._refus_salon(salon, e))
        ou = f"<#{fiche['fil']}>" if fiche.get("fil") else fiche["url"]
        await self._dire(interaction, f"✅ **{chaine.titre(fiche)}** est ouvert. "
                                      f"Glisse les pages ici : {ou}")
        await self._prevenir(guild, fiche, chaine.ouvertes(fiche))
        await self.suivi_public(guild, fiche)

    @staticmethod
    def _refus_salon(salon, erreur) -> str:
        return (f"❌ Je n'ai pas pu écrire dans {salon.mention} (`{erreur}`). "
                "`/perms_salons` règle les droits.")

    async def _creer_fiche(self, guild, membre, salon, manga, chapitre, total=None,
                           *, note=None, lien=None, fait=None):
        """Poste la fiche et ouvre son fil. Lève discord.HTTPException."""
        maintenant = time.time()
        fiche = {
            "cle": chaine.cle_de(manga, chapitre), "manga": manga,
            "chapitre": chapitre, "pages": total, "salon": salon.id,
            "ouvert_le": maintenant, "lots": [], "etapes": {
                "pages": {"par": membre.id, "le": maintenant, "note": note,
                          "lien": lien}},
        }
        # D'avance ? La fiche reprend là où en est le chapitre.
        avance = stocklib.contient(self.stock(manga), chapitre)
        if avance is not None:
            for etape in chaine.ETAPES[1:stocklib.rang(avance.get("fait")) + 1]:
                fiche["etapes"][etape] = {
                    "par": avance.get("par") or membre.id, "stock": True,
                    "le": avance.get("le") or maintenant,
                    "note": None, "lien": None}
        chaine.avancer(fiche, fait or "pages", membre.id)
        if self._est_publie(manga, chapitre):
            fiche["reprise"] = True     # refait exprès : la synchro n'y touche pas

        message = await salon.send(view=self._vue(guild, fiche),
                                   allowed_mentions=discord.AllowedMentions.none())
        fiche.update(message=message.id, url=message.jump_url)
        self._store.setdefault("fiches", {})[fiche["cle"]] = fiche
        self._store.setdefault("messages", {})[str(message.id)] = fiche["cle"]
        self._oter_du_stock(manga, chapitre)
        self._confier(guild, fiche)
        self.sauver()
        log.info("Atelier : %s ouvert par %s", fiche["cle"], membre)

        await self._ouvrir_fil(message, fiche)
        await self.reecrire(guild, fiche)
        return fiche

    async def _ouvrir_fil(self, message, fiche):
        if not ATELIER_FIL:
            return
        nom = MANGAS.get(fiche["manga"], {}).get("name", "?")
        try:
            fil = await message.create_thread(
                name=f"{nom} ch. {fiche['chapitre']}"[:100],
                auto_archive_duration=ATELIER_FIL_ARCHIVE)
            fiche["fil"] = fil.id
            self._store.setdefault("fils", {})[str(fil.id)] = fiche["cle"]
            self.sauver()
            await fil.send(
                "📂 **Toutes les pages du chapitre passent par ici**\n"
                "Glisse les tiennes, dix par message : je les compte et je les "
                "range sous ton étape.\n"
                "-# Garde le même nom de fichier pour une page du début à la "
                "fin. C'est ce qui permet l'avant/après du Q-check "
                "(`/avant_apres`).")
        except discord.HTTPException as e:
            log.warning("Fil de %s non cree : %s", fiche["cle"], e)

    async def cloturer(self, guild, manga, chapitre, *, url=None, par=None, le=None):
        """Le chapitre est sorti (`/release`, ou vu sur le site) : on ferme."""
        if self._oter_du_stock(manga, chapitre):
            self.sauver()

        fiche = self.fiche(manga, chapitre)
        if fiche is None or fiche.get("sortie"):
            return None
        le = le or time.time()
        fiche.setdefault("etapes", {})[chaine.DERNIERE] = {
            "par": par, "le": le, "note": None, "lien": url}
        # Sorti, même si la fiche n'était pas allée au bout : plus personne
        # n'est dessus et plus rien ne relance.
        fiche.update(sortie={"le": le, "url": url, "par": par},
                     etape=chaine.DERNIERE, termine=True, postes={})
        fiche.pop("retour", None)
        self.sauver()
        log.info("Atelier : %s sorti, fiche fermee", fiche["cle"])

        await self.reecrire(guild, fiche)
        await self.reecrire_suivi(guild, fiche, suivilib.texte(fiche, []))
        fil = await self.fil(guild, fiche)
        if fil is not None:
            try:
                await fil.send("🚀 **Sorti !** Merci à toute la chaîne, le fil "
                               "se ferme. L'avant/après reste sur la fiche."
                               + (f"\n{url}" if url else ""))
                try:
                    await fil.edit(archived=True, locked=True)
                except discord.Forbidden:   # verrouiller demande plus de droits
                    await fil.edit(archived=True)
            except discord.HTTPException as e:
                log.info("Fil de %s non ferme : %s", fiche["cle"], e)
        return fiche

    # ═══════════════════════════════════════════════
    # /a_faire
    # ═══════════════════════════════════════════════

    def _onglet(self, guild, membre, onglet):
        if onglet == "tout":
            return vues.tout_vue(guild, self.toutes_les_fiches())
        if onglet == "avance":
            return vues.avance_vue(self.stock(), membre)
        return vues.a_faire_vue(self.en_cours(), membre)

    @app_commands.command(
        name="a_faire",
        description="Ce qui t'attend à l'atelier, et tout ce qui est en cours")
    @app_commands.guilds(GUILD)
    async def a_faire(self, interaction: discord.Interaction):
        if not est_equipe(interaction.user):
            return await self._dire(interaction, PAS_EQUIPE)
        await interaction.response.send_message(
            view=self._onglet(interaction.guild, interaction.user, "moi"),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def faire_ajout(self, interaction, manga, segments, fait, *, en_cours):
        """➕ Ajouter : des fiches tout de suite, ou une ligne d'avance."""
        guild, membre = self._membre(interaction)
        if not peut(membre, fait or "pages"):
            return await self._dire(
                interaction, f"🔒 {chaine.maj(chaine.LE[fait or 'pages'])}, "
                             "c'est un autre métier.")
        chapitres = stocklib.deplier(segments)
        if en_cours and len(chapitres) > AJOUT_MAX:
            return await self._dire(
                interaction, f"⚠️ {len(chapitres)} fiches d'un coup, ça fait "
                             f"{len(chapitres)} fils. {AJOUT_MAX} au maximum : "
                             "mets le reste **D'avance**.")
        salon = self._salon(guild)
        if en_cours and salon is None:
            return await self._dire(
                interaction, "❌ Je ne trouve pas le salon de l'atelier. Il "
                             "s'appelle `pages-raws` d'habitude.")
        await interaction.response.defer()

        # Un chapitre qui a déjà sa fiche avance sur sa fiche, dans tous les cas.
        avancees = self._avancer_fiches(manga, segments, fait, membre.id)
        sortis = [c for c in chapitres if self._est_publie(manga, c)]
        ouvertes, deja, erreur = [], [], None
        if en_cours:
            for c in chapitres:
                fiche = self.fiche(manga, c)
                if c in sortis or (fiche or {}).get("sortie"):
                    continue
                if fiche is not None:
                    if all(fiche is not f for f, _ in avancees):
                        deja.append(c)
                    continue
                try:
                    ouvertes.append(await self._creer_fiche(
                        guild, membre, salon, manga, c, fait=fait))
                except discord.HTTPException as e:
                    erreur = self._refus_salon(salon, e)
                    break
        else:
            self._poser_avance(manga, segments, fait, membre.id)
        self.sauver()
        log.info("Atelier : %s ajoute %s %s (%s, %s)", membre, manga,
                 ", ".join(chapitres[:12]), fait or "rien",
                 "en cours" if en_cours else "d'avance")

        await interaction.edit_original_response(
            view=self._onglet(guild, membre, "tout" if en_cours else "avance"))
        fiches = [f for f, _ in avancees]
        poses = [] if en_cours else [
            c for c in chapitres if self.fiche(manga, c) is None and c not in sortis]
        lignes = [
            (ouvertes and "✅ Ouvert : " + ", ".join(
                f"<#{f['fil']}>" if f.get("fil") else f["url"] for f in ouvertes)),
            (poses and "📦 D'avance : " + _abreger(poses)),
            (fiches and f"✅ Noté sur la fiche, {chaine.LE[fait or 'pages']} compris : "
             + _abreger([f["chapitre"] for f in fiches])),
            (deja and "ℹ️ Déjà en cours : " + _abreger(deja)),
            (sortis and "🚀 Déjà sur le site, donc pas ajouté : " + _abreger(sortis)),
            erreur]
        await self._dire(interaction, f"**{chaine.nom_serie(manga)}**\n" + "\n".join(
            ligne for ligne in lignes if ligne)[:1800])

        for fiche, nouvelles in avancees:
            self._confier(guild, fiche)
            await self.reecrire(guild, fiche)
            await self._prevenir(guild, fiche, nouvelles)
        for fiche in ouvertes:
            await self._prevenir(guild, fiche, chaine.ouvertes(fiche))
            if len(ouvertes) == 1:
                await self.suivi_public(guild, fiche)
            else:
                # Plusieurs d'un coup, c'est du rangement : les lecteurs
                # seront prévenus à la prochaine étape, pas dix fois ici.
                fiche["annonces"] = suivilib.visibles(fiche)
        self.sauver()

    async def faire_avance_retirer(self, interaction, manga, du, au):
        _, membre = self._membre(interaction)
        if not est_staff(membre):
            return await self._dire(interaction, "🔒 C'est réservé au staff.")
        self._retirer_stock(manga, du, au)
        self.sauver()
        log.info("Atelier : d'avance %s — %s→%s retire par %s", manga, du, au, membre)
        await interaction.response.edit_message(
            view=vues.avance_vue(self.stock(), membre))

    # ═══════════════════════════════════════════════
    # /chapitre
    # ═══════════════════════════════════════════════

    def _proposer(self, serie, saisie, fiches) -> list:
        """Les chapitres proposés pendant la frappe."""
        choix = []
        for fiche in fiches:
            chapitre = str(fiche.get("chapitre"))
            if (serie and fiche.get("manga") != serie) or saisie not in chapitre:
                continue
            etat = ("sorti" if fiche.get("sortie") else
                    "prêt à sortir" if fiche.get("termine") else
                    " + ".join(chaine.NOMS[e] for e in chaine.ouvertes(fiche)))
            nom = MANGAS.get(fiche.get("manga"), {}).get("name", "?")
            choix.append(app_commands.Choice(
                name=f"{chapitre} — {nom}, {etat}"[:100], value=chapitre))
        return choix[:25]

    @app_commands.command(
        name="chapitre",
        description="Ouvrir un nouveau chapitre, ou retrouver sa fiche")
    @app_commands.describe(serie="La série", numero="Le numéro : 142, 58.5…")
    @app_commands.choices(serie=SERIES)
    @app_commands.guilds(GUILD)
    async def chapitre(self, interaction: discord.Interaction,
                       serie: app_commands.Choice[str],
                       numero: app_commands.Range[str, 1, 12]):
        membre, numero = interaction.user, numero.strip()
        if not est_equipe(membre):
            return await self._dire(interaction, PAS_EQUIPE)
        fiche = self.fiche(serie.value, numero)
        if fiche is not None:
            return await interaction.response.send_message(
                view=self._vue(interaction.guild, fiche), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        if not peut(membre, "pages"):
            return await self._dire(
                interaction, f"Pas encore de fiche pour **{serie.name} {numero}**. "
                             "C'est l'équipe Pages qui l'ouvre.")
        if ":" in numero:
            return await self._dire(interaction, "❌ Un numéro, tout simplement.")
        await interaction.response.send_modal(formulaires.Ouvrir(
            serie.value, numero,
            stocklib.contient(self.stock(serie.value), numero),
            publie=self._est_publie(serie.value, numero)))

    @chapitre.autocomplete("numero")
    async def _ac_chapitre(self, interaction: discord.Interaction, saisie: str):
        return self._proposer(
            getattr(interaction.namespace, "serie", None), saisie,
            [f for f in self.toutes_les_fiches() if not f.get("sortie")])

    # ═══════════════════════════════════════════════
    # /avant_apres
    # ═══════════════════════════════════════════════

    @app_commands.command(
        name="avant_apres",
        description="Mettre et comparer les pages d'avant et d'après le Q-check")
    @app_commands.describe(serie="La série", numero="Le numéro du chapitre")
    @app_commands.choices(serie=SERIES)
    @app_commands.guilds(GUILD)
    async def avant_apres(self, interaction: discord.Interaction,
                          serie: app_commands.Choice[str], numero: str):
        if not est_equipe(interaction.user):
            return await self._dire(interaction, PAS_EQUIPE)
        fiche = self.fiche(serie.value, numero)
        if fiche is not None:
            return await self.montrer_comparaison(
                interaction, interaction.guild, fiche)

        try:
            numero = stocklib.label(stocklib.num(numero))
        except ValueError:
            return await self._dire(interaction, "❌ Un numéro, tout simplement.")
        if self._est_publie(serie.value, numero) \
                or not self._ouvre_pour_pages(interaction.user):
            return await self._dire(
                interaction, f"❌ Pas de fiche pour **{serie.name} {numero}**.")
        vue = ui.View(timeout=None)
        vue.add_item(vues.bouton(
            "ouvrir-pages", "", chaine.cle_de(serie.value, numero),
            "Ouvrir sa fiche", "📂", Style.primary))
        await self._dire(
            interaction, f"**{serie.name} {numero}** n'a pas encore de fiche, et "
                         "c'est elle qui retient les pages. Je l'ouvre au Q-check, "
                         "ou là où en est le chapitre s'il est d'avance.", view=vue)

    @staticmethod
    def _ouvre_pour_pages(membre) -> bool:
        return any(peut(membre, e) for e in ("pages", "edit", "qcheck"))

    async def _ouvrir_pour_pages(self, interaction, guild, membre, cle):
        """Ouvre la fiche d'un chapitre édité, pour y mettre l'avant/après."""
        manga, _, chapitre = cle.partition(":")
        if not self._ouvre_pour_pages(membre):
            return await self._dire(interaction, "🔒 C'est un autre métier.")
        fiche = self.fiche(manga, chapitre)
        if fiche is not None:           # deux clics, ou quelqu'un d'autre
            return await self.montrer_comparaison(interaction, guild, fiche)
        salon = self._salon(guild)
        if salon is None:
            return await self._dire(
                interaction, "❌ Je ne trouve pas le salon de l'atelier. Il "
                             "s'appelle `pages-raws` d'habitude.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        avance = stocklib.contient(self.stock(manga), chapitre)
        try:
            fiche = await self._creer_fiche(guild, membre, salon, manga, chapitre,
                                            fait=None if avance else "edit")
        except discord.HTTPException as e:
            return await self._dire(interaction, self._refus_salon(salon, e))
        await interaction.followup.send(
            view=vues.pages_vue(fiche, suivante=self._suivante(fiche)),
            ephemeral=True)
        await self._prevenir(guild, fiche, chaine.ouvertes(fiche))
        await self.suivi_public(guild, fiche)

    @avant_apres.autocomplete("numero")
    async def _ac_avant_apres(self, interaction: discord.Interaction, saisie: str):
        fiches = [f for f in self.toutes_les_fiches() if f.get("qcheck_vu")]
        fiches.sort(key=lambda f: -(f.get("ouvert_le") or 0))
        serie = getattr(interaction.namespace, "serie", None)
        choix = self._proposer(serie, saisie, fiches)
        for plage in self.stock(serie) if serie in MANGAS else []:
            if stocklib.rang(plage.get("fait")) < stocklib.rang("edit"):
                continue
            choix += [app_commands.Choice(
                name=f"{n} — {MANGAS[serie]['name']}, d'avance"[:100], value=n)
                for n in stocklib.deplier([(plage["de_n"], plage["a_n"])])
                if saisie in n]
        return choix[:25]

    # ═══════════════════════════════════════════════
    # /atelier_site
    # ═══════════════════════════════════════════════

    @app_commands.command(
        name="atelier_site",
        description="(Staff) Reporter l'avancement des chapitres sur le site")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.guilds(GUILD)
    async def atelier_site(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            contenu, brut, resume = await self.preparer_site()
        except Exception as e:                         # noqa: BLE001
            log.warning("atelier.js non prepare : %s", e)
            return await self._dire(
                interaction, f"❌ Impossible de lire le site : `{e}`")
        if contenu == brut:
            return await interaction.followup.send(
                view=vues.message(f"## ✅ Le site est à jour\n{resume}",
                                  couleur=COLOR_SUCCESS), ephemeral=True)

        boutons, suite = [], "-# Le fichier va dans `js/data/atelier.js`."
        if site_configure() and interaction.user.guild_permissions.administrator:
            boutons.append(vues.bouton("site", "", "", "Envoyer sur le site",
                                       "🚀", Style.primary))
            suite = "-# Rien n'est envoyé tant que tu n'as pas cliqué."
        elif not site_configure():
            suite += (" Pour l'envoyer d'ici : `SITE_REPO` et `SITE_REPO_TOKEN` "
                      "dans le `.env`.")
        await interaction.followup.send(
            f"**📝 Ce qui va changer sur le site**\n{resume}"[:1900] + f"\n{suite}",
            file=discord.File(io.BytesIO(contenu.encode("utf-8")), "atelier.js"),
            view=_rangee(boutons), ephemeral=True)

    async def _envoyer_au_site(self, interaction, membre):
        if not membre.guild_permissions.administrator or not site_configure():
            return await self._dire(interaction, "🔒 C'est réservé aux admins.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            contenu, brut, _ = await self.preparer_site()
            if contenu == brut:
                return await self._dire(interaction, "✅ Le site est déjà à jour.")
            url = await self.envoyer_site(contenu, membre)
        except Exception as e:                         # noqa: BLE001
            log.warning("atelier.js non envoye : %s", e)
            return await interaction.followup.send(
                view=vues.message(f"## ❌ L'envoi a échoué\n```{e}```\nVérifie le "
                                  "dépôt, la branche et les droits du jeton.",
                                  couleur=COLOR_WARNING), ephemeral=True)
        log.info("Atelier : atelier.js envoye par %s", membre)
        await self._dire(interaction, f"🚀 C'est envoyé. [Voir le commit]({url})")


def _abreger(chapitres) -> str:
    """« 260, 261 et 262 », « 57, 58, 59… 93 (37 chapitres) »."""
    if len(chapitres) <= 6:
        return chaine.enumerer(chapitres)
    return f"{', '.join(chapitres[:3])}… {chapitres[-1]} ({len(chapitres)} chapitres)"


def _rangee(boutons):
    vue = ui.View(timeout=None)
    for b in boutons:
        vue.add_item(b)
    return vue


async def setup(bot):
    await bot.add_cog(Atelier(bot))
