"""
Ce qui s'affiche
=================
La fiche, le panneau « à faire », l'avant/après. Rien ici ne modifie quoi
que ce soit : ces fonctions lisent une fiche et rendent un affichage.

**Les boutons ne savent rien faire.** Chacun porte dans son identifiant
l'action, l'étape et le chapitre :

    fab:fini:clean:tougen-anki:142

et le cog les aiguille (`on_interaction`). Un bouton marche donc partout de
la même façon — sur la fiche, dans le fil, en MP — et survit aux
redémarrages sans qu'il y ait de vue à rebrancher.
"""
import discord
from discord import ui

from bot import stock as stocklib
from bot.atelier import chaine, pages
from bot.atelier.droits import (
    du_metier, est_equipe, est_staff, peut, role_du_metier, tient,
)
from bot.config import (
    GUILD_ID, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARNING,
    ATELIER_JAUGE, ATELIER_JAUGE_CASES, ATELIER_RALLONGE_JOURS,
    ATELIER_RALLONGE_MAX, ATELIER_RELANCE_JOURS,
)

PREFIXE = "fab"
Style = discord.ButtonStyle

# Limites de Discord pour un message : 40 éléments, 4000 caractères.
TACHES_MAX = 9
TEXTE_MAX = 3600


# ═══════════════════════════════════════════════════════
# Briques
# ═══════════════════════════════════════════════════════

def bouton(action, arg, cle, label, emoji=None, style=Style.secondary,
           actif=True) -> ui.Button:
    return ui.Button(label=label or None, emoji=emoji, style=style, disabled=not actif,
                     custom_id=f"{PREFIXE}:{action}:{arg}:{cle}")


def lien(label, url, emoji=None) -> ui.Button:
    return ui.Button(label=label, url=url, emoji=emoji, style=Style.link)


def bouton_etape(guild, fiche, etape) -> ui.Button:
    """LE bouton d'une étape : « Je prends », puis « C'est fini »."""
    if tient(guild, fiche, etape) is None:
        return bouton("prendre", etape, fiche["cle"], "Je prends", "🙋",
                      Style.primary)
    return bouton("fini", etape, fiche["cle"], "C'est fini", "✅",
                  Style.success)


def url_fil(fiche):
    if not fiche.get("fil"):
        return None
    return f"https://discord.com/channels/{GUILD_ID}/{fiche['fil']}"


def lien_fiche(fiche):
    return fiche.get("url") or url_fil(fiche) or "https://discord.com"


def quand(ts, forme="R") -> str:
    return f"<t:{int(ts)}:{forme}>" if ts else "?"


def couper(texte, maximum) -> str:
    texte = " ".join(str(texte or "").split())
    return texte if len(texte) <= maximum else texte[:maximum - 1] + "…"


def jauge(fiche, etape) -> str:
    """« **14/20** ▰▰▰▰▰▰▰▱▱▱ », ou rien si personne n'a rien compté."""
    fait, total = pages.fait(fiche, etape), pages.total(fiche)
    if not fait:
        return ""
    if not total:
        return f"**{fait}** page{'s' if fait > 1 else ''}"
    texte = f"**{fait}/{total}**"
    if ATELIER_JAUGE:
        pleines = round(min(1, fait / total) * ATELIER_JAUGE_CASES)
        texte += " " + "▰" * pleines + "▱" * (ATELIER_JAUGE_CASES - pleines)
    return texte


def echeance(fiche, etape) -> str:
    """« à rendre dans 3 jours », « 🔴 en retard, c'était il y a 2 jours »."""
    ts = chaine.poste(fiche, etape).get("echeance")
    reste = chaine.reste(fiche, etape)
    if reste is None:
        return ""
    if reste < 0:
        return f"🔴 en retard, c'était {quand(ts)}"
    return f"{'🟠 ' if reste <= 1 else ''}à rendre {quand(ts)}"


def _page(*elements, couleur=COLOR_NEUTRAL) -> ui.LayoutView:
    vue = ui.LayoutView(timeout=None)
    vue.add_item(ui.Container(*elements, accent_colour=couleur))
    return vue


def message(texte, *boutons, couleur=COLOR_NEUTRAL) -> ui.LayoutView:
    """Un court message, avec ses boutons en dessous."""
    elements = [ui.TextDisplay(texte)]
    if boutons:
        elements.append(ui.ActionRow(*boutons))
    return _page(*elements, couleur=couleur)


# ═══════════════════════════════════════════════════════
# La fiche
# ═══════════════════════════════════════════════════════

def _ligne_faite(fiche, etape) -> str:
    fait = fiche["etapes"][etape]
    qui = f"<@{fait['par']}>" if fait.get("par") else "*le bot*"
    ligne = f"✅ **{chaine.NOMS[etape]}** · {qui}"
    if fait.get("stock"):
        ligne += " · fait d'avance"
    corriges = len(pages.version(fiche, "qcheck"))
    if etape == "qcheck" and corriges:
        ligne += f" · {corriges} page{'s' if corriges > 1 else ''} corrigée" \
                 f"{'s' if corriges > 1 else ''}"
    total, compte = fiche.get("pages"), pages.fait(fiche, etape)
    if etape in ("pages", "clean", "edit") and total and 0 < compte < total:
        # Trois raws manquantes se paient à l'edit si personne ne le voit.
        # Pas pour la trad : elle se fait dans un doc, pas en images.
        ligne += f" · ⚠️ {compte}/{total}"
    if str(fait.get("lien") or "").startswith("http"):
        ligne += f" · [fichier]({fait['lien']})"
    elif fait.get("lien"):
        ligne += f" · {couper(fait['lien'], 60)}"
    if fait.get("note"):
        ligne += f"\n> {couper(fait['note'], 200)}"
    return ligne


def _ligne_ouverte(guild, fiche, etape) -> str:
    membre = tient(guild, fiche, etape)
    tete = f"**{chaine.libelle(etape)}** — "
    if membre is None:
        role = role_du_metier(guild, etape) if guild else None
        jours = chaine.delai(etape, pages.total(fiche))
        return (tete + "**libre**" + (f" · {role.mention}" if role else "")
                + (f"\n-# compte {jours:.0f} jours" if jours else ""))
    detail = [echeance(fiche, etape)]
    if not fiche.get("retour"):         # après un renvoi, la jauge mentirait
        detail.append(jauge(fiche, etape) if etape != "qcheck" else "")
    detail = " · ".join(d for d in detail if d)
    return tete + membre.mention + (f"\n{detail}" if detail else "")


def _ligne_attente(fiche, etape) -> str:
    apres = chaine.enumerer(chaine.LE[e] for e in chaine.manque(fiche, etape))
    return f"-# ⬜ {chaine.NOMS[etape]} · après {apres}"


def fiche_vue(guild, fiche, couverture=None) -> ui.LayoutView:
    """La fiche : une étape, une ligne, un bouton en face."""
    cle, faites = fiche["cle"], fiche.get("etapes") or {}
    sortie, termine = fiche.get("sortie"), fiche.get("termine")

    titre = (f"## {chaine.nom_serie(fiche.get('manga'))} — "
             f"chapitre {fiche.get('chapitre')}")
    infos = []
    if pages.total(fiche):
        infos.append(f"{pages.total(fiche)} pages")
    if fiche.get("eta") and not sortie:
        infos.append(f"sortie visée le {date_fr(fiche['eta'])}")
    dort = chaine.immobile(fiche)
    if not termine and dort >= ATELIER_RELANCE_JOURS:
        infos.append(f"⏳ rien n'a bougé depuis {dort:.0f} jours")
    if infos:
        titre += "\n-# " + " · ".join(infos)
    elements = [ui.Section(titre, accessory=ui.Thumbnail(couverture))
                if couverture else ui.TextDisplay(titre), ui.Separator()]

    retour = fiche.get("retour")
    if retour and not termine:
        elements += [ui.TextDisplay(
            f"🔁 **{chaine.maj(chaine.LE[retour['vers']])}** "
            + ("— corrigé, à revérifier" if retour["vers"] in faites
               else f"**à reprendre** — renvoi {chaine.DU.get(retour['de'], '')}")
            + "\n"
            f"> {couper(retour.get('motif'), 500)}"), ui.Separator()]

    en_cours = chaine.ouvertes(fiche)
    for etape in chaine.TRAVAIL:
        if etape in faites:
            elements.append(ui.TextDisplay(_ligne_faite(fiche, etape)))
        elif etape in en_cours:
            elements.append(ui.Section(
                _ligne_ouverte(guild, fiche, etape),
                accessory=bouton_etape(guild, fiche, etape)))
        elif not sortie:
            elements.append(ui.TextDisplay(_ligne_attente(fiche, etape)))

    if sortie:
        ou = f" · [voir]({sortie['url']})" if sortie.get("url") else ""
        elements.append(ui.TextDisplay(f"🚀 **Sorti** {quand(sortie.get('le'))}{ou}"))
    elif termine:
        elements.append(ui.TextDisplay(
            "🎉 **Prêt à sortir** — `/release`, et la fiche se ferme toute seule."))

    boutons = []
    if fiche.get("fil"):
        boutons.append(lien("Les pages", url_fil(fiche), "📂"))
    if fiche.get("qcheck_vu"):
        boutons.append(bouton("voir", "", cle, "Avant / après", "🔍"))
    if not sortie:
        if "edit" in faites:            # au Q-check, ou juste après
            boutons.append(bouton("renvoyer", "", cle, "Renvoyer", "🔁"))
    # Même sortie : fermée par erreur, le staff doit pouvoir la rouvrir.
    boutons.append(bouton("autre", "", cle, "⋯ Autre chose"))
    if boutons:
        elements += [ui.Separator(), ui.ActionRow(*boutons)]
    return _page(*elements,
                 couleur=COLOR_SUCCESS if termine or sortie else COLOR_NEUTRAL)


def date_fr(iso) -> str:
    """« 2027-01-14 » → « 14/01 »."""
    morceaux = str(iso).split("-")
    return f"{morceaux[2]}/{morceaux[1]}" if len(morceaux) == 3 else str(iso)


# ═══════════════════════════════════════════════════════
# « ⋯ Autre chose » — seulement ce que la personne peut faire
# ═══════════════════════════════════════════════════════

def renvoi_par(membre, fiche):
    """L'étape au nom de laquelle cette personne peut renvoyer, ou None."""
    if fiche.get("sortie") or not fiche.get("etapes"):
        return None
    if fiche.get("termine"):
        return "qcheck" if peut(membre, "qcheck", fiche) else None
    permises = [e for e in chaine.ouvertes(fiche) if peut(membre, e, fiche)]
    return permises[-1] if permises else None      # la plus avancée


def autres_actions(membre, fiche) -> list:
    """[(valeur, emoji, libellé, explication)]."""
    staff, options = est_staff(membre), []
    for etape in chaine.ouvertes(fiche):
        qui = chaine.preneur(fiche, etape)
        if not qui or not (staff or qui == membre.id):
            continue
        p, le = chaine.poste(fiche, etape), chaine.LE[etape]
        options.append((f"compter:{etape}", "📄",
                        f"Dire où j'en suis — {chaine.NOMS[etape]}",
                        "Un nombre de pages, si tu ne les déposes pas dans le fil"))
        if (qui == membre.id and p.get("echeance")
                and p.get("rallonges", 0) < ATELIER_RALLONGE_MAX):
            options.append((f"temps:{etape}", "⏰",
                            f"{ATELIER_RALLONGE_JOURS} jours de plus — "
                            f"{chaine.NOMS[etape]}", "Sans te justifier"))
        options.append((f"rendre:{etape}", "↩️", f"Rendre {le}",
                        "Quelqu'un d'autre pourra s'en charger"))
    if renvoi_par(membre, fiche):
        options.append(("renvoyer:", "🔁", "Renvoyer à une étape déjà faite",
                        "En disant ce qui ne va pas"))
    if est_equipe(membre) and not fiche.get("sortie"):
        options += [
            ("date:", "🎯", "Date de sortie visée", "La fixer ou la retirer"),
            ("total:", "✏️", "Nombre de pages du chapitre", "Le corriger")]
    if staff:
        options.append(("replacer:", "🔧", "Remettre la fiche à une étape",
                        "Staff : quand la fiche ne dit plus la vérité"))
    ouvreur = ((fiche.get("etapes") or {}).get("pages") or {}).get("par")
    if staff or (ouvreur == membre.id and not fiche.get("sortie")):
        options.append(("supprimer:", "🗑️", "Supprimer la fiche",
                        "Le chapitre quitte l'atelier"))
    return options


def menu_autre(membre, fiche) -> ui.View:
    vue = ui.View(timeout=None)
    vue.add_item(ui.Select(
        custom_id=f"{PREFIXE}:choix::{fiche['cle']}",
        placeholder="Qu'est-ce que tu veux faire ?",
        options=[discord.SelectOption(value=v, emoji=e, label=l[:100],
                                      description=d[:100])
                 for v, e, l, d in autres_actions(membre, fiche)]))
    return vue


# ═══════════════════════════════════════════════════════
# /a_faire
# ═══════════════════════════════════════════════════════

ONGLETS = (("moi", "Pour moi", "🎒"), ("tout", "Tout l'atelier", "🏭"),
           ("avance", "D'avance", "📦"))


def _onglets(actuel) -> ui.ActionRow:
    """Les trois onglets et « Ajouter », au même endroit partout."""
    return ui.ActionRow(*(
        bouton("onglet", o, "", nom, emoji,
               Style.primary if o == actuel else Style.secondary, o != actuel)
        for o, nom, emoji in ONGLETS),
        bouton("ajouter", actuel, "", "Ajouter", "➕", Style.success))


def taches(fiches, membre) -> tuple:
    """(ce que la personne a pris, ce qu'elle peut prendre)."""
    guild = getattr(membre, "guild", None)
    prises, metier, reste = [], [], []
    for fiche in fiches:
        for etape in chaine.ouvertes(fiche):
            if chaine.preneur(fiche, etape) == membre.id:
                prises.append((fiche, etape))
            elif tient(guild, fiche, etape) is None:
                if du_metier(membre, etape, fiche):
                    metier.append((fiche, etape))
                elif peut(membre, etape, fiche):
                    reste.append((fiche, etape))
    prises.sort(key=lambda t: chaine.poste(*t).get("echeance") or float("inf"))
    # Le staff peut tout prendre : on ne lui montre tout que s'il n'y a
    # rien pour son métier.
    return prises, metier or reste


def a_faire_vue(fiches, membre) -> ui.LayoutView:
    prises, libres = taches(fiches, membre)
    places = TACHES_MAX - min(len(libres), 3)       # toujours un peu de libre
    elements = [ui.TextDisplay("## 🎒 À faire")]

    if prises:
        for fiche, etape in prises[:places]:
            detail = " · ".join(d for d in (
                echeance(fiche, etape),
                jauge(fiche, etape) if not fiche.get("retour")
                else "🔁 à reprendre") if d)
            elements.append(ui.Section(
                f"{chaine.emoji(etape)} **{chaine.titre(fiche)}** · "
                f"{chaine.NOMS[etape]}" + (f"\n{detail}" if detail else ""),
                accessory=lien("Ouvrir", lien_fiche(fiche))))
        if len(prises) > places:
            elements.append(ui.TextDisplay(
                f"-# …et {len(prises) - places} de plus, dans « Tout l'atelier »."))
    else:
        elements.append(ui.TextDisplay("Rien sur ton établi pour l'instant."))

    if libres:
        montrees = libres[:TACHES_MAX - min(len(prises), places)]
        elements += [ui.Separator(), ui.TextDisplay("### 🙋 À prendre")]
        for fiche, etape in montrees:
            jours = chaine.delai(etape, pages.total(fiche))
            detail = " · ".join(d for d in (
                f"{pages.total(fiche)} pages" if pages.total(fiche) else "",
                f"{jours:.0f} jours" if jours else "") if d)
            elements.append(ui.Section(
                f"{chaine.emoji(etape)} **{chaine.titre(fiche)}** · "
                f"{chaine.NOMS[etape]}" + (f"\n-# {detail}" if detail else ""),
                accessory=bouton("saisir", etape, fiche["cle"], "Je prends",
                                 "🙋", Style.primary)))
        if len(libres) > len(montrees):
            elements.append(ui.TextDisplay(
                f"-# …et {len(libres) - len(montrees)} de plus."))

    retard = any((chaine.reste(*t) or 0) < 0 for t in prises)
    return _page(*elements, ui.Separator(), _onglets("moi"),
                 couleur=COLOR_WARNING if retard else COLOR_NEUTRAL)


def _etat(guild, fiche) -> str:
    if fiche.get("termine"):
        return "🎉 prêt à sortir"
    morceaux = []
    for etape in chaine.ouvertes(fiche):
        membre = tient(guild, fiche, etape)
        reste = chaine.reste(fiche, etape)
        morceaux.append(
            f"{chaine.libelle(etape)} "
            + (membre.mention if membre else "*libre*")
            + (" 🔴" if membre and reste is not None and reste < 0 else ""))
    return " · ".join(morceaux)


def tout_vue(guild, fiches) -> ui.LayoutView:
    """Tous les chapitres en cours, série par série."""
    fiches = [f for f in fiches if not f.get("sortie")]
    par_serie = {}
    for fiche in fiches:
        par_serie.setdefault(fiche.get("manga"), []).append(fiche)

    lignes, coupe = [], 0
    for manga, lot in par_serie.items():
        lignes.append(f"### {chaine.nom_serie(manga)}")
        for fiche in sorted(lot, key=_rang):
            lignes.append(f"[**{fiche.get('chapitre')}**]({lien_fiche(fiche)}) · "
                          + _etat(guild, fiche))
    while len("\n".join(lignes)) > TEXTE_MAX:
        lignes.pop()
        coupe += 1
    if coupe:
        lignes.append(f"-# …et {coupe} de plus. `/chapitre` les retrouve.")
    elements = [ui.TextDisplay("## 🏭 Tout l'atelier"),
                ui.TextDisplay("\n".join(lignes) or "Aucun chapitre en cours. "
                               "**➕ Ajouter** en ouvre un.")]
    if fiches:
        # Un menu tient 25 lignes : au-delà, les numéros restent cliquables.
        elements.append(ui.ActionRow(ui.Select(
            custom_id=f"{PREFIXE}:choisir::", placeholder="Voir une fiche…",
            options=[discord.SelectOption(
                value=f["cle"], label=chaine.titre(f)[:100],
                description=_etapes_en_clair(f)[:100])
                for lot in par_serie.values()
                for f in sorted(lot, key=_rang)][:25])))
    return _page(*elements, ui.Separator(), _onglets("tout"))


def _etapes_en_clair(fiche) -> str:
    """« Q-check à faire », « Clean et Trad à faire »."""
    if fiche.get("termine"):
        return "Prêt à sortir"
    return chaine.enumerer(
        chaine.NOMS[e] for e in chaine.ouvertes(fiche)) + " à faire"


def _rang(fiche) -> tuple:
    try:
        return (0, stocklib.num(fiche.get("chapitre")))
    except ValueError:
        return (1, 0)


def avance_vue(stock, membre) -> ui.LayoutView:
    """Les chapitres déjà avancés, qui n'ont pas encore de fiche."""
    lignes = []
    for manga, plages in (stock or {}).items():
        if plages:
            lignes.append(f"### {chaine.nom_serie(manga)}")
            lignes += [stocklib.ligne(p)
                       for p in sorted(plages, key=lambda p: p["de_n"])]
    boutons = []
    if est_staff(membre) and lignes:
        boutons.append(bouton("avance-retirer", "", "", "Retirer", "➖"))
    return _page(
        ui.TextDisplay("## 📦 D'avance\n-# Des chapitres déjà avancés, sans "
                       "fiche. Leur fiche démarrera à la bonne étape."),
        ui.TextDisplay("\n".join(lignes)[:TEXTE_MAX] or "Rien d'avance."),
        *([ui.ActionRow(*boutons)] if boutons else []),
        ui.Separator(), _onglets("avance"))


# ═══════════════════════════════════════════════════════
# L'avant/après
# ═══════════════════════════════════════════════════════

IMAGE = "avant-apres.jpg"


# Les deux versions qu'on compare, sous l'étape où leurs pages sont rangées.
VERSIONS = {"edit": "Avant Q-check", "qcheck": "Après Q-check"}
METTRE = {"edit": "Mettre l'avant", "qcheck": "Mettre l'après"}


def bouton_mettre(fiche, etape, style=Style.primary) -> ui.Button:
    return bouton("poser", etape, fiche["cle"], METTRE[etape], "📤", style)


def bouton_suivant(suivante) -> ui.Button:
    return bouton("panneau", "", suivante["cle"],
                  f"Passer au {suivante['chapitre']}", "⏭️")


def pages_vue(fiche, mot="", suivante=None) -> ui.LayoutView:
    """Ce que le bot a de chaque version, et de quoi mettre le reste."""
    nb = {e: len(pages.version(fiche, e)) for e in VERSIONS}
    etat = "\n".join(
        f"{'✅' if nb[e] else '⬜'} **{nom}** · "
        + (f"{nb[e]} page{'s' if nb[e] > 1 else ''}" if nb[e] else "aucune page")
        for e, nom in VERSIONS.items())
    boutons = [bouton_mettre(fiche, e, Style.secondary if nb[e] else Style.primary)
               for e in VERSIONS]
    if all(nb.values()):
        boutons.append(bouton("voir", "", fiche["cle"], "Comparer", "🔍",
                              Style.success))
    if suivante is not None:
        boutons.append(bouton_suivant(suivante))
    return _page(
        ui.TextDisplay(f"## 🔍 Avant / après Q-check\n**{chaine.titre(fiche)}**"),
        ui.TextDisplay(etat + (f"\n\n{mot}" if mot else "")),
        ui.Separator(),
        ui.TextDisplay("Clique sur la version que tu veux mettre, puis envoie "
                       "les images dans la conversation, dix par message."),
        ui.ActionRow(*boutons))


def comparaison_vue(fiche, resultat, index, mode, nb_zones, totale) -> ui.LayoutView:
    """Une page corrigée à la fois. `mode` : « z » zoom, « p » page entière."""
    cle, paires = fiche["cle"], resultat.changees
    nb = len(paires)
    tete = (f"## 🔍 Avant / après Q-check\n**{chaine.titre(fiche)}** · "
            f"**{nb}** page{'s' if nb > 1 else ''} changée"
            f"{'s' if nb > 1 else ''}")
    if pages.total(fiche):
        tete += f" sur {pages.total(fiche)}"

    detail = f"### {pages.nom_page(fiche, paires[index][0])}"
    if totale:
        detail += " · toute la page a changé"
    else:
        detail += f" · {nb_zones} correction{'s' if nb_zones > 1 else ''}"

    elements = [
        ui.TextDisplay(tete),
        ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{IMAGE}")),
        ui.TextDisplay(detail),
        ui.ActionRow(
            bouton("page", f"{index - 1}{mode}", cle, "", "◀️", actif=index > 0),
            bouton("rien", "", cle, f"{index + 1} / {nb}", actif=False),
            bouton("page", f"{index + 1}{mode}", cle, "", "▶️",
                   actif=index < nb - 1),
            bouton("page", f"{index}{'p' if mode == 'z' else 'z'}", cle,
                   "Page entière" if mode == "z" else "Zoom",
                   "🖼️" if mode == "z" else "🔎", actif=not totale),
            bouton("panneau", "", cle, "Pages", "📤"))]

    if nb > 1:
        # Un menu tient 25 lignes : on montre celles autour de la page ouverte.
        debut = max(0, min(index - 12, nb - 25))
        elements.append(ui.ActionRow(ui.Select(
            custom_id=f"{PREFIXE}:aller:{mode}:{cle}",
            placeholder="Aller à une page…",
            options=[discord.SelectOption(
                label=pages.nom_page(fiche, avant)[:100], value=str(i),
                default=i == index)
                for i, (avant, _) in list(enumerate(paires))[debut:debut + 25]])))

    notes = [r["motif"] for r in fiche.get("retours") or []
             if r.get("de") in ("qcheck", "sortie") and r.get("motif")]
    notes += [((fiche.get("etapes") or {}).get("qcheck") or {}).get("note")]
    notes = [n for n in notes if n]
    pied = []
    if notes:
        pied.append("**Ce qu'a dit le Q-check**\n"
                    + "\n".join(f"> {couper(n, 300)}" for n in notes[-3:]))
    petits = []
    if resultat.identiques:
        petits.append(f"{resultat.identiques} page(s) redéposée(s) sans changement")
    if resultat.seules:
        noms = ", ".join(couper(x["n"], 30) for x in resultat.seules[:5])
        petits.append(f"sans version d'avant : {noms}")
    if resultat.illisibles:
        petits.append(f"{resultat.illisibles} page(s) introuvable(s) dans le fil")
    if petits:
        pied.append("-# " + " · ".join(petits))
    if pied:
        elements += [ui.Separator(), ui.TextDisplay("\n".join(pied))]
    return _page(*elements)
