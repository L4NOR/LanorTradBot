"""Qui a le droit de quoi, dans l'atelier."""
from bot.atelier import chaine
from bot.config import (
    ROLES, ATELIER_ETAPE_ROLES, ATELIER_ROLES_JOKER, ATELIER_TITULAIRES,
)

_TITULAIRES = {uid for serie in ATELIER_TITULAIRES.values()
               for uid in serie.values()}


def _ids(cles) -> set:
    # Lu à chaque appel : le resolver complète ROLES au démarrage.
    return {ROLES.get(c) for c in cles} - {None}


def _porte(membre, cles) -> bool:
    ids = _ids(cles)
    return any(r.id in ids for r in getattr(membre, "roles", ()))


def est_staff(membre) -> bool:
    """Peut tout faire dans l'atelier."""
    return (membre.guild_permissions.administrator
            or _porte(membre, ATELIER_ROLES_JOKER))


def est_equipe(membre) -> bool:
    """Fait partie de la chaîne : métier, en test, titulaire ou staff."""
    metiers = {c for cles in ATELIER_ETAPE_ROLES.values() for c in cles}
    return (est_staff(membre) or membre.id in _TITULAIRES
            or _porte(membre, metiers | {"trial"}))


def du_metier(membre, etape, fiche=None) -> bool:
    """L'étape s'adresse à cette personne : son métier, ou elle est titulaire."""
    if fiche is not None and chaine.titulaire(fiche, etape) == membre.id:
        return True
    return _porte(membre, ATELIER_ETAPE_ROLES.get(etape, ()))


def peut(membre, etape, fiche=None) -> bool:
    """A le droit de faire cette étape."""
    return du_metier(membre, etape, fiche) or est_staff(membre)


def role_du_metier(guild, etape):
    for cle in ATELIER_ETAPE_ROLES.get(etape, ()):
        role = guild.get_role(ROLES.get(cle) or 0)
        if role is not None:
            return role
    return None


def tient(guild, fiche, etape):
    """Le membre qui est sur l'étape, ou None s'il a quitté le serveur."""
    qui = chaine.preneur(fiche, etape)
    return guild.get_member(qui) if qui and guild else None
