"""Слушатель событий PlayerokAPI (alleexxeeyy/PlayerokAPI, коммит f8989cd, лицензия MIT в LICENSE).
В установленном пакете его нет: в папке listener нет __init__.py, и pip её пропускает.
Импорты поменяны на абсолютные, остальное без изменений."""
from .listener import EventListener  # noqa: F401
