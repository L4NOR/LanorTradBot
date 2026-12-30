"""
Tests hors-ligne de l'atelier.
    python -m tests.test_atelier
Un faux serveur Discord, et un chapitre qui y vit pour de vrai : ouverture,
pages glissées dans le fil, étapes, renvoi du Q-check, avant/après, sortie.
Chaque message envoyé passe au contrôle des limites de Discord.
"""
import asyncio
import datetime
import io
import json
import os
import sys
import tempfile
import time
import unicodedata
from types import SimpleNamespace

# bot.config exige un token et un serveur au chargement : valeurs factices.
os.environ.setdefault("DISCORD_TOKEN", "test-hors-ligne")
os.environ.setdefault("LANOR_SERVER", "test")

import discord  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from bot import storage  # noqa: E402

storage.DATA_DIR = tempfile.mkdtemp(prefix="atelier-")

from bot import config  # noqa: E402
from bot.atelier import chaine, formulaires, image, pages, vues  # noqa: E402
from bot.atelier import comparaison, droits  # noqa: E402
from bot.cogs import atelier as cog_atelier  # noqa: E402
from bot.cogs import presence  # noqa: E402
from bot.site import SiteData, expand_chapters  # noqa: E402

CHECKS = []


def verifie(nom, ok):
    CHECKS.append((nom, bool(ok)))


# ═══════════════════════════════════════════════════════
# Les limites de Discord, contrôlées à chaque envoi
# ═══════════════════════════════════════════════════════

FAUTES = []


def controler(vue):
    if vue is None:
        return
    composants = vue.to_components()
    ids, textes, total = [], 0, 0

    def voir(c):
        nonlocal textes, total
        total += 1
        t = c["type"]
        if c.get("custom_id"):
            ids.append(c["custom_id"])
        if t == 10:
            textes += len(c["content"])
            if not c["content"].strip():
                FAUTES.append("texte vide")
        if t == 2:
            if not (c.get("label") or c.get("emoji")):
                FAUTES.append(f"bouton sans rien : {c}")
            if len(c.get("label") or "") > 80:
                FAUTES.append("libellé de bouton trop long")
        if t == 3:
            if not 1 <= len(c["options"]) <= 25:
                FAUTES.append(f"menu de {len(c['options'])} lignes")
            valeurs = [o["value"] for o in c["options"]]
            if len(set(valeurs)) != len(valeurs):
                FAUTES.append(f"menu avec doublons : {valeurs}")
        for e in [c.get("emoji")] + [o.get("emoji") for o in c.get("options", [])]:
            nom = (e or {}).get("name")
            if nom and all(unicodedata.category(x) not in ("So", "Sm", "Sk")
                           for x in nom):
                FAUTES.append(f"« {nom} » n'est pas un emoji")
        if t == 1 and len(c["components"]) > 5:
            FAUTES.append("plus de 5 boutons sur une rangée")
        for enfant in c.get("components", []) or []:
            voir(enfant)
        for cle in ("accessory", "component"):
            if c.get(cle):
                voir(c[cle])

    for c in composants:
        voir(c)
    if total > 40:
        FAUTES.append(f"{total} éléments (max 40)")
    if textes > 4000:
        FAUTES.append(f"{textes} caractères (max 4000)")
    if len(ids) != len(set(ids)):
        FAUTES.append(f"identifiants en double : {ids}")
    if any(len(i) > 100 for i in ids):
        FAUTES.append("identifiant de plus de 100 caractères")


def textes_de(vue) -> str:
    if vue is None:
        return ""
    return "\n".join(i.content for i in vue.walk_children()
                     if isinstance(i, discord.ui.TextDisplay))


def boutons_de(vue) -> dict:
    """{identifiant: libellé}."""
    if vue is None:
        return {}
    return {i.custom_id: i.label for i in vue.walk_children()
            if isinstance(i, discord.ui.Button) and i.custom_id}


# ═══════════════════════════════════════════════════════
# Un faux Discord
# ═══════════════════════════════════════════════════════

_compteur = [1000]


def nouvel_id():
    _compteur[0] += 1
    return _compteur[0]


class Piece:
    def __init__(self, nom, octets):
        self.id, self.filename, self._octets = nouvel_id(), nom, octets

    async def read(self):
        return self._octets


class Message:
    def __init__(self, salon, auteur, contenu=None, vue=None, pieces=()):
        self.id, self.channel, self.author = nouvel_id(), salon, auteur
        self.guild = salon.guild
        self.content, self.view, self.attachments = contenu, vue, list(pieces)
        self.created_at = datetime.datetime.now(datetime.timezone.utc)
        self.jump_url = f"https://discord.com/channels/1/{salon.id}/{self.id}"

    async def create_thread(self, name, auto_archive_duration):
        fil = Fil(self.guild, name)
        self.guild.fils[fil.id] = fil
        return fil

    async def edit(self, **k):
        controler(k.get("view"))
        self.view = k.get("view", self.view)
        self.content = k.get("content", self.content)
        self.edits = getattr(self, "edits", []) + [k]

    async def delete(self):
        self.channel.messages.remove(self)

    async def reply(self, contenu, **_):
        return await self.channel.send(contenu)


class _Lieu:
    def __init__(self, guild, nom):
        self.id, self.guild, self.name, self.messages = nouvel_id(), guild, nom, []
        self.mention = f"<#{self.id}>"

    async def send(self, content=None, *, view=None, file=None, **_):
        controler(view)
        await asyncio.sleep(0)          # le réseau : d'autres messages passent
        m = Message(self, self.guild.me, content, view)
        m.fichier = file
        self.messages.append(m)
        return m

    def get_partial_message(self, mid):
        for m in self.messages:
            if m.id == mid:
                return m
        return Absent()

    async def fetch_message(self, mid):
        m = self.get_partial_message(mid)
        if isinstance(m, Absent):
            raise introuvable()
        return m


def introuvable():
    return discord.NotFound(SimpleNamespace(status=404, reason="?"), "inconnu")


class Absent:
    async def edit(self, **_):
        raise introuvable()

    async def delete(self):
        raise introuvable()


class Salon(_Lieu):
    pass


class Fil(_Lieu, discord.Thread):
    """Un vrai `discord.Thread` aux yeux d'isinstance, sans réseau derrière."""
    __slots__ = ("__dict__",)
    archived = locked = False

    def __init__(self, guild, nom):
        _Lieu.__init__(self, guild, nom)

    mention = None

    async def edit(self, **k):
        self.archived = k.get("archived", False)

    async def join(self):
        self.rejoint = True

    async def history(self, limit=None, oldest_first=True, before=None):
        for m in list(self.messages):
            if before is None or m.id < before.id:
                yield m


class Membre(discord.Member):
    __slots__ = ("__dict__",)

    def __init__(self, uid, nom, *roles, admin=False):
        self._user = SimpleNamespace(id=uid, bot=False)
        self._nom, self._r, self._admin = nom, roles, admin
        self.mp = []

    id = property(lambda s: s._user.id)
    bot = property(lambda s: False)
    mention = property(lambda s: f"<@{s.id}>")
    display_name = property(lambda s: s._nom)
    roles = property(lambda s: [SimpleNamespace(id=config.ROLES[r]) for r in s._r])
    guild_permissions = property(
        lambda s: SimpleNamespace(administrator=s._admin))

    def __eq__(self, autre):
        return getattr(autre, "id", None) == self.id

    def __hash__(self):
        return hash(self.id)

    def __str__(self):
        return self._nom

    async def send(self, content=None, *, view=None, **_):
        controler(view)
        self.mp.append((content, view))


class Guilde:
    def __init__(self, membres):
        self.id = config.GUILD_ID
        self.me = SimpleNamespace(id=1, bot=True)
        self.membres = {m.id: m for m in membres}
        self.salons, self.fils = {}, {}
        self.member_count = len(membres)

    def salon(self, cle):
        s = Salon(self, cle)
        self.salons[s.id] = s
        config.CHANNELS[cle] = s.id
        return s

    def get_member(self, uid):
        return self.membres.get(uid)

    def get_channel(self, cid):
        return self.salons.get(cid)

    def get_thread(self, fid):
        return self.fils.get(fid)

    async def fetch_channel(self, cid):
        raise introuvable()

    def get_role(self, rid):
        return SimpleNamespace(id=rid, mention=f"<@&{rid}>") if rid else None


class Interaction:
    """Un clic, une commande ou un formulaire envoyé."""

    def __init__(self, bot, guild, qui, message=None, custom_id=None, valeurs=None):
        self.client, self.guild, self.user, self.message = bot, guild, qui, message
        self.type = discord.InteractionType.component
        self.data = {"custom_id": custom_id, "values": valeurs or []}
        self.modal, self.dits, self.vue, self.fichier = None, [], None, None
        self.channel = getattr(message, "channel", None)
        self.app_permissions = discord.Permissions.all()
        self._fait = False
        self.response = SimpleNamespace(
            is_done=lambda: self._fait, send_message=self._repond,
            send_modal=self._modal, edit_message=self._edite, defer=self._defer)
        self.followup = SimpleNamespace(send=self._repond)

    def _une_fois(self):
        if self._fait:
            FAUTES.append(f"deux réponses au même clic : {self.data}")
        self._fait = True

    async def _defer(self, **_):
        self._une_fois()

    async def _repond(self, content=None, *, view=None, file=None, **_):
        controler(view)
        self._fait = True
        if content and len(content) > 2000:
            FAUTES.append("message de plus de 2000 caractères")
        self.dits.append((content or "") + textes_de(view))
        self.vue, self.fichier = view, file or self.fichier

    async def _modal(self, modal):
        self._une_fois()
        controler(modal)
        self.modal = modal

    async def _edite(self, **k):
        self._une_fois()
        controler(k.get("view"))
        self.vue = k.get("view")
        self.dits.append((k.get("content") or "") + textes_de(self.vue))
        if self.message is not None:
            await self.message.edit(**k)

    async def edit_original_response(self, *, view=None, attachments=()):
        controler(view)
        self.vue = view
        self.fichier = attachments[0] if attachments else None
        self.dits.append(textes_de(view))

    async def delete_original_response(self):
        if not self._fait:
            FAUTES.append("réponse effacée avant d'exister")

    @property
    def dit(self):
        return "\n".join(self.dits)


def remplir(modal, **champs):
    """Écrit dans un formulaire comme le ferait Discord."""
    for nom, valeur in champs.items():
        composant = getattr(modal, nom).component
        if isinstance(composant, discord.ui.Select):
            composant._values = [valeur]
        else:
            composant._value = valeur
    for label in modal.walk_children():     # un champ vide revient en « »
        if isinstance(label, discord.ui.TextInput) and label._value is None:
            label._value = ""


# ═══════════════════════════════════════════════════════
# De fausses planches
# ═══════════════════════════════════════════════════════

def planche(numero, texte="", qualite=None) -> bytes:
    im = Image.new("RGB", (700, 1000), "white")
    d = ImageDraw.Draw(im)
    for i in range(6):
        d.rectangle((30 + i * 9, 40 + i * 150, 670 - numero * 7, 150 + i * 150),
                    outline="black", width=5)
    d.ellipse((200, 400, 500, 560), fill="white", outline="black", width=4)
    d.text((230, 465), texte or f"bulle {numero}", fill="black", font_size=34)
    sortie = io.BytesIO()
    im.save(sortie, "JPEG", quality=qualite) if qualite else im.save(sortie, "PNG")
    return sortie.getvalue()


# ═══════════════════════════════════════════════════════
# 1. La logique seule
# ═══════════════════════════════════════════════════════

def tester_logique():
    f = {"cle": "x:1", "manga": "x", "chapitre": "1",
         "etapes": {"pages": {"par": 1}}}
    chaine.recalculer(f)
    verifie("clean et trad s'ouvrent ensemble", chaine.ouvertes(f) == ["clean", "trad"])
    verifie("le clean seul n'ouvre pas l'edit", chaine.finir(f, "clean", 1) == [])
    verifie("clean + trad ouvrent l'edit", chaine.finir(f, "trad", 1) == ["edit"])
    verifie("l'edit ouvre le Q-check", chaine.finir(f, "edit", 7) == ["qcheck"])
    auteur, rouvertes = chaine.renvoyer(f, "edit", 2, "p.7", de="qcheck")
    verifie("renvoi : l'edit rouvre, son auteur est connu",
            auteur == 7 and rouvertes == ["edit"])
    verifie("renvoi : le clean et la trad restent acquis",
            set(f["etapes"]) == {"pages", "clean", "trad"})
    chaine.finir(f, "edit", 7)
    chaine.finir(f, "qcheck", 2)
    verifie("chaîne bouclée, renvoi réglé", f["termine"] and "retour" not in f)

    verifie("« 07_Corrigé.PNG » et « 07 (1).png » sont la page 07",
            pages.racine("07_Corrigé.PNG") == pages.racine("07 (1).png") == "07")
    verifie("« book.png » reste « book »", pages.racine("book.png") == "book")
    avant = [f"TA_142_{n:02}.png" for n in range(1, 21)]
    verifie("pages reliées par nom ou par numéro",
            pages.apparier(avant, ["TA_142_07_v2.png", "12.jpg"]) == {0: 6, 1: 11})
    verifie("numéro devant : « 07_TA_142 » est la page 7",
            pages.apparier(["06_TA_142.png", "07_TA_142.png"],
                           ["07_TA_142 v3.png"]) == {0: 1})
    verifie("noms muets, autant de chaque côté : dans l'ordre",
            pages.apparier(["image.png"] * 2, ["unknown.png"] * 2) == {0: 0, 1: 1})
    verifie("rien à relier : rien d'inventé",
            pages.apparier(avant, ["couverture.png"]) == {})
    f = {"lots": [{"e": e, "m": 1, "a": i, "n": n} for i, (e, n) in enumerate(
        [("edit", "01.png"), ("edit", "02.png"), ("edit", "05.png"),
         ("qcheck", "05.png"), ("qcheck", "03.png"), ("qcheck", "credits.png")])]}
    verifie("toutes les pages envoyées, dans l'ordre, même d'un seul côté",
            [tuple(x and x["n"] for x in p) for p in pages.planches(f)]
            == [("01.png", None), ("02.png", None), (None, "03.png"),
                ("05.png", "05.png"), (None, "credits.png")])

    f = {"cle": "x:2", "manga": "x", "chapitre": "2", "pages": 20,
         "etapes": {"pages": {"par": 1}}, "avancement": {"pages": 17, "clean": 14}}
    chaine.finir(f, "clean", 1)
    texte = textes_de(vues.fiche_vue(None, f))
    verifie("clean fini : le « 14/20 » annoncé avant s'efface", "14/20" not in texte)
    verifie("… mais trois raws manquantes restent signalées", "⚠️ 17/20" in texte)

    ref = datetime.date(2026, 12, 30)
    verifie("« 14/01 » dit en décembre, c'est l'an prochain",
            formulaires.lire_date("14/01", ref) == "2027-01-14")
    verifie("« 2027-02-03 » passe aussi",
            formulaires.lire_date("2027-02-03", ref) == "2027-02-03")
    verifie("majuscule sans abîmer les dates Discord ni « Q-check »",
            chaine.maj("le Q-check <t:1:R>") == "Le Q-check <t:1:R>")


def tester_image():
    a = image.ouvrir(planche(3, "Je t'avait"))
    b = image.ouvrir(planche(3, "Je t'avais"))
    ecart = image.ecart(a, b)
    verifie("une lettre corrigée se voit", len(ecart.zones) == 1)
    x0, y0, x1, y1 = ecart.zones[0]
    verifie("… et au bon endroit", x0 > 0.3 and 0.4 < y0 < y1 < 0.6)
    verifie("un ré-export JPEG n'est pas une correction",
            image.ecart(a, image.ouvrir(planche(3, "Je t'avait", 80))).identique)
    petite = a.resize((500, 714))
    verifie("un ré-export plus petit non plus", image.ecart(a, petite).identique)
    noire = Image.new("RGB", a.size, "black")
    verifie("page refaite : reconnue comme telle", image.ecart(a, noire).totale)
    for nom, octets in (("page entière", image.cote_a_cote(a, b, ecart.zones)),
                        ("zoom", image.zooms(a, b, ecart.zones))):
        rendu = Image.open(io.BytesIO(octets))
        verifie(f"image « {nom} » lisible et sous 8 Mo",
                rendu.width > 1000 and len(octets) < 8_000_000)

    def carres(octets):
        """Des pixels franchement rouges, sous le bandeau."""
        im = Image.open(io.BytesIO(octets)).convert("RGB")
        im = im.crop((0, image.BANDEAU + 4, im.width, im.height))
        return any(r > 200 and v < 110 and b < 110 for _, (r, v, b)
                   in im.getcolors(im.width * im.height))

    octets = planche(3, "Je t'avait"), planche(3, "Je t'avais")
    verifie("avec ou sans les carrés, en page entière comme en zoom",
            [carres(comparaison.rendre(*octets, mode).image) for mode in "pzPZ"]
            == [True, True, False, False])
    verifie("une page envoyée d'un seul côté se dessine quand même",
            comparaison.rendre(octets[0], None, "p").corrections == 0
            and comparaison.rendre(None, octets[1], "Z").image)
    bord = [(0.0, 0.0, 0.03, 0.02), (0.97, 0.98, 1.0, 1.0)]
    verifie("une correction dans un coin ne casse rien",
            len(image.zooms(a, b, bord)) > 0)


# ═══════════════════════════════════════════════════════
# 2. Un chapitre, de l'ouverture à la sortie
# ═══════════════════════════════════════════════════════

class Scene:
    def __init__(self):
        config.ATELIER_TITULAIRES.clear()
        droits._TITULAIRES.clear()
        self.chef = Membre(1, "Chef", "founder")
        self.mika = Membre(2, "Mika", "cleaner")
        self.sora = Membre(3, "Sora", "translator")
        self.kai = Membre(4, "Kai", "typesetter")
        self.zed = Membre(5, "Zed", "qc")
        self.lecteur = Membre(6, "Lecteur")
        self.guild = Guilde([self.chef, self.mika, self.sora, self.kai,
                             self.zed, self.lecteur])
        self.salon = self.guild.salon("raws_archive")
        self.equipe = self.guild.salon("workshop_chat")
        self.public = self.guild.salon("suivi_fabrication")
        self.bot = SimpleNamespace(
            get_guild=lambda _: self.guild, get_cog=self._get_cog)
        self.cog = cog_atelier.Atelier(self.bot)

        self.site = None

    def _get_cog(self, nom):
        if nom == "SiteSync" and self.site:
            return SimpleNamespace(data=self.site)
        return self.cog if nom == "Atelier" else None

    def publier(self, serie, *chapitres):
        """Met des chapitres en ligne sur un faux site."""
        self.site = SiteData(
            series=[{"id": serie, "title": serie}],
            chapters=expand_chapters({serie: {"c": [
                [c, 20, {"d": "2026-10-17"}] for c in chapitres]}}))

    async def clic(self, qui, custom_id, message=None, valeurs=None, salon=None):
        i = Interaction(self.bot, self.guild, qui, message, custom_id, valeurs)
        i.channel = salon or i.channel
        await self.cog.on_interaction(i)
        return i

    async def envoyer(self, qui, modal, message=None, **champs):
        remplir(modal, **champs)
        i = Interaction(self.bot, self.guild, qui, message)
        await modal.on_submit(i)
        return i

    async def commande(self, qui, nom, *args, salon=None):
        i = Interaction(self.bot, self.guild, qui)
        i.channel = salon
        await getattr(self.cog, nom).callback(self.cog, i, *args)
        return i

    async def deposer(self, qui, fil, *fichiers):
        m = Message(fil, qui, pieces=[Piece(n, o) for n, o in fichiers])
        fil.messages.append(m)
        await self.cog.on_message(m)
        return m


async def tester_parcours():
    s = Scene()
    serie = discord.app_commands.Choice(name="🗡️ Tougen Anki", value="tougen-anki")

    i = await s.commande(s.lecteur, "a_faire")
    verifie("un lecteur n'entre pas dans l'atelier", "réservé à l'équipe" in i.dit)
    i = await s.commande(s.chef, "chapitre", serie, "142")
    verifie("/chapitre inconnu : propose de l'ouvrir",
            isinstance(i.modal, formulaires.Ouvrir))
    i = await s.envoyer(s.chef, i.modal, pages="20", note="double page p.12", lien="")
    fiche = s.cog.fiche("tougen-anki", "142")
    fil = s.guild.fils[fiche["fil"]]
    message = s.salon.messages[0]
    verifie("la fiche est postée, une seule dans le salon", len(s.salon.messages) == 1)
    verifie("un bouton par étape ouverte, « Je prends »",
            [l for c, l in boutons_de(message.view).items() if ":prendre:" in c]
            == ["Je prends", "Je prends"])
    verifie("le fil prévient le clean et la trad",
            sum("qui prend" in (m.content or "") for m in fil.messages) == 2)
    verifie("le mot de l'ouverture suit dans le fil",
            any("double page p.12" in (m.content or "") for m in fil.messages))
    verifie("les lecteurs voient une seule annonce", len(s.public.messages) == 1)
    verifie("… sans aucun nom d'équipier", "<@" not in
            s.public.messages[0].content.replace("<@&", ""))
    i = await s.commande(s.chef, "chapitre", serie, "142.0")
    verifie("/chapitre connu : montre la fiche", "Tougen Anki" in i.dit and not i.modal)

    cle = fiche["cle"]
    i = await s.clic(s.sora, f"fab:prendre:clean:{cle}", message)
    verifie("la trad ne prend pas le clean", "un autre métier" in i.dit)
    i = await s.clic(s.kai, f"fab:fini:edit:{cle}", message)
    verifie("trop tôt : la fiche dit ce qu'elle attend",
            "il manque le clean et la trad" in i.dit)
    await s.clic(s.mika, f"fab:prendre:clean:{cle}", message)
    verifie("Mika est sur le clean, avec une échéance",
            chaine.preneur(fiche, "clean") == 2
            and chaine.poste(fiche, "clean")["echeance"] > time.time())
    verifie("son bouton devient « C'est fini »",
            f"fab:fini:clean:{cle}" in boutons_de(message.view))

    # Vingt pages d'un coup : deux messages arrivent en même temps.
    raws = [(f"TA_{n:02}.png", planche(n)) for n in range(1, 21)]
    ensemble = [Message(fil, s.mika, pieces=[Piece(n, o) for n, o in lot])
                for lot in (raws[:10], raws[10:])]
    await asyncio.gather(*(s.cog.on_message(m) for m in ensemble))
    recus = [m for m in fil.messages if (m.content or "").startswith("📥")]
    verifie("deux messages en même temps : un seul accusé, à 20/20",
            len(recus) == 1 and "20/20" in recus[0].content)
    for m in ensemble:
        await s.cog.on_raw_message_delete(
            SimpleNamespace(channel_id=fil.id, message_id=m.id))
    await recus[0].delete()
    fiche.pop("accuse")

    # Déposer sans avoir cliqué : on est dessus quand même. Dix par message.
    chaine.rendre(fiche, "clean")
    await s.deposer(s.mika, fil, *raws[:10])
    verifie("déposer ses pages, c'est prendre l'étape",
            chaine.preneur(fiche, "clean") == 2)
    verifie("10/20 comptées", pages.fait(fiche, "clean") == 10)
    await s.deposer(s.mika, fil, *raws[10:])
    accuses = [m for m in fil.messages if (m.content or "").startswith("📥")]
    verifie("un seul accusé de réception, à jour",
            len(accuses) == 1 and "20/20" in accuses[0].content)
    verifie("… avec « C'est fini » dessous",
            "C'est fini" in boutons_de(accuses[0].view).values())
    verifie("la jauge publique monte sans nouveau message",
            len(s.public.messages) == 1 and "20/20" in s.public.messages[0].content)

    i = await s.clic(s.mika, f"fab:fini:clean:{cle}", accuses[0])
    i = await s.envoyer(s.mika, i.modal, accuses[0])
    verifie("clean fini : on attend encore la trad", "on attend encore la trad" in i.dit)
    await s.clic(s.sora, f"fab:prendre:trad:{cle}", message)
    i = await s.clic(s.sora, f"fab:fini:trad:{cle}", message)
    await s.envoyer(s.sora, i.modal, message, note="p.4 : jeu de mots", lien="")
    verifie("l'edit s'ouvre, le mot de la trad arrive avec",
            any("qui prend" in (m.content or "") and "jeu de mots" in m.content
                for m in fil.messages))

    # ── L'edit livre, le Q-check corrige ──
    await s.clic(s.kai, f"fab:prendre:edit:{cle}", message)
    i = await s.clic(s.kai, f"fab:fini:edit:{cle}", message)
    verifie("edit sans pages dans le fil : le formulaire prévient",
            "Aucune page de l'edit" in textes_de(i.modal))
    edites = [(f"TA_{n:02}.png", planche(n, "Je t'avait")) for n in range(1, 21)]
    await s.deposer(s.kai, fil, *edites[:10])
    i = await s.clic(s.kai, f"fab:fini:edit:{cle}", message)
    await s.envoyer(s.kai, i.modal, message)
    # Kai a cliqué trop vite : la fin de ses pages arrive après.
    await s.deposer(s.kai, fil, *edites[10:])
    verifie("les pages en retard complètent la version d'avant",
            len(pages.version(fiche, "edit")) == 20
            and not pages.version(fiche, "qcheck"))
    verifie("la fiche propose l'avant/après",
            f"fab:voir::{cle}" in boutons_de(message.view))
    i = await s.clic(s.zed, f"fab:voir::{cle}", message)
    demande = textes_de(fil.messages[-1].view)
    verifie("rien de corrigé : le bot demande l'après, dans le fil",
            "✅ **1. L'avant** · 20 pages" in demande
            and "👉 **2. L'après**" in demande and f"<#{fil.id}>" in i.dit)

    await s.deposer(
        s.zed, fil, ("TA_07_corrigé.png", planche(7, "Je t'avais")),
        ("TA_12.jpg", planche(12, "Je t'avais", 90)),
        ("TA_13.jpg", planche(13, "Je t'avait", 85)))       # rien de changé
    verifie("le dépôt met Zed sur le Q-check", chaine.preneur(fiche, "qcheck") == 5)
    verifie("ses pages sont la version d'après",
            len(pages.version(fiche, "qcheck")) == 3
            and len(pages.version(fiche, "edit")) == 20)
    await s.clic(s.zed, f"fab:voir::{cle}", message)
    montre = fil.messages[-1]
    verifie("avant/après montré dans le fil : les 20 pages, dont 2 corrigées",
            "**20** pages · **2** corrigées" in textes_de(montre.view))
    verifie("… on commence à la page 1, même sans version d'après",
            "Page 1 · pas de version d'après" in textes_de(montre.view)
            and montre.fichier is not None)
    menu = next(x for x in montre.view.walk_children()
                if isinstance(x, discord.ui.Select))
    verifie("… le menu liste tout et marque les corrigées",
            [o.label for o in menu.options if "corrigée" in o.label]
            == ["Page 7 · corrigée", "Page 12 · corrigée"] and len(menu.options) == 20)
    i = await s.clic(s.lecteur, f"fab:page:11p:{cle}", montre)
    verifie("n'importe qui peut tourner la page",
            "Page 12 · 1 correction" in i.dit and i.fichier is not None)
    verifie("… avec un bouton pour enlever les carrés",
            boutons_de(i.vue).get(f"fab:page:11P:{cle}") == "Sans les carrés")
    i = await s.clic(s.lecteur, f"fab:page:11P:{cle}", montre)
    verifie("sans les carrés : ça tient d'une page à l'autre, et au zoom",
            boutons_de(i.vue).get(f"fab:page:11p:{cle}") == "Avec les carrés"
            and {f"fab:page:12P:{cle}", f"fab:page:11Z:{cle}"} <= set(boutons_de(i.vue)))
    i = await s.clic(s.lecteur, f"fab:page:12P:{cle}", montre)
    verifie("une page renvoyée telle quelle est dite identique",
            "Page 13 · identique" in i.dit)
    i = await s.clic(s.zed, f"fab:aller:z:{cle}", valeurs=["6"])
    verifie("le menu saute à une page", "Page 7" in i.dit)
    verifie("comparaison retenue : pas de nouveau calcul",
            len(fiche["ecarts"]) == 3)

    # ── Renvoi : c'est l'edit qui corrige ──
    i = await s.clic(s.zed, f"fab:renvoyer::{cle}", message)
    i = await s.envoyer(s.zed, i.modal, message, cible="edit",
                        motif="p.3 : contresens")
    verifie("renvoi : Kai, qui avait fait l'edit, le reprend",
            chaine.preneur(fiche, "edit") == 4 and "Kai" in i.dit)
    verifie("… le motif est sur la fiche et dans le fil",
            "contresens" in textes_de(message.view)
            and any("contresens" in (m.content or "") for m in fil.messages))
    nb_public = len(s.public.messages)
    await s.deposer(s.kai, fil, ("TA_03.png", planche(3, "Je l'avais")))
    verifie("la page reprise par l'edit va dans l'après",
            {x["n"] for x in pages.version(fiche, "qcheck")}
            == {"TA_03.png", "TA_07_corrigé.png", "TA_12.jpg", "TA_13.jpg"})
    i = await s.clic(s.kai, f"fab:fini:edit:{cle}", message)
    await s.envoyer(s.kai, i.modal, message)
    await s.clic(s.zed, f"fab:voir::{cle}", message)
    vu = textes_de(fil.messages[-1].view)
    verifie("avant/après : 3 pages, sans les échanges de l'équipe",
            "**3** corrigées" in vu and "contresens" not in vu)
    verifie("… et l'ancien affichage a laissé la place", montre not in fil.messages)
    verifie("un renvoi ne réveille pas les lecteurs",
            len(s.public.messages) == nb_public)

    # ── Se tromper d'étape, supprimer un message ──
    m = await s.deposer(s.chef, fil, ("credits.png", planche(1, "staff")))
    lot = f"{m.id}-{m.id}"
    await s.clic(s.chef, f"fab:ranger-en:{lot}:{cle}", fil.messages[-1], ["rien"])
    verifie("« ne les compte pas » oublie les pages",
            all(x["n"] != "credits.png" for x in fiche["lots"]))
    m = await s.deposer(s.zed, fil, ("TA_19.png", planche(19, "Je t'avais")))
    await s.cog.on_raw_message_delete(
        SimpleNamespace(channel_id=fil.id, message_id=m.id))
    verifie("un message supprimé du fil ne compte plus",
            len(pages.version(fiche, "qcheck")) == 4)
    archive = Message(fil, s.kai, pieces=[Piece("ch142.zip", b"")])
    await s.cog.on_message(archive)
    verifie("une archive : le bot explique", "archives" in fil.messages[-1].content)

    # ── Fin ──
    if chaine.preneur(fiche, "qcheck") is None:
        await s.clic(s.zed, f"fab:prendre:qcheck:{cle}", message)
    i = await s.clic(s.zed, f"fab:fini:qcheck:{cle}", message)
    i = await s.envoyer(s.zed, i.modal, message)
    verifie("Q-check fini : prêt à sortir",
            fiche["termine"] and "Prêt à sortir" in textes_de(message.view))
    await s.cog.cloturer(s.guild, "tougen-anki", "142", url="https://x.y", par=1)
    verifie("la sortie ferme la fiche et le fil",
            fil.archived and "Sorti" in textes_de(message.view))
    verifie("les lecteurs lisent « sorti »", "sorti" in s.public.messages[-1].content)
    i = await s.commande(s.chef, "avant_apres", serie, "142", salon=s.equipe)
    verifie("/avant_apres marche encore après la sortie", "J'ai déjà les pages" in i.dit)
    await s.clic(s.chef, f"fab:montrer::{cle}", salon=s.equipe)
    verifie("… et peut se montrer dans un autre salon",
            "**3** corrigées" in textes_de(s.equipe.messages[-1].view))
    i = await s.clic(s.zed, f"fab:prendre:qcheck:{cle}", message)
    verifie("un vieux bouton répond sans rien casser", "déjà fait" in i.dit)


async def tester_a_cote():
    """Le menu « ⋯ », /a_faire, l'avance, les rappels, la suppression."""
    s = Scene()
    for n in range(1, 31):
        i = Interaction(s.bot, s.guild, s.chef)
        await s.cog.ouvrir_fiche(i, "catenaccio", str(n), 18, note="x" * 400,
                                 lien="https://exemple.org/" + "y" * 200)
    fiche = s.cog.fiche("catenaccio", "1")
    cle, message = fiche["cle"], s.salon.messages[0]

    i = await s.commande(s.mika, "a_faire")
    verifie("/a_faire : trente cleans libres tiennent dans un message",
            "de plus" in i.dit)
    i = await s.clic(s.mika, f"fab:saisir:clean:{cle}")
    verifie("prendre depuis /a_faire met la liste à jour",
            chaine.preneur(fiche, "clean") == 2 and "à rendre" in i.dit)
    i = await s.clic(s.mika, "fab:onglet:tout:")
    verifie("« tout l'atelier » reste sous les limites", "Catenaccio" in i.dit)

    i = await s.clic(s.mika, f"fab:autre::{cle}", message)
    menu = {o.value for o in i.vue.children[0].options}
    verifie("« ⋯ » : Mika voit ce qui est à elle, pas les outils du staff",
            {"rendre:clean", "temps:clean", "compter:clean"} <= menu
            and not {"replacer:", "supprimer:"} & menu)
    i = await s.clic(s.sora, f"fab:autre::{cle}", message)
    verifie("« ⋯ » : Sora ne voit pas l'étape de Mika",
            "rendre:clean" not in {o.value for o in i.vue.children[0].options})
    avant = chaine.poste(fiche, "clean")["echeance"]
    await s.clic(s.mika, f"fab:choix::{cle}", None, ["temps:clean"])
    verifie("⏰ trois jours de plus",
            chaine.poste(fiche, "clean")["echeance"] - avant > 2.9 * 86400)
    i = await s.clic(s.mika, f"fab:choix::{cle}", None, ["compter:clean"])
    i = await s.envoyer(s.mika, i.modal, faites="25", total="18")
    verifie("25 pages sur 18 : refusé", "de trop" in i.dit)
    i = await s.clic(s.mika, f"fab:choix::{cle}", None, ["date:"])
    await s.envoyer(s.mika, i.modal, date="14/01")
    verifie("la date visée s'affiche", "14/01" in textes_de(message.view))

    # Les rappels, avec les boutons dans le MP.
    poste = chaine.poste(fiche, "clean")
    poste["echeance"] = time.time() + 3600
    await s.cog.relance.coro(s.cog)
    await s.cog.relance.coro(s.cog)
    verifie("la veille : un MP, un seul", len(s.mika.mp) == 1)
    verifie("… avec de quoi répondre dedans",
            {"C'est fini", "Je rends"} <= set(boutons_de(s.mika.mp[0][1]).values()))
    i = Interaction(s.bot, None, s.mika, None, f"fab:rendre:clean:{cle}")
    await s.cog.on_interaction(i)
    verifie("rendre depuis le MP fonctionne", chaine.preneur(fiche, "clean") is None)
    chaine.attribuer(fiche, "clean", 2)
    chaine.poste(fiche, "clean")["echeance"] = time.time() - 3 * 86400
    await s.cog.relance.coro(s.cog)
    verifie("en retard : le staff est prévenu", any(
        "jours de retard" in (m.content or "") for m in s.equipe.messages))
    chaine.poste(fiche, "clean")["echeance"] = time.time() - 30 * 86400
    await s.cog.relance.coro(s.cog)
    verifie("trop en retard : l'étape se libère", chaine.preneur(fiche, "clean") is None)

    # D'avance.
    i = await s.clic(s.chef, "fab:onglet:avance:")
    i = await s.clic(s.chef, "fab:ajouter:avance:")
    i = await s.envoyer(s.chef, i.modal, serie="tougen-anki",
                        chapitres="248-293", fait="clean", ou="avance")
    verifie("d'avance : une plage en une ligne", "248 → 293" in i.dit)
    i = Interaction(s.bot, s.guild, s.chef)
    await s.cog.ouvrir_fiche(i, "tougen-anki", "250", None, note=None, lien=None)
    reprise = s.cog.fiche("tougen-anki", "250")
    verifie("d'avance : la fiche démarre à la trad", chaine.ouvertes(reprise) == ["trad"])
    verifie("… et le 250 quitte la réserve", all(
        not p["de_n"] <= 250 <= p["a_n"] for p in s.cog.stock("tougen-anki")))
    i = await s.clic(s.chef, "fab:avance-retirer::")
    await s.envoyer(s.chef, i.modal, serie="tougen-anki", du="248", au="293")
    verifie("d'avance : retirée", not s.cog.stock("tougen-anki"))

    i = await s.clic(s.chef, f"fab:choix::{cle}", None, ["replacer:"])
    await s.envoyer(s.chef, i.modal, etape="qcheck")
    verifie("remettre à une étape", chaine.ouvertes(fiche) == ["qcheck"])
    i = await s.clic(s.chef, f"fab:choix::{cle}", None, ["supprimer:"])
    verifie("supprimer demande confirmation", s.cog.fiche_par_cle(cle) is not None)
    await s.clic(s.chef, f"fab:supprimer-oui::{cle}")
    verifie("… puis supprime", s.cog.fiche_par_cle(cle) is None)
    i = await s.clic(s.chef, f"fab:voir::{cle}", message)
    verifie("un bouton d'une fiche supprimée le dit", "ne sont plus là" in i.dit)


async def tester_ajout():
    """➕ Ajouter, depuis n'importe quel onglet."""
    s = Scene()
    for onglet in ("moi", "tout", "avance"):
        i = await s.clic(s.chef, f"fab:onglet:{onglet}:")
        verifie(f"« Ajouter » est sur l'onglet « {onglet} »",
                f"fab:ajouter:{onglet}:" in boutons_de(i.vue))

    async def ajouter(qui, chapitres, fait, ou, serie="tougen-anki"):
        i = await s.clic(qui, "fab:ajouter:tout:")
        return await s.envoyer(qui, i.modal, serie=serie, chapitres=chapitres,
                               fait=fait, ou=ou)

    i = await s.clic(s.chef, "fab:ajouter:tout:")
    ou = i.modal.ou.component.options
    verifie("depuis « Tout l'atelier », « En cours » est déjà choisi",
            [o.value for o in ou if o.default] == ["cours"])
    i = await s.clic(s.chef, "fab:ajouter:avance:")
    verifie("depuis « D'avance », c'est « D'avance »",
            [o.value for o in i.modal.ou.component.options if o.default] == ["avance"])

    i = await ajouter(s.chef, "260, 261 et 262", "edit", "cours")
    fiches = [s.cog.fiche("tougen-anki", c) for c in ("260", "261", "262")]
    verifie("trois chapitres édités : trois fiches au Q-check",
            all(f and chaine.ouvertes(f) == ["qcheck"] for f in fiches))
    verifie("… chacune avec son fil, où le Q-check est prévenu",
            all("qui prend" in s.guild.fils[f["fil"]].messages[-1].content
                for f in fiches))
    verifie("… et la réponse les liste", i.dit.count("<#") == 3)
    verifie("… sans trois annonces aux lecteurs", not s.public.messages)
    await ajouter(s.chef, "263", "pages", "cours")
    verifie("un seul chapitre : les lecteurs sont prévenus",
            len(s.public.messages) == 1)

    i = await ajouter(s.chef, "263-264", "edit", "avance")
    f263 = s.cog.fiche("tougen-anki", "263")
    verifie("déjà une fiche : c'est elle qui avance",
            chaine.ouvertes(f263) == ["qcheck"] and "Noté sur la fiche" in i.dit)
    verifie("… et seul le 264 part d'avance",
            [(p["de"], p["a"]) for p in s.cog.stock("tougen-anki")] == [("264", "264")])

    i = await ajouter(s.chef, "300-340", "pages", "cours")
    verifie("41 fiches d'un coup : refusé, avec la solution",
            "D'avance" in i.dit and s.cog.fiche("tougen-anki", "300") is None)
    i = await ajouter(s.sora, "270", "edit", "cours")
    verifie("la trad ne déclare pas un edit", "un autre métier" in i.dit)
    i = await ajouter(s.chef, "262-260", "edit", "cours")
    verifie("une plage à l'envers : le bot explique", "Je n'ai pas compris" in i.dit)
    s.publier("Tougen Anki", "256", "255")
    i = await ajouter(s.chef, "255-257", "edit", "avance")
    verifie("ce qui est déjà en ligne n'est pas ajouté",
            "Déjà sur le site" in i.dit
            and any(p["de"] == "257" for p in s.cog.stock("tougen-anki"))
            and all(p["de_n"] > 256 for p in s.cog.stock("tougen-anki")))

    i = await s.clic(s.zed, "fab:onglet:tout:")
    menu = next(x for x in i.vue.walk_children()
                if isinstance(x, discord.ui.Select))
    i = await s.clic(s.zed, menu.custom_id, None, [fiches[0]["cle"]])
    verifie("« Voir une fiche » l'ouvre sans quitter /a_faire",
            "chapitre 260" in i.dit)


async def tester_sorties():
    """En ligne sur le site = sorti, même sans /release."""
    s = Scene()
    for ch in ("254", "255", "256", "257"):
        i = Interaction(s.bot, s.guild, s.chef)
        await s.cog.ouvrir_fiche(i, "tougen-anki", ch, 20, note=None, lien=None)
        if ch != "257":
            chaine.replacer(s.cog.fiche("tougen-anki", ch), "sortie", 1)
    s.cog.stock()["tougen-anki"] = [cog_atelier.stocklib.plage("250", "293", "clean")]
    s.publier("Tougen Anki", "256", "255", "254", "250", "251", "252", "253")
    await s.cog.fermer_les_sorties()
    fiches = {c: s.cog.fiche("tougen-anki", c) for c in ("254", "255", "256", "257")}
    verifie("254, 255 et 256 en ligne : leurs fiches se ferment toutes",
            all(fiches[c].get("sortie") for c in ("254", "255", "256")))
    verifie("… à la vraie date de sortie", datetime.date.fromtimestamp(
        fiches["255"]["sortie"]["le"]).isoformat() == "2026-10-17")
    verifie("… et leurs fils aussi", s.guild.fils[fiches["255"]["fil"]].archived)
    verifie("le 257, pas encore en ligne, ne bouge pas",
            not fiches["257"].get("sortie") and not fiches["257"]["termine"])
    verifie("ils quittent aussi la réserve",
            [(p["de"], p["a"]) for p in s.cog.stock("tougen-anki")] == [("257", "293")])
    i = await s.clic(s.chef, "fab:onglet:tout:")
    verifie("« Tout l'atelier » ne les montre plus",
            "[**255**]" not in i.dit and "[**257**]" in i.dit)

    cle = fiches["256"]["cle"]
    i = await s.clic(s.mika, f"fab:autre::{cle}")
    verifie("fiche fermée : rien à y faire pour l'équipe", "Rien d'autre" in i.dit)
    i = await s.clic(s.chef, f"fab:choix::{cle}", None, ["replacer:"])
    await s.envoyer(s.chef, i.modal, etape="edit")
    await s.cog.fermer_les_sorties()
    verifie("fermée par erreur : le staff la rouvre, et elle le reste",
            chaine.ouvertes(fiches["256"]) == ["edit"]
            and not s.guild.fils[fiches["256"]["fil"]].archived)

    chaine.replacer(fiches["257"], "sortie", 1)
    statut = presence.Presence(s.bot)._phrases()
    verifie("le statut du bot n'annonce plus de « prêt à sortir »",
            not any("prêt" in p for p in statut))

    i = Interaction(s.bot, s.guild, s.chef)
    await s.cog.ouvrir_fiche(i, "tougen-anki", "253", 20, note=None, lien=None)
    await s.cog.fermer_les_sorties()
    verifie("un chapitre en ligne rouvert exprès reste ouvert",
            not s.cog.fiche("tougen-anki", "253").get("sortie"))


async def tester_avant_apres():
    """On dépose l'avant, on dépose l'après, tout le monde voit."""
    s = Scene()
    serie = discord.app_commands.Choice(name="🗡️ Tougen Anki", value="tougen-anki")
    mien = Fil(s.guild, "Qcheck 257 à 262 (Tougen Anki)")
    s.guild.fils[mien.id] = mien
    cle, cle258 = "tougen-anki:257", "tougen-anki:258"
    avant = [(f"{n:02}.png", planche(n, "Je t'avait")) for n in range(1, 13)]
    apres = [(n, planche(i, "Je t'avais") if i in (7, 9) else o)
             for i, (n, o) in enumerate(avant, 1)]

    def dernier():
        return mien.messages[-1]

    def du_bot():
        return [m for m in mien.messages if m.author is s.guild.me]

    await s.deposer(s.chef, mien, avant[0])
    verifie("un fil quelconque : le bot ne se mêle de rien", not du_bot())
    i = await s.commande(s.lecteur, "avant_apres", serie, "257", salon=mien)
    verifie("un lecteur ne dépose pas", "réservé à l'équipe" in i.dit)
    i = await s.commande(s.chef, "avant_apres", serie, "abc", salon=mien)
    verifie("un numéro qui n'en est pas un : refusé", "Un numéro" in i.dit)

    # ── L'avant ──
    await s.commande(s.chef, "avant_apres", serie, "257", salon=mien)
    verifie("sans fiche ni préparatifs, le bot demande l'avant",
            "👉 **1. L'avant**" in textes_de(dernier().view) and mien.rejoint
            and s.cog.fiche("tougen-anki", "257") is None)
    await s.deposer(s.zed, mien, ("99.png", planche(9)))
    verifie("… à la personne qui l'a demandé seulement",
            not s.cog.dossier(cle)["lots"])
    await s.deposer(s.chef, mien, *avant[:10])
    await s.deposer(s.chef, mien, *avant[10:])
    verifie("12 pages en deux envois, un seul message du bot, tout en bas",
            "**1. L'avant** · 12 pages" in textes_de(dernier().view)
            and du_bot() == [dernier()])

    # ── L'après ──
    await s.clic(s.chef, f"fab:suite::{cle}", dernier())
    verifie("« L'avant est complet » : au tour de l'après",
            "👉 **2. L'après**" in textes_de(dernier().view))
    await s.deposer(s.chef, mien, *apres[:10])
    await s.deposer(s.chef, mien, *apres[10:])
    dossier = s.cog.dossier(cle)
    verifie("les 12 pages d'après n'écrasent pas l'avant",
            [len(pages.version(dossier, e)) for e in pages.VERSIONS] == [12, 12])

    # ── Montrer ──
    i = await s.clic(s.chef, f"fab:montrer::{cle}", dernier())
    montre = dernier()
    verifie("« Montrer à tous » : un message public, avec l'image",
            "**12** pages · **2** corrigées" in textes_de(montre.view)
            and montre.fichier is not None and montre.author is s.guild.me)
    verifie("… en page entière d'abord", f"fab:page:0z:{cle}" in boutons_de(montre.view))
    verifie("… et il ne reste que lui", du_bot() == [montre])
    i2 = await s.clic(s.lecteur, f"fab:page:8p:{cle}", montre)
    verifie("un lecteur peut le feuilleter", "Page 9 · 1 correction" in i2.dit)
    i2 = await s.clic(s.lecteur, f"fab:recommencer::{cle}", montre)
    verifie("… mais rien d'autre", "réservé à l'équipe" in i2.dit
            and len(dossier["lots"]) == 24)
    nb = len(dossier["lots"])
    await s.deposer(s.chef, mien, ("chat.png", planche(2)))
    verifie("une fois montré, le bot n'attend plus rien", len(dossier["lots"]) == nb)

    # ── Le suivant, dans le même fil ──
    verifie("il propose de faire le 258", f"fab:depot::{cle258}" in boutons_de(i.vue))
    await s.clic(s.chef, f"fab:depot::{cle258}", salon=mien)
    await s.deposer(s.chef, mien, *avant[:4])
    await s.deposer(s.chef, mien, *apres[:4])       # sans cliquer entre les deux
    d258 = s.cog.dossier(cle258)
    verifie("les mêmes pages qui reviennent : c'est l'après, même sans cliquer",
            [len(pages.version(d258, e)) for e in pages.VERSIONS] == [4, 4]
            and "👉 **2. L'après**" in textes_de(dernier().view))
    await s.clic(s.chef, f"fab:montrer::{cle258}", dernier())
    verifie("aucune page corrigée : elles se montrent quand même",
            "**4** pages · aucune différence" in textes_de(dernier().view)
            and montre in mien.messages)
    mien.messages.remove(perdu := await mien.fetch_message(d258["lots"][0]["m"]))
    i = await s.clic(s.chef, f"fab:page:1p:{cle258}", dernier())
    verifie("une page introuvable : dit, sans bloquer les autres",
            "supprimée de la conversation" in i.dit
            and f"fab:page:2p:{cle258}" in boutons_de(i.vue))
    await s.cog.on_raw_message_delete(SimpleNamespace(
        channel_id=mien.id, message_id=perdu.id))
    verifie("un envoi supprimé ne compte plus", not pages.version(d258, "edit"))

    # ── Y revenir ──
    i = await s.commande(s.chef, "avant_apres", serie, "257", salon=mien)
    verifie("déjà déposé : montrer, ajouter ou recommencer",
            {f"fab:montrer::{cle}", f"fab:completer::{cle}", f"fab:recommencer::{cle}"}
            <= set(boutons_de(i.vue)))
    i = await s.clic(s.zed, f"fab:recommencer::{cle}", salon=mien)
    verifie("recommencer : pas sur les pages d'un autre", "🔒" in i.dit)
    await s.clic(s.chef, f"fab:completer::{cle}", salon=mien)
    await s.deposer(s.chef, mien, ("03.png", planche(3, "Je t'avais")))
    await s.clic(s.chef, f"fab:montrer::{cle}", dernier())
    verifie("ajouter une page à l'après, puis remontrer",
            "**12** pages · **3** corrigées" in textes_de(dernier().view)
            and montre not in mien.messages)
    await s.clic(s.chef, f"fab:recommencer::{cle}", salon=mien)
    verifie("recommencer repart de l'avant", not s.cog.dossier(cle)["lots"]
            and "👉 **1. L'avant**" in textes_de(dernier().view))
    await s.deposer(s.chef, mien, *avant[:3])

    # ── La fiche s'ouvre plus tard ──
    i = Interaction(s.bot, s.guild, s.chef)
    await s.cog.faire_ajout(i, "tougen-anki", [(257, 257)], "edit", en_cours=True)
    fiche = s.cog.fiche("tougen-anki", "257")
    verifie("une fiche ouverte ensuite reprend les pages déposées",
            len(pages.version(fiche, "edit")) == 3
            and cle not in s.cog._store["dossiers"])
    await s.deposer(s.chef, mien, avant[3])
    verifie("… et le dépôt en cours continue", len(pages.version(fiche, "edit")) == 4)
    s.cog._store["poses"] = {k: {**p, "fin": 0} for k, p in s.cog._store["poses"].items()}
    await s.deposer(s.chef, mien, avant[4])
    verifie("une demi-heure sans rien : le fil redevient un fil",
            len(pages.version(fiche, "edit")) == 4)

    # ── Ailleurs qu'un fil, sans les droits, et les chapitres proposés ──
    await s.commande(s.chef, "avant_apres", serie, "300", salon=s.equipe)
    await s.deposer(s.chef, s.equipe, *avant[:2])
    verifie("ça marche aussi dans un salon",
            "· 2 pages" in textes_de(s.equipe.messages[-1].view))
    i = Interaction(s.bot, s.guild, s.chef)
    i.channel, i.app_permissions = mien, discord.Permissions.none()
    await s.cog.avant_apres.callback(s.cog, i, serie, "301")
    verifie("il manque un droit : le bot le dit", "Il me manque un droit" in i.dit)
    s.cog.stock()["tougen-anki"] = [cog_atelier.stocklib.plage("260", "262", "edit")]
    i.namespace = SimpleNamespace(serie="tougen-anki")
    choix = [c.value for c in await s.cog._ac_avant_apres(i, "")]
    verifie("à la frappe : les fiches, les pages déposées et l'avance",
            {"257", "258", "300", "260", "261", "262"} <= set(choix)
            and len(choix) == len(set(choix)))
    for vieux in (f"fab:panneau::{cle258}", f"fab:poser:edit:{cle258}"):
        i = await s.clic(s.chef, vieux, salon=mien)
        verifie("un bouton de la version précédente mène au bon endroit",
                "**1. L'avant**" in textes_de(dernier().view))


def tester_menage():
    """Les anciens chapitres quittent la sauvegarde, une fois, avec copie."""
    s = Scene()
    plage = cog_atelier.stocklib.plage
    for manga, ch in (("tougen-anki", "256"), ("tougen-anki", "257"),
                      ("tokyo-underworld", "56.5"), ("tokyo-underworld", "59"),
                      ("catenaccio", "92"), ("catenaccio", "93"),
                      ("satsudou", "18")):
        cle = chaine.cle_de(manga, ch)
        fil = len(s.cog._store["fiches"]) + 500
        s.cog._store["fiches"][cle] = {"cle": cle, "manga": manga, "chapitre": ch,
                                       "etapes": {}, "fil": fil, "message": fil + 100}
        s.cog._store["fils"][str(fil)] = s.cog._store["messages"][str(fil + 100)] = cle
    s.cog.stock()["catenaccio"] = [plage("90", "120", "clean")]
    s.cog.stock()["tokyo-underworld"] = [plage("44", "58", "qcheck")]
    s.cog.sauver()
    s.cog._retirer_anciens(cog_atelier.A_RETIRER)
    restent = ["tougen-anki:257", "tokyo-underworld:59", "catenaccio:93", "satsudou:18"]
    verifie("ménage : seuls les chapitres sous la limite partent",
            list(s.cog._store["fiches"]) == restent)
    verifie("… avec leurs fils et leurs messages",
            sorted(s.cog._store["fils"].values()) == sorted(restent)
            == sorted(s.cog._store["messages"].values()))
    verifie("… et leur part de la réserve",
            [(p["de"], p["a"]) for p in s.cog.stock("catenaccio")] == [("93", "120")]
            and "tokyo-underworld" not in s.cog.stock())
    copie = os.path.join(os.path.dirname(s.cog._store.path), "atelier.avant-menage.json")
    with open(copie, encoding="utf-8") as f:
        verifie("… une copie d'avant est gardée", len(json.load(f)["fiches"]) == 7)
    s.cog._store["fiches"]["catenaccio:5"] = {"cle": "catenaccio:5",
                                              "manga": "catenaccio", "chapitre": "5"}
    s.cog._retirer_anciens(cog_atelier.A_RETIRER)
    verifie("… et ça ne se rejoue pas", "catenaccio:5" in s.cog._store["fiches"])


def tester_note():
    """L'avancement noté une fois au démarrage (`A_NOTER`)."""
    s = Scene()
    plage = cog_atelier.stocklib.plage
    s.cog.stock()["tougen-anki"] = [plage("257", "293", "clean")]
    fiche = {"cle": "tougen-anki:261", "manga": "tougen-anki", "chapitre": "261",
             "etapes": {"pages": {"par": 1}}, "salon": 1, "message": None}
    chaine.recalculer(fiche)
    s.cog._store["fiches"][fiche["cle"]] = fiche
    s.cog._noter(cog_atelier.A_NOTER)
    verifie("260 et 262 : notés édités dans la réserve",
            [(p["de"], p["a"], p["fait"]) for p in s.cog.stock("tougen-anki")]
            == [("257", "259", "clean"), ("260", "260", "edit"),
                ("262", "262", "edit"), ("263", "293", "clean")])
    verifie("261, qui avait une fiche : au Q-check", chaine.ouvertes(fiche) == ["qcheck"])
    s.cog._retirer_stock("tougen-anki", 262, 262)
    s.cog._noter(cog_atelier.A_NOTER)
    verifie("… une seule fois : le redémarrage suivant n'y revient pas",
            all(p["de"] != "262" for p in s.cog.stock("tougen-anki")))


# ═══════════════════════════════════════════════════════
# 3. Les fiches d'avant la refonte
# ═══════════════════════════════════════════════════════

async def tester_migration():
    """Le fichier de données de production, tel que l'ancien bot l'écrivait."""
    s = Scene()
    fil = Fil(s.guild, "Catenaccio ch. 112")
    s.guild.fils[fil.id] = fil
    message = Message(s.salon, s.guild.me)
    s.salon.messages.append(message)
    jour = 86400
    t0 = time.time() - 10 * jour

    def ancien_depot(qui, le, *fichiers):
        m = Message(fil, qui, pieces=[Piece(n, o) for n, o in fichiers])
        m.created_at = datetime.datetime.fromtimestamp(le, datetime.timezone.utc)
        fil.messages.append(m)

    ancien_depot(s.mika, t0 + jour, *[(f"{n:02}.png", planche(n)) for n in (1, 2, 3)])
    ancien_depot(s.kai, t0 + 4 * jour,
                 *[(f"{n:02}.png", planche(n, "Je t'avait")) for n in (1, 2, 3)])
    ancien_depot(s.zed, t0 + 6 * jour, ("02.png", planche(2, "Je t'avais")))

    fait = {e: {"par": p, "le": t0 + j * jour, "note": None, "lien": None}
            for e, p, j in (("pages", 1, 0), ("clean", 2, 2), ("trad", 3, 3),
                            ("edit", 4, 5))}
    chemin = os.path.join(storage.DATA_DIR, "atelier.json")
    ancien = {
        "fiches": {"catenaccio:112": {
            "cle": "catenaccio:112", "manga": "catenaccio", "chapitre": "112",
            "pages": 3, "etape": "qcheck", "termine": False, "salon": s.salon.id,
            "message": message.id, "url": message.jump_url, "image": "raw1.png",
            "fil": fil.id, "ouvert_le": t0, "depots": {"clean": 3, "edit": 3},
            "avancement": {"pages": 3}, "etapes": fait,
            "postes": {"qcheck": {"pris_par": 5, "pris_le": t0 + 5 * jour,
                                  "echeance": time.time() + jour, "rallonges": 1,
                                  "rappels": []}}}},
        "messages": {str(message.id): "catenaccio:112"},
        "fils": {str(fil.id): "catenaccio:112"},
        "stock": {"satsudou": [{"de": "30", "a": "40", "de_n": 30.0, "a_n": 40.0,
                                "fait": "clean", "etape": "trad"}]}}
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(ancien, f)

    s.cog = cog_atelier.Atelier(s.bot)
    fiche = s.cog.fiche("catenaccio", "112")
    verifie("migration : Zed garde son Q-check et sa rallonge",
            chaine.poste(fiche, "qcheck").get("rallonges") == 1
            and chaine.preneur(fiche, "qcheck") == 5)
    verifie("migration : la réserve est intacte", len(s.cog.stock("satsudou")) == 1)
    copie = os.path.join(storage.DATA_DIR, "atelier.avant-refonte.json")
    with open(copie, encoding="utf-8") as f:
        verifie("migration : l'ancien fichier est gardé à côté",
                json.load(f) == ancien)

    i = await s.clic(s.zed, "lanortrad:atelier_etape:qcheck", message)
    edit = message.edits[-1]
    verifie("un clic sur un ancien bouton redessine la fiche",
            "L'atelier a changé" in i.dit and edit.get("embeds") == []
            and edit.get("attachments") == [] and edit["content"] is None)
    await s.cog.reecrire(s.guild, fiche)
    verifie("… une seule fois", "embeds" not in message.edits[-1])

    await s.clic(s.zed, "fab:voir::catenaccio:112", message)
    vu = textes_de(fil.messages[-1].view)
    verifie("avant/après sur un chapitre d'avant la refonte",
            "**3** pages · **1** corrigée" in vu and "Page 1" in vu)
    avant = json.dumps(s.cog._store.data, sort_keys=True)
    s.cog = cog_atelier.Atelier(s.bot)
    verifie("migration : ne se rejoue pas au redémarrage",
            json.dumps(s.cog._store.data, sort_keys=True) == avant)


def vider_donnees():
    for nom in os.listdir(storage.DATA_DIR):
        os.remove(os.path.join(storage.DATA_DIR, nom))


def main():
    tester_logique()
    tester_image()
    vider_donnees()
    tester_note()
    vider_donnees()
    tester_menage()
    for scenario in (tester_parcours, tester_a_cote, tester_ajout, tester_sorties,
                     tester_avant_apres,
                     tester_migration):
        vider_donnees()
        asyncio.run(scenario())
    verifie("chaque message respecte les limites de Discord"
            + "".join(f"\n          ✗ {f}" for f in dict.fromkeys(FAUTES)),
            not FAUTES)

    rates = [nom for nom, ok in CHECKS if not ok]
    for nom, ok in CHECKS:
        print(("  [OK]  " if ok else "  [KO]  ") + nom)
    print(f"\n{len(CHECKS) - len(rates)}/{len(CHECKS)} tests passés")
    return 1 if rates else 0


if __name__ == "__main__":
    sys.exit(main())
