
from sqlalchemy.sql import Select

import databases.current as db
from databases.current import Warnings
from databases.transactions.DatabaseTransactions import DatabaseTransactions


class UserTransactions(DatabaseTransactions):

    def add_user_empty(self, userid: int, overwrite=False):
        if self.user_exists(userid) is True and overwrite is False:
            return False
        with self.createsession() as session:
            session.merge(db.Users(uid=userid))
            self.commit(session)
        return True

    def user_exists(self, userid: int):
        with self.createsession() as session:
            exists = session.scalar(Select(db.Users).where(db.Users.uid == userid))
        if exists is None:
            return False
        return True, exists

    # Warning related functions
    def user_add_warning(self, userid: int, reason: str):
        with self.createsession() as session:
            session.add(db.Warnings(uid=userid, reason=reason, type="WARN"))
            self.commit(session)
        return True

    def user_add_watchlist(self, userid: int, reason: str):
        with self.createsession() as session:
            session.add(db.Warnings(uid=userid, reason=reason, type="WATCH"))
            self.commit(session)
        return True

    def user_get_warnings(self, userid: int, type):
        warning_dict = {}
        warning_list = []
        with self.createsession() as session:
            warnings = session.scalars(Select(Warnings).where(Warnings.uid == userid, Warnings.type == type.upper()).order_by(Warnings.uid)).all()
        if len(warnings) == 0 or warnings is None:
            return False
        for warning in warnings:
            warning_dict[warning.id] = warning.reason
            warning_list.append(warning.id)
        return warning_list, warning_dict

    def user_remove_warning(self, id: int):
        with self.createsession() as session:
            warning = session.scalar(Select(Warnings).where(Warnings.id == id))
            if warning is None:
                return
            session.delete(warning)
            self.commit(session)
