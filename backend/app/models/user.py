from sqlalchemy import Boolean, Column, Integer, String, text

from app.core.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="auditor")
    is_active = Column(Boolean, default=True)
    # Set when an administrator chooses the password. get_current_user refuses
    # everything else until the account has replaced it.
    must_change_password = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    # 'all', or 'groups' for only the subnet groups it was granted. See
    # app/core/access.py. Server default because another product shares this table.
    device_scope = Column(String(10), nullable=False, default="all", server_default="all")

    @property
    def restricted(self) -> bool:
        return self.role != "admin" and self.device_scope == "groups"
