"""
Tests hors-ligne du récap du dimanche.
    python -m tests.test_recap
Un faux site qui gagne des chapitres au fil de la semaine, un faux salon, et
des dimanches simulés : ce qui est noté, ce qui est posté, et quand.
"""
import asyncio
import datetime
import json
import logging
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

from bot.cogs import recap as R  # noqa: E402
from bot.site import SiteData  # noqa: E402

logging.getLogger("lanortrad").setLevel(logging.CRITICAL)

SALON_ID = 111
R.CHANNELS[R.RECAP_CHANNEL] = SALON_ID

DIMANCHE = datetime.datetime(2026, 12, 6, 18, 5, tzinfo=R.FUSEAU)
JOUR = datetime.timedelta(days=1)


def ts(moment):
    return int(moment.timestamp())


def chapitres(*nums):
    """Comme chapters.js une fois déplié : du plus récent au plus ancien."""
    return [{"num": n, "pages": 20} for n in nums]


def site(tougen=("249", "248", "247"), cat=("59", "58.5", "58"),
         avec_cat=True, oneshot=False):
    series = [{"id": "Tougen Anki", "title": "Tougen Anki"}]
    chapters = {"Tougen Anki": chapitres(*tougen)}
    if avec_cat:
        series.append({"id": "Catenaccio", "title": "Catenaccio"})
        chapters["Catenaccio"] = chapitres(*cat)
    if oneshot:
        series.append({"id": "Sake to Sakana", "title": "Sake to Sakana"})
        chapters["Sake to Sakana"] = chapitres("1")
    return SiteData(base_url="https://lanortrad.com", series=series, chapters=chapters)


# ─── Faux Discord ───

class Salon:
    id = SALON_ID
    mention = f"<#{SALON_ID}>"

    def __init__(self):
        self.envois = []

    def __str__(self):
        return "nouveaux-chapitres"

    async def send(self, contenu=None, **kwargs):
        self.envois.append(kwargs)


class Serveur:
    icon = None

    def __init__(self, salon):
        self.salon = salon

    def get_channel(self, salon_id):
        return self.salon if salon_id == SALON_ID else None


class FauxSync:
    def __init__(self):
        self.data = None

    async def refresh(self):
        return self.data


class FauxRelease:
    def __init__(self, items):
        self.items = items

    def recent(self, since_ts=0):
        return [it for it in self.items if it.get("ts", 0) >= since_ts]


def faux_bot(sync, release, serveur):
    cogs = {"SiteSync": sync, "Release": release}
    evenements = []
    return SimpleNamespace(get_cog=cogs.get, get_guild=lambda _id: serveur,
                           dispatch=lambda nom, *args: evenements.append((nom, args)),
                           evenements=evenements)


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


def interaction(serveur):
    journal = []
    return SimpleNamespace(guild=serveur, user=SimpleNamespace(id=1),
                           response=Reponse(journal), followup=Suite(journal),
                           journal=journal)


def nouveau_cog(dossier, nom, sync, release, serveur):
    cog = R.Recap(faux_bot(sync, release, serveur))
    # Le vrai data/ n'est jamais touché : le stock vit dans un dossier jetable.
    cog._store.path = os.path.join(dossier, nom)
    cog._store.data = {"initialise": False, "vus": {}, "journal": [],
                       "dernier_ts": None, "derniere_semaine": None}
    return cog


async def scenarios(dossier):
    r = {}
    salon = Salon()
    serveur = Serveur(salon)
    sync = FauxSync()
    release = FauxRelease([
        {"name": "Tougen Anki", "chapter": "249", "lang": "fr", "ts": ts(DIMANCHE - 3 * JOUR)},
        {"name": "Tougen Anki", "chapter": "249", "lang": "en", "ts": ts(DIMANCHE - 3 * JOUR)},
        {"name": "Catenaccio", "chapter": "58", "lang": "fr", "ts": ts(DIMANCHE - 10 * JOUR)},
        {"name": "Oneshots", "chapter": "1", "lang": "fr", "ts": ts(DIMANCHE - 2 * JOUR)},
    ])
    cog = nouveau_cog(dossier, "recap.json", sync, release, serveur)

    # Premier passage (vendredi) : rien de « nouveau », mais la semaine est reprise
    vendredi = DIMANCHE - 2 * JOUR
    r["init_silencieux"] = (cog.noter(site(), ts(vendredi)) == []
                            and cog._store.get("initialise") is True
                            and cog._store["vus"]["Tougen Anki"] == ["247", "248", "249"]
                            and cog.bot.evenements == [])
    r["reprise"] = cog._store["journal"] == [
        {"serie": "Tougen Anki", "num": "249", "ts": ts(DIMANCHE - 3 * JOUR)}]
    r["rien_de_neuf"] = cog.noter(site(), ts(vendredi) + 1800) == []

    # Samedi : deux Tougen d'un coup et un bonus Catenaccio
    samedi = DIMANCHE - JOUR
    site2 = dict(tougen=("251", "250", "249", "248", "247"), cat=("59.5", "59", "58.5", "58"))
    donnees2 = site(**site2)
    r["deux_d_un_coup"] = len(cog.noter(donnees2, ts(samedi))) == 3
    r["ordre_journal"] = [(e["serie"], e["num"]) for e in cog._store["journal"]] == [
        ("Tougen Anki", "249"), ("Tougen Anki", "250"), ("Tougen Anki", "251"),
        ("Catenaccio", "59.5")]
    r["evenement"] = cog.bot.evenements == [("nouveaux_chapitres", (
        [("Tougen Anki", "250"), ("Tougen Anki", "251"), ("Catenaccio", "59.5")],
        donnees2))]

    # Le site perd Catenaccio le temps d'une lecture : rien ne « ressort »
    cog.noter(site(**site2, avec_cat=False), ts(samedi) + 1800)
    r["trou_sans_doublon"] = cog.noter(site(**site2), ts(samedi) + 3600) == []

    # Un oneshot apparaît
    site4 = site(**site2, oneshot=True)
    r["nouvelle_serie"] = len(cog.noter(site4, ts(samedi) + 5400)) == 1

    # Quand publier
    r["pas_samedi"] = not cog.doit_publier(samedi)
    r["pas_avant_18h"] = not cog.doit_publier(DIMANCHE.replace(hour=17, minute=59))
    r["dimanche_18h"] = cog.doit_publier(DIMANCHE)

    # Dimanche 18 h 05 : le récap part
    sync.data = site4
    await cog.passage(DIMANCHE)
    r["poste"] = len(salon.envois) == 1
    envoi = salon.envois[0] if salon.envois else {}
    embed = envoi.get("embed")
    texte = embed.description if embed else ""
    r["periode"] = "Du dimanche 29 novembre au dimanche 6 décembre" in texte
    r["total"] = "**5** chapitres sur **3** séries" in texte
    r["liens"] = all(u in texte for u in (
        "https://lanortrad.com/manga/tougen-anki/chapitre-249/",
        "https://lanortrad.com/manga/tougen-anki/chapitre-251/",
        "https://lanortrad.com/manga/catenaccio/chapitre-59.5/",
        "https://lanortrad.com/manga/sake-to-sakana/chapitre-1/"))
    r["ordre"] = (texte.index("Tougen Anki") < texte.index("Catenaccio")
                  < texte.index("Sake to Sakana")
                  and texte.index("chapitre-249/") < texte.index("chapitre-251/"))
    r["emoji"] = "🍶 **Sake to Sakana**" in texte
    mentions = envoi.get("allowed_mentions")
    r["sans_ping"] = (mentions is not None and mentions.everyone is False
                      and mentions.roles is False and mentions.users is False)
    vue = envoi.get("view")
    r["bouton"] = bool(vue) and [b.url for b in vue.children] == ["https://lanortrad.com/planning"]

    await cog.passage(DIMANCHE + datetime.timedelta(minutes=30))
    r["une_fois"] = len(salon.envois) == 1

    # La semaine suivante : seulement ce qui est sorti depuis
    site5 = site(tougen=("252", "251", "250", "249", "248", "247"),
                 cat=("59.5", "59", "58.5", "58"), oneshot=True)
    sync.data = site5
    await cog.passage(DIMANCHE + 2 * JOUR)
    r["mardi_rien"] = len(salon.envois) == 1
    await cog.passage(DIMANCHE + 7 * JOUR)
    texte = salon.envois[-1]["embed"].description if len(salon.envois) == 2 else ""
    r["semaine_2"] = ("**1** chapitre sur **1** série" in texte
                      and "chapitre-252/" in texte and "chapitre-251/" not in texte)

    # Semaine vide : rien de posté, et on ne retente pas toutes les 30 min
    await cog.passage(DIMANCHE + 14 * JOUR)
    r["semaine_vide"] = (len(salon.envois) == 2
                         and cog._store["derniere_semaine"] == R.semaine(DIMANCHE + 14 * JOUR))

    # Écrit sur le disque
    with open(cog._store.path, encoding="utf-8") as f:
        sur_disque = json.load(f)
    r["persiste"] = (sur_disque["derniere_semaine"] == R.semaine(DIMANCHE + 14 * JOUR)
                     and "252" in sur_disque["vus"]["Tougen Anki"])

    # Salon introuvable : erreur claire (la boucle la signale au staff)
    try:
        cog._salon(SimpleNamespace(get_channel=lambda _id: None))
        r["salon_absent"] = False
    except RuntimeError as e:
        r["salon_absent"] = "RECAP_CHANNEL" in str(e)

    # ─── /recap ───
    salon2 = Salon()
    serveur2 = Serveur(salon2)
    sync2 = FauxSync()
    sync2.data = site4
    cog2 = nouveau_cog(dossier, "recap2.json", sync2, FauxRelease([]), serveur2)
    cog2.noter(site4, ts(DIMANCHE - 3 * JOUR))
    cog2._store["journal"] = [{"serie": "Tougen Anki", "num": "251", "ts": ts(samedi)}]
    vrai_maintenant = R.heure_de_paris
    R.heure_de_paris = lambda: DIMANCHE.replace(hour=17, minute=0)
    try:
        i = interaction(serveur2)
        await cog2.recap.callback(cog2, i, False)
        contenu, kw = i.journal[-1]
        r["apercu"] = ("Aperçu" in contenu and "dimanche à 18 h" in contenu
                       and f"<#{SALON_ID}>" in contenu and kw.get("ephemeral") is True
                       and "chapitre-251/" in kw["embed"].description
                       and not salon2.envois)

        i = interaction(serveur2)
        await cog2.recap.callback(cog2, i, True)
        r["publier"] = (len(salon2.envois) == 1 and "Récap publié" in i.journal[-1][0])
        await cog2.passage(DIMANCHE)
        r["publier_remplace"] = len(salon2.envois) == 1

        i = interaction(serveur2)
        await cog2.recap.callback(cog2, i, False)
        r["apercu_deja_parti"] = "déjà parti" in i.journal[-1][0]
    finally:
        R.heure_de_paris = vrai_maintenant
    return r


async def gros_volumes():
    """Une série très fournie, puis 40 séries : l'embed doit tenir."""
    data = site(tougen=tuple(str(n) for n in range(260, 240, -1)))
    beaucoup = [{"serie": "Tougen Anki", "num": str(n), "ts": 1} for n in range(241, 251)]
    embed, _ = R.composer_recap(None, data, beaucoup, DIMANCHE - 7 * JOUR, DIMANCHE)
    compresse = (embed is not None and "(10 chapitres)" in embed.description
                 and "chapitre-241/" in embed.description
                 and "chapitre-250/" in embed.description
                 and "chapitre-245/" not in embed.description)

    series = [{"id": f"Serie numero {n}", "title": f"Serie numero {n}"} for n in range(40)]
    enorme = SiteData(base_url="https://lanortrad.com", series=series,
                      chapters={s["id"]: chapitres("6", "5", "4", "3", "2", "1") for s in series})
    entrees = [{"serie": s["id"], "num": str(n), "ts": 1} for s in series for n in range(1, 7)]
    embed, vue = R.composer_recap(None, enorme, entrees, DIMANCHE - 7 * JOUR, DIMANCHE)
    tient = (embed is not None and len(embed.description) <= 4096
             and "autres séries" in embed.description and len(vue.children) <= 5)
    return compresse, tient


def main():
    with tempfile.TemporaryDirectory() as dossier:
        r = asyncio.run(scenarios(dossier))
    compresse, tient = asyncio.run(gros_volumes())

    checks = [
        ("semaine : un numéro par semaine", R.semaine(DIMANCHE) == "2026-S49"
         and DIMANCHE.weekday() == 6),
        ("dates en français, « 1er » compris",
         R.date_fr(datetime.date(2026, 12, 1)) == "mardi 1er décembre"
         and R.date_fr(DIMANCHE) == "dimanche 6 décembre"),
        ("emoji de la série, 📖 par défaut",
         R.emoji_de("Tougen Anki") == "🗡️" and R.emoji_de("Inconnue") == "📖"),
        ("chapitre retiré du site : pas annoncé",
         R.composer_recap(None, site(), [{"serie": "Tougen Anki", "num": "999", "ts": 1}],
                          DIMANCHE - 7 * JOUR, DIMANCHE) == (None, None)),
        ("beaucoup de chapitres d'une série : « ch. 241 → ch. 250 »", compresse),
        ("40 séries tiennent dans l'embed", tient),

        ("1er passage : le catalogue est mémorisé sans rien noter", r["init_silencieux"]),
        ("1er passage : la semaine est reprise de /sorties (FR seulement)", r["reprise"]),
        ("rien de neuf : rien de noté", r["rien_de_neuf"]),
        ("deux chapitres d'un coup comptent pour deux", r["deux_d_un_coup"]),
        ("journal du plus ancien au plus récent, bonus compris", r["ordre_journal"]),
        ("les nouveautés sont annoncées au reste du bot (MP)", r["evenement"]),
        ("série absente une fois : rien ne ressort", r["trou_sans_doublon"]),
        ("nouvelle série : ses chapitres sont notés", r["nouvelle_serie"]),
        ("pas de récap le samedi", r["pas_samedi"]),
        ("pas avant 18 h", r["pas_avant_18h"]),
        ("dimanche 18 h : c'est l'heure", r["dimanche_18h"]),
        ("le récap est posté", r["poste"]),
        ("il dit la période", r["periode"]),
        ("il fait le total", r["total"]),
        ("un lien par chapitre, bonus compris", r["liens"]),
        ("la série la plus fournie d'abord, chapitres dans l'ordre", r["ordre"]),
        ("emoji des oneshots", r["emoji"]),
        ("aucun ping", r["sans_ping"]),
        ("bouton vers le planning", r["bouton"]),
        ("une seule fois par dimanche", r["une_fois"]),
        ("pas de récap en semaine", r["mardi_rien"]),
        ("le suivant ne reprend que les nouveautés", r["semaine_2"]),
        ("semaine vide : rien de posté, pas de nouvel essai", r["semaine_vide"]),
        ("tout est écrit sur le disque", r["persiste"]),
        ("salon introuvable : erreur claire", r["salon_absent"]),
        ("/recap : aperçu privé, rien de posté", r["apercu"]),
        ("/recap publier : posté tout de suite", r["publier"]),
        ("/recap publier remplace celui de dimanche", r["publier_remplace"]),
        ("/recap après publication : « déjà parti »", r["apercu_deja_parti"]),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
