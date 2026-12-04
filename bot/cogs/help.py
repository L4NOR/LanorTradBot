"""
/aide — la liste des commandes et le guide en images, selon ton rôle
=====================================================================
`/aide` répond par la liste des commandes. Le bouton « 📖 Guide en images »
remplace ce même message par les planches du dossier `guide/`, une à la
fois : ◀ ▶ pour tourner les pages, le menu pour sauter à l'une d'elles,
📋 pour revenir à la liste.

Chacun ne voit que ce qui le concerne, liste comme planches :
  lecteurs  → 01 à 04
  équipe    → + l'atelier (05 à 10)   rôle métier, en test ou titulaire
  staff     → + annonces, accueil (11, 12)   gérer les messages
  admins    → + modération (13)   administrateur ou gérer le serveur

Une commande ajoutée au bot doit aussi l'être ici : `tests/test_aide.py`
échoue tant qu'elle manque à la liste.
"""
import os
from typing import NamedTuple

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import (
    GUILD_ID, COLOR_NEUTRAL, SITE, ROLES,
    ATELIER_ETAPE_ROLES, ATELIER_ROLES_JOKER, ATELIER_TITULAIRES,
)
from bot.embeds import brand_embed

GUILD = discord.Object(id=GUILD_ID) if GUILD_ID else None

# Les planches vivent à la racine du dépôt, à côté de bot/.
GUIDE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "guide")

# Les messages éphémères gardent leurs boutons 10 minutes après le dernier
# clic. Le jeton d'une interaction vit 15 minutes : on a donc encore le droit
# de retirer les boutons proprement quand le délai tombe.
DELAI = 600


# ═══════════════════════════════════════════════════════
# Qui voit quoi
# ═══════════════════════════════════════════════════════

LECTEUR, EQUIPE, STAFF, ADMIN = range(4)

# Les rôles de la chaîne : les métiers, les passe-partout et les personnes
# en test. Les titulaires en font partie aussi, rôle ou pas.
_ROLES_EQUIPE = (
    {cle for cles in ATELIER_ETAPE_ROLES.values() for cle in cles}
    | set(ATELIER_ROLES_JOKER)
    | {"trial"}
)
_TITULAIRES = {uid for serie in ATELIER_TITULAIRES.values()
               for uid in serie.values()}


def niveau_de(member) -> int:
    """LECTEUR, EQUIPE, STAFF ou ADMIN : chaque niveau voit aussi les précédents."""
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return LECTEUR
    if perms.administrator or perms.manage_guild:
        return ADMIN
    if perms.manage_messages:
        return STAFF
    # Lu à chaque appel : le resolver complète ROLES au démarrage.
    ids = {ROLES.get(cle) for cle in _ROLES_EQUIPE} - {None}
    if member.id in _TITULAIRES or any(r.id in ids for r in member.roles):
        return EQUIPE
    return LECTEUR


# ═══════════════════════════════════════════════════════
# Le guide en images
# ═══════════════════════════════════════════════════════

class Planche(NamedTuple):
    fichier: str
    titre: str
    niveau: int


PLANCHES = [
    Planche("01-vue-ensemble.png", "Vue d'ensemble", LECTEUR),
    Planche("02-commandes.png", "Les commandes pour tout le monde", LECTEUR),
    Planche("03-alertes.png", "Être prévenu·e des sorties", LECTEUR),
    Planche("04-sorties.png", "Les sorties de chapitres", LECTEUR),
    Planche("05-atelier-chaine.png", "Atelier · la chaîne de fabrication", EQUIPE),
    Planche("06-atelier-fiche.png", "Atelier · lire une fiche", EQUIPE),
    Planche("07-atelier-boutons.png", "Atelier · les boutons de la fiche", EQUIPE),
    Planche("08-atelier-fil.png", "Atelier · le fil et les pages", EQUIPE),
    Planche("09-atelier-echeances.png", "Atelier · échéances et rappels", EQUIPE),
    Planche("10-atelier-etabli.png", "Atelier · établi, liste et stock", EQUIPE),
    Planche("11-annonces.png", "Annonces, pages et automatismes", STAFF),
    Planche("12-accueil.png", "Accueil, support et recrutement", STAFF),
    Planche("13-moderation.png", "Modération et administration", ADMIN),
]


def planches_pour(member) -> list:
    """Les planches de son niveau, sans celles dont l'image manque."""
    niveau = niveau_de(member)
    return [p for p in PLANCHES
            if p.niveau <= niveau
            and os.path.isfile(os.path.join(GUIDE_DIR, p.fichier))]


# ═══════════════════════════════════════════════════════
# La liste des commandes
# ═══════════════════════════════════════════════════════

def liste_embed(guild, member, *, avec_guide: bool = False) -> discord.Embed:
    niveau = niveau_de(member)

    description = (
        "Tout passe par les commandes slash : tape `/` et laisse-toi "
        "guider.\n"
        f"📚 Les chapitres se lisent sur **{SITE['accueil']}**"
    )
    if avec_guide:
        description += "\n📖 Le bouton en dessous ouvre le guide en images."

    embed = brand_embed(
        guild,
        title="🩸 Les commandes de LanorTrad",
        description=description,
        color=COLOR_NEUTRAL,
    )

    embed.add_field(
        name="📖 Suivre les sorties",
        value=(
            "`/planning` — le rythme de parution, jour par jour\n"
            "`/atelier` — où en est chaque prochain chapitre\n"
            "`/sorties` — les derniers chapitres publiés\n"
            "`/alertes` — choisir les séries qui te pinguent\n"
            "*et le 🔔 suivi de fabrication, pour voir les "
            "chapitres avancer entre deux sorties*\n"
            "*Chaque dimanche soir, le récap de toutes les sorties "
            "de la semaine.*"
        ),
        inline=False,
    )

    embed.add_field(
        name="📌 Tes lectures",
        value=(
            "`/marque_page` — retenir où tu t'es arrêté dans une série\n"
            "`/mes_lectures` — ce qu'il te reste à lire, avec le lien du "
            "chapitre suivant\n"
            "`/marque_page_retirer` — oublier une série\n"
            "`/mp_sorties` — un MP quand un chapitre sort dans tes séries"
        ),
        inline=False,
    )

    embed.add_field(
        name="📚 Le catalogue",
        value=(
            "`/catalogue` — toutes les séries\n"
            "`/serie <nom>` — la fiche complète d'une série\n"
            "`/site` — tous les liens utiles"
        ),
        inline=False,
    )

    embed.add_field(
        name="🤝 Nous parler",
        value=(
            "`/postuler` — rejoindre la team scantrad\n"
            "*Pour le reste, ouvre un ticket dans le salon support.*\n"
            "`/close` — fermer ton ticket quand c'est réglé"
        ),
        inline=False,
    )

    embed.add_field(
        name="🔎 Le serveur",
        value=(
            "`/membre` — la fiche d'un membre\n"
            "`/serveur` — les chiffres du serveur\n"
            "`/ping` — vérifier que le bot répond"
        ),
        inline=False,
    )

    if niveau >= EQUIPE:
        atelier = (
            "`/mes_taches` — ton établi : ce que tu as pris, ce qui "
            "attend ton métier\n"
            "`/atelier_raws` — ouvrir la fiche d'un chapitre\n"
            "*Tout le reste est au bouton, sur la fiche : les cinq "
            "métiers y sont, clique sur le tien quand c'est fait.*\n"
            "`/atelier_avancement` — 14 pages sur 20, sans la fiche "
            "sous la main\n"
            "`/atelier_stock` — une plage déjà avancée, sans ouvrir de fiche\n"
            "`/atelier_stock_retirer` — effacer une plage du stock\n"
            "`/atelier_liste` — tout ce qui est en cours, stock compris\n"
            "`/atelier_fiche` — revoir une fiche\n"
            "`/atelier_eta` — fixer la date de sortie visée"
        )
        if niveau >= STAFF:
            atelier += ("\n`/atelier_export` — le `atelier.js` du site, "
                        "à jour depuis les fiches")
        embed.add_field(
            name="🏭 L'atelier — la chaîne de fabrication",
            value=atelier,
            inline=False,
        )

        embed.add_field(
            name="🎨 Lire une fiche",
            value=(
                "*Vert = fait · bleu = c'est ton tour · gris = pas encore. "
                "Le clean et la trad avancent ensemble, l'edit attend les "
                "deux. 🔁 renvoie à une étape déjà passée, et `/release` "
                "ferme la fiche.*"
            ),
            inline=False,
        )

    if niveau >= STAFF:
        embed.add_field(
            name="🛠️ Équipe",
            value=(
                "`/release` — publier une sortie à la main\n"
                "`/site_sync` — forcer la synchro avec le site\n"
                "`/recap` — aperçu du récap du dimanche (ou le poster "
                "tout de suite)\n"
                "`/annonce` — annonce signée, avec ping\n"
                "`/candidatures` — les candidatures en cours\n"
                "`/clear` `/lent` `/verrou` `/deverrou`\n"
                "`/timeout` `/kick` `/ban`\n"
                "`/warn` `/warns` `/delwarn` `/clearwarns`"
            ),
            inline=False,
        )

    if niveau >= ADMIN:
        embed.add_field(
            name="⚙️ Administration",
            value=(
                "`/publier <page>` — (re)poster les pages de référence\n"
                "`/atelier_etape` `/atelier_retirer` — corriger une fiche\n"
                "`/atelier_pousser` — écrire `atelier.js` dans le dépôt du site\n"
                "`/panneau_alertes` · `/ticket_setup` · `/recrutement_panel`\n"
                "`/suivi_setup` — créer le rôle et le salon du suivi\n"
                "`/raid` · `/lockdown` — protection du serveur\n"
                "`/logs` — état du cache des messages\n"
                "`/dis` — faire parler le bot"
            ),
            inline=False,
        )

        embed.add_field(
            name="🧱 Structure du serveur",
            value=(
                "`/backup` — sauvegarde de la structure\n"
                "`/roles_base` `/roles_ajouter` `/roles_retirer` — des rôles "
                "en masse\n"
                "`/roles_ranger` — remettre les rôles dans l'ordre prévu\n"
                "`/perms_roles` `/perms_salons` — réappliquer les permissions\n"
                "`/onboarding_setup` `/onboarding_preparer` "
                "`/onboarding_etat` — l'accueil intégré de Discord"
            ),
            inline=False,
        )

    return embed


# ═══════════════════════════════════════════════════════
# Les vues
# ═══════════════════════════════════════════════════════

class _Ephemere(discord.ui.View):
    """Vue posée sur un message éphémère.

    À l'expiration, les boutons sont retirés au lieu de rester affichés
    sans plus rien faire. Il faut pour ça la dernière interaction reçue :
    c'est son jeton qui permet de modifier le message.
    """

    def __init__(self, interaction: discord.Interaction):
        super().__init__(timeout=DELAI)
        self.derniere = interaction

    async def on_timeout(self):
        try:
            await self.derniere.edit_original_response(view=None)
        except discord.HTTPException:
            pass


class AideView(_Ephemere):
    """La liste des commandes, avec le bouton qui ouvre le guide."""

    @discord.ui.button(label="Guide en images", emoji="📖",
                       style=discord.ButtonStyle.primary)
    async def guide(self, interaction: discord.Interaction,
                    button: discord.ui.Button):
        planches = planches_pour(interaction.user)
        if not planches:
            await interaction.response.send_message(
                "📖 Le guide en images n'est pas disponible pour le moment.",
                ephemeral=True)
            return
        # Le message change de vue : celle-ci ne doit plus y toucher.
        self.stop()
        await GuideView(interaction, planches).afficher(interaction)


class GuideView(_Ephemere):
    """Une planche à la fois, avec de quoi tourner les pages."""

    def __init__(self, interaction: discord.Interaction, planches: list):
        super().__init__(interaction)
        self.planches = planches
        self.index = 0

        self.menu = discord.ui.Select(placeholder="Aller à une page…", row=1)
        self.menu.callback = self._choisir
        self.add_item(self.menu)

    def _rafraichir(self):
        total = len(self.planches)
        self.precedent.disabled = self.index == 0
        self.suivant.disabled = self.index >= total - 1
        self.compteur.label = f"{self.index + 1} / {total}"
        self.menu.options = [
            discord.SelectOption(
                label=f"{p.fichier[:2]} · {p.titre}",
                value=str(i),
                default=i == self.index,
            )
            for i, p in enumerate(self.planches)
        ]

    async def afficher(self, interaction: discord.Interaction):
        """Montre la planche courante dans le message du bouton cliqué."""
        self.derniere = interaction
        self._rafraichir()
        planche = self.planches[self.index]

        embed = brand_embed(
            interaction.guild,
            title=f"📖 {planche.titre}",
            description="*Clique sur l'image pour l'agrandir.*",
            color=COLOR_NEUTRAL,
        )
        embed.set_image(url=f"attachment://{planche.fichier}")
        fichier = discord.File(os.path.join(GUIDE_DIR, planche.fichier),
                               filename=planche.fichier)

        # Une planche pèse 500 à 700 Ko : on accuse réception d'abord, pour
        # que l'envoi de l'image ne fasse jamais dépasser les 3 secondes.
        await interaction.response.defer()
        await interaction.edit_original_response(
            embed=embed, attachments=[fichier], view=self)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary, row=0)
    async def precedent(self, interaction: discord.Interaction,
                        button: discord.ui.Button):
        self.index = max(0, self.index - 1)
        await self.afficher(interaction)

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary,
                       disabled=True, row=0)
    async def compteur(self, interaction: discord.Interaction,
                       button: discord.ui.Button):
        pass   # simple affichage, jamais cliquable

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary, row=0)
    async def suivant(self, interaction: discord.Interaction,
                      button: discord.ui.Button):
        self.index = min(len(self.planches) - 1, self.index + 1)
        await self.afficher(interaction)

    @discord.ui.button(label="Commandes", emoji="📋",
                       style=discord.ButtonStyle.primary, row=0)
    async def liste(self, interaction: discord.Interaction,
                    button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(
            embed=liste_embed(interaction.guild, interaction.user,
                              avec_guide=True),
            attachments=[],
            view=AideView(interaction))

    async def _choisir(self, interaction: discord.Interaction):
        self.index = int(self.menu.values[0])
        await self.afficher(interaction)


# ═══════════════════════════════════════════════════════
# La commande
# ═══════════════════════════════════════════════════════

class Help(commands.Cog):
    """Aide."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="aide", description="Toutes les commandes du bot")
    @app_commands.guilds(GUILD)
    async def aide(self, interaction: discord.Interaction):
        avec_guide = bool(planches_pour(interaction.user))
        embed = liste_embed(interaction.guild, interaction.user,
                            avec_guide=avec_guide)
        if avec_guide:
            await interaction.response.send_message(
                embed=embed, view=AideView(interaction), ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Help(bot))
