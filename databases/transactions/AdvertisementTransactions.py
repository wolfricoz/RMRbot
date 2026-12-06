"""Index of the adverts posted in the server. An advert is sent to the website when it has consent, is approved and is
not deleted."""
from datetime import datetime, timezone

from sqlalchemy import or_
from sqlalchemy.sql import Select

from databases.current import AdvertisementHolds, Advertisements
from databases.transactions.DatabaseTransactions import DatabaseTransactions
from databases.transactions.UserTransactions import UserTransactions


class AdvertisementTransactions(DatabaseTransactions):
    """Index of the adverts posted in the server."""

    def add(self, message_id: int, thread_id: int, forum_id: int, user_id: int):
        # user_id is a foreign key to users.uid, so the user has to exist first.
        UserTransactions().add_user_empty(user_id)
        with self.createsession() as session:
            session.merge(Advertisements(id=message_id, thread_id=thread_id, forum_id=forum_id, user_id=user_id))
            self.commit(session)
        return True

    def get(self, message_id: int):
        with self.createsession() as session:
            return session.get(Advertisements, message_id)

    def get_by_thread(self, thread_id: int):
        with self.createsession() as session:
            return session.scalars(Select(Advertisements).where(Advertisements.thread_id == thread_id)).all()

    def get_by_user(self, user_id: int, include_deleted=False):
        query = Select(Advertisements).where(Advertisements.user_id == user_id)
        if not include_deleted:
            query = query.where(Advertisements.deleted.is_(None))
        with self.createsession() as session:
            return session.scalars(query).all()

    def get_unpublished(self):
        """Adverts with consent that haven't been received by the website yet, unless they're held back until later."""
        with self.createsession() as session:
            return session.scalars(Select(Advertisements).outerjoin(
                    AdvertisementHolds, AdvertisementHolds.advert_id == Advertisements.id,
            ).where(
                    Advertisements.consent_at.is_not(None),
                    Advertisements.deleted.is_(None),
                    Advertisements.published_at.is_(None),
                    or_(AdvertisementHolds.retry_at.is_(None), AdvertisementHolds.retry_at <= datetime.now(tz=timezone.utc)),
            )).all()

    def get_ids(self) -> set[int]:
        """The message ids of every advert the bot has a record of, deleted ones included."""
        with self.createsession() as session:
            return set(session.scalars(Select(Advertisements.id)).all())

    def get_by_forums(self, forum_ids: list[int]):
        """Every advert in these forums, deleted ones included (for statistics)."""
        if not forum_ids:
            return []
        with self.createsession() as session:
            return session.scalars(Select(Advertisements).where(Advertisements.forum_id.in_(forum_ids))).all()

    def get_active(self):
        """Adverts that aren't deleted."""
        with self.createsession() as session:
            return session.scalars(Select(Advertisements).where(Advertisements.deleted.is_(None))).all()

    def set_consent(self, message_id: int, consent: bool):
        return self._update(message_id, consent_at=datetime.now(tz=timezone.utc) if consent else None)

    def set_approved(self, message_id: int, approved: bool):
        return self._update(message_id, approved=approved)

    def set_published(self, message_id: int, published: bool = True, url: str | None = None):
        """Marks the advert as received by the website, with its page url; unpublishing clears both."""
        if published:
            self.clear_hold(message_id)
        return self._update(
                message_id,
                published_at=datetime.now(tz=timezone.utc) if published else None,
                url=url if published else None,
        )

    def set_hold(self, message_id: int, reason: str, retry_at: datetime | None = None) -> bool:
        """Stores why the advert isn't on the website and when to try again. Returns whether the reason is new, so the
        author is told once."""
        with self.createsession() as session:
            hold = session.get(AdvertisementHolds, message_id)
            is_new = hold is None or hold.reason != reason
            session.merge(AdvertisementHolds(advert_id=message_id, reason=reason, retry_at=retry_at))
            self.commit(session)
        return is_new

    def clear_hold(self, message_id: int):
        with self.createsession() as session:
            hold = session.get(AdvertisementHolds, message_id)
            if hold is not None:
                session.delete(hold)
                self.commit(session)

    def set_deleted(self, message_id: int, deleted: bool = True):
        return self._update(message_id, deleted=datetime.now(tz=timezone.utc) if deleted else None)

    def _update(self, message_id: int, **values):
        with self.createsession() as session:
            advert = session.get(Advertisements, message_id)
            if advert is None:
                return False
            for key, value in values.items():
                setattr(advert, key, value)
            self.commit(session)
        return True
