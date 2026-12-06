import discord
# import for the decorator and callback...
from discord import Interaction, ui
# Only roles?
from discord.ui import ChannelSelect, RoleSelect


def _select_view(select_cls: type, placeholder: str) -> type[ui.View]:
    """A view with one select of select_cls and a cancel button. After it stops, value holds the picked ids, or None
    when cancelled."""

    class ConfigSelect(ui.View):
        value = None

        @ui.select(cls=select_cls, placeholder=placeholder)
        async def picked(self, interaction: Interaction, select: ui.Select):
            self.value = [item.id for item in select.values]
            await interaction.response.edit_message()
            self.stop()

        @ui.button(label="Cancel", style=discord.ButtonStyle.danger)
        async def cancel(self, interaction: Interaction, button: discord.ui.Button):
            self.value = None
            self.stop()

    return ConfigSelect


ConfigSelectChannels = _select_view(ChannelSelect, "Select a channel please!")
ConfigSelectRoles = _select_view(RoleSelect, "Select a role please!")
