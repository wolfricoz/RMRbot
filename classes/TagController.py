"""In this file all ForumTag related functions will be stored, this includes the creation of tags, the deletion of tags, the editing of tags, and the checking of tags. This file will also contain the TagController class which will be used to create new tag types."""
import logging
import re

import discord
from discord import ForumChannel, ForumTag, Message, Thread

from resources.enums.ForumStatus import ForumStatus


class TagController() :
	"""This class is used to handle the tags for the forums."""
	status_tags = {
		"new"      : ForumStatus.NEW,
		"approved" : ForumStatus.APPROVED,
		"bump"     : ForumStatus.BUMP
	}

	# WARNING: You can only apply tags once in the same function, otherwise it'll overwrite the previous tag.

	# New workflow: Initialize class > add tags > commit.

	def __init__(self, forum: discord.ForumChannel, thread: discord.Thread) :
		self.thread = thread
		self.status = ""
		self.tags = [tag.name.lower() for tag in thread.applied_tags if
		                     tag.name.lower() not in self.status_tags.keys()]
		self.forum = forum

	async def set_status(self, status: str) :
		"""This function is used to set the status of the thread."""
		self.status = self.status_tags.get(status.lower(), ForumStatus.NEW)
		if len(self.tags) > 4:
			self.tags[0] = status.lower()
			return
		self.tags.append(status.lower())
		logging.info(f"[TagController] Status set to '{self.status}' for thread '{self.thread.name}'")

	async def add_tags(self, tags: str | list['str']) :
		if isinstance(tags, str) :
			if len(self.tags) >= 4 :
				logging.info("Can't add more than 4 tags to the thread.")
				return
			self.tags.append(tags.lower())
			# A single tag name is fully handled above. Without this return we fall through into
			# the loop below, which iterates the string's CHARACTERS and appends them as bogus
			# one-letter tags - burning the 4-tag budget and letting set_status() overwrite a real
			# tag once the inflated count trips its cap check.
			return
		for tag in tags :
			if len(self.tags) >= 4 :
				logging.info("Can't add more than 4 tags to the thread.")
				return
			if tag.lower() in self.tags :
				continue
			self.tags.append(tag.lower())

	async def remove_tags(self, tags: str | list['str']) :
		# A single tag name arrives as a str and must be wrapped before we iterate it: looping over
		# a bare string yields its characters, so removing "pending" used to build the set
		# {d,e,g,i,n,p} and silently delete any tag whose whole name was one of those letters.
		# Wrapping also routes the str case through .lower() below, so remove_tags("Pending") now
		# matches the lowercased names stored in __init__ instead of quietly removing nothing.
		if isinstance(tags, str) :
			tags = [tags]
		removing = {tag.lower() for tag in tags}
		missing = removing - set(self.tags)
		if missing :
			logging.info(
				f"[TagController] Tried to remove non-existent tag(s) '{', '.join(sorted(missing))}' from added_tags for thread '{self.thread.name}'")
		# Filter instead of a set difference so the surviving tags keep their order: set iteration
		# order varies between runs, and both set_status() and commit_tags() index/slice this list.
		self.tags = [tag for tag in self.tags if tag not in removing]
		logging.info(
			f"[TagController] Removed tags request={tags} | resulting added_tags={self.tags} for thread '{self.thread.name}'")

	async def commit_tags(self) :
		"""Applies the tags to the thread."""
		# self.calculate_finalized_tags()
		await self.thread.edit(applied_tags=self.get_tags(self.tags[:5]))
		logging.info(f"[TagController] Tags applied to thread '{self.thread.name }'")
		return self.tags

	# Support functions


	def get_tags(self, tags) -> list[ForumTag] :
		"""This function is used to find the status tags in the forum."""
		found_tags = []
		for a in self.forum.available_tags :
			if a.name.lower() in tags :
				found_tags.append(a)
				logging.info(f"[TagController] Found tag {a.name} in forum '{self.forum.name}'")
		logging.info(
			f"[TagController] get_tags resolved={[t.name for t in found_tags]} from query={tags} for thread '{self.thread.name}'")
		return found_tags

	async def find_tags_in_content(self, thread: Thread, forum: ForumChannel, message: Message) :
		skip = ['New', 'Approved', 'Bump']
		matched = []
		count = len(thread.applied_tags)
		for r in forum.available_tags :
			limitreg = re.compile(fr"(limit.*?{r}|no.*?{r}|dont.*?{r}|don\'t.*?{r})", flags=re.I)
			limitmatch = limitreg.search(message.content)
			if limitmatch :
				continue
			if r.name in skip :
				pass
			if count >= 4 :
				break
			tagreg = re.compile(rf"{r.name}", flags=re.I)
			match = tagreg.search(message.content)
			matcht = tagreg.search(thread.name)
			if match :
				matched.append(r)
				count += 1
			if matcht :
				matched.append(r)
				count += 1
		return matched
