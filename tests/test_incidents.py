"""
Tests hors-ligne : boucles protégées, erreurs signalées, données sauvegardées.
    python -m tests.test_incidents
"""
import asyncio
import logging
import os
import sys
import tempfile
import zipfile
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

import discord  # noqa: E402

from bot import incidents  # noqa: E402
from bot.cogs import backup, errors  # noqa: E402
from bot.config import CHANNELS  # noqa: E402


# ─── De faux objets Discord, juste ce qu'il faut ───

class FauxSalon:
    def __init__(self):
        self.envois = []

    async def send(self, **kwargs):
        self.envois.append(kwargs)


class FausseReponse:
    def __init__(self):
        self.messages = []
        self._fait = False

    def is_done(self):
        return self._fait

    async def send_message(self, message, **kwargs):
        self._fait = True
        self.messages.append((message, kwargs))


def faux_bot(salon):
    guild = SimpleNamespace(get_channel=lambda ch_id: salon if ch_id == 4242 else None)
    return SimpleNamespace(get_guild=lambda gid: guild)


def faux_membre():
    return SimpleNamespace(mention="<@1>")


async def scenarios():
    resultats = {}
    salon = FauxSalon()
    CHANNELS["bot_logs"] = 4242
    incidents._derniers.clear()

    # 1. Une boucle qui plante ne lève pas : elle repartira au tour suivant.
    class Cog:
        bot = faux_bot(salon)
        tours = 0

        @incidents.protege("test")
        async def boucle(self):
            Cog.tours += 1
            raise KeyError("serie-inconnue")

    cog = Cog()
    try:
        await cog.boucle()
        await cog.boucle()
        resultats["boucle_survit"] = Cog.tours == 2
    except Exception:                                # noqa: BLE001
        resultats["boucle_survit"] = False
    # … et l'erreur n'est signalée qu'une fois malgré deux tours ratés.
    resultats["signalee_une_fois"] = len(salon.envois) == 1
    embed = salon.envois[0]["embed"] if salon.envois else None
    resultats["titre"] = embed is not None and "boucle test" in embed.title
    resultats["limites"] = embed is not None and all(
        len(f.value) <= 1024 for f in embed.fields) and len(embed) <= 6000
    resultats["sans_ping"] = (salon.envois[0]["allowed_mentions"].everyone is False
                              if salon.envois else False)

    # 2. Un arrêt demandé (annulation) passe toujours.
    class Annulee:
        bot = None

        @incidents.protege("annulee")
        async def boucle(self):
            raise asyncio.CancelledError()

    try:
        await Annulee().boucle()
        resultats["annulation"] = False
    except asyncio.CancelledError:
        resultats["annulation"] = True

    # 3. Sans salon ni bot, signaler ne plante jamais.
    resultats["sans_bot"] = await incidents.signaler(None, "x", ValueError("y")) is False

    # 4. Un bouton qui plante : réponse éphémère + signalement.
    salon2 = FauxSalon()
    reponse = FausseReponse()
    interaction = SimpleNamespace(client=faux_bot(salon2), user=faux_membre(),
                                  response=reponse)
    item = SimpleNamespace(label="Je m'y mets")
    await errors._erreur_vue(SimpleNamespace(), interaction, RuntimeError("boum"), item)
    resultats["bouton_reponse"] = bool(reponse.messages) and \
        reponse.messages[0][1].get("ephemeral") is True
    resultats["bouton_signale"] = len(salon2.envois) == 1 and \
        "Je m'y mets" in salon2.envois[0]["embed"].title
    return resultats


def archive():
    """L'archive prend les .json de data/, pas le cache des messages."""
    with tempfile.TemporaryDirectory() as racine:
        data = os.path.join(racine, "data")
        os.makedirs(data)
        for nom in ("atelier.json", "warns.json"):
            with open(os.path.join(data, nom), "w", encoding="utf-8") as f:
                f.write('{"ok": true}')
        with open(os.path.join(data, "messages.db"), "wb") as f:
            f.write(b"cache")

        avant = (backup.DATA_DIR, backup.BACKUP_DIR, backup.ARCHIVE_MAX)
        backup.DATA_DIR = data
        backup.BACKUP_DIR = os.path.join(data, "backups")
        try:
            chemin = backup.archive_donnees()
            with zipfile.ZipFile(chemin) as z:
                contenu = sorted(z.namelist())
            backup.ARCHIVE_MAX = 1
            trop_lourd = backup.pieces_jointes(chemin)
            backup.ARCHIVE_MAX = avant[2]
            jointes = backup.pieces_jointes(chemin, None)
            ok_joint = len(jointes) == 1 and isinstance(jointes[0], discord.File)
            for f in jointes:
                f.close()
        finally:
            backup.DATA_DIR, backup.BACKUP_DIR, backup.ARCHIVE_MAX = avant
    return contenu, trop_lourd, ok_joint


def main():
    # Les erreurs provoquées exprès seraient loggées avec leur trace : on
    # les tait, seul le verdict des tests compte ici.
    logging.getLogger("lanortrad").setLevel(logging.CRITICAL)
    r = asyncio.run(scenarios())
    contenu, trop_lourd, ok_joint = archive()

    checks = [
        ("une boucle qui plante repart au tour suivant", r["boucle_survit"]),
        ("la même erreur n'est signalée qu'une fois par heure", r["signalee_une_fois"]),
        ("le signalement dit où l'erreur s'est produite", r["titre"]),
        ("le signalement reste sous les limites de Discord", r["limites"]),
        ("le signalement ne pingue personne", r["sans_ping"]),
        ("un arrêt demandé de la boucle passe toujours", r["annulation"]),
        ("sans bot ni salon, signaler ne plante pas", r["sans_bot"]),
        ("un bouton qui plante répond en éphémère", r["bouton_reponse"]),
        ("un bouton qui plante est signalé avec son nom", r["bouton_signale"]),
        ("l'archive contient les .json de data/",
         contenu == ["atelier.json", "warns.json"]),
        ("l'archive laisse le cache des messages de côté",
         "messages.db" not in contenu),
        ("une archive trop lourde n'est pas jointe", trop_lourd == []),
        ("une archive normale est jointe", ok_joint),
    ]

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("  [OK]  " if ok else "  [KO]  ") + name)
    print(f"\n{len(checks) - len(failed)}/{len(checks)} tests passés")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
