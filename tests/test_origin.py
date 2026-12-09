"""Exclusão de notícias brasileiras pela origem (DEC-075)."""

from pathlib import Path

import pytest

from tensdireito_content_engine.origin import (
    DEFAULT_EXCLUDED_ORIGINS,
    excluded_origin,
    load_excluded_origins,
)

REPO_CONFIG = Path(__file__).resolve().parent.parent / "config" / "apoios.yaml"
ORIGINS = load_excluded_origins(REPO_CONFIG)


# URLs reais dos rascunhos brasileiros abertos como issues (run de 2026-12-09).
@pytest.mark.parametrize(
    "url",
    [
        "https://istoedinheiro.com.br/salario-minimo-2027-1744-aumento-123-reais",
        "https://portal6.com.br/2026/12/07/quem-paga-30-do-salario-minimo/",
        "https://massa.com.br/servicos-informacoes-uteis/tarifa-social/",
        "https://www.terra.com.br/economia/x",
        "https://veja.abril.com.br/economia/x",
        "https://g1.globo.com/economia/noticia/x.ghtml",
        "https://oglobo.globo.com/economia/x",
        "https://noticias.r7.com/economia/x",
        "https://melhorinvestimento.net/noticias/tarifa-social-prazo-abril-2027",
        "https://port.pravda.ru/news/x",
        "https://dnbrasil.dn.pt/x",
        "https://www.msn.com/pt-br/dinheiro/x/ar-AA1",
        "https://www.gov.br/inss/pt-br/x",
    ],
)
def test_brazilian_origins_are_excluded(url):
    assert excluded_origin(url, "Título neutro", ORIGINS) is not None


@pytest.mark.parametrize(
    "url",
    [
        "https://executivedigest.sapo.pt/x",
        "https://www.msn.com/pt-pt/financas/economia/salario-minimo-brasileiros-visto/ar-AA2",
        "https://www.dn.pt/economia/x",
        "https://dinheirovivo.dn.pt/x",
        "https://eco.sapo.pt/x",
        "https://www.brisa.pt/x",
        "https://observador.pt/br/x",
        "https://www.msn.com/pt-brx/x",
        "https://seg-social.pt/x",
    ],
)
def test_portuguese_origins_are_kept(url):
    assert excluded_origin(url, "Pensões sobem em janeiro", ORIGINS) is None


def test_reason_names_the_host_and_the_rule():
    reason = excluded_origin("https://istoedinheiro.com.br/x", "T", ORIGINS)
    assert reason == "origem fora de Portugal: «istoedinheiro.com.br» (.br)"


@pytest.mark.parametrize(
    "title",
    [
        "Salário mínimo pode chegar a R$ 1.744 em 2027, com aumento de R$ 123",
        "Benefício sobe para R$1.200",
    ],
)
def test_amounts_in_reais_in_the_title_are_excluded(title):
    reason = excluded_origin("https://news.example/x", title, ORIGINS)
    assert reason == "origem fora de Portugal: valor em reais (R$) no título"


def test_euro_amounts_are_not_reais():
    assert excluded_origin("https://news.example/x", "Apoio sobe para 277 €", ORIGINS) is None
    assert excluded_origin("https://news.example/x", "US$ 10 mil milhões", ORIGINS) is None


def test_yaml_adds_origins_to_the_defaults(tmp_path):
    path = tmp_path / "apoios.yaml"
    path.write_text(
        "prioridade:\n  origens_excluidas: ['https://www.Exemplo.com/', '.AO', msn.com/ES-ES/]\n",
        encoding="utf-8",
    )
    origins = load_excluded_origins(path)
    assert {"exemplo.com", ".ao", "msn.com/es-es"} <= set(origins)
    assert set(load_excluded_origins(tmp_path / "nao-existe.yaml")) <= set(origins)
    assert excluded_origin("https://noticias.exemplo.com/x", "T", origins)
    assert excluded_origin("https://jornal.co.ao/x", "T", origins)


def test_repo_config_keeps_every_default():
    assert {o.lower() for o in DEFAULT_EXCLUDED_ORIGINS} <= set(ORIGINS)


def test_invalid_url_does_not_raise():
    assert excluded_origin("http://[::1", "Título", ORIGINS) is None
