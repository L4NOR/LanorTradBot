"""
Les pages déposées dans le fil
===============================
Chaque image glissée dans le fil d'un chapitre est rangée sous une étape.
On ne garde pas l'image : on retient où elle est (message + pièce jointe),
et Discord la conserve.

    fiche["lots"] = [{"e": étape, "m": message, "a": pièce jointe,
                      "n": nom du fichier, "le": quand, "par": qui,
                      "s": salon, si ce n'est pas le fil du chapitre}, …]

**L'avant/après du Q-check vient de là.** Une fois l'edit livré :

    rangé sous « edit »    = la version AVANT Q-check
    rangé sous « qcheck »  = la version APRÈS (les pages corrigées)

Peu importe qui corrige : le Q-check lui-même, ou l'edit après un renvoi.
Et on ne redépose que les pages corrigées, le bot les remet en face des
bonnes d'après leur nom. Aucun import Discord ici.
"""
import re
import time
import unicodedata

# Les deux étapes qu'on compare : l'avant, puis l'après.
VERSIONS = ("edit", "qcheck")

EXTENSIONS = ("png", "jpg", "jpeg", "webp", "gif")
ARCHIVES = ("zip", "rar", "7z", "pdf", "cbz", "cbr")

# Discord prend dix fichiers par message : un chapitre arrive en plusieurs
# fois. En dessous de ce délai, c'est le même dépôt qui continue.
MEME_DEPOT = 15 * 60

# Ce qu'on ajoute à un nom de fichier quand on le corrige : « 07_v2 »,
# « 07 (1) », « 07-corrigé » restent la page 07.
_BRUIT = re.compile(
    r"(?:[\s_\-.]+|(?<=\d))(?:v\d+|copie|copy|final\w*|corr\w*|fix\w*|qc\w*|"
    r"qcheck\w*|ok|new|bis|modif\w*|avant|apres)$|\s*\(\d+\)$")

# Les noms que donnent un copier-coller ou un téléphone : ils ne disent
# rien de la page, deux « image.png » sont deux pages différentes.
_ANONYMES = {"", "image", "img", "unknown", "photo", "capture", "screenshot",
             "untitled", "sans_titre", "page"}


def extension(nom) -> str:
    return nom.rsplit(".", 1)[-1].lower() if "." in nom else ""


def racine(nom) -> str:
    """« 07_Corrigé.PNG » → « 07 »."""
    texte = unicodedata.normalize("NFKD", str(nom))
    texte = "".join(c for c in texte if not unicodedata.combining(c)).lower()
    texte = texte.rsplit(".", 1)[0] if "." in texte else texte
    while True:
        court = _BRUIT.sub("", texte)
        if court == texte or not court:
            return texte.strip(" _-.")
        texte = court


# ═══════════════════════════════════════════════════════
# Le numéro de page, lu dans le nom
# ═══════════════════════════════════════════════════════

def _nombres(nom) -> list:
    return [int(n) for n in re.findall(r"\d+", racine(nom))]


def _colonne(noms) -> int:
    """Lequel des nombres du nom est la page ?

    Dans « TA_142_07 », « TA_142_08 »… c'est celui qui change. À égalité
    (un seul fichier), le dernier.
    """
    series = [s for s in map(_nombres, noms) if s]
    if not series:
        return -1
    largeur = min(len(s) for s in series)
    varie = [len({s[i] for s in series}) for i in range(largeur)]
    meilleur = max(varie)
    return largeur - 1 - varie[::-1].index(meilleur) if meilleur > 1 else -1


def numero(nom, colonne=-1):
    """Le numéro de page dans `nom`, ou None."""
    nombres = _nombres(nom)
    if not nombres:
        return None
    return nombres[colonne] if -1 <= colonne < len(nombres) else nombres[-1]


def apparier(avant, apres, *, par_ordre=True) -> dict:
    """{indice dans `apres`: indice dans `avant`}, d'après les noms.

    Même nom d'abord, même numéro de page ensuite. Si aucun nom ne parle et
    qu'il y a autant de pages des deux côtés, on les prend dans l'ordre.
    """
    paires, pris = {}, set()

    par_nom = {}
    for i, nom in enumerate(avant):
        if racine(nom) not in _ANONYMES:
            par_nom.setdefault(racine(nom), i)
    for j, nom in enumerate(apres):
        i = par_nom.get(racine(nom))
        if i is not None and i not in pris:
            paires[j] = i
            pris.add(i)

    colonne = _colonne(avant)
    par_numero = {}
    for i, nom in enumerate(avant):
        n = numero(nom, colonne)
        if n is not None and i not in pris:
            par_numero.setdefault(n, i)
    for j, nom in enumerate(apres):
        if j in paires:
            continue
        i = par_numero.get(numero(nom, colonne))
        if i is not None and i not in pris:
            paires[j] = i
            pris.add(i)

    if par_ordre and not paires and len(avant) == len(apres):
        return {i: i for i in range(len(avant))}
    return paires


# ═══════════════════════════════════════════════════════
# Ce qu'il y a sous chaque étape
# ═══════════════════════════════════════════════════════

def version(fiche, etape) -> list:
    """Les pages d'une étape, la dernière de chaque, dans l'ordre de lecture."""
    par_page = {}
    for lot in sorted((x for x in fiche.get("lots") or [] if x["e"] == etape),
                      key=lambda x: (x["m"], x["a"])):
        r = racine(lot["n"])
        par_page[r if r not in _ANONYMES else f"#{lot['a']}"] = lot
    lots = list(par_page.values())
    colonne = _colonne([x["n"] for x in lots])

    def ordre(paire):
        rang, lot = paire
        n = numero(lot["n"], colonne)
        return (0, n, racine(lot["n"])) if n is not None else (1, rang, "")
    return [lot for _, lot in sorted(enumerate(lots), key=ordre)]


def total(fiche):
    """Le nombre de pages du chapitre : annoncé, sinon celui des raws."""
    return fiche.get("pages") or len(version(fiche, "pages")) or None


def fait(fiche, etape) -> int:
    """Combien de pages sont faites : comptées dans le fil, ou annoncées."""
    compte = max(len(version(fiche, etape)),
                 int((fiche.get("avancement") or {}).get(etape) or 0),
                 int((fiche.get("depots") or {}).get(etape) or 0))
    maximum = fiche.get("pages")
    return min(compte, maximum) if maximum else compte


# ═══════════════════════════════════════════════════════
# Où ranger ce qui arrive
# ═══════════════════════════════════════════════════════

def ranger(fiche, etape, noms, *, corrige=False, quand=None) -> list:
    """L'étape de chaque fichier déposé alors qu'on en est à `etape`.

    Avant que le Q-check ait vu le chapitre, tout va à l'étape en cours.
    Après, une page qui existe déjà est une correction, et une page qui
    manquait complète la version de l'edit. `corrige` : la personne est au
    Q-check et n'a pas fait l'edit — ce qu'elle dépose est corrigé.
    """
    if etape not in ("edit", "qcheck") or not fiche.get("qcheck_vu"):
        return [etape] * len(noms)

    avant = version(fiche, "edit")
    if not avant:
        return ["qcheck" if corrige else "edit"] * len(noms)
    attendu = total(fiche)
    if attendu and len(avant) >= attendu:
        return ["qcheck"] * len(noms)

    connues = apparier([x["n"] for x in avant], noms, par_ordre=False)
    if attendu:
        continue_edit = not corrige
    else:
        continue_edit = (not corrige and
                         (quand or time.time())
                         - max(x["le"] for x in avant) < MEME_DEPOT)
    return ["qcheck" if j in connues or not continue_edit else "edit"
            for j in range(len(noms))]


def ajouter(fiche, message_id, fichiers, etapes, par, le=None, salon=None):
    """Retient des pages. `fichiers` : [(id de pièce jointe, nom)]."""
    ailleurs = {"s": salon} if salon and salon != fiche.get("fil") else {}
    lots = fiche.setdefault("lots", [])
    connus = {x["a"] for x in lots}
    for (piece, nom), etape in zip(fichiers, etapes):
        if piece not in connus:
            lots.append({"e": etape, "m": message_id, "a": piece, "n": nom,
                         "le": le or time.time(), "par": par, **ailleurs})


def deja_la(fiche, etape, noms) -> bool:
    """La plupart de ces fichiers sont-ils déjà rangés sous cette étape ?"""
    connus = {racine(x["n"]) for x in version(fiche, etape)} - _ANONYMES
    return 2 * sum(racine(n) in connus for n in noms) > len(noms)


def reclasser(fiche, premier, dernier, etape) -> int:
    """Change l'étape des pages déposées entre deux messages. None : oublie-les."""
    vises = [x for x in fiche.get("lots") or [] if premier <= x["m"] <= dernier]
    if etape is None:
        fiche["lots"] = [x for x in fiche["lots"] if x not in vises]
    else:
        for lot in vises:
            lot["e"] = etape
    return len(vises)


def oublier(fiche, message_id) -> int:
    """Un message du fil a été supprimé : ses pages ne comptent plus."""
    avant = fiche.get("lots") or []
    fiche["lots"] = [x for x in avant if x["m"] != message_id]
    return len(avant) - len(fiche["lots"])


# ═══════════════════════════════════════════════════════
# L'avant/après
# ═══════════════════════════════════════════════════════

def planches(fiche) -> list:
    """[(avant, après)] : tout ce qui a été envoyé, dans l'ordre de lecture.

    None du côté où la page n'a pas été envoyée.
    """
    avant, apres = (version(fiche, e) for e in VERSIONS)
    liens = apparier([x["n"] for x in avant], [x["n"] for x in apres])
    corrigees = {i: apres[j] for j, i in liens.items()}
    suite = [(lot, corrigees.get(i)) for i, lot in enumerate(avant)]

    colonne = _colonne([x["n"] for x in avant])
    for j, lot in enumerate(apres):
        if j in liens:
            continue
        # Une page ajoutée se glisse à son numéro, sinon elle va à la fin.
        n = numero(lot["n"], colonne)
        place = len(suite)
        for k, (a, b) in enumerate(suite):
            autre = numero((a or b)["n"], colonne)
            if n is not None and autre is not None and autre > n:
                place = k
                break
        suite.insert(place, (None, lot))
    return suite


def nom_page(fiche, lot) -> str:
    """« Page 7 », ou le nom du fichier s'il ne porte pas de numéro."""
    colonne = _colonne([x["n"] for x in version(fiche, "edit")])
    n = numero(lot["n"], colonne)
    return f"Page {n}" if n is not None else lot["n"]


def dater(fiche, le) -> str:
    """À quelle étape rattacher une page d'avant la refonte, d'après sa date.

    Les anciennes fiches comptaient les pages sans retenir lesquelles. En
    relisant le fil, la date suffit : l'edit dépose entre la fin du
    clean/trad et sa validation, le Q-check après.
    """
    faites = fiche.get("etapes") or {}
    livre = [(faites.get("edit") or {}).get("le")]
    livre += [r.get("le") for r in fiche.get("retours") or []
              if r.get("de") in ("qcheck", "sortie")]
    livre = min((x for x in livre if x), default=None)
    pret = max((faites.get(e) or {}).get("le") or 0 for e in ("clean", "trad"))
    if livre and le > livre:
        return "qcheck"
    if pret and le > pret:
        return "edit"
    return "clean" if "pages" in faites and len(
        version(fiche, "pages")) >= (total(fiche) or 1) else "pages"
