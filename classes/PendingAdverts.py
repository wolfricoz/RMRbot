"""The list of adverts waiting for staff approval, per automod forum. Each advert is labelled New (a fresh post) or
Bump (bumped with changes, back in review). Every place the list is shown uses the same message (PendingAdverts.message):

* the daily list in the `pendingapproval` channel (ForumTasks);
* the DMs /forum pendingadverts sends;
* the pending board: one message per forum in the channel set as `pendingboard` (/config channels), edited to the
  current list. Its message ids are kept in the config (PENDINGBOARD-<forum id>), so it carries on after a restart.

In the pendingapproval channel and the DMs, the lines about adverts that are no longer pending are crossed out:
approved (with the approver, when the bot saw who it was) or removed. Only the last LOG_HISTORY messages in the channel
are checked, and DMs only for DM_LIFETIME; the DMs are tracked in memory, so after a restart older DMs stop updating.
The bot posting in the pendingapproval channel also triggers an update, so a line that is out of date by the time it is
posted (the daily list goes through the queue) is crossed out too. Approvers and removals are remembered in memory, so
after a restart lines are crossed out without the approver, and removals from before the restart aren't crossed out.

Updates are batched per guild, so a burst of approvals edits each message once. Ported from mousebot."""
import asyncio
import logging
import re
from datetime import datetime, timedelta

import discord
from discord.ext import commands

from databases.transactions.ConfigData import ConfigData
from databases.transactions.ConfigTransactions import ConfigTransactions
from resources.enums.ForumStatus import ForumStatus

# Seconds to wait after a change before editing, so changes close together become one edit.
DEBOUNCE = 10
# How long a /forum pendingadverts DM keeps getting its lines crossed out.
DM_LIFETIME = timedelta(hours=24)
# How many of the latest messages in the pendingapproval channel get their lines crossed out.
LOG_HISTORY = 200
# Messages are limited to 2000 characters; the bot sends at most 1800 per message, leaving room for the markers.
MESSAGE_LIMIT = 2000
# How long approvers and removed adverts are remembered for crossing out.
MEMORY = timedelta(days=7)
# The advert a log line is about: its link (thread.jump_url) or its mention (<#id>).
THREAD_REFERENCE = re.compile(r"discord\.com/channels/\d+/(\d+)|<#(\d+)>")


class PendingAdverts :
	"""Builds the pending adverts list and keeps every copy of it current."""

	# guild id -> {DM channel id: (DM channel, last sent at)}: the DMs /forum pendingadverts sent.
	_dms: dict[int, dict[int, tuple[discord.abc.Messageable, datetime]]] = {}
	# guild id -> the scheduled update. Changes while it waits or runs are picked up by it, never by a second one, so
	# two updates can't both post a board message.
	_timers: dict[int, asyncio.Task] = {}
	# Guilds with changes the running update may have missed.
	_dirty: set[int] = set()
	# thread id -> (approver id, approved at): who approved the advert, for the crossed out lines.
	_approvers: dict[int, tuple[int, datetime]] = {}
	# thread id -> removed at: adverts whose thread was deleted.
	_removed: dict[int, datetime] = {}

	@staticmethod
	def _remember(store: dict, thread_id: int, value) :
		"""Stores value for the thread and forgets entries older than MEMORY. Values are tuples ending in, or are, the
		time they were stored."""
		now = discord.utils.utcnow()
		for key in [key for key, stored in store.items()
		            if now - (stored[-1] if isinstance(stored, tuple) else stored) > MEMORY] :
			del store[key]
		store[thread_id] = value

	@staticmethod
	def note_approval(thread_id: int, approver_id: int) :
		"""Remembers who approved the advert, so its pending lines are crossed out with their name."""
		PendingAdverts._remember(PendingAdverts._approvers, thread_id, (approver_id, discord.utils.utcnow()))

	@staticmethod
	def is_log_message(bot: commands.Bot, message: discord.Message) -> bool :
		"""Whether the bot posted the message in the guild's pendingapproval channel."""
		if message.guild is None or bot.user is None or message.author.id != bot.user.id :
			return False
		try :
			channel_id = ConfigData().get_key_or_none(message.guild.id, "PENDINGAPPROVAL")
		except KeyError :
			return False
		return channel_id is not None and int(channel_id) == message.channel.id

	@staticmethod
	def note_removed(thread_id: int) :
		"""Remembers that the advert's thread was deleted, so its pending lines are crossed out as removed."""
		PendingAdverts._remember(PendingAdverts._removed, thread_id, discord.utils.utcnow())

	@staticmethod
	def forums(bot: commands.Bot, guild: discord.Guild) -> list[discord.ForumChannel] :
		"""The guild's automod forums (/config forums)."""
		try :
			forum_ids = ConfigData().get_key(guild.id, "FORUM")
		except Exception :
			# Config not loaded (yet) for this guild.
			return []
		return [forum for forum in (bot.get_channel(forum_id) for forum_id in forum_ids)
		        if isinstance(forum, discord.ForumChannel)]

	@staticmethod
	def pending(forum: discord.ForumChannel) -> list[discord.Thread] :
		"""The forum's open adverts without the approved tag."""
		return [thread for thread in forum.threads
		        if ForumStatus.APPROVED.value not in [tag.name.lower() for tag in thread.applied_tags]]

	@staticmethod
	def kind(thread: discord.Thread) -> str :
		"""Bump when the advert is back in review after a bump, New otherwise (a fresh post awaiting its first review)."""
		if ForumStatus.BUMP.value in [tag.name.lower() for tag in thread.applied_tags] :
			return "Bump"
		return "New"

	@staticmethod
	def line(thread: discord.Thread) -> str :
		"""One pending advert as a list entry. Uses owner_id: the author may not be cached."""
		return f"- **{PendingAdverts.kind(thread)}** {thread.jump_url} by <@{thread.owner_id}>"

	@staticmethod
	def message(forum: discord.ForumChannel) -> str :
		"""The forum's pending adverts as one message, as posted in the pendingapproval channel and DMed."""
		lines = [PendingAdverts.line(thread) for thread in PendingAdverts.pending(forum)]
		if not lines :
			return f"{forum.name} is up to date! All adverts are checked and approved! Good job everyone!"
		posts = "\n".join(lines)
		return f"{forum.name} has {len(lines)} pending adverts:\n {posts}"

	@staticmethod
	def track_dm(guild_id: int, channel: discord.abc.Messageable) :
		"""Crosses out the lines of the pending list just DMed in channel from now on, like in the pendingapproval
		channel."""
		PendingAdverts._dms.setdefault(guild_id, {})[channel.id] = (channel, discord.utils.utcnow())

	@staticmethod
	def refresh(bot: commands.Bot, guild: discord.Guild | None) :
		"""Schedules an update of the guild's pending lists in DEBOUNCE seconds, unless one is on its way."""
		if guild is None :
			return
		PendingAdverts._dirty.add(guild.id)
		timer = PendingAdverts._timers.get(guild.id)
		if timer is not None and not timer.done() :
			return
		PendingAdverts._timers[guild.id] = asyncio.create_task(PendingAdverts._refresh_later(bot, guild))

	@staticmethod
	async def _refresh_later(bot: commands.Bot, guild: discord.Guild) :
		# Runs again when something changed during the update.
		while guild.id in PendingAdverts._dirty :
			await asyncio.sleep(DEBOUNCE)
			PendingAdverts._dirty.discard(guild.id)
			try :
				await PendingAdverts.update(bot, guild)
			except Exception as e :
				logging.error(f"Failed to update the pending adverts list in {guild.name}: {e}", exc_info=True)

	@staticmethod
	async def update(bot: commands.Bot, guild: discord.Guild) :
		"""Edits the guild's pending board to the current pending adverts, and crosses out the lines about adverts that
		are no longer pending in the pendingapproval channel and the tracked DMs."""
		await PendingAdverts._update_board(bot, guild)
		await PendingAdverts._update_log(bot, guild)
		await PendingAdverts._update_dms(bot, guild)

	@staticmethod
	async def _update_log(bot: commands.Bot, guild: discord.Guild) :
		try :
			channel_id = ConfigData().get_key_or_none(guild.id, "PENDINGAPPROVAL")
		except KeyError :
			return
		channel = bot.get_channel(int(channel_id)) if channel_id else None
		if not isinstance(channel, discord.TextChannel | discord.Thread) :
			return
		await PendingAdverts._cross_out_channel(bot, guild, channel)

	@staticmethod
	async def _update_dms(bot: commands.Bot, guild: discord.Guild) :
		cutoff = discord.utils.utcnow() - DM_LIFETIME
		dms = PendingAdverts._dms.get(guild.id, {})
		for channel_id, (channel, sent_at) in list(dms.items()) :
			if sent_at < cutoff :
				del dms[channel_id]
				continue
			await PendingAdverts._cross_out_channel(bot, guild, channel, after=cutoff)

	@staticmethod
	async def _cross_out_channel(bot: commands.Bot, guild: discord.Guild, channel: discord.abc.Messageable,
	                             after: datetime | None = None) :
		"""Crosses out the lines about adverts that are no longer pending in the bot's latest messages in channel."""
		try :
			messages = [message async for message in channel.history(limit=LOG_HISTORY, after=after)
			            if message.author.id == bot.user.id]
		except discord.HTTPException as e :
			logging.warning(f"Failed to read the pending adverts in {channel} for {guild.name}: {e}")
			return
		for message in messages :
			content = PendingAdverts.cross_out(guild, message.content, message.created_at)
			if content is None :
				continue
			try :
				await message.edit(content=content, allowed_mentions=discord.AllowedMentions.none())
			except discord.HTTPException as e :
				logging.warning(f"Failed to cross out pending adverts in message {message.id} in {guild.name}: {e}")

	@staticmethod
	def status(guild: discord.Guild, thread_id: int) -> str | None :
		"""approved or removed when the advert is no longer pending, None while it is (or the bot can't tell)."""
		thread = guild.get_thread(thread_id)
		if thread is not None :
			approved = ForumStatus.APPROVED.value in [tag.name.lower() for tag in thread.applied_tags]
			return "approved" if approved else None
		# Archived threads aren't cached either, so only a deletion the bot saw counts as removed.
		return "removed" if thread_id in PendingAdverts._removed else None

	@staticmethod
	def cross_out(guild: discord.Guild, content: str, posted_at: datetime) -> str | None :
		"""The message with the lines about adverts that are no longer pending crossed out, or None if nothing
		changes. A line is crossed out once: an advert that is bumped again gets a new line."""
		lines = content.split("\n")
		detailed = [PendingAdverts._cross_out_line(guild, line, posted_at, True) for line in lines]
		if detailed == lines :
			return None
		result = "\n".join(detailed)
		if len(result) <= MESSAGE_LIMIT :
			return result
		# Too long with the approvers: icons only, for as many lines as fit. The rest wait for room that won't come,
		# which is rare: the bot sends at most 1800 characters per message.
		length = len(content)
		changed = False
		for index, line in enumerate(lines) :
			new = PendingAdverts._cross_out_line(guild, line, posted_at, False)
			if new == line or length + len(new) - len(line) > MESSAGE_LIMIT :
				continue
			lines[index] = new
			length += len(new) - len(line)
			changed = True
		return "\n".join(lines) if changed else None

	@staticmethod
	def _cross_out_line(guild: discord.Guild, line: str, posted_at: datetime, detailed: bool) -> str :
		# The daily list's lines are list items: the strikethrough goes after the "- ", or the list breaks. Its first
		# item starts with a space.
		indent = line[: len(line) - len(line.lstrip())]
		bullet = indent + "- " if line.lstrip().startswith("- ") else indent
		text = line[len(bullet) :]
		reference = THREAD_REFERENCE.search(text)
		if reference is None or text.startswith("~~") :
			return line
		thread_id = int(reference.group(1) or reference.group(2))
		status = PendingAdverts.status(guild, thread_id)
		if status is None :
			return line
		icon = "✅" if status == "approved" else "🗑️"
		if not detailed :
			return f"{bullet}~~{text}~~ {icon}"
		marker = f"{icon} {status}"
		approver = PendingAdverts._approvers.get(thread_id)
		# Only an approval made after the line was posted is this line's approval.
		if status == "approved" and approver is not None and approver[1] > posted_at :
			marker += f" by <@{approver[0]}>"
		return f"{bullet}~~{text}~~ {marker}"

	@staticmethod
	def _board_text(forum: discord.ForumChannel) -> str :
		"""PendingAdverts.message, cut at a line to fit in one message."""
		text = PendingAdverts.message(forum)
		if len(text) <= MESSAGE_LIMIT :
			return text
		shown = text[: MESSAGE_LIMIT - 30].rsplit("\n", 1)[0]
		return f"{shown}\n...and {text.count(chr(10)) - shown.count(chr(10))} more"

	@staticmethod
	async def _update_board(bot: commands.Bot, guild: discord.Guild) :
		try :
			channel_id = ConfigData().get_key_or_none(guild.id, "PENDINGBOARD")
		except KeyError :
			return
		channel = bot.get_channel(int(channel_id)) if channel_id else None
		if not isinstance(channel, discord.TextChannel | discord.Thread) :
			return
		for forum in PendingAdverts.forums(bot, guild) :
			text = PendingAdverts._board_text(forum)
			key = f"PENDINGBOARD-{forum.id}"
			message_id = ConfigData().get_key_or_none(guild.id, key)
			if message_id is not None :
				try :
					# embed=None clears the embed older board messages had.
					await channel.get_partial_message(int(message_id)).edit(
						content=text, embed=None, allowed_mentions=discord.AllowedMentions.none())
					continue
				except discord.NotFound :
					# Removed: posts a new one below.
					pass
				except discord.HTTPException as e :
					logging.warning(f"Failed to edit the pending board for forum {forum.id} in {guild.name}: {e}")
					continue
			try :
				message = await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
			except discord.HTTPException as e :
				logging.warning(f"Failed to post the pending board for forum {forum.id} in {guild.name}: {e}")
				continue
			# The config table's key includes an autoincrement id, so overwrite=True would add a second row instead
			# of replacing the old message id: remove it first.
			ConfigTransactions().config_unique_remove(guild.id, key)
			ConfigTransactions().config_unique_add(guild.id, key, message.id, overwrite=True)
