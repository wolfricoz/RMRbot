"""This cogs handles all the tasks."""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord_py_utilities.invites import check_invite

from databases.current import Timers
from databases.exceptions.KeyNotFound import KeyNotFound
import classes.searchbans as searchbans
from classes import permissions
from databases.transactions.ConfigData import ConfigData
from databases.transactions.DatabaseTransactions import DatabaseTransactions
from databases.transactions.TimersTransactions import TimersTransactions
from classes.forumtasks import ForumTasks
from classes.ForumPurge import check_purge_dates
from classes.queue import queue


class Tasks(commands.GroupCog) :
	def __init__(self, bot: commands.Bot) :
		"""loads tasks"""
		self.bot = bot
		self.config_reload.start()
		self.search_ban_check.start()
		self.check_invites_task.start()
		self.forum_manager.start()
		self.purge_schedule.start()

	def cog_unload(self) :
		"""unloads tasks"""
		self.config_reload.cancel()
		self.search_ban_check.cancel()
		self.check_invites_task.cancel()
		self.forum_manager.cancel()
		self.purge_schedule.cancel()

	@tasks.loop(hours=3)
	async def config_reload(self) :
		"""Reloads the config for the latest data."""
		for guild in self.bot.guilds :
			ConfigData().load_guild(guild.id)
		print("config reload")
		ConfigData().output_to_json()

	def remove_entry(self, data: Timers) :
		TimersTransactions().remove_timer(data)
		logging.debug(
			f"searchban expired with id {data.id} with data: {data.uid}, {data.guild}, {data.role}, {data.reason}, {data.removal}, {data.created_at}")

	@tasks.loop(minutes=60)
	async def search_ban_check(self) :
		logging.info("Checking search bans...")

		# Get the current time once to keep the comparison consistent
		now = datetime.now(timezone.utc)

		for data in DatabaseTransactions().get_table("timers") :
			# Calculate expiration
			removal_time = data.created_at.replace(tzinfo=timezone.utc) + timedelta(hours=data.removal)
			now = datetime.now(timezone.utc)

			if now < removal_time :
				continue

			guild = self.bot.get_guild(data.guild)
			if not guild :
				# If the bot is no longer in the guild, clean up the timer
				self.remove_entry(data)
				continue

			try :
				role_id = ConfigData().get_key_int(guild.id, 'posttimeout')
				role = guild.get_role(role_id)

				# Fetch member if not in cache (more reliable)
				member = guild.get_member(data.uid)
				if member is None :
					try :
						member = await guild.fetch_member(data.uid)
					except discord.NotFound :
						self.remove_entry(data)
						continue

				# Check if they even have the role
				if role not in member.roles :
					self.remove_entry(data)
					continue

				# Perform the removal
				await searchbans.remove(member, role, data)

				# Notify the logs
				advert_mod_id = ConfigData().get_key_int(guild.id, "advertmod")
				advert_mod_channel = guild.get_channel(advert_mod_id)
				if advert_mod_channel :
					await advert_mod_channel.send(f"{member.mention}'s search ban has expired.")

			except KeyNotFound :
				self.remove_entry(data)
			except Exception as e :
				logging.error(f"Error processing search ban for {data.uid}: {e}")

		logging.info("Finished checking all roles on users for searchbans")


	@tasks.loop(hours=24)
	async def forum_manager(self) -> None :
		"""makes all posts active again"""
		print("starting the forum manager! The forum will be cleaned.")
		archived_thread: discord.Thread
		channel: discord.ForumChannel
		regex = re.compile(f"search", flags=re.IGNORECASE)
		channels = [
			channel
			for guild in self.bot.guilds
			for channel in guild.channels
			if channel.type == discord.ChannelType.forum and regex.search(channel.name)
		]
		for channel in channels :
			logging.debug(f"[Forum Manager] Checking {channel.name}")
			forum = ForumTasks(channel, self.bot)
			queue().add(forum.start())

	@tasks.loop(hours=1)
	async def purge_schedule(self) :
		"""Announces the yearly search forum purges 7 days ahead and runs them on their day."""
		# Purges missed while the bot was offline are reported once, on the first run after a start.
		await check_purge_dates(self.bot, report_missed=self.purge_schedule.current_loop == 0)

	@tasks.loop(hours=24)
	async def check_invites_task(self) :
		"""Checks if the invite is still valid."""
		invite_pattern = r"(https?://)?(www\.)?(discord\.(gg|io|me|li)|discordapp\.com/invite)/[a-zA-Z0-9\-]+"
		logging.info("Checking invites")
		count = 0
		for guild in self.bot.guilds :
			invite_channel_id = ConfigData().get_key_or_none(guild.id, "checkinvites")
			if invite_channel_id is None :
				continue
			invite_channel = self.bot.get_channel(int(invite_channel_id))
			for channel in guild.channels :
				await asyncio.sleep(60)
				if channel.type != discord.ChannelType.text :
					continue
				async for message in channel.history(limit=10) :
					if message.author.bot :
						continue

					match = re.search(invite_pattern, message.content)
					if not match :
						continue
					invite_link = match.group()
					result = await check_invite(self.bot, guild, invite_link)
					if not result :
						await invite_channel.send(f"The invite link {invite_link} in {channel.mention} is invalid or expired.")
		logging.info(f"Finished checking all invites, found {count} invites.")

	@tasks.loop(hours=24)
	async def reload_logs(self) :
		"""Reloads the logs module at 1am every day."""
		if self.reload_logs.current_loop == 0 :
			return
		# Calculate how long we need to wait until 1am
		now = datetime.now()
		future = datetime(now.year, now.month, now.day, 1, 0)
		if now.hour >= 1 :  # If it's past 1am, set target to 1am tomorrow
			future += timedelta(days=1)
		await discord.utils.sleep_until(future)  # Sleep until the specified time

		# Reload the logs module
		logging.info("Reloading logs module")
		await self.bot.reload_extension("logs")

	@purge_schedule.before_loop
	async def before_purge_schedule(self) :
		await self.bot.wait_until_ready()

	@forum_manager.before_loop  # it's called before the actual task runs
	async def before_forum_manager(self) :
		await self.bot.wait_until_ready()

	@app_commands.command(name="expirecheck")
	@permissions.check_app_roles_admin()
	async def expirecheck(self, interaction: discord.Interaction) :
		"""forces the automatic user expiration check to start; normally runs every 48 hours"""
		self.check_users_expiration.restart()
		await interaction.response.send_message("[Debug]Checking all entries.")

	@app_commands.command(name="searchbans")
	@permissions.check_app_roles_admin()
	async def check_search_bans(self, interaction: discord.Interaction) :
		"""forces the automatic search ban check to start; normally runs every 30 minutes"""
		await interaction.response.send_message("[Debug]Checking all searchbans.")
		self.search_ban_check.restart()

	@app_commands.command(name="checkinvites")
	@permissions.check_app_roles_admin()
	async def check_invites(self, interaction: discord.Interaction) :
		"""forces the automatic invite check to start; normally runs every hour"""
		await interaction.response.send_message("[Debug]Checking all invites.")
		self.check_invites_task.restart()

	@search_ban_check.before_loop
	async def before_sbc(self) :
		"""stops event from starting before the bot has fully loaded"""
		await self.bot.wait_until_ready()

	@config_reload.before_loop  # it's called before the actual task runs
	async def before_checkactiv(self) :
		"""stops event from starting before the bot has fully loaded"""
		await self.bot.wait_until_ready()

	@check_invites_task.before_loop
	async def before_checkinvites(self) :
		"""stops event from starting before the bot has fully loaded"""
		await self.bot.wait_until_ready()


async def setup(bot) :
	"""Adds the cog to the bot."""
	await bot.add_cog(Tasks(bot))
