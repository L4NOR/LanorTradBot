"""
Tests hors-ligne de /aide.
    python -m tests.test_aide
Vérifie que la liste de /aide colle aux commandes du bot (aucune oubliée,
aucune disparue), que chaque planche du guide existe, que chacun voit son
niveau, et que les embeds restent sous les limites de Discord.
"""
import ast
import glob
import os
import re
import sys
from types import SimpleNamespace

# bot.config exige un token et un serveur au chargement. Rien ne se
# connecte ici : des valeurs factices suffisent.
os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

from bot.cogs import help as aide  # noqa: E402
from bot.config import ROLES, ATELIER_TITULAIRES  # noqa: E402

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Discord refuse un embed qui dépasse ces tailles.
CHAMP_MAX, TITRE_CHAMP_MAX, EMBED_MAX, CHAMPS_MAX = 1024, 256, 6000, 25
# Taille maximale d'une pièce jointe envoyée par un bot.
FICHIER_MAX = 10 * 1000 * 1000


def _mot_cle(appel: ast.Call, nom: str):
    for kw in appel.keywords:
        if kw.arg == nom and isinstance(kw.value, ast.Constant):
            return kw.value.value
    return None


def commandes_declarees() -> set:
    """Les commandes slash de premier niveau déclarées dans bot/cogs/.

    Un groupe (`app_commands.Group`) compte pour une commande : `/backup`
    couvre `/backup creer`, `/backup liste`, etc.
    """
    noms = set()
    for chemin in glob.glob(os.path.join(RACINE, "bot", "cogs", "*.py")):
        with open(chemin, encoding="utf-8") as f:
            arbre = ast.parse(f.read())
        for noeud in ast.walk(arbre):
            if (isinstance(noeud, ast.Call)
                    and ast.unparse(noeud.func) == "app_commands.Group"):
                noms.add(_mot_cle(noeud, "name"))
            if isinstance(noeud, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in noeud.decorator_list:
                    if (isinstance(deco, ast.Call)
                            and ast.unparse(deco.func) == "app_commands.command"):
                        noms.add(_mot_cle(deco, "name") or noeud.name)
    return noms - {None}


def membre(*, admin=False, gerer_serveur=False, gerer_messages=False,
           roles=(), uid=1):
    """Un faux membre, avec juste ce que /aide regarde."""
    return SimpleNamespace(
        id=uid,
        roles=[SimpleNamespace(id=r) for r in roles],
        guild_permissions=SimpleNamespace(
            administrator=admin, manage_guild=gerer_serveur,
            manage_messages=gerer_messages),
    )


def texte(embed) -> str:
    return "\n".join([embed.description or ""]
                     + [f"{c.name}\n{c.value}" for c in embed.fields])


def listees(embed) -> set:
    return set(re.findall(r"`/([a-z_]+)", texte(embed)))


def dans_les_limites(embed) -> bool:
    return (len(embed.fields) <= CHAMPS_MAX
            and len(embed) <= EMBED_MAX
            and all(len(c.value) <= CHAMP_MAX and len(c.name) <= TITRE_CHAMP_MAX
                    for c in embed.fields))


def main():
    lecteur = membre()
    cleaner = membre(roles=[ROLES["cleaner"]])
    en_test = membre(roles=[ROLES["trial"]])
    titulaire = membre(uid=next(iter(ATELIER_TITULAIRES["*"].values())))
    staff = membre(gerer_messages=True)
    admin = membre(admin=True)
    gerant = membre(gerer_serveur=True)     # admin sans « gérer les messages »

    declarees = commandes_declarees()
    vu_par_admin = listees(aide.liste_embed(None, admin, avec_guide=True))
    oubliees = sorted(declarees - vu_par_admin - {"aide"})
    fantomes = sorted(vu_par_admin - declarees)

    images = {os.path.basename(p)
              for p in glob.glob(os.path.join(aide.GUIDE_DIR, "*.png"))}
    planches = {p.fichier for p in aide.PLANCHES}

    checks = [
        (f"commandes trouvées dans bot/cogs ({len(declarees)})",
         len(declarees) > 40),
        ("aucune commande absente de /aide"
         + (f" — manquent : {', '.join('/' + c for c in oubliees)}" if oubliees else ""),
         not oubliees),
        ("aucune commande de /aide qui n'existe plus"
         + (f" — en trop : {', '.join('/' + c for c in fantomes)}" if fantomes else ""),
         not fantomes),

        ("lecteur : niveau lecteur", aide.niveau_de(lecteur) == aide.LECTEUR),
        ("rôle Clean : niveau équipe", aide.niveau_de(cleaner) == aide.EQUIPE),
        ("rôle En test : niveau équipe", aide.niveau_de(en_test) == aide.EQUIPE),
        ("titulaire sans rôle : niveau équipe",
         aide.niveau_de(titulaire) == aide.EQUIPE),
        ("gérer les messages : niveau staff", aide.niveau_de(staff) == aide.STAFF),
        ("administrateur : niveau admin", aide.niveau_de(admin) == aide.ADMIN),
        ("gérer le serveur : niveau admin", aide.niveau_de(gerant) == aide.ADMIN),

        ("lecteur : pas d'atelier dans sa liste",
         "mes_taches" not in listees(aide.liste_embed(None, lecteur))),
        ("équipe : /mes_taches dans sa liste",
         "mes_taches" in listees(aide.liste_embed(None, cleaner))),
        ("équipe : pas de /atelier_export (réservé au staff)",
         "atelier_export" not in listees(aide.liste_embed(None, cleaner))),
        ("staff : pas d'administration",
         "dis" not in listees(aide.liste_embed(None, staff))),
        ("admin sans « gérer les messages » : voit aussi la partie staff",
         "release" in listees(aide.liste_embed(None, gerant))),

        ("embeds sous les limites de Discord, à chaque niveau",
         all(dans_les_limites(aide.liste_embed(None, m, avec_guide=True))
             for m in (lecteur, cleaner, staff, admin))),

        ("chaque planche a son image dans guide/",
         planches <= images),
        ("chaque image de guide/ est une planche",
         images <= planches),
        ("images sous 10 Mo",
         all(os.path.getsize(os.path.join(aide.GUIDE_DIR, f)) < FICHIER_MAX
             for f in planches & images)),
        ("25 planches au plus (limite du menu)", len(aide.PLANCHES) <= 25),
        ("planches : 4 pour un lecteur", len(aide.planches_pour(lecteur)) == 4),
        ("planches : 10 pour l'équipe", len(aide.planches_pour(cleaner)) == 10),
        ("planches : 12 pour le staff", len(aide.planches_pour(staff)) == 12),
        ("planches : 13 pour un admin", len(aide.planches_pour(admin)) == 13),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
