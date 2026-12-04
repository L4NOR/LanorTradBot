"""
Tests hors-ligne des MP de sortie.
    python -m tests.test_mp_sorties
Le texte du MP selon où en est le lecteur, puis /mp_sorties et les envois,
avec de faux lecteurs : MP ouverts, MP fermés, absent du cache du bot.
"""
import asyncio
import json
import logging
import os
import sys
import tempfile
from types import SimpleNamespace

import discord

os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

from bot.cogs import mp_sorties as M  # noqa: E402
from bot.site import SiteData  # noqa: E402

logging.getLogger("lanortrad").setLevel(logging.CRITICAL)
M.PAUSE_ENTRE_MP = 0


def chapitres(*nums):
    """Comme chapters.js une fois déplié : du plus récent au plus ancien."""
    return [{"num": n, "pages": 20} for n in nums]


SITE = SiteData(
    base_url="https://lanortrad.com",
    series=[{"id": "Tougen Anki", "title": "Tougen Anki"},
            {"id": "Catenaccio", "title": "Catenaccio"},
            {"id": "Satsudou", "title": "Satsudou"}],
    chapters={"Tougen Anki": chapitres("251", "250", "249", "248", "247", "246", "245"),
              "Catenaccio": chapitres("59.5", "59", "58.5"),
              "Satsudou": chapitres("18", "17")},
)
SORTIS = [("Tougen Anki", "250"), ("Tougen Anki", "251"), ("Catenaccio", "59.5")]
PAR_SERIE = {"Tougen Anki": ["250", "251"], "Catenaccio": ["59.5"]}


def refus():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"),
                             "Cannot send messages to this user")


# ─── Faux Discord ───

class Lecteur:
    def __init__(self, uid, mp_ouverts=True):
        self.id = uid
        self.mp_ouverts = mp_ouverts
        self.recus = []

    async def send(self, contenu=None, **kwargs):
        if not self.mp_ouverts:
            raise refus()
        self.recus.append(kwargs)


class FauxLectures:
    def __init__(self, marques):
        self._marques = marques

    def marques(self, uid):
        return self._marques.get(str(uid), {})


class Bot:
    def __init__(self, lecteurs, marques, en_cache):
        self.lecteurs = lecteurs
        self.en_cache = en_cache
        self.lectures = FauxLectures(marques)
        self.recherches = []

    def get_cog(self, nom):
        return self.lectures if nom == "Lectures" else None

    def get_user(self, uid):
        return self.lecteurs.get(uid) if uid in self.en_cache else None

    async def fetch_user(self, uid):
        self.recherches.append(uid)
        if uid not in self.lecteurs:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                                   "Unknown User")
        return self.lecteurs[uid]


class Reponse:
    def __init__(self, journal):
        self.journal = journal

    async def defer(self, **kwargs):
        pass

    async def send_message(self, contenu=None, **kwargs):
        self.journal.append((contenu, kwargs))


class Suite:
    def __init__(self, journal):
        self.journal = journal

    async def send(self, contenu=None, **kwargs):
        self.journal.append((contenu, kwargs))


def interaction(lecteur):
    journal = []
    return SimpleNamespace(user=lecteur, guild=None, response=Reponse(journal),
                           followup=Suite(journal), journal=journal)


def choix(valeur):
    return SimpleNamespace(value=valeur, name=valeur)


def pur():
    """Le texte du MP, selon où en est le lecteur."""
    r = {}
    a_jour = {"Tougen Anki": {"chapitre": "249"}}
    embed, vue = M.message_mp(SITE, a_jour, {"Tougen Anki": ["250", "251"]})
    r["a_jour"] = (embed is not None
                   and "les ch. 250 et 251 sont sortis" in embed.description
                   and "il t'en reste" not in embed.description
                   and embed.title == "🔔 Nouveaux chapitres"
                   and [b.url for b in vue.children]
                   == ["https://lanortrad.com/manga/tougen-anki/chapitre-250/"]
                   and vue.children[0].label == "Tougen Anki · ch. 250"
                   and embed.footer.text == M.PIED)

    embed, vue = M.message_mp(SITE, {"Tougen Anki": {"chapitre": "245"}},
                              {"Tougen Anki": ["250", "251"]})
    r["en_retard"] = (embed is not None
                      and "Ton marque-page est au ch. 245 : il t'en reste **6**"
                      in embed.description
                      and [b.url for b in vue.children]
                      == ["https://lanortrad.com/manga/tougen-anki/chapitre-246/"])

    r["deja_lu"] = M.message_mp(SITE, {"Tougen Anki": {"chapitre": "251"}},
                                {"Tougen Anki": ["250", "251"]}) == (None, None)
    r["pas_concerne"] = M.message_mp(SITE, {"Satsudou": {"chapitre": "17"}},
                                     PAR_SERIE) == (None, None)

    embed, vue = M.message_mp(SITE, {"Tougen Anki": {"chapitre": "abc"}},
                              {"Tougen Anki": ["250"]})
    r["marque_inconnue"] = (embed is not None and embed.title == "🔔 Nouveau chapitre"
                            and [b.url for b in vue.children]
                            == ["https://lanortrad.com/manga/tougen-anki/chapitre-250/"])

    embed, vue = M.message_mp(SITE, {"Tougen Anki": {"chapitre": "249"},
                                     "Catenaccio": {"chapitre": "59"}}, PAR_SERIE)
    r["deux_series"] = (embed is not None and len(vue.children) == 2
                        and "⚽ **Catenaccio** : le ch. 59.5 est sorti." in embed.description
                        and "🗡️ **Tougen Anki**" in embed.description)
    return r


async def scenarios(dossier):
    r = pur()

    lecteurs = {
        1: Lecteur(1),                          # MP ouverts, à jour
        2: Lecteur(2, mp_ouverts=False),        # MP fermés
        3: Lecteur(3),                          # pas dans le cache du bot
        4: Lecteur(4),                          # abonné, pas concerné
        5: Lecteur(5),                          # aucun marque-page
        6: Lecteur(6),                          # concerné, pas abonné
    }
    marques = {
        "1": {"Tougen Anki": {"chapitre": "249"}, "Catenaccio": {"chapitre": "59"}},
        "2": {"Tougen Anki": {"chapitre": "249"}},
        "3": {"Tougen Anki": {"chapitre": "245"}},
        "4": {"Satsudou": {"chapitre": "17"}},
        "6": {"Tougen Anki": {"chapitre": "249"}},
    }
    bot = Bot(lecteurs, marques, en_cache={1, 2, 4, 5, 6})
    cog = M.MPSorties(bot)
    # Le vrai data/ n'est jamais touché : le stock vit dans un dossier jetable.
    cog._store.path = os.path.join(dossier, "mp_sorties.json")
    cog._store.data = {"abonnes": {}}

    # /mp_sorties oui : MP de vérification, puis abonné
    i = interaction(lecteurs[1])
    await cog.mp_sorties.callback(cog, i, choix("oui"))
    texte = i.journal[-1][0]
    r["oui"] = (cog.abonne(1) and len(lecteurs[1].recus) == 1
                and lecteurs[1].recus[0]["embed"].title == "🔔 MP de sortie activés"
                and "C'est activé" in texte and "**Tougen Anki**" in texte
                and "**Catenaccio**" in texte and i.journal[-1][1].get("ephemeral") is True)

    i = interaction(lecteurs[2])
    await cog.mp_sorties.callback(cog, i, choix("oui"))
    r["mp_fermes"] = not cog.abonne(2) and i.journal[-1][0] == M.MP_FERMES

    i = interaction(lecteurs[5])
    await cog.mp_sorties.callback(cog, i, choix("oui"))
    r["sans_marque_page"] = cog.abonne(5) and "aucun marque-page" in i.journal[-1][0]

    i = interaction(lecteurs[5])
    await cog.mp_sorties.callback(cog, i, choix("non"))
    r["non"] = not cog.abonne(5) and "C'est arrêté" in i.journal[-1][0]
    i = interaction(lecteurs[5])
    await cog.mp_sorties.callback(cog, i, choix("non"))
    r["non_deux_fois"] = "rien à arrêter" in i.journal[-1][0]

    # Une fournée de sorties
    cog._abonner(2)        # abonné avant d'avoir fermé ses MP
    cog._abonner(3)
    cog._abonner(4)
    avant = {uid: len(l.recus) for uid, l in lecteurs.items()}
    envoyes = await cog.prevenir(SORTIS, SITE)
    recus = {uid: len(l.recus) - avant[uid] for uid, l in lecteurs.items()}
    r["envoyes"] = envoyes == 2
    r["un_seul_mp"] = (recus[1] == 1
                       and len(lecteurs[1].recus[-1]["view"].children) == 2)
    r["hors_cache"] = recus[3] == 1 and bot.recherches == [3]
    r["pas_concerne_rien"] = recus[4] == 0
    r["pas_abonne_rien"] = recus[6] == 0
    r["refus_compte"] = cog._store["abonnes"]["2"]["echecs"] == 1

    # Trois refus de suite : l'abonnement s'arrête
    await cog.prevenir(SORTIS, SITE)
    await cog.prevenir(SORTIS, SITE)
    r["trois_refus"] = not cog.abonne(2) and cog.abonne(1)

    # Un MP qui repasse remet le compteur à zéro
    cog._store["abonnes"]["1"]["echecs"] = 2
    await cog.prevenir(SORTIS, SITE)
    r["compteur_remis"] = cog._store["abonnes"]["1"]["echecs"] == 0

    # Écrit sur le disque
    with open(cog._store.path, encoding="utf-8") as f:
        r["persiste"] = set(json.load(f)["abonnes"]) == {"1", "3", "4"}

    # Branché sur l'événement du récap, et une erreur est signalée, pas avalée
    r["ecoute"] = "on_nouveaux_chapitres" in [nom for nom, _ in cog.get_listeners()]
    signales = []

    async def faux_signaler(bot_, lieu, erreur, **kw):
        signales.append((lieu, type(erreur).__name__))

    async def panne(*args):
        raise ValueError("boum")

    vrai_signaler = M.signaler
    M.signaler, cog.prevenir = faux_signaler, panne
    try:
        await cog.on_nouveaux_chapitres(SORTIS, SITE)
    finally:
        M.signaler = vrai_signaler
    r["erreur_signalee"] = signales == [("MP de sortie", "ValueError")]
    return r


def main():
    with tempfile.TemporaryDirectory() as dossier:
        r = asyncio.run(scenarios(dossier))

    checks = [
        ("un chapitre", M.sortis(["250"]) == "le ch. 250 est sorti"),
        ("deux et trois chapitres",
         M.sortis(["250", "251"]) == "les ch. 250 et 251 sont sortis"
         and M.sortis(["250", "251", "252"]) == "les ch. 250, 251 et 252 sont sortis"),
        ("une fournée", M.sortis(["250", "251", "252", "253", "254"])
         == "5 chapitres sont sortis, du ch. 250 au ch. 254"),
        ("lecteur à jour : ce qui sort, bouton vers le premier", r["a_jour"]),
        ("lecteur en retard : ce qu'il lui reste, bouton vers son suivant", r["en_retard"]),
        ("déjà lu : pas de MP", r["deja_lu"]),
        ("pas de marque-page sur la série : pas de MP", r["pas_concerne"]),
        ("marque-page illisible : prévenu quand même", r["marque_inconnue"]),
        ("deux séries : un seul MP, deux boutons", r["deux_series"]),

        ("/mp_sorties oui : MP de vérification, puis activé", r["oui"]),
        ("/mp_sorties oui avec MP fermés : expliqué, rien d'activé", r["mp_fermes"]),
        ("/mp_sorties oui sans marque-page : on le dit", r["sans_marque_page"]),
        ("/mp_sorties non : arrêté", r["non"]),
        ("/mp_sorties non deux fois : message clair", r["non_deux_fois"]),
        ("sorties : seuls les abonnés concernés reçoivent", r["envoyes"]),
        ("un seul MP par lecteur et par fournée", r["un_seul_mp"]),
        ("lecteur absent du cache : retrouvé", r["hors_cache"]),
        ("abonné non concerné : rien", r["pas_concerne_rien"]),
        ("concerné mais pas abonné : rien", r["pas_abonne_rien"]),
        ("MP refusé : compté", r["refus_compte"]),
        ("trois refus de suite : abonnement arrêté", r["trois_refus"]),
        ("un MP qui passe remet le compteur à zéro", r["compteur_remis"]),
        ("abonnements écrits sur le disque", r["persiste"]),
        ("branché sur les nouveautés du récap", r["ecoute"]),
        ("une panne est signalée au staff", r["erreur_signalee"]),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
