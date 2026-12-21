import logging

import discord

from databases.transactions.InterestTransactions import InterestTransactions
from views.buttons.InterestReport import InterestReport


class InterestModal(discord.ui.Modal, title="Let them know you're interested") :
	"""DMs an advert's author a short message from someone interested, with a button to report it."""

	message = discord.ui.TextInput(
		label="Your message",
		style=discord.TextStyle.long,
		placeholder="Introduce yourself and say what caught your eye...",
		max_length=500,
	)

	def __init__(self, thread: discord.Thread, on_sent) :
		super().__init__(timeout=None)
		self.thread = thread
		self.on_sent = on_sent

	async def on_submit(self, interaction: discord.Interaction) :
		try :
			author = await interaction.client.fetch_user(self.thread.owner_id)
		except discord.HTTPException :
			await interaction.response.send_message("The author of this advert could not be found.", ephemeral=True)
			return

		embed = discord.Embed(title="Someone is interested in your advert!", description=self.message.value)
		embed.add_field(name="From", value=f"{interaction.user.mention} ({interaction.user.name})", inline=True)
		embed.add_field(name="Advert", value=f"[{self.thread.name}]({self.thread.jump_url})", inline=True)
		embed.set_footer(text=f"Sent through {interaction.guild.name}. "
		                      f"If this message is abusive, press Report to send it to the staff.")
		# Logged first, so the report button can carry its id; it counts as delivered once the DM went through.
		interest_id = InterestTransactions().add(interaction.guild.id, self.thread.id, author.id, interaction.user.id)
		try :
			await author.send(embed=embed,
			                  view=InterestReport.view(interaction.guild.id, interaction.user.id, interest_id))
		except discord.Forbidden :
			await interaction.response.send_message(
				f"{author.mention} doesn't accept direct messages, so your message could not be delivered.",
				ephemeral=True)
			return

		InterestTransactions().set_delivered(interest_id)
		self.on_sent(interaction.user.id, self.thread.id)
		await interaction.response.send_message(
			f"Your message has been sent to {author.mention}! They reply by messaging you directly, so make sure "
			f"you accept direct messages from members of this server (Privacy Settings for this server).",
			ephemeral=True)

	async def on_error(self, interaction: discord.Interaction, error: Exception) -> None :
		logging.error(error)
		await interaction.response.send_message("Oops! Something went wrong.", ephemeral=True)
