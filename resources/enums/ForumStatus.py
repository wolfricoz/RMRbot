import enum

import discord


class ForumStatus(enum.Enum) :
	APPROVED = "approved"
	NEW = "new"
	BUMP = "bump"

	def __str__(self):
		return self.value

	def tagged(self, thread: discord.Thread) -> bool :
		"""Whether the thread has this status tag; tag names match case-insensitively."""
		return any(tag.name.lower() == self.value for tag in thread.applied_tags)
