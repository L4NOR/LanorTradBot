"""
Gestionnaire d'erreurs global : commandes slash, boutons et formulaires
========================================================================
Au lieu de laisser une interaction planter en silence (l'utilisateur voit
juste « L'application ne répond pas » ou « Échec de l'interaction »), on
intercepte chaque erreur :
  - message clair et bilingue à l'utilisateur (éphémère)
  - trace complète loggée côté serveur
  - les erreurs imprévues sont posées dans #bot-logs (voir bot/incidents.py)

Les boutons et formulaires n'ont pas de gestionnaire global dans
discord.py : on remplace donc `on_error` des classes View, LayoutView et
Modal tant que ce cog est chargé. Une vue qui définit son propre `on_error` garde le sien.
"""
import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.incidents import signaler

log = logging.getLogger("lanortrad.errors")

MESSAGE_INTERNE = (
    "❌ Une erreur interne est survenue. Le staff a été prévenu.\n"
    "🇬🇧 An internal error occurred. Staff has been notified."
)


async def _repondre(interaction: discord.Interaction, message: str):
    """Répond en éphémère, que l'interaction ait déjà été traitée ou non."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


def _nom_composant(item) -> str:
    return (getattr(item, "label", None) or getattr(item, "placeholder", None)
            or getattr(item, "custom_id", None) or type(item).__name__)


async def _erreur_vue(view, interaction: discord.Interaction, error: Exception, item):
    lieu = f"{type(view).__name__} · « {_nom_composant(item)} »"
    log.error("Erreur sur %s", lieu, exc_info=error)
    await signaler(interaction.client, lieu, error, qui=interaction.user)
    await _repondre(interaction, MESSAGE_INTERNE)


async def _erreur_formulaire(modal, interaction: discord.Interaction, error: Exception):
    lieu = f"formulaire « {getattr(modal, 'title', None) or type(modal).__name__} »"
    log.error("Erreur sur %s", lieu, exc_info=error)
    await signaler(interaction.client, lieu, error, qui=interaction.user)
    await _repondre(interaction, MESSAGE_INTERNE)


class ErrorHandler(commands.Cog):
    """Capture les erreurs des commandes, des boutons et des formulaires."""

    def __init__(self, bot):
        self.bot = bot
        # On branche notre handler sur l'arbre de commandes
        self._previous = bot.tree.on_error
        bot.tree.on_error = self.on_app_command_error
        # … et sur toutes les vues et tous les formulaires
        self._vue_avant = discord.ui.View.on_error
        self._layout_avant = discord.ui.LayoutView.on_error
        self._modal_avant = discord.ui.Modal.on_error
        discord.ui.View.on_error = _erreur_vue
        discord.ui.LayoutView.on_error = _erreur_vue
        discord.ui.Modal.on_error = _erreur_formulaire

    async def cog_unload(self):
        # Restaure les handlers d'origine si le cog est déchargé
        self.bot.tree.on_error = self._previous
        discord.ui.View.on_error = self._vue_avant
        discord.ui.LayoutView.on_error = self._layout_avant
        discord.ui.Modal.on_error = self._modal_avant

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ):
        # ─── Erreurs "attendues" → message court ───
        if isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ Doucement — réessaie dans **{error.retry_after:.0f}s**."
        elif isinstance(error, app_commands.MissingPermissions):
            msg = "🚫 Tu n'as pas la permission d'utiliser cette commande."
        elif isinstance(error, app_commands.BotMissingPermissions):
            perms = ", ".join(error.missing_permissions)
            msg = f"🚫 Il me manque des permissions : `{perms}`."
        elif isinstance(error, app_commands.CheckFailure):
            msg = "🚫 Tu ne peux pas utiliser cette commande ici."
        else:
            # ─── Erreur inattendue → log complet, #bot-logs, message générique ───
            cmd = interaction.command.name if interaction.command else "?"
            original = getattr(error, "original", error)
            log.error("Erreur dans /%s", cmd, exc_info=original)
            await signaler(self.bot, f"/{cmd}", original, qui=interaction.user)
            msg = MESSAGE_INTERNE

        await _repondre(interaction, msg)


async def setup(bot):
    await bot.add_cog(ErrorHandler(bot))
