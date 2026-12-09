"""Exclusão de notícias de fora de Portugal pela origem (DEC-075).

As pesquisas do Bing Notícias (`setlang=pt-PT&cc=PT`) devolvem também notícias
brasileiras: "salário mínimo", "tarifa social de energia" ou "pensão" existem nos dois
países. Uma notícia cuja origem é brasileira passa a prioridade baixa (arquivada, com o
motivo no relatório): nunca dá rascunho, mas não desaparece do registo.

Uma origem excluída é uma de três formas:

- `.br` — sufixo de domínio de topo: qualquer anfitrião que termine assim;
- `globo.com` — o anfitrião ou qualquer subdomínio (`g1.globo.com`);
- `msn.com/pt-br` — anfitrião (ou subdomínio) e início do caminho do URL.

O título com um valor em reais (`R$ 1.744`) também conta como origem brasileira.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

# Run de 2026-12-09: domínios brasileiros encontrados nos rascunhos (issues do repo).
DEFAULT_EXCLUDED_ORIGINS = (
    ".br",
    "globo.com",
    "r7.com",
    "melhorinvestimento.net",
    "revistaoeste.com",
    "oliberal.com",
    "prensamercosur.org",
    "tupi.fm",
    "port.pravda.ru",
    "dnbrasil.dn.pt",
    "msn.com/pt-br",
)

# "R$ 1.744", "R$1744", "R$ 123" — valores em reais no título.
_BRL_AMOUNT = re.compile(r"(?<![A-Za-z])R\$\s?\d")


def load_excluded_origins(path: Path) -> tuple[str, ...]:
    """Predefinições + `prioridade.origens_excluidas` de `config/apoios.yaml`."""
    origins = {_normalized(origin) for origin in DEFAULT_EXCLUDED_ORIGINS}
    path = Path(path)
    if path.is_file():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("prioridade") or {}
        for origin in section.get("origens_excluidas") or ():
            if normalized := _normalized(str(origin)):
                origins.add(normalized)
    return tuple(sorted(origin for origin in origins if origin))


def excluded_origin(url: str, title: str, origins: tuple[str, ...]) -> str | None:
    """Motivo legível se a notícia for de uma origem excluída; `None` caso contrário."""
    try:
        parts = urlsplit(url)
    except ValueError:
        parts = None
    if parts is not None:
        host = (parts.hostname or "").lower().rstrip(".")
        path = parts.path.lower()
        for origin in origins:
            if _matches(host, path, origin):
                return f"origem fora de Portugal: «{host}» ({origin})"
    if _BRL_AMOUNT.search(title):
        return "origem fora de Portugal: valor em reais (R$) no título"
    return None


def _matches(host: str, path: str, origin: str) -> bool:
    if not host:
        return False
    if origin.startswith("."):
        return host.endswith(origin)
    origin_host, _, origin_path = origin.partition("/")
    if host != origin_host and not host.endswith("." + origin_host):
        return False
    if not origin_path:
        return True
    prefix = "/" + origin_path
    return path == prefix or path.startswith(prefix + "/")


def _normalized(origin: str) -> str:
    """`https://www.Globo.com/` → `globo.com`; `.BR` → `.br`; `msn.com/pt-BR/` → `msn.com/pt-br`."""
    value = origin.strip().lower()
    value = re.sub(r"^[a-z]+://", "", value)
    if value.startswith("www."):
        value = value[4:]
    return value.rstrip("/")
