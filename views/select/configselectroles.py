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


# class ConfigSelectRoles(discord.ui.RoleSelect):
#     def __init__(self):
#         super().__init__(placeholder="Select a role")
#
#
#     async def callback(self, interaction: discord.Interaction):
#         await interaction.response.send_message(content=f"Your choice is {self.values[0]}!", ephemeral=True)
#
#     async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
#         print(error)
#         await interaction.response.send_message('Oops! Something went wrong.\n'
#                                                 f'{error}')
#         raise error
#
# class MyView(discord.ui.View):
#   def __init__(self, ctx):
#         super().__init__(timeout = 300)
#         self.ctx = ctx
#   @discord.ui.select(cls = discord.ui.RoleSelect, custom_id="menu_dump_RoleSelect" , placeholder="Select another role here...")
#   async def menu_dump_RoleSelect_callback(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
#

# class SelectView(discord.ui.View):
#     def __init__(self, *, timeout=180):
#         super().__init__(timeout=timeout)
#         self.add_item(Select())
