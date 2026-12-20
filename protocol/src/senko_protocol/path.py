# Спільні шляхи визначають розташування сокета й базового каталогу.

from pathlib import Path


SOCKET_PATH = Path("/run/senko/senko.sock")
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
