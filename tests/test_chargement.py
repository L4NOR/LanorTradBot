"""
Tests hors-ligne : chaque cog du bot se charge.
    python -m tests.test_chargement
Attrape avant le déploiement ce que la compilation ne voit pas : un import
cassé, un nom mal tapé dans un décorateur, deux commandes du même nom.
Rien ne se connecte à Discord : les cogs sont chargés dans un bot qui ne
démarre jamais.
"""
import asyncio
import logging
import os
import sys

# bot.config exige un token et un serveur au chargement : valeurs factices.
os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

import discord  # noqa: E402
from discord.ext import commands  # noqa: E402

from bot.config import GUILD_ID  # noqa: E402
from bot.main import COGS, intents  # noqa: E402


async def charger():
    bot = commands.Bot(command_prefix=commands.when_mentioned,
                       intents=intents, help_command=None)
    # Sans `async with`, les cogs qui attendent wait_until_ready() au
    # démarrage lèveraient « Client has not been properly initialised ».
    async with bot:
        return await _charger(bot)


async def _charger(bot):
    echecs = {}
    for cog in COGS:
        try:
            await bot.load_extension(cog)
        except Exception as e:                       # noqa: BLE001
            echecs[cog] = f"{type(e).__name__}: {e}"

    commandes = bot.tree.get_commands(guild=discord.Object(id=GUILD_ID))
    vue_branchee = discord.ui.View.on_error.__name__ == "_erreur_vue"
    layout_branche = discord.ui.LayoutView.on_error.__name__ == "_erreur_vue"
    modal_branche = discord.ui.Modal.on_error.__name__ == "_erreur_formulaire"

    # Le déchargement arrête les boucles et rend les handlers d'origine.
    for ext in list(bot.extensions):
        await bot.unload_extension(ext)
    vue_rendue = "_erreur_vue" not in (discord.ui.View.on_error.__name__,
                                       discord.ui.LayoutView.on_error.__name__)
    return echecs, commandes, vue_branchee and layout_branche, modal_branche, vue_rendue


def main():
    logging.basicConfig(level=logging.WARNING)
    echecs, commandes, vue_branchee, modal_branche, vue_rendue = asyncio.run(charger())

    checks = [
        (f"{len(COGS) - len(echecs)}/{len(COGS)} cogs chargés"
         + "".join(f"\n          ✗ {cog} — {err}" for cog, err in echecs.items()),
         not echecs),
        (f"{len(commandes)} commandes slash enregistrées", len(commandes) >= 50),
        ("erreurs des boutons rattrapées (View et LayoutView)", vue_branchee),
        ("erreurs des formulaires rattrapées (Modal.on_error)", modal_branche),
        ("handlers d'origine rendus au déchargement", vue_rendue),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
