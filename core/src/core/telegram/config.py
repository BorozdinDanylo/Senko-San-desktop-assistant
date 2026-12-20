# Параметри підключення Telegram зібрані в одному місці.

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str = ""
    owner_id: int = 0
    api_id: int = 0
    api_hash: str = ""
    account_enabled: bool = False
    chat_ids: frozenset[int] = frozenset()
    directory: Path = Path.home() / ".local/share/senko/telegram"

    @classmethod
    def from_env(cls) -> TelegramConfig:
        return cls(
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            owner_id=int(os.getenv("TELEGRAM_OWNER_ID", "").strip() or "0"),
            api_id=int(os.getenv("TELEGRAM_API_ID", "").strip() or "0"),
            api_hash=os.getenv("TELEGRAM_API_HASH", "").strip(),
            account_enabled=os.getenv("TELEGRAM_ACCOUNT_ENABLED", "")
            .strip()
            .lower()
            in {"1", "true", "yes"},
            chat_ids=frozenset(
                int(value.strip())
                for value in os.getenv("TELEGRAM_ACCOUNT_CHAT_IDS", "").split(
                    ","
                )
                if value.strip()
            ),
            directory=Path(
                os.getenv("TELEGRAM_STATE_DIR", "").strip()
                or str(cls.directory)
            ).expanduser(),
        )

    @property
    def bot_enabled(self) -> bool:
        return bool(self.bot_token and self.owner_id > 0)

    @property
    def session_path(self) -> Path:
        return self.directory / "account.session"

    def prepare_directory(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.chmod(0o700)
