"""
Les fenêtres qui s'ouvrent quand on clique
===========================================
Chacune ramasse quelques champs et passe la main au cog. Presque tout est
facultatif : appuyer sur Envoyer sans rien écrire est une réponse valable.

Une fenêtre peut rester ouverte longtemps : la fiche a pu bouger entre
l'ouverture et l'envoi, le cog revérifie donc tout.
"""
import datetime

import discord
from discord import ui

from bot import stock as stocklib
from bot.atelier import chaine, pages
from bot.config import MANGAS


def _champ(texte, *, aide=None, exemple=None, defaut=None, requis=False,
           long=False, maximum=300) -> ui.Label:
    return ui.Label(text=texte, description=aide, component=ui.TextInput(
        placeholder=exemple, default=None if defaut is None else str(defaut),
        required=requis, max_length=maximum,
        style=discord.TextStyle.paragraph if long else discord.TextStyle.short))


def _liste(texte, options, *, aide=None, exemple=None) -> ui.Label:
    return ui.Label(text=texte, description=aide, component=ui.Select(
        placeholder=exemple, options=options, required=True))


def options_etapes(etapes, defaut=None) -> list:
    return [discord.SelectOption(value=e, label=chaine.NOMS[e],
                                 emoji=chaine.emoji(e), default=e == defaut)
            for e in etapes]


def options_series(cles=None) -> list:
    return [discord.SelectOption(value=c, label=m["name"], emoji=m["emoji"])
            for c, m in MANGAS.items() if cles is None or c in cles]


def nombre(texte):
    """« 20 » → 20, « » → None. Lève ValueError sinon."""
    texte = str(texte or "").strip()
    if not texte:
        return None
    valeur = int(texte)
    if not 0 <= valeur <= 999:
        raise ValueError(texte)
    return valeur


def lire_date(texte, aujourdhui=None):
    """« 14/01 », « 14/01/2027 » ou « 2027-01-14 » → « 2027-01-14 »."""
    texte = str(texte).strip()
    if "/" not in texte:
        return datetime.date.fromisoformat(texte).isoformat()
    aujourdhui = aujourdhui or datetime.date.today()
    morceaux = [int(m) for m in texte.split("/")]
    if len(morceaux) == 3:
        jour, mois, annee = morceaux
        return datetime.date(annee + 2000 if annee < 100 else annee,
                             mois, jour).isoformat()
    jour, mois = morceaux
    date = datetime.date(aujourdhui.year, mois, jour)
    if (aujourdhui - date).days > 60:       # « 14/01 » dit en décembre
        date = datetime.date(aujourdhui.year + 1, mois, jour)
    return date.isoformat()


class _Formulaire(ui.Modal):
    """Une fenêtre liée à une fiche (ou à rien, pour le stock)."""

    def __init__(self, titre, cle=None):
        super().__init__(title=titre[:45])
        self.cle = cle

    def _cog(self, interaction):
        return interaction.client.get_cog("Atelier")

    async def _fiche(self, interaction):
        """La fiche, ou None après avoir prévenu qu'elle n'existe plus."""
        fiche = self._cog(interaction).fiche_par_cle(self.cle)
        if fiche is None:
            await self._refuser(interaction, "Cette fiche n'existe plus.")
        return fiche

    async def _refuser(self, interaction, texte):
        await interaction.response.send_message(f"❌ {texte}", ephemeral=True)


# ═══════════════════════════════════════════════════════
# Sur une fiche
# ═══════════════════════════════════════════════════════

def avertissement(fiche, etape):
    """Ce qu'il vaut mieux savoir avant de valider, ou None."""
    fait, total = pages.fait(fiche, etape), pages.total(fiche)
    if etape == "qcheck":
        if not pages.version(fiche, "qcheck"):
            return ("💡 Tu as corrigé des pages ? **Glisse-les d'abord dans le "
                    "fil** : ce sont elles qui font l'avant/après. "
                    "Rien à corriger ? Envoie.")
        return None
    if etape == "edit" and fiche.get("qcheck_vu"):
        return ("💡 **Glisse d'abord les pages corrigées dans le fil**, même "
                "nom de fichier : elles iront dans l'avant/après.")
    if etape == "edit" and not pages.version(fiche, "edit"):
        return ("⚠️ **Aucune page de l'edit dans le fil.** Sans elles, pas "
                "d'avant/après au Q-check. Si tu peux, glisse-les d'abord.")
    if total and 0 < fait < total:
        return f"⚠️ Le compte est à **{fait}/{total}** pages."
    return None


class Fini(_Formulaire):
    def __init__(self, fiche, etape):
        super().__init__(f"{chaine.NOMS[etape]} fini — {chaine.titre(fiche)}",
                         fiche["cle"])
        self.etape = etape
        texte = avertissement(fiche, etape)
        if texte:
            self.add_item(ui.TextDisplay(texte))
        self.note = _champ("Un mot pour la suite", aide="Facultatif", long=True,
                           maximum=400, exemple="Double page p.12, onomatopées "
                                                "laissées en japonais…")
        self.lien = _champ("Un lien", aide="Facultatif : Drive, Mega…")
        self.add_item(self.note)
        self.add_item(self.lien)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is not None:
            await self._cog(interaction).faire_fini(
                interaction, fiche, self.etape,
                note=self.note.component.value.strip() or None,
                lien=self.lien.component.value.strip() or None)


class Renvoi(_Formulaire):
    def __init__(self, fiche, cibles, de):
        super().__init__(f"Renvoyer — {chaine.titre(fiche)}", fiche["cle"])
        self.de = de
        defaut = "edit" if "edit" in cibles else cibles[-1]
        self.cible = _liste(
            "Quelle étape reprendre ?", options_etapes(cibles, defaut),
            aide="La personne qui l'a faite sera prévenue")
        self.motif = _champ("Qu'est-ce qui ne va pas ?", requis=True, long=True,
                            maximum=500, exemple="p.7 bulle 3 : contresens · "
                                                 "p.12 : le texte déborde")
        self.add_item(self.cible)
        self.add_item(self.motif)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is not None:
            await self._cog(interaction).faire_renvoi(
                interaction, fiche, self.cible.component.values[0],
                self.motif.component.value.strip(), self.de)


class Compter(_Formulaire):
    def __init__(self, fiche, etape):
        super().__init__(f"Où j'en suis — {chaine.NOMS[etape]}", fiche["cle"])
        self.etape = etape
        self.faites = _champ("Pages faites", requis=True, maximum=3,
                             defaut=pages.fait(fiche, etape) or None)
        self.total = _champ("Sur combien ?", maximum=3,
                            defaut=pages.total(fiche))
        self.add_item(self.faites)
        self.add_item(self.total)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is None:
            return
        try:
            faites = nombre(self.faites.component.value)
            total = nombre(self.total.component.value) or pages.total(fiche)
        except ValueError:
            return await self._refuser(interaction, "Des nombres, tout simplement.")
        if total and faites > total:
            return await self._refuser(
                interaction, f"**{faites}** pages faites sur **{total}** : "
                             "l'un des deux nombres est de trop.")
        await self._cog(interaction).faire_compte(
            interaction, fiche, self.etape, faites, total)


class Total(_Formulaire):
    def __init__(self, fiche):
        super().__init__(f"Nombre de pages — {chaine.titre(fiche)}", fiche["cle"])
        self.total = _champ("Combien de pages dans ce chapitre ?", requis=True,
                            maximum=3, defaut=pages.total(fiche))
        self.add_item(self.total)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is None:
            return
        try:
            total = nombre(self.total.component.value)
        except ValueError:
            total = None
        if not total:
            return await self._refuser(interaction, "Un nombre, tout simplement.")
        fiche["pages"] = total
        await self._cog(interaction).fiche_modifiee(
            interaction, fiche, f"✏️ **{total}** pages, c'est noté.")


class Date(_Formulaire):
    def __init__(self, fiche):
        super().__init__(f"Sortie visée — {chaine.titre(fiche)}", fiche["cle"])
        self.date = _champ("Quel jour ?", aide="Vide : plus de date",
                           exemple="14/01", maximum=10, defaut=fiche.get("eta"))
        self.add_item(self.date)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is None:
            return
        texte = self.date.component.value.strip()
        if not texte:
            fiche.pop("eta", None)
            reponse = "🎯 Plus de date visée."
        else:
            try:
                fiche["eta"] = lire_date(texte)
            except ValueError:
                return await self._refuser(
                    interaction, "Je n'ai pas compris la date. Par exemple "
                                 "`14/01`, ou `14/01/2027`.")
            jour = datetime.date.fromisoformat(fiche["eta"])
            reponse = f"🎯 Sortie visée le **{jour:%d/%m/%Y}**."
        await self._cog(interaction).fiche_modifiee(interaction, fiche, reponse)


class Replacer(_Formulaire):
    def __init__(self, fiche):
        super().__init__(f"Remettre à… — {chaine.titre(fiche)}", fiche["cle"])
        self.etape = _liste(
            "Où en est vraiment ce chapitre ?",
            [discord.SelectOption(value=e, label=f"À faire : {chaine.NOMS[e]}",
                                  emoji=chaine.emoji(e)) for e in chaine.TRAVAIL]
            + [discord.SelectOption(value=chaine.DERNIERE,
                                    label="Tout est fait, prêt à sortir",
                                    emoji=chaine.emoji(chaine.DERNIERE))],
            aide="Ce qui vient avant compte comme fait, le reste est à refaire")
        self.add_item(self.etape)

    async def on_submit(self, interaction):
        fiche = await self._fiche(interaction)
        if fiche is not None:
            await self._cog(interaction).faire_replacement(
                interaction, fiche, self.etape.component.values[0])


# ═══════════════════════════════════════════════════════
# Ouvrir un chapitre, et les chapitres d'avance
# ═══════════════════════════════════════════════════════

class Ouvrir(_Formulaire):
    """/chapitre sur un chapitre qui n'a pas encore de fiche."""

    def __init__(self, manga, chapitre, avance=None, publie=False):
        super().__init__(f"Nouveau — {MANGAS[manga]['name']} {chapitre}")
        self.manga, self.chapitre = manga, chapitre
        texte = "Pas encore de fiche pour ce chapitre : **Envoyer** l'ouvre."
        if avance and avance.get("fait") not in (None, "pages"):
            texte += (f"\n📦 Il est d'avance ({chaine.NOMS[avance['fait']]} "
                      "fait) : la fiche démarrera à la bonne étape.")
        if publie:
            texte += ("\n⚠️ Il est **déjà sur le site**. N'envoie que pour le "
                      "refaire.")
        self.add_item(ui.TextDisplay(texte))
        self.pages = _champ("Combien de pages ?", maximum=3, exemple="20",
                            aide="Facultatif : sinon le bot compte les raws")
        self.note = _champ("Un mot pour l'équipe", long=True, maximum=400,
                           aide="Facultatif", exemple="Double page, couleurs…")
        self.lien = _champ("Un lien vers les pages",
                           aide="Facultatif : sinon, glisse-les dans le fil")
        for champ in (self.pages, self.note, self.lien):
            self.add_item(champ)

    async def on_submit(self, interaction):
        try:
            total = nombre(self.pages.component.value)
        except ValueError:
            return await self._refuser(
                interaction, "Le nombre de pages s'écrit en chiffres.")
        await self._cog(interaction).ouvrir_fiche(
            interaction, self.manga, self.chapitre, total or None,
            note=self.note.component.value.strip() or None,
            lien=self.lien.component.value.strip() or None)


class Ajouter(_Formulaire):
    """Un ou plusieurs chapitres, en cours ou d'avance."""

    def __init__(self, en_cours=True):
        super().__init__("Ajouter des chapitres")
        self.serie = _liste("La série", options_series())
        self.chapitres = _champ("Quels chapitres ?", requis=True, maximum=60,
                                exemple="260, ou 260-262, ou 260, 261")
        self.fait = _liste(
            "Qu'est-ce qui est déjà fait ?",
            [discord.SelectOption(value="aucune", label="Rien encore",
                                  emoji="⬜")]
            + [discord.SelectOption(
                value=e, emoji=chaine.emoji(e),
                label=chaine.NOMS[e] if e == "pages"
                else f"Tout, jusqu'à : {chaine.NOMS[e]}")
               for e in chaine.TRAVAIL])
        self.ou = _liste(
            "Où les mettre ?",
            [discord.SelectOption(
                value="cours", label="En cours", emoji="🏭", default=en_cours,
                description="On s'y met : une fiche et un fil par chapitre"),
             discord.SelectOption(
                value="avance", label="D'avance", emoji="📦",
                default=not en_cours,
                description="Pour plus tard : une simple ligne, sans fiche")])
        for champ in (self.serie, self.chapitres, self.fait, self.ou):
            self.add_item(champ)

    async def on_submit(self, interaction):
        try:
            segments = stocklib.lire(self.chapitres.component.value)
        except ValueError:
            return await self._refuser(
                interaction, "Je n'ai pas compris les chapitres. Par exemple "
                             "`260`, `260-262`, `260, 261` ou `45.5`, du plus "
                             "petit au plus grand.")
        fait = self.fait.component.values[0]
        await self._cog(interaction).faire_ajout(
            interaction, self.serie.component.values[0], segments,
            None if fait == "aucune" else fait,
            en_cours=self.ou.component.values[0] == "cours")


class AvanceRetirer(_Formulaire):
    def __init__(self, series):
        super().__init__("Retirer des chapitres d'avance")
        self.serie = _liste("La série", options_series(series))
        self.du = _champ("Du chapitre", requis=True, maximum=12)
        self.au = _champ("Au chapitre", maximum=12,
                         aide="Vide : un seul chapitre")
        for champ in (self.serie, self.du, self.au):
            self.add_item(champ)

    async def on_submit(self, interaction):
        try:
            du = stocklib.num(self.du.component.value)
            au = stocklib.num(self.au.component.value.strip() or du)
        except ValueError:
            return await self._refuser(
                interaction, "Les chapitres s'écrivent en chiffres : `44`, `45.5`.")
        await self._cog(interaction).faire_avance_retirer(
            interaction, self.serie.component.values[0], min(du, au), max(du, au))
