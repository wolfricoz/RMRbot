"""Creates a custom warning modal for the bot."""
import logging

import discord


class InputModal(discord.ui.Modal, title='Input Modal'):
    custom_id = "InputModal"

    def __init__(self, confirmation):
        super().__init__(timeout=None)  # Set a timeout for the modal
        self.confirmation = confirmation

    reason = discord.ui.TextInput(label='What is the reason?', style=discord.TextStyle.long, placeholder='Type your reason here...', max_length=512)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await reply(interaction, self.confirmation)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await reply_error(interaction, error)


async def reply(interaction: discord.Interaction, message: str) -> None:
    """Answers the modal with an ephemeral message; a failed answer is logged, not raised."""
    try:
        await interaction.response.send_message(message, ephemeral=True)
    except discord.errors.HTTPException:
        pass
    except Exception as e:
        logging.error(e)


async def reply_error(interaction: discord.Interaction, error: Exception) -> None:
    """The modals' on_error: shows the error to the user."""
    print(error)
    await reply(interaction, f"An error occurred: {error}")


async def send_modal(interaction: discord.Interaction, confirmation):
    """Sends the modal to the channel."""
    view = InputModal(confirmation)
    await interaction.response.send_modal(view)
    await view.wait()
    return view.reason
