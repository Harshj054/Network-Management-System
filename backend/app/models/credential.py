from sqlalchemy import Column, Integer, String

from app.core.database import Base


class Credential(Base):
    __tablename__ = "credentials"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), unique=True, nullable=False)
    type = Column(String(20), nullable=False)  # snmp_v2c, snmp_v3, ssh
    username = Column(String(100), nullable=True)
    password = Column(String(255), nullable=True)
    community_string = Column(String(255), nullable=True)
    # SNMPv3 (Task 6.1). `username` is the USM user and `password` the
    # authentication key; the privacy key is kept separately, encrypted.
    security_level = Column(String(12), nullable=True)   # noAuthNoPriv | authNoPriv | authPriv
    auth_protocol = Column(String(8), nullable=True)     # MD5 SHA SHA224 SHA256 SHA384 SHA512
    priv_protocol = Column(String(8), nullable=True)     # DES 3DES AES AES192 AES256
    priv_password = Column(String(255), nullable=True)
    context_name = Column(String(64), nullable=True)
