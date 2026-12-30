"""
/avant_apres — on dépose l'avant, on dépose l'après, tout le monde voit
========================================================================
Dans le fil ou le salon où la commande est tapée :

  1. le bot demande les pages d'avant ; on les glisse dans la conversation ;
  2. il demande celles d'après ; on les glisse aussi ;
  3. il poste l'avant/après, visible de tous, qu'on feuillette page à page.

Aucune fiche n'est nécessaire. Un chapitre qui n'en a pas reçoit un
« dossier », qui ne contient que ses pages ; s'il est ouvert plus tard, la
fiche reprend le dossier.

    data["dossiers"] = {clé: {"cle", "manga", "chapitre", "lots"}}
    data["poses"]    = {"salon:membre": {"cle", "e": étape, "fin": quand}}
"""
import io
import logging
import time

import discord

from bot import stock as stocklib
from bot.atelier import chaine, pages, vues
from bot.atelier.droits import est_staff
from bot.config import MANGAS

log = logging.getLogger("lanortrad.atelier")

AVANT, APRES = pages.VERSIONS

# Le temps d'aller chercher ses fichiers. Chaque envoi repart pour autant.
POSE_DUREE = 30 * 60


# Les boutons ouverts à tous : feuilleter ce qui est montré à tous.
PUBLICS = ("page", "aller")


class AvantApres:
    """La part du cog qui reçoit les deux versions et les montre."""

    # ─────────────────────────────────────────────
    # Où sont les pages d'un chapitre
    # ─────────────────────────────────────────────
    def dossier(self, cle):
        """La fiche d'un chapitre, ou à défaut son dossier de pages."""
        return self.fiche_par_cle(cle) or self._store.get("dossiers", {}).get(cle)

    def _ouvrir_dossier(self, manga, chapitre):
        """Comme `dossier`, en le créant. ValueError si ce n'est pas un numéro."""
        fiche = self.fiche(manga, chapitre)
        if fiche is not None:
            return fiche
        chapitre = stocklib.label(stocklib.num(chapitre))
        cle = chaine.cle_de(manga, chapitre)
        # Un dossier ouvert puis abandonné sans une page ne sert à personne.
        attendus = {p["cle"] for p in self._poses().values()}
        dossiers = {c: d for c, d in self._store.get("dossiers", {}).items()
                    if d["lots"] or c in attendus}
        self._store["dossiers"] = dossiers
        return dossiers.setdefault(cle, {
            "cle": cle, "manga": manga, "chapitre": chapitre, "lots": []})

    def _reprendre_dossier(self, fiche):
        """Une fiche s'ouvre : elle hérite des pages déjà déposées."""
        try:
            cle = chaine.cle_de(fiche["manga"], stocklib.label(
                stocklib.num(fiche["chapitre"])))
        except ValueError:
            return
        dossier = self._store.get("dossiers", {}).pop(cle, None) or {}
        fiche.update({c: v for c, v in dossier.items()
                      if c in ("lots", "ecarts", "depot", "montre")})

    @staticmethod
    def _complet(fiche) -> bool:
        return all(pages.version(fiche, e) for e in pages.VERSIONS)

    # ─────────────────────────────────────────────
    # Qui est en train de déposer quoi
    # ─────────────────────────────────────────────
    def _poses(self) -> dict:
        maintenant = time.time()
        return {k: p for k, p in self._store.get("poses", {}).items()
                if p["fin"] > maintenant}

    def _attendre(self, salon, membre, fiche, version):
        """Les prochaines images de `membre` dans ce salon sont cette version."""
        self._store["poses"] = {**self._poses(), f"{salon.id}:{membre.id}": {
            "cle": fiche["cle"], "e": version, "fin": time.time() + POSE_DUREE}}

    def _ne_plus_attendre(self, fiche):
        self._store["poses"] = {k: p for k, p in self._poses().items()
                                if p["cle"] != fiche["cle"]}

    def _attendu(self, salon, membre) -> tuple:
        """(fiche ou dossier, version) qu'on attend de cette personne ici."""
        pose = self._poses().get(f"{salon.id}:{membre.id}")
        fiche = self.dossier(pose["cle"]) if pose else None
        return (fiche, pose["e"]) if fiche is not None else (None, None)

    # ─────────────────────────────────────────────
    # 1 et 2. Déposer
    # ─────────────────────────────────────────────
    async def lancer_avant_apres(self, interaction, manga, chapitre):
        """La commande, et « Faire le 258 »."""
        if manga not in MANGAS:
            return await self._dire(interaction, "❌ Je ne connais pas cette série.")
        try:
            fiche = self._ouvrir_dossier(manga, chapitre)
        except ValueError:
            return await self._dire(interaction, "❌ Un numéro, tout simplement.")
        guild, membre = self._membre(interaction)
        await self._patienter(interaction)
        await self._relire(guild, fiche)
        if not self._complet(fiche):
            return await self._demander(interaction, membre, fiche,
                                        interaction.channel)
        nb = [len(pages.version(fiche, e)) for e in pages.VERSIONS]
        await self._dire(
            interaction, f"J'ai déjà les pages de **{chaine.titre(fiche)}** : "
                         f"{nb[0]} avant, {nb[1]} après.",
            view=vues.rangee(
                vues.bouton("montrer", "", fiche["cle"], "Montrer à tous", "👁️",
                            discord.ButtonStyle.success),
                vues.bouton("completer", "", fiche["cle"], "Ajouter à l'après", "➕"),
                vues.bouton("recommencer", "", fiche["cle"], "Recommencer", "🔄")))

    async def voir_avant_apres(self, interaction, fiche):
        """Le bouton d'une fiche : montrer ce qu'on a, sinon le demander."""
        guild, membre = self._membre(interaction)
        await self._patienter(interaction)
        await self._relire(guild, fiche)
        # Depuis le salon des fiches, ça se passe dans le fil du chapitre.
        salon = interaction.channel
        if not isinstance(salon, discord.Thread):
            salon = await self.fil(guild, fiche) or salon
        if self._complet(fiche):
            await self.montrer_a_tous(interaction, fiche, salon)
        else:
            await self._demander(interaction, membre, fiche, salon)

    async def completer(self, interaction, fiche):
        _, membre = self._membre(interaction)
        await self._patienter(interaction)
        await self._demander(interaction, membre, fiche, interaction.channel,
                             version=APRES)

    async def recommencer(self, interaction, fiche):
        """Oublie les deux versions. Les messages, eux, restent."""
        _, membre = self._membre(interaction)
        lots = [x for x in fiche.get("lots") or [] if x["e"] in pages.VERSIONS]
        if lots and not est_staff(membre) \
                and membre.id not in {x["par"] for x in lots}:
            return await self._dire(
                interaction, "🔒 Seuls le staff et la personne qui a déposé ces "
                             "pages peuvent recommencer.")
        await self._patienter(interaction)
        fiche["lots"] = [x for x in fiche.get("lots") or [] if x not in lots]
        fiche.pop("ecarts", None)
        self.sauver()
        log.info("Avant/apres : %s recommence par %s", fiche["cle"], membre)
        await self._demander(interaction, membre, fiche, interaction.channel)

    async def _demander(self, interaction, membre, fiche, salon, version=None):
        """Poste « envoie les pages », et se met à les attendre."""
        if salon is None:
            return await self._dire(interaction, "❌ Je ne vois pas ce salon.")
        if version is None:
            version = APRES if pages.version(fiche, AVANT) else AVANT
        refus = self._droits_manquants(interaction) \
            if salon is interaction.channel else None
        if refus:
            return await self._dire(interaction, refus)
        if isinstance(salon, discord.Thread):
            try:
                await salon.join()      # sinon un fil privé reste muet
            except discord.HTTPException as e:
                log.info("Fil %s non rejoint : %s", salon.id, e)
        try:
            await self._suivre_depot(salon, membre, fiche, version)
        except discord.HTTPException as e:
            return await self._dire(interaction, self._refus_salon(salon, e))
        if salon is interaction.channel:
            try:                        # le message public suffit
                await interaction.delete_original_response()
            except discord.HTTPException:
                pass
        else:
            await self._dire(interaction, f"📥 C'est par là : <#{salon.id}>")

    @staticmethod
    def _droits_manquants(interaction):
        droits = interaction.app_permissions
        ecrire = (droits.send_messages_in_threads
                  if isinstance(interaction.channel, discord.Thread)
                  else droits.send_messages)
        if (droits.view_channel and droits.read_message_history
                and droits.attach_files and ecrire):
            return None
        return ("❌ Il me manque un droit ici : voir le salon, lire l'historique, "
                "écrire et joindre des fichiers. `/perms_salons` règle ça.")

    async def _suivre_depot(self, salon, membre, fiche, version):
        """Le message qui guide le dépôt. Il reste sous les dernières pages."""
        ancien = fiche.get("depot")
        message = await salon.send(view=vues.depot_vue(fiche, version),
                                   allowed_mentions=discord.AllowedMentions.none())
        fiche["depot"] = {"salon": salon.id, "message": message.id}
        self._attendre(salon, membre, fiche, version)
        self.sauver()
        await self._effacer(salon, ancien)

    @staticmethod
    async def _effacer(salon, note):
        """Supprime un ancien message du bot, s'il était dans ce salon."""
        if note and note["salon"] == salon.id:
            try:
                await salon.get_partial_message(note["message"]).delete()
            except discord.HTTPException:
                pass

    async def recevoir_version(self, message, fiche, fichiers, version):
        """Des pages arrivent, et on sait lesquelles on attendait."""
        if message.channel.id == fiche.get("fil"):
            await self.relire_fil(message.channel, fiche, avant=message)
        if version == AVANT and pages.deja_la(
                fiche, AVANT, [nom for _, nom in fichiers]):
            version = APRES     # les mêmes pages qui reviennent : c'est l'après
        pages.ajouter(fiche, message.id, fichiers, [version] * len(fichiers),
                      message.author.id, message.created_at.timestamp(),
                      message.channel.id)
        a_sa_fiche = self.fiche_par_cle(fiche["cle"]) is fiche
        if a_sa_fiche:
            self._se_mettre_dessus(message.guild, message.author, fiche, version)
        self.sauver()
        try:
            await self._suivre_depot(message.channel, message.author, fiche, version)
        except discord.HTTPException as e:
            log.warning("Depot de %s non suivi : %s", fiche["cle"], e)
        if a_sa_fiche:
            await self.reecrire(message.guild, fiche)

    async def passer_a_l_apres(self, interaction, fiche):
        """« L'avant est complet » : on attend maintenant l'après."""
        _, membre = self._membre(interaction)
        self._attendre(interaction.channel, membre, fiche, APRES)
        self.sauver()
        await interaction.response.edit_message(view=vues.depot_vue(fiche, APRES))

    # ─────────────────────────────────────────────
    # 3. Montrer à tout le monde
    # ─────────────────────────────────────────────
    async def montrer_a_tous(self, interaction, fiche, salon):
        guild, membre = self._membre(interaction)
        await self._patienter(interaction)
        resultat = await self.comparer(guild, fiche)
        if not resultat.changees:
            return await self._dire(interaction, self._rien_a_montrer(fiche, resultat))
        vue, fichier = await self._page_comparee(guild, fiche, resultat, 0, "p")
        try:
            message = await salon.send(
                view=vue, allowed_mentions=discord.AllowedMentions.none(),
                **({"file": fichier} if fichier else {}))
        except discord.HTTPException as e:
            return await self._dire(interaction, self._refus_salon(salon, e))
        # Remontré au même endroit : l'ancien affichage laisse la place.
        await self._effacer(salon, fiche.pop("depot", None))
        await self._effacer(salon, fiche.get("montre"))
        fiche["montre"] = {"salon": salon.id, "message": message.id}
        self._ne_plus_attendre(fiche)
        self.sauver()
        log.info("Avant/apres : %s montre par %s", fiche["cle"], membre)

        ou = "" if salon is interaction.channel else f" dans <#{salon.id}>"
        suivant = stocklib.label(int(stocklib.num(fiche["chapitre"])) + 1)
        await self._dire(
            interaction, f"✅ Tout le monde peut voir l'avant/après{ou}.",
            view=vues.rangee(vues.bouton(
                "depot", "", chaine.cle_de(fiche["manga"], suivant),
                f"Faire le {suivant}", "⏭️")))

    async def tourner(self, interaction, fiche, index, mode):
        """Une autre page. Ouvert à tous ceux qui voient le message."""
        guild = interaction.guild
        await interaction.response.defer()
        resultat = await self.comparer(guild, fiche)
        if not resultat.changees:
            return await self._dire(interaction, self._rien_a_montrer(fiche, resultat))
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
                f"❌ {pages.nom_page(fiche, paire[0])} a été supprimée de la "
                "conversation.",
                vues.bouton("page", f"{index + 1}{mode}", fiche["cle"],
                            "Page suivante", "▶️",
                            actif=index + 1 < len(resultat.changees))), None
        return (vues.comparaison_vue(fiche, resultat, index, mode, nb, totale),
                discord.File(io.BytesIO(image), filename=vues.IMAGE))

    @staticmethod
    def _rien_a_montrer(fiche, resultat) -> str:
        """Pourquoi il n'y a rien à montrer, et ce qu'il faut faire."""
        if not pages.version(fiche, AVANT) or not pages.version(fiche, APRES):
            return ("Il me manque l'avant ou l'après : les pages ont dû être "
                    "supprimées. Relance `/avant_apres`.")
        if resultat.seules:
            noms = ", ".join(f"`{vues.couper(x['n'], 60)}`"
                             for x in resultat.seules[:5])
            return (f"Je n'arrive pas à relier {noms} aux pages d'avant. Garde "
                    "le même nom de fichier (ou au moins le même numéro de "
                    "page) et renvoie-les.")
        if resultat.illisibles:
            return "Je ne retrouve plus ces pages : elles ont été supprimées."
        return (f"Aucune différence : les {resultat.identiques} page(s) d'après "
                "sont identiques à celles d'avant.")

    # ─────────────────────────────────────────────
    async def _relire(self, guild, fiche):
        """Les fiches d'avant la refonte : leurs pages sont dans leur fil."""
        if fiche.get("a_relire"):
            fil = await self.fil(guild, fiche)
            if fil is not None:
                await self.relire_fil(fil, fiche)

    @staticmethod
    async def _patienter(interaction):
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
