"""Handles all forum related actions; such as automod and warnings."""
import asyncio
import logging
import re
import typing
from collections import Counter
from datetime import datetime, timedelta

import discord
import pytz
from discord import app_commands
from discord.app_commands import Choice
from discord.ext import commands
# TODO: dead code - unused import
from sqlalchemy.sql.functions import now

import classes.permissions as permissions
from classes.Advert import Advert
from classes.AdvertReview import AdvertReview
from classes.PendingAdverts import PendingAdverts
from classes import PurgeSchedule
from classes.ForumPurge import ForumPurge, MANUAL_REMINDER, check_purge_dates
from classes.Support.LogTo import automod_log
from classes.Support.discord_tools import send_message, send_response
from classes.TagController import TagController
from classes.automod import AutoMod
from databases.transactions.ApprovalTransactions import ApprovalTransactions
from databases.transactions.ConfigData import ConfigData
from databases.transactions.PurgeTransactions import PurgeTransactions
from classes.moduser import ModUser
from classes.queue import queue
from classes.searchbans import add_search_ban, warning_count_check
from resources.enums.ForumStatus import ForumStatus
from views.buttons.InterestReport import InterestReport
from views.buttons.confirmButtons import confirmAction
from views.modals.custom import Custom
from views.paginations.paginate import paginate
from classes.Website.Advert import Advert as WebsiteAdvert


class Forum(commands.GroupCog, name="forum") :

	def __init__(self, bot: commands.Bot) :
		self.bot = bot
		# Persistent, so the report buttons on older messages keep working after a restart. The interest button is
		# part of PostOptions, which main.py registers.
		self.bot.add_dynamic_items(InterestReport)

	async def cog_load(self) :
		# Kept, so the task isn't garbage collected before it runs.
		self._pending_start = asyncio.create_task(self._refresh_pending_on_start())

	async def _refresh_pending_on_start(self) :
		"""Brings the pending boards up to date with changes made while the bot was offline."""
		await self.bot.wait_until_ready()
		for guild in self.bot.guilds :
			PendingAdverts.refresh(self.bot, guild)

	@commands.Cog.listener()
	async def on_thread_create(self, thread: discord.Thread) :
		"""Initiates automod to check the thread"""
		# gets the config
		forums = AutoMod.config(guildid=thread.guild.id)
		bot = self.bot
		forum_channel = bot.get_channel(thread.parent_id)

		if forum_channel.id not in forums :
			return

		# Checks if there is space for new tags
		msg: discord.Message = await AutoMod.get_message(thread)
		if msg is None :
			queue().add(automod_log(bot, thread.guild.id,
			                        f"Message not found in {thread.name} posted by {thread.owner.mention}", "automodlog"),
			            priority=0)
			queue().add(AutoMod.reminder(thread, thread.guild.id))
			return
		title_status = await AutoMod.check_title(msg, thread)
		if title_status is False:
			queue().add(automod_log(bot, thread.guild.id,
			                        f"`pairing format not found in title {thread.name}` posted by {thread.owner.mention} and has been removed",
			                        "automodlog"),
			            priority=0)
			return

		header_status = await AutoMod.check_header(msg, thread)
		duplicate_status = await AutoMod.duplicate(thread=thread, bot=bot, originalmsg=msg)
		if header_status and isinstance(header_status, bool) :
			queue().add(automod_log(bot, thread.guild.id,
			                        f"Header not found in `{thread.name}` posted by {thread.owner.mention} and has been removed",
			                        "automodlog"),
			            priority=0)
			return
		if header_status and isinstance(header_status, int) :
			mod_channel = bot.get_channel(ConfigData().get_key_int(thread.guild.id, 'advertmod'))

			queue().add(send_message(mod_channel,
			                         f"{thread.owner.mention} posted an advert with the the character age **{header_status}** in {thread.jump_url}.", ),
			            priority=0)
		if duplicate_status :
			queue().add(automod_log(bot, thread.guild.id,
			                        f"{thread.name} is a duplicate of {duplicate_status.channel.mention} ", "automodlog"),
			            priority=0)
			return
		queue().add(AutoMod.reminder(thread, thread.guild.id))
		# Applies the status tag 'new' to the thread
		queue().add(AutoMod.info(thread))
		queue().add(AutoMod.add_relevant_tags(forum_channel, thread, msg))
		queue().add(automod_log(bot, thread.guild.id,
		                        f"{thread.jump_url} successfully checked by automod and awaiting review by staff",
		                        "pendingapproval", "Success"),
		            priority=0)
		# Creates the advert's record and asks the author whether it may go on the website.
		queue().add(WebsiteAdvert(msg).run())
	# await ForumAutoMod.age(msg, botmsg)

	@commands.Cog.listener('on_thread_create')
	async def on_profile_create(self, thread: discord.Thread) :
		tagcontroller = TagController(thread.parent, thread)
		try :
			key = ConfigData().get_key_int(thread.guild.id, "rpprofiles")
		except KeyError :
			logging.warning(f"No rpprofiles channel set for {thread.guild.name}")
			return
		rpprofiles = thread.guild.get_channel(key)
		if rpprofiles is None or rpprofiles.type != discord.ChannelType.forum or thread.parent_id != rpprofiles.id :
			return
		items = [
			r"\*?\*?Name:?\*?\*?:?(?:.*)",
			r"\*?\*?Pronouns:?\*?\*?:?(?:.*)",
			r"\*?\*?Timezone:?\*?\*?:?(?:.*)",
			r"\*?\*?Availability:?\*?\*?:?(?:.*)",
			r"\*?\*?Preferred Genres:?\*?\*?:?(?:(?:\n\*? .*)*)",
			r"\*?\*?Preferred Character Gender Pairings:?\*?\*?:?(?:.*)",
			r"\*?\*?Preferred Writer Gender:?\*?\*?:?(?:.*)",
			r"\*?\*?Preferred Point of View:?\*?\*?:?(?:.*)",
			r"\*?\*?Average writing length:?\*?\*?:?(?:.*)",
			r"\*?\*?NSFW or SFW\??\*?\*?:?(?:.*)"
		]
		ages = [
			r"\*?\*?Preferred Character Age:?\*?\*?:?\s*(\d+).{,3}?\n",
			r"\*?\*?Preferred Writer Age:?\*?\*?:?\s*(\d+).{,3}?\n",
		]
		items += ages
		text = await thread.fetch_message(thread.id)
		modchannel = self.bot.get_channel(ConfigData().get_key_int(thread.guild.id, "advertmod"))
		# TODO: dead code - forum is never used
		forum = self.bot.get_channel(thread.parent_id)
		for item in items :
			match = re.search(item, text.content, re.I)
			if match is None :
				queue().add(automod_log(self.bot, thread.guild.id,
				                        f"{thread.owner.mention} Failed to follow the profile template in {thread.name}. it failed at {item}",
				                        "automodlog"), priority=0)
				queue().add(Advert.send_advert_to_user(thread, text, "Your advert:", "no"))
				queue().add(thread.delete())
				return
		character_age = int(re.search(ages[0], text.content, re.DOTALL | re.I).group(1))
		writer_age = int(re.search(ages[1], text.content, re.DOTALL | re.I).group(1))
		if character_age < 18 or writer_age < 18 :
			await modchannel.send(
				f"{thread.owner.mention} has posted an profile with underaged ages in {thread.mention}."
				f"\nPreferred Character Age: {character_age}\nPreferred Writer Age: {writer_age}")
			await tagcontroller.add_tags('waiting')
			await tagcontroller.commit_tags()
			return
		await tagcontroller.remove_tags('waiting')
		await tagcontroller.set_status(ForumStatus.APPROVED.value)
		await tagcontroller.commit_tags()

	@commands.Cog.listener()
	async def on_message(self, message) :
		"""Checks if user wants to bump"""
		if message.author.bot :
			return
		if message.channel.type is discord.ChannelType.text :
			return
		if message.channel.type is discord.ChannelType.private :
			logging.info(f"Private message from {message.author}:\n{message.content}")
			return
		forums = AutoMod.config(guildid=message.guild.id)
		dobreg = re.compile(r"bump|bumping", flags=re.IGNORECASE)
		match = dobreg.search(message.content)
		try :
			thread: discord.Thread = message.guild.get_thread(message.channel.id)
			forum: discord.ForumChannel = self.bot.get_channel(thread.parent_id)
		except Exception as e :
			print(e)
			return
		if message.channel.type != discord.ChannelType.public_thread or forum.id not in forums :
			return
		if message.id == message.channel.id :
			return
		# Staff can mention bumping (e.g. to remind the author to use the bump command) without it being removed.
		if match and not permissions.check_staff(message.author) :
			remind = await message.channel.send(
				f"Please use the bump command instead of bumping manually. You can do this by typing `/forum bump`. "
				f"This message will be removed in 60 seconds so you can bump!")
			await asyncio.sleep(60)
			try :
				await message.delete()
			except discord.NotFound :
				pass
			await remind.delete()

	# Could be replaced with on_raw_message_delete, however currently we have a task running to delete the threads
	# without message doing the same effectively. Potentially useful to remember for future.
	@commands.Cog.listener("on_message_delete")
	async def on_message_delete(self, message: discord.Message) :
		"""Removes the thread if the main message is removed."""
		logging.debug("on_message_delete: started")
		if message.channel.type != discord.ChannelType.public_thread :
			logging.debug("on_message_delete: not a thread")
			return
		forums = AutoMod.config(message.guild.id)
		forum: discord.ForumChannel = self.bot.get_channel(message.channel.parent_id)
		if message.author == self.bot :
			logging.debug("on_message_delete: bot message")
			return
		if forum.id not in forums :
			logging.debug("on_message_delete: forum not found")
			return
		if message.id != message.channel.id :
			logging.debug("on_message_delete: not main message")
			return
		mod_channel_id = ConfigData().get_key_int(message.guild.id, 'removallog')
		mod_channel = self.bot.get_channel(mod_channel_id)
		await mod_channel.send(
			f"{message.author.mention} removed main post from {message.channel.mention}, "
			f"formerly known as `{message.channel}`. Message content:")
		count = 0
		while count < len(message.content) :
			await mod_channel.send(message.content[count :count + 1500])
			count += 1500
		# Website.on_raw_thread_delete marks the advert deleted and removes it from the website.
		await message.channel.delete()
		logging.debug("on_message_delete: finished")

	# Raw: also fires for adverts that aren't in the bot's cache (e.g. posted before the last restart).
	@commands.Cog.listener("on_raw_message_edit")
	async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) :
		"""Keeps a diff against the last approved version in an edited advert's thread, for moderators to check when
		it is bumped. The website gets the new version once a moderator approves it (see AdvertReview.approved)."""
		# An advert is the opening message of a forum thread, whose id is the thread's id.
		if payload.guild_id is None or payload.message_id != payload.channel_id :
			return
		if payload.message.author.bot :
			return
		guild = self.bot.get_guild(payload.guild_id)
		thread = guild.get_thread(payload.channel_id) if guild else None
		if thread is None or thread.parent_id not in AutoMod.config(guild.id) :
			return
		await AdvertReview.edited(thread, payload.message.content)

	# Commands start here
	# noinspection PyUnresolvedReferences
	@app_commands.command(name="bump", description="Bumps your post!")
	async def bump(self, interaction: discord.Interaction) :
		"""Allows you to bump your advert every 72 hours."""
		forums = AutoMod.config(interaction.guild.id)
		thread: discord.Thread = interaction.guild.get_thread(interaction.channel.id)
		forum: discord.ForumChannel = self.bot.get_channel(thread.parent_id)
		if forum.id not in forums :
			await interaction.response.send_message("Forum not found")
			return
		await interaction.response.defer(ephemeral=True)
		queue().add(AutoMod.bump(self.bot, interaction), 2)

	@app_commands.command(name="close", description="Removes your post from the forum and sends you a copy.")
	async def close(self, interaction: discord.Interaction) :
		"""Closes the advert and sends the advert to your dms"""
		await interaction.response.defer(ephemeral=True)
		await AutoMod.close_thread(interaction)

	async def search_commands_autocompletion(self, interaction: discord.Interaction, current: str) -> typing.List[
		app_commands.Choice[str]] :
		"""generates the options for autocomplete."""
		data = []
		search_commands = ConfigData().get_key(interaction.guild.id, "SEARCH")
		data.append(app_commands.Choice(name="custom", value="custom"))
		for x in search_commands :
			if current.lower() in x.lower() :
				data.append(app_commands.Choice(name=x.lower(), value=x))
		return data

	# /forum warn here.
	@app_commands.command()
	@permissions.check_app_roles()
	@app_commands.autocomplete(warning_type=search_commands_autocompletion)
	@app_commands.choices(warn=[Choice(name=x, value=x) for x in ['Yes', 'No']])
	async def warn(self, interaction: discord.Interaction, warning_type: str, thread_message: str = None,
	               warn: Choice[str] = "Yes") -> None :
		"""Warns the user and removes the advert; logs the warning in database."""
		if type(warn) is Choice :
			warn = warn.value
		warnings: dict = ConfigData().get_key(interaction.guild.id, "SEARCH")
		reason = warnings.get(warning_type.upper())
		if reason is None and warning_type.upper() != "CUSTOM" :
			await interaction.response.send_message("Please select a valid warning type.")
			return
		if interaction.channel.type != discord.ChannelType.public_thread and thread_message is None :
			await interaction.response.send_message("Please use the command in a thread, or fill in a message link.")
			return
		thread_message, thread_channel = await Advert.get_message(thread_message, interaction)
		bot = self.bot
		if warning_type.upper() == "CUSTOM" :
			await interaction.response.send_modal(
				Custom(bot=bot, thread=thread_message, thread_channel=thread_channel, warn=warn))
			return
		await interaction.response.defer(ephemeral=True)
		lc = ConfigData().get_key_int(interaction.guild.id, "ADVERTLOG")
		mc = ConfigData().get_key_int(interaction.guild.id, "ADVERTMOD")
		loggingchannel = bot.get_channel(lc)
		modchannel = bot.get_channel(mc)
		user = thread_message.author

		# adds warning to database
		warning, active_warnings = await Advert.send_in_channel(interaction, user, thread_channel, reason, warning_type,
		                                                        modchannel,
		                                                        warn)
		try :
			await warning_count_check(interaction, user, interaction.guild, active_warnings)
		except Exception as e :
			logging.error(e, exc_info=True)
		# Logs the advert and sends it to the user.
		await Advert.logadvert(thread_message, loggingchannel)
		reminder = "**__The removed advert: (Please make the required changes before reposting.)__**"

		await Advert.send_advert_to_user(interaction, thread_message, reminder, warning)

		try :
			await interaction.followup.send(f"{thread_message.author.mention} successfully warned")
		except discord.NotFound :
			pass

	@app_commands.command()
	@permissions.check_app_roles()
	async def bans(self, interaction: discord.Interaction) :
		"""View all the search bans in the server."""
		await paginate.create_pagination_table(interaction, "timers", "Search Bans")

	@app_commands.command()
	@permissions.check_app_roles()
	async def history(self, interaction: discord.Interaction, user: discord.Member) :
		"""View the user's past warnings"""
		await paginate.create_pagination_user(interaction, user, "search", "search")

	@app_commands.command()
	@permissions.check_app_roles_admin()
	async def purge(self, interaction: discord.Interaction) :
		"""Purges all threads in the search forums."""
		view = confirmAction()
		await view.send_message(interaction,
		                        f"Are you sure you want to purge **ALL** of adverts in the search channels?")
		await view.wait()
		if view.confirmed is False :
			await interaction.followup.send("Purge cancelled")
			return
		await interaction.followup.send(f"Purge started")

		async def done(purge: ForumPurge) :
			await send_message(interaction.channel, purge.summary())

		amount = await ForumPurge(self.bot, interaction.guild).run(MANUAL_REMINDER, on_complete=done,
		                                                           keep_owner_id=interaction.user.id)
		await interaction.channel.send(f"Purge queued, {amount} adverts to be removed.")

	purgedates = app_commands.Group(name="purgedates", description="The yearly search forum purge dates")

	@purgedates.command(name="add")
	@permissions.check_app_roles_admin()
	async def purgedates_add(self, interaction: discord.Interaction, day: app_commands.Range[int, 1, 31],
	                         month: app_commands.Range[int, 1, 12]) :
		"""Adds a purge date that repeats every year; announced 7 days before."""
		if not PurgeSchedule.is_valid_date(day, month) :
			await send_response(interaction, f"{day}-{month} isn't a date every year.", ephemeral=True)
			return
		date = PurgeSchedule.format_date(day, month)
		if not PurgeTransactions().add(interaction.guild.id, day, month) :
			await send_response(interaction, f"{date} is already a purge date.", ephemeral=True)
			return
		upcoming = PurgeSchedule.next_occurrence(day, month, discord.utils.utcnow())
		await send_response(interaction, f"Added {date}. The next purge on it is "
		                                 f"{PurgeSchedule.discord_time(upcoming, 'F')} "
		                                 f"({PurgeSchedule.discord_time(upcoming, 'R')}).", ephemeral=True)

	@purgedates.command(name="remove")
	@permissions.check_app_roles_admin()
	async def purgedates_remove(self, interaction: discord.Interaction, day: app_commands.Range[int, 1, 31],
	                            month: app_commands.Range[int, 1, 12]) :
		"""Removes a purge date."""
		removed = PurgeTransactions().remove(interaction.guild.id, day, month)
		date = PurgeSchedule.format_date(day, month) if PurgeSchedule.is_valid_date(day, month) else f"{day}-{month}"
		await send_response(interaction, f"Removed {date}." if removed else f"{date} isn't a purge date.",
		                    ephemeral=True)

	@purgedates.command(name="list")
	@permissions.check_app_roles()
	async def purgedates_list(self, interaction: discord.Interaction) :
		"""Shows the purge dates; ✅ marks the most recent completed purge."""
		entries = PurgeTransactions().get_for_guild(interaction.guild.id)
		if not entries :
			await send_response(interaction, "There are no purge dates; add one with /forum purgedates add.",
			                    ephemeral=True)
			return
		now = discord.utils.utcnow()
		upcoming = {entry.id : PurgeSchedule.next_occurrence(entry.day, entry.month, now) for entry in entries}
		soonest = min(upcoming, key=upcoming.get)
		lines = []
		for entry in entries :
			mark = "✅" if entry.checked else "⬜"
			last = (PurgeSchedule.discord_time(PurgeSchedule.as_utc(entry.last_purged_at), "d")
			        if entry.last_purged_at else "never")
			line = (f"{mark} **{PurgeSchedule.format_date(entry.day, entry.month)}**: last run {last}, next "
			        f"{PurgeSchedule.discord_time(upcoming[entry.id], 'R')}")
			if entry.id == soonest :
				line += " ⏭️"
			lines.append(line)
		embed = discord.Embed(title="Search forum purge dates", description="\n".join(lines))
		embed.set_footer(text="✅ most recent purge · ⏭️ next purge · announced 7 days before · purges at midnight US/Eastern")
		await send_response(interaction, None, embed=embed, ephemeral=True)

	@purgedates.command(name="check")
	@permissions.check_app_roles_admin()
	async def purgedates_check(self, interaction: discord.Interaction) :
		"""Runs the hourly purge check now: posts due announcements and starts due purges."""
		await interaction.response.defer(ephemeral=True)
		await check_purge_dates(self.bot, report_missed=True)
		await interaction.followup.send("Purge dates checked; anything it did is logged in the automod log.",
		                                ephemeral=True)

	@app_commands.command(name="count", description="counts all posts in the search forums")
	async def count_posts(self, interaction: discord.Interaction) :
		amount = 0
		forums = ConfigData().get_key(interaction.guild.id, "FORUM")
		for x in forums :
			forum: discord.ForumChannel = self.bot.get_channel(x)
			if isinstance(forum, discord.ForumChannel) is False :
				continue
			for _ in forum.threads :
				amount += 1
			async for _ in forum.archived_threads(limit=None) :
				amount += 1
		await send_response(interaction, f"Total amount of posts: {amount}")

	@app_commands.command(name="searchban", description="ADMIN adcommand: search bans the users")
	@permissions.check_app_roles_admin()
	async def searchban(self, interaction: discord.Interaction, member: discord.Member, days: int) -> None :
		"""Allows admin to add a searchban to a user."""
		await interaction.response.defer(ephemeral=True)
		tz = pytz.timezone("US/Eastern")
		cooldown = datetime.now(tz=tz) + timedelta(days=days)
		hours = days * 24
		reason = f"{interaction.guild.name} **__SEARCH BAN__**: Hello, I'm a staff member from RMR. Due to your frequent refusal to follow our search rules concerning ads, your ad posting privileges have been revoked and you've been given a search ban of {days} day(s). Please use this time to thoroughly review RMR's rules. Continued refusal to follow the server's search rules can result in a permanent search ban.\n\n This search ban expires on:\n {cooldown.strftime('%m/%d/%Y')}"
		await member.send(reason)
		await add_search_ban(member, interaction.guild, reason, hours)
		await ModUser.log_ban(interaction, member, reason, interaction.guild, typeofaction="searchbanned")
		await interaction.followup.send(
			f"{member.mention} has been search banned for {days} day(s)\n\n The bot automatically removes the role.")

	@app_commands.command(name="fillapprovals", description="Stores the current text of approved adverts on their earlier approvals, for edit diffs.")
	@permissions.check_app_roles_admin()
	async def fill_approvals(self, interaction: discord.Interaction) :
		"""One-off backfill: approvals logged before the approved text was kept get the advert's current text, so later
		edits can be diffed. Adverts awaiting review (bump tag) are skipped: their text has unreviewed edits."""
		await interaction.response.defer(ephemeral=True)
		forums = AutoMod.config(interaction.guild.id)
		filled = deleted = pending = missing = 0
		for thread_id in ApprovalTransactions().get_threads_without_content(interaction.guild.id) :
			thread = interaction.guild.get_thread(thread_id)
			if thread is None :
				try :
					thread = await interaction.guild.fetch_channel(thread_id)
				except discord.NotFound :
					# Deleted (older approvals that logged a reply's id end up here too): marked so they aren't retried.
					ApprovalTransactions().fill_content(thread_id, "deleted")
					deleted += 1
					continue
				except discord.HTTPException :
					missing += 1
					continue
			if not isinstance(thread, discord.Thread) or thread.parent_id not in forums :
				missing += 1
				continue
			if "bump" in [tag.name.lower() for tag in thread.applied_tags] :
				pending += 1
				continue
			try :
				message = await thread.fetch_message(thread.id)
			except discord.NotFound :
				# The advert itself was removed.
				ApprovalTransactions().fill_content(thread.id, "deleted")
				deleted += 1
				continue
			except discord.HTTPException :
				missing += 1
				continue
			ApprovalTransactions().fill_content(thread.id, message.content)
			filled += 1
		await interaction.followup.send(
			f"Filled {filled} approval(s) with the advert's current text and marked {deleted} as deleted.\n"
			f"Skipped {pending} awaiting review (they get their text at the next approval) "
			f"and {missing} that couldn't be checked or aren't adverts.",
			ephemeral=True,
		)

	@app_commands.command(name="leaderboard", description="ADMIN: moderators with the most advert approvals")
	@app_commands.guild_only()
	@permissions.check_app_roles_admin()
	async def leaderboard(self, interaction: discord.Interaction, days: int = 30) :
		"""The 10 members of this server with the most approvals in the last days."""
		# Auto-approved bumps are logged with the bot as approver.
		counts = Counter(record.uid for record in ApprovalTransactions().get_by_guild(interaction.guild.id, days)
		                 if record.uid != self.bot.user.id)
		embed = discord.Embed(title=f"Approval Leaderboard of the last {days} days", color=0x00ff00)
		embed.set_footer(text="Top 10 Approvals")
		for uid, total in counts.most_common() :
			if len(embed.fields) >= 10 :
				break
			member = interaction.guild.get_member(uid)
			if member is None :
				continue
			embed.add_field(name=member.name, value=total, inline=False)
		await send_response(interaction, "", embed=embed)

	@app_commands.command(name="pendingadverts", description="checks for pending adverts")
	@app_commands.guild_only()
	@permissions.check_app_roles()
	async def pending_adverts(self, interaction: discord.Interaction):
		"""DMs you the adverts awaiting approval in each automod forum, labelled New or Bump, as in the pendingapproval
		channel. For 24 hours their lines are crossed out as adverts are approved or removed (see PendingAdverts)."""
		await send_response(interaction, f"Checking all channels for pending adverts, please wait...")
		for forum in PendingAdverts.forums(self.bot, interaction.guild) :
			queue().add(self._send_pending_dm(interaction.user, interaction.guild.id, forum))

	@staticmethod
	async def _send_pending_dm(user: discord.User | discord.Member, guild_id: int, forum: discord.ForumChannel) :
		try :
			message = await send_message(user, PendingAdverts.message(forum))
		except discord.HTTPException as e :
			logging.warning(f"Failed to DM {user} the pending adverts of {forum.name}: {e}")
			return
		PendingAdverts.track_dm(guild_id, message.channel)

	@staticmethod
	def _is_automod_forum(guild: discord.Guild | None, forum_id: int | None) -> bool :
		"""Whether forum_id is one of the guild's automod forums; False while the guild's config isn't loaded."""
		if guild is None :
			return False
		try :
			return forum_id in AutoMod.config(guild.id)
		except Exception :
			return False

	@commands.Cog.listener()
	async def on_thread_update(self, before: discord.Thread, after: discord.Thread) :
		"""Updates the pending adverts list when an advert's tags change: approved, bumped, or tagged as new."""
		if before.applied_tags == after.applied_tags or not self._is_automod_forum(after.guild, after.parent_id) :
			return
		PendingAdverts.refresh(self.bot, after.guild)

	@commands.Cog.listener()
	async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) :
		"""Updates the pending adverts list when an advert is removed (warned, closed, purged or by automod)."""
		guild = self.bot.get_guild(payload.guild_id)
		if not self._is_automod_forum(guild, payload.parent_id) :
			return
		PendingAdverts.note_removed(payload.thread_id)
		PendingAdverts.refresh(self.bot, guild)

	@commands.Cog.listener('on_message')
	async def refresh_pending_on_log(self, message: discord.Message) :
		"""Crosses out the lines that were out of date when the bot posted them in the pendingapproval channel: the
		daily pending list goes through the queue, so an advert can be approved before its line is posted."""
		if PendingAdverts.is_log_message(self.bot, message) :
			PendingAdverts.refresh(self.bot, message.guild)

	@app_commands.command(name="copy", description="Copy a forum with all settings!")
	@app_commands.checks.has_permissions(manage_channels=True)
	async def copy(self, interaction: discord.Interaction, forum: discord.ForumChannel, name: str = None) :
		"""Copy a forum with all settings!"""
		await send_response(interaction, "Copying a forum with all settings!", ephemeral=True)
		f = await forum.clone(name=f"{name if name else forum.name}-Copy", category=forum.category)
		[await f.create_tag(name=tag.name, moderated=tag.moderated, emoji=tag.emoji,
		                    reason="Forum copied through forum manager") for tag in forum.available_tags]
		queue().add(f.edit(default_thread_slowmode_delay=forum.default_thread_slowmode_delay,
		             default_auto_archive_duration=forum.default_auto_archive_duration,
		             default_layout=forum.default_layout,
		             default_sort_order=forum.default_sort_order,
		             default_reaction_emoji=forum.default_reaction_emoji), priority=2)
		await send_message(interaction.channel, f"Forum {forum.mention} copied to {f.mention}")

	@app_commands.command(name='stats')
	@app_commands.checks.has_permissions(manage_channels=True)
	async def stats(self, interaction: discord.Interaction, forum: discord.ForumChannel) :
		"""Get stats for a forum"""
		await send_response(interaction, f"Getting stats for {forum.name}", ephemeral=True)
		embed = discord.Embed(title=f"Stats for {forum.name}")
		data = {
			"Threads"  : len(forum.threads),
			"archived" : len([thread for thread in forum.threads if thread.archived]),
			"tags"     : ", ".join([tag.name for tag in forum.available_tags]),
			"layout"   : forum.default_layout,
			"sort mode"     : forum.default_sort_order,
			"slowmode" : forum.default_thread_slowmode_delay,
			"auto archive" : forum.default_auto_archive_duration,
			"reaction" : forum.default_reaction_emoji
		}
		for key, value in data.items() :
			embed.add_field(name=key, value=value, inline=False)
		await send_message(interaction.channel, embed=embed)


async def setup(bot: commands.Bot) :
	"""Adds cog to the bot."""
	await bot.add_cog(Forum(bot))
