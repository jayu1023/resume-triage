from cryptography.fernet import Fernet

from .config import settings

_fernet = Fernet(settings.encryption_key)

encrypt = _fernet.encrypt
decrypt = _fernet.decrypt
