"""
Tests hors-ligne des annonces de sortie.
    python -m tests.test_sorties
Publie de fausses sorties dans un faux salon et regarde les liens proposés :
le nôtre d'abord, puis celui de BigSolo quand la série y est.
"""
import asyncio
import logging
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

from bot.cogs import releases as R  # noqa: E402
from bot.config import MANGAS, bigsolo_url  # noqa: E402

logging.getLogger("lanortrad").setLevel(logging.CRITICAL)

BIGSOLO = {
    "tougen-anki":      "https://bigsolo.org/manga/tougen-anki",
    "satsudou":         "https://bigsolo.org/manga/satsudou",
    "tokyo-underworld": "https://bigsolo.org/manga/tokyo-underworld",
    "ao-no-exorcist":   "https://bigsolo.org/manga/blue-exorcist",
    "catenaccio":       "https://bigsolo.org/manga/catenaccio",
}


class Salon:
    """Un salon texte qui garde ce qu'on y poste."""
    mention = "#nouveaux-chapitres"

    def __init__(self):
        self.recus = []

    async def send(self, **kwargs):
        self.recus.append(kwargs)

        async def create_thread(**_):
            return None
        return SimpleNamespace(jump_url="https://discord.test/1",
                               create_thread=create_thread)


async def publier(cog, salon, manga, lang="fr", **kwargs):
    """(description de l'embed, liens des boutons) d'une sortie publiée."""
    await cog.post_release(None, manga_key=manga, chapter="12", lang=lang,
                           link=kwargs.pop("link", None), **kwargs)
    envoi = salon.recus[-1]
    return envoi["embed"].description, [b.url for b in envoi["view"].children]


async def scenarios(dossier):
    salon = Salon()
    cog = R.Release(SimpleNamespace(get_cog=lambda nom: None))
    # Le vrai data/ n'est jamais touché : l'historique vit dans un dossier jetable.
    cog._history.path = os.path.join(dossier, "releases.json")
    cog._history.data = {"items": []}
    cog._target_channel = lambda guild, is_fr: salon

    r = {}
    r["toutes"] = True
    for manga, attendu in BIGSOLO.items():
        texte, liens = await publier(cog, salon, manga)
        r["toutes"] &= attendu in texte and liens[1] == attendu

    texte, liens = await publier(cog, salon, "ao-no-exorcist",
                                 link="https://lanortrad.com/lecture", note="Merci !")
    r["notre_lien_dabord"] = (
        liens[0] == "https://lanortrad.com/lecture"
        and texte.index("https://lanortrad.com/lecture")
        < texte.index("bigsolo.org") < texte.index("Merci !"))

    texte, liens = await publier(cog, salon, "oneshot")
    r["sans_bigsolo"] = "BigSolo" not in texte and not any("bigsolo" in u for u in liens)

    texte, liens = await publier(cog, salon, "tougen-anki", lang="en")
    r["en"] = "BigSolo" not in texte and not any("bigsolo" in u for u in liens)
    return r


def main():
    with tempfile.TemporaryDirectory() as dossier:
        r = asyncio.run(scenarios(dossier))

    checks = [
        ("les bonnes adresses BigSolo",
         {k: bigsolo_url(k) for k in MANGAS if bigsolo_url(k)} == BIGSOLO),
        ("chaque série : le lien BigSolo dans le texte et en bouton", r["toutes"]),
        ("notre lien passe avant, la note après", r["notre_lien_dabord"]),
        ("oneshot, absent de BigSolo : aucun lien", r["sans_bigsolo"]),
        ("sortie EN : aucun lien vers la VF", r["en"]),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
