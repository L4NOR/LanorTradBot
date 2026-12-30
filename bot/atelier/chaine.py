"""
La chaîne — où en est un chapitre
==================================
Une fiche est un simple dictionnaire. Ce module dit quelles étapes sont
ouvertes, qui est dessus et pour quand, et ce qui se passe quand une étape
est finie ou renvoyée. Aucun import Discord : tout se teste hors-ligne.

    pages → (clean + trad en même temps) → edit → qcheck → sortie

Ce que chaque étape attend se règle dans `ATELIER_PREALABLES`.
"""
import time

from bot import site as sitelib
from bot.config import (
    MANGAS, ATELIER_PREALABLES, ATELIER_TITULAIRES, ATELIER_SANS_ECHEANCE,
    ATELIER_DELAIS, ATELIER_DELAI_PAGES, ATELIER_DELAI_PAGES_REF,
    ATELIER_DELAI_PAGES_MIN, ATELIER_DELAI_PAGES_MAX, ATELIER_RALLONGE_JOURS,
)

ETAPES = list(sitelib.STEP_IDS)
TRAVAIL = ETAPES[:-1]                   # « sortie » n'est le travail de personne
DERNIERE = ETAPES[-1]

JOUR = 86400

NOMS = {"pages": "Pages", "clean": "Clean", "trad": "Trad", "edit": "Edit",
        "qcheck": "Q-check", "sortie": "Sortie"}
LE = {"pages": "les pages", "clean": "le clean", "trad": "la trad",
      "edit": "l'edit", "qcheck": "le Q-check", "sortie": "la sortie"}
DU = {"pages": "des pages", "clean": "du clean", "trad": "de la trad",
      "edit": "de l'edit", "qcheck": "du Q-check", "sortie": "de la sortie"}


# ═══════════════════════════════════════════════════════
# Dire les choses
# ═══════════════════════════════════════════════════════

def emoji(etape) -> str:
    info = sitelib.STEP_INFO.get(etape)
    return info[2] if info else "•"


def libelle(etape) -> str:
    """« 🧽 Clean »."""
    return f"{emoji(etape)} {NOMS.get(etape, etape)}"


def maj(texte) -> str:
    """Majuscule au début, sans toucher au reste (« Le Q-check »)."""
    return texte[:1].upper() + texte[1:]


def enumerer(morceaux) -> str:
    """« le clean et la trad »."""
    morceaux = list(morceaux)
    if len(morceaux) < 2:
        return "".join(morceaux)
    return ", ".join(morceaux[:-1]) + " et " + morceaux[-1]


def nom_serie(manga) -> str:
    info = MANGAS.get(manga, {})
    return f"{info.get('emoji', '📖')} {info.get('name', manga)}"


def titre(fiche) -> str:
    """« 🗡️ Tougen Anki 142 »."""
    return f"{nom_serie(fiche.get('manga'))} {fiche.get('chapitre')}"


def cle_de(manga, chapitre) -> str:
    return f"{manga}:{str(chapitre).strip()}"


# ═══════════════════════════════════════════════════════
# Quelles étapes sont ouvertes
# ═══════════════════════════════════════════════════════

def prealables(etape) -> tuple:
    """Ce que `etape` attend. Sans réglage : celle d'avant."""
    if etape in ATELIER_PREALABLES:
        return tuple(ATELIER_PREALABLES[etape])
    rang = ETAPES.index(etape)
    return (ETAPES[rang - 1],) if rang else ()


def ouvertes(fiche) -> list:
    """Les étapes à faire maintenant."""
    if not fiche or fiche.get("termine"):
        return []
    faites = fiche.get("etapes") or {}
    return [e for e in TRAVAIL
            if e not in faites and all(p in faites for p in prealables(e))]


def manque(fiche, etape) -> list:
    """Ce que `etape` attend encore."""
    faites = fiche.get("etapes") or {}
    return [p for p in prealables(etape) if p not in faites]


def dependantes(etape) -> list:
    """Tout ce qui est à refaire si `etape` l'est, dans l'ordre."""
    touchees = {etape}
    for e in ETAPES:                    # dans l'ordre : un passage suffit
        if any(p in touchees for p in prealables(e)):
            touchees.add(e)
    touchees.discard(etape)
    return [e for e in ETAPES if e in touchees]


# ═══════════════════════════════════════════════════════
# Qui est dessus — un poste par étape ouverte
# ═══════════════════════════════════════════════════════

def poste(fiche, etape) -> dict:
    """Le poste d'une étape, en lecture."""
    return (fiche.get("postes") or {}).get(etape) or {}


def preneur(fiche, etape):
    """L'id de la personne dessus, ou None."""
    return poste(fiche, etape).get("pris_par")


def titulaire(fiche, etape):
    """À qui revient cette étape sur cette série (`ATELIER_TITULAIRES`)."""
    serie = ATELIER_TITULAIRES.get((fiche or {}).get("manga")) or {}
    return serie.get(etape) or (ATELIER_TITULAIRES.get("*") or {}).get(etape)


def _poste_libre() -> dict:
    return {"pris_par": None, "pris_le": None, "echeance": None,
            "rallonges": 0, "rappels": [], "libre_le": time.time(),
            "rappels_libre": 0}


def attribuer(fiche, etape, membre_id):
    """Pose une étape sur quelqu'un, avec une échéance neuve."""
    rendu_par = poste(fiche, etape).get("rendu_par")
    neuf = _poste_libre()
    neuf.update(pris_par=membre_id, pris_le=time.time(), libre_le=None,
                echeance=echeance(fiche, etape, membre_id))
    if rendu_par:
        neuf["rendu_par"] = rendu_par
    fiche.setdefault("postes", {})[etape] = neuf


def rendre(fiche, etape):
    """Libère une étape, en retenant qui l'a rendue.

    Un titulaire qui rend a dit qu'il ne pouvait pas : on ne la lui
    recollera pas au prochain démarrage.
    """
    ancien = poste(fiche, etape)
    rendu_par = list(ancien.get("rendu_par") or [])
    if ancien.get("pris_par") and ancien["pris_par"] not in rendu_par:
        rendu_par.append(ancien["pris_par"])
    fiche.setdefault("postes", {})[etape] = {**_poste_libre(),
                                             "rendu_par": rendu_par}


# ═══════════════════════════════════════════════════════
# Avancer, reculer
# ═══════════════════════════════════════════════════════

def recalculer(fiche) -> list:
    """Accorde les postes aux étapes faites. Rend celles qui s'ouvrent.

    Tout ce qui touche à `fiche["etapes"]` passe ensuite par ici.
    """
    faites = fiche.setdefault("etapes", {})
    fiche["termine"] = all(e in faites for e in TRAVAIL)
    en_cours = ouvertes(fiche)
    anciens = fiche.get("postes") or {}
    fiche["postes"] = {e: anciens.get(e) or _poste_libre() for e in en_cours}
    # Le statut du bot et l'export du site lisent encore ce champ.
    fiche["etape"] = en_cours[0] if en_cours else DERNIERE
    # « J'en suis à 14 » ne veut plus rien dire une fois l'étape finie. Pour
    # les raws, si : c'est ce qui signale un lot incomplet.
    for e in faites:
        if e != "pages":
            (fiche.get("avancement") or {}).pop(e, None)
    # À partir d'ici, une page déposée peut être une page corrigée.
    if "edit" in faites:
        fiche["qcheck_vu"] = True
    return [e for e in en_cours if e not in anciens]


def finir(fiche, etape, par, *, note=None, lien=None) -> list:
    """Valide une étape. Rend celles qui s'ouvrent (parfois aucune)."""
    fiche.setdefault("etapes", {})[etape] = {
        "par": par, "le": time.time(), "note": note, "lien": lien}
    nouvelles = recalculer(fiche)
    _regler_retour(fiche)
    return nouvelles


def avancer(fiche, fait, par) -> list:
    """Note que tout est fait jusqu'à `fait` compris. Ne recule jamais."""
    faites = fiche.setdefault("etapes", {})
    for e in ETAPES[:ETAPES.index(fait) + 1]:
        if e not in faites:
            faites[e] = {"par": preneur(fiche, e) or par, "le": time.time(),
                         "note": None, "lien": None}
    nouvelles = recalculer(fiche)
    _regler_retour(fiche)
    return nouvelles


def _regler_retour(fiche):
    """Un renvoi est réglé quand l'étape qui l'a demandé est passée."""
    retour = fiche.get("retour")
    if retour and (fiche["termine"] or retour.get("de") in fiche["etapes"]):
        fiche.pop("retour")             # il reste dans `retours`


def renvoyer(fiche, cible, par, motif, *, de) -> tuple:
    """Rouvre `cible`. Rend (id de qui l'avait faite, étapes rouvertes).

    Ce qui dépend de `cible` est à revalider ; le reste est acquis : une
    trad corrigée ne demande pas de renettoyer les pages.
    """
    faites = fiche.setdefault("etapes", {})
    auteur = (faites.get(cible) or {}).get("par")
    for e in [cible] + dependantes(cible):
        faites.pop(e, None)
    retour = {"de": de, "vers": cible, "par": par, "le": time.time(),
              "motif": motif, "auteur": auteur}
    fiche.setdefault("retours", []).append(retour)
    fiche["retour"] = retour
    return auteur, recalculer(fiche)


def replacer(fiche, cible, par):
    """(Staff) Remet la fiche à `cible` : avant c'est fait, après non."""
    faites = fiche.setdefault("etapes", {})
    rang = ETAPES.index(cible)
    for i, e in enumerate(ETAPES):
        if i < rang and e not in faites:
            faites[e] = {"par": par, "le": time.time(),
                         "note": None, "lien": None}
        elif i >= rang:
            faites.pop(e, None)
    fiche["postes"] = {}
    fiche.pop("retour", None)
    fiche.pop("sortie", None)
    recalculer(fiche)


# ═══════════════════════════════════════════════════════
# Les échéances
# ═══════════════════════════════════════════════════════

def delai(etape, pages=None):
    """Le délai d'une étape en jours, selon le nombre de pages. None : aucun."""
    base = ATELIER_DELAIS.get(etape)
    if not base:
        return None
    if etape in ATELIER_DELAI_PAGES and pages:
        # Deux fois plus de pages ne demandent pas deux fois plus de temps :
        # on suit le volume à moitié, borné des deux côtés.
        facteur = 0.5 + 0.5 * pages / float(ATELIER_DELAI_PAGES_REF or 1)
        base *= max(ATELIER_DELAI_PAGES_MIN,
                    min(ATELIER_DELAI_PAGES_MAX, facteur))
    return base


def echeance(fiche, etape, membre_id=None, depart=None):
    """Quand `etape` serait à rendre si on la prenait maintenant."""
    if membre_id in ATELIER_SANS_ECHEANCE:
        return None
    jours = delai(etape, fiche.get("pages"))
    return (depart or time.time()) + jours * JOUR if jours else None


def reste(fiche, etape):
    """Jours avant l'échéance (négatif : en retard), ou None."""
    quand = poste(fiche, etape).get("echeance")
    return (quand - time.time()) / JOUR if quand else None


def rallonger(fiche, etape):
    """Quelques jours de plus. En retard, on repart d'aujourd'hui."""
    p = fiche["postes"][etape]
    p["echeance"] = (max(p.get("echeance") or 0, time.time())
                     + ATELIER_RALLONGE_JOURS * JOUR)
    p["rallonges"] = p.get("rallonges", 0) + 1
    p["rappels"] = []


def immobile(fiche) -> float:
    """Jours depuis le dernier mouvement de la fiche."""
    moments = [e.get("le") or 0 for e in (fiche.get("etapes") or {}).values()]
    moments += [(p or {}).get("pris_le") or 0
                for p in (fiche.get("postes") or {}).values()]
    dernier = max(moments, default=0) or fiche.get("ouvert_le") or 0
    return (time.time() - dernier) / JOUR if dernier else 0.0
