"""
Tests hors-ligne des marque-pages.
    python -m tests.test_lectures
Les outils (adresse d'un chapitre, ce qu'il reste à lire), puis les trois
commandes de bout en bout, avec un faux site et de fausses interactions.
"""
import asyncio
import json
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

from bot.cogs import lectures as L  # noqa: E402
from bot.site import SiteData  # noqa: E402


def chapitres(*nums):
    """Comme chapters.js une fois déplié : du plus récent au plus ancien."""
    return [{"num": n, "pages": 20} for n in nums]


SITE = SiteData(
    base_url="https://lanortrad.com",
    series=[
        {"id": "Tougen Anki", "title": "Tougen Anki", "accent": "#e0245e",
         "url": "manga.html?id=Tougen%20Anki"},
        {"id": "Catenaccio", "title": "Catenaccio"},
        {"id": "Countdown", "title": "Countdown"},              # rien en ligne
    ],
    chapters={
        "Tougen Anki": chapitres("249", "248", "247", "246", "245"),
        "Catenaccio": chapitres("59", "58.5", "58", "57"),
    },
)


# ─── Faux Discord ───

class Reponse:
    def __init__(self, journal):
        self.journal = journal
        self._fait = False

    def is_done(self):
        return self._fait

    async def defer(self, **kwargs):
        self._fait = True

    async def send_message(self, contenu=None, **kwargs):
        self._fait = True
        self.journal.append((contenu, kwargs))


class Suite:
    def __init__(self, journal):
        self.journal = journal

    async def send(self, contenu=None, **kwargs):
        self.journal.append((contenu, kwargs))


def interaction(uid=42, serie=None):
    journal = []
    return SimpleNamespace(
        user=SimpleNamespace(id=uid), guild=None,
        response=Reponse(journal), followup=Suite(journal),
        namespace=SimpleNamespace(serie=serie), journal=journal)


class FauxSync:
    data = SITE

    async def refresh(self):
        return self.data


def faux_bot():
    sync = FauxSync()
    return SimpleNamespace(get_cog=lambda nom: sync if nom == "SiteSync" else None)


def dernier(inter):
    contenu, kwargs = inter.journal[-1]
    embed = kwargs.get("embed")
    vue = kwargs.get("view")
    texte = (contenu or "") + (embed.description if embed else "")
    urls = [b.url for b in vue.children] if vue else []
    return texte, urls, kwargs


async def scenarios(dossier):
    cog = L.Lectures(faux_bot())
    # Le vrai data/ n'est jamais touché : le stock vit dans un dossier jetable.
    cog._store.path = os.path.join(dossier, "marque_pages.json")
    cog._store.data = {"lecteurs": {}}
    r = {}

    # Rien encore
    i = interaction()
    await cog.mes_lectures.callback(cog, i)
    r["vide"] = "Aucun marque-page" in dernier(i)[0]

    # Arrêté au 246 : 3 à lire, bouton vers le 247
    i = interaction()
    await cog.marque_page.callback(cog, i, "Tougen Anki", "246")
    texte, urls, kw = dernier(i)
    r["pose"] = cog.marques(42).get("Tougen Anki", {}).get("chapitre") == "246"
    r["pose_reste"] = "Il t'en reste **3**" in texte and "du ch. 247 au ch. 249" in texte
    r["pose_lien"] = urls == ["https://lanortrad.com/manga/tougen-anki/chapitre-247/"]
    r["pose_prive"] = kw.get("ephemeral") is True

    # Saisie libre : « ch. 58,5 » → le bonus 58.5, il reste le 59
    i = interaction()
    await cog.marque_page.callback(cog, i, "catenaccio", "ch. 58,5")
    texte, urls, _ = dernier(i)
    r["bonus"] = cog.marques(42).get("Catenaccio", {}).get("chapitre") == "58.5"
    r["bonus_lien"] = urls == ["https://lanortrad.com/manga/catenaccio/chapitre-59/"]

    # Sans chapitre : à jour sur le dernier sorti
    i = interaction(uid=7)
    await cog.marque_page.callback(cog, i, "Tougen Anki", None)
    texte, urls, _ = dernier(i)
    r["a_jour"] = ("Tu es à jour" in texte
                   and cog.marques(7)["Tougen Anki"]["chapitre"] == "249"
                   and urls == ["https://lanortrad.com/manga.html?id=Tougen%20Anki"])

    # Chapitre qui n'existe pas : refus, rien d'enregistré
    i = interaction(uid=8)
    await cog.marque_page.callback(cog, i, "Tougen Anki", "300")
    texte = dernier(i)[0]
    r["inconnu"] = "du ch. 245 au ch. 249" in texte and not cog.marques(8)
    i = interaction(uid=8)
    await cog.marque_page.callback(cog, i, "Série Fantôme", "1")
    r["serie_inconnue"] = "Série inconnue" in dernier(i)[0] and not cog.marques(8)
    i = interaction(uid=8)
    await cog.marque_page.callback(cog, i, "Countdown", None)
    r["rien_en_ligne"] = "Aucun chapitre" in dernier(i)[0] and not cog.marques(8)

    # Le bilan : 4 à lire sur 2 séries, la plus en retard d'abord
    i = interaction()
    await cog.mes_lectures.callback(cog, i)
    texte, urls, _ = dernier(i)
    r["bilan_total"] = "**4** chapitres à lire sur 2 série(s)" in texte
    r["bilan_ordre"] = texte.index("Tougen Anki") < texte.index("Catenaccio")
    r["bilan_liens"] = urls == [
        "https://lanortrad.com/manga/tougen-anki/chapitre-247/",
        "https://lanortrad.com/manga/catenaccio/chapitre-59/"]

    # Survit à un redémarrage : c'est bien écrit sur le disque
    with open(cog._store.path, encoding="utf-8") as f:
        r["persiste"] = json.load(f)["lecteurs"]["42"]["Tougen Anki"]["chapitre"] == "246"

    # Suggestions pendant la frappe
    i = interaction(serie="Tougen Anki")
    tous = await cog._auto_chapitre(i, "")
    r["auto_dernier"] = tous[0].name == "Ch. 249 (le dernier sorti)" and len(tous) == 5
    r["auto_filtre"] = [c.value for c in await cog._auto_chapitre(i, "8")] == ["248"]
    r["auto_serie"] = [c.value for c in await cog._auto_serie(i, "toug")] == ["Tougen Anki"]
    r["auto_sans_chapitre"] = [c.value for c in await cog._auto_serie(i, "count")] == []
    r["auto_retirer"] = [c.value for c in await cog._auto_retirer(interaction(), "cat")] \
        == ["Catenaccio"]

    # Retirer
    i = interaction()
    await cog.marque_page_retirer.callback(cog, i, "catenaccio")
    r["retire"] = "Catenaccio" not in cog.marques(42) and "retiré" in dernier(i)[0]
    i = interaction()
    await cog.marque_page_retirer.callback(cog, i, "Catenaccio")
    r["retire_deux_fois"] = "Pas de marque-page" in dernier(i)[0]

    # Un chapitre disparu du site, et beaucoup de séries : le bilan tient
    marques = {"Tougen Anki": {"chapitre": "abc"}, "Ancienne": {"chapitre": "3"}}
    marques.update({f"Serie {n}": {"chapitre": "1"} for n in range(40)})
    embed, vue = cog.bilan(None, SITE, marques)
    r["bilan_inconnus"] = ("n'est plus sur le site" in embed.description
                           and "n'est plus au catalogue" in embed.description)
    r["bilan_limites"] = len(embed.description) <= 4096 and len(vue.children) <= 5
    return r


def main():
    with tempfile.TemporaryDirectory() as dossier:
        r = asyncio.run(scenarios(dossier))

    checks = [
        ("slug comme sur le site", L.slugify("Tougen Anki") == "tougen-anki"
         and L.slugify("Éclat d'Âme !") == "eclat-d-ame"
         and L.slugify("Ao  No--Exorcist") == "ao-no-exorcist"),
        ("adresse d'un chapitre bonus",
         L.url_chapitre("https://lanortrad.com/", "Catenaccio", "58.5")
         == "https://lanortrad.com/manga/catenaccio/chapitre-58.5/"),
        ("saisie libre : « ch. 245 », « 0245 », « 58,5 »",
         L.trouver_chapitre(SITE.chapters["Tougen Anki"], "ch. 245") == "245"
         and L.trouver_chapitre(SITE.chapters["Tougen Anki"], "0245") == "245"
         and L.trouver_chapitre(SITE.chapters["Catenaccio"], "58,5") == "58.5"
         and L.trouver_chapitre(SITE.chapters["Tougen Anki"], "999") is None),
        ("à lire : suit l'ordre du site, bonus compris",
         [c["num"] for c in L.a_lire(SITE.chapters["Catenaccio"], "58")] == ["58.5", "59"]),
        ("à lire : un chapitre retiré du site se rattrape au numéro",
         [c["num"] for c in L.a_lire(SITE.chapters["Tougen Anki"], "246.5")]
         == ["247", "248", "249"]),
        ("à lire : à jour = rien", L.a_lire(SITE.chapters["Tougen Anki"], "249") == []),
        ("à lire : numéro illisible = on ne sait pas",
         L.a_lire(SITE.chapters["Tougen Anki"], "abc") is None),

        ("/mes_lectures sans marque-page invite à en poser un", r["vide"]),
        ("/marque_page enregistre le chapitre", r["pose"]),
        ("/marque_page dit ce qu'il reste", r["pose_reste"]),
        ("/marque_page : le bouton ouvre le chapitre suivant", r["pose_lien"]),
        ("/marque_page répond en privé", r["pose_prive"]),
        ("/marque_page comprend « ch. 58,5 »", r["bonus"]),
        ("bonus : le suivant est le 59", r["bonus_lien"]),
        ("sans chapitre : à jour sur le dernier sorti", r["a_jour"]),
        ("chapitre absent du site : refusé, rien d'enregistré", r["inconnu"]),
        ("série inconnue : refusée", r["serie_inconnue"]),
        ("série sans chapitre en ligne : refusée", r["rien_en_ligne"]),
        ("/mes_lectures fait le total", r["bilan_total"]),
        ("/mes_lectures : la plus en retard d'abord", r["bilan_ordre"]),
        ("/mes_lectures : un bouton par série à lire", r["bilan_liens"]),
        ("les marque-pages sont écrits sur le disque", r["persiste"]),
        ("suggestions : le dernier sorti en tête", r["auto_dernier"]),
        ("suggestions : filtrées par ce qu'on tape", r["auto_filtre"]),
        ("suggestions de séries", r["auto_serie"]),
        ("pas de suggestion pour une série sans chapitre", r["auto_sans_chapitre"]),
        ("suggestions pour retirer : ses propres séries", r["auto_retirer"]),
        ("/marque_page_retirer retire", r["retire"]),
        ("retirer deux fois : message clair", r["retire_deux_fois"]),
        ("bilan : chapitre ou série disparus signalés", r["bilan_inconnus"]),
        ("bilan : 42 séries tiennent dans l'embed", r["bilan_limites"]),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
