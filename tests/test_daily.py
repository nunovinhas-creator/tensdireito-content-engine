import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from _fake_http import FEED_URL, HOST, NO_ROBOTS, FakeServer, feed

from tensdireito_content_engine import cli
from tensdireito_content_engine.collectors import CollectorRegistry
from tensdireito_content_engine.collectors.rss import RssCollector
from tensdireito_content_engine.domain import EndpointType, RawItem
from tensdireito_content_engine.normalize import normalize_published_at

DAY = date(2026, 10, 9)
T0 = datetime(2026, 10, 9, 8, 0, tzinfo=UTC)


def config_dir(tmp_path: Path, *endpoint_ids: str) -> Path:
    lines = []
    for index, endpoint_id in enumerate(endpoint_ids):
        source_id = f"source_{index}"
        lines.extend(
            (
                f"- id: {source_id}",
                f"  name: Fonte {index}",
                "  entity_type: press",
                "  tier: T3",
                f"  domains: [source{index}.example]",
                "  registry_status: VALIDATED",
                '  validated_at: "2026-10-01T09:00:00Z"',
                "  validated_by: editor_teste",
                "  endpoints:",
                f"    - id: {endpoint_id}",
                "      endpoint_type: rss",
                f"      url: https://source{index}.example/feed.xml",
                "      endpoint_status: ACTIVE",
                '      validated_at: "2026-10-01T09:00:00Z"',
                "      validated_by: editor_teste",
            )
        )
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "sources.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


def item(
    endpoint_id: str,
    *,
    raw: str = "<item>Texto exacto</item>",
    published: str | None = "2026-10-09T10:00:00+01:00",
    title: str = "  Notícia   diária ",
    url: str = "https://news.example/story",
) -> RawItem:
    return RawItem(
        url=url,
        title=title,
        raw_content=raw,
        fetched_at=T0,
        source_endpoint_id=endpoint_id,
        published_at_raw=published,
    )


class FakeRss:
    endpoint_type = EndpointType.RSS

    def __init__(self, produce):
        self.produce = produce

    def fetch(self, endpoint, since):
        assert since is None
        return self.produce(endpoint.id)


def invoke_daily(monkeypatch, tmp_path, sources, collector):
    monkeypatch.setattr(cli, "default_registry", lambda: CollectorRegistry([collector]))
    db = tmp_path / "tde.sqlite3"
    report_dir = tmp_path / "reports"
    code = cli.main(
        [
            "--config",
            str(sources),
            "--db",
            str(db),
            "daily",
            "--date",
            DAY.isoformat(),
            "--report-dir",
            str(report_dir),
        ]
    )
    return code, db, report_dir / f"{DAY.isoformat()}.txt"


def test_daily_runs_real_rss_parser_against_local_fixture(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    config_path = sources / "sources.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        .replace("source0.example", HOST)
        .replace("https://feed.example.org/feed.xml", FEED_URL),
        encoding="utf-8",
    )
    fixture_path = Path(__file__).parent / "fixtures" / "rss" / "valid.xml"
    server = FakeServer(
        {
            (HOST, "/robots.txt"): NO_ROBOTS,
            (HOST, "/rss.xml"): feed(fixture_path.read_bytes()),
        }
    )
    registry = CollectorRegistry([RssCollector(server.transport(), now=lambda: T0)])
    monkeypatch.setattr(cli, "default_registry", lambda: registry)

    db = tmp_path / "tde.sqlite3"
    report = tmp_path / "reports" / f"{DAY.isoformat()}.txt"
    code = cli.main(
        [
            "--config",
            str(sources),
            "--db",
            str(db),
            "daily",
            "--date",
            DAY.isoformat(),
            "--report-dir",
            str(report.parent),
        ]
    )
    output = capsys.readouterr().out

    assert code == 0
    assert "itens obtidos: 3" in output
    # DEC-057: os itens da fixture são de 6 e 7 de Outubro ou não têm data; o dia é 9.
    assert "notícias selecionadas: 0" in output
    assert "Não foram encontradas notícias na janela diária." in report.read_text(encoding="utf-8")
    assert server.paths() == [f"{HOST}/robots.txt", f"{HOST}/rss.xml"]


def test_daily_first_and_repeated_execution_are_idempotent(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id)])

    code, db, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    first_output = capsys.readouterr().out
    assert code == 0
    assert "itens obtidos: 1" in first_output
    assert "notícias selecionadas: 1" in first_output
    assert "Data: 09/10/2026 10:00" in report.read_text(encoding="utf-8")

    code, _, repeated_report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    second_output = capsys.readouterr().out
    assert code == 0
    assert "itens obtidos: 1" in second_output
    assert "notícias selecionadas: 1" in second_output
    assert repeated_report.read_bytes() == report.read_bytes()
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM raw_item").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (0,)


def test_daily_generates_only_eligible_non_duplicate_drafts(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "feed_a", "feed_b")
    eligible = item(
        "feed_a",
        title="Nova prestação aumenta para trabalhadores; prazo para pedir apoio",
        raw=(
            "<item><description>A nova prestação aumenta e cria direito para trabalhadores. "
            "Deve requerer apoio até 31 de outubro.</description></item>"
        ),
    )
    duplicate = item(
        "feed_b",
        title=eligible.title,
        raw=eligible.raw_content,
    )
    low_score = item(
        "feed_b",
        title="Nota local",
        raw="<item><description>Notas de cultura local.</description></item>",
        url="https://news.example/local",
    )
    collector = FakeRss(
        lambda endpoint_id: [eligible] if endpoint_id == "feed_a" else [duplicate, low_score]
    )

    code, db, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr().out

    assert code == 0
    assert "duplicados na janela: 1" in output
    assert "rascunhos WhatsApp gerados: 1" in output
    with sqlite3.connect(db) as connection:
        drafts = connection.execute(
            "SELECT raw_item_id, editorial_score, verification_status, status, message "
            "FROM whatsapp_draft"
        ).fetchall()
    assert len(drafts) == 1
    assert drafts[0][1:4] == (74.0, "unverified", "pending")
    assert drafts[0][4].startswith("📢 **NOVA PRESTAÇÃO AUMENTA")
    assert "\n👉 " in drafts[0][4]
    assert drafts[0][4].endswith("👉 **Tensdireito.com — informação útil para o seu bolso.**")

    code, _, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    capsys.readouterr()
    assert code == 0
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (1,)


def test_daily_requires_validated_source_for_drafts(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(
        lambda endpoint_id: [
            item(
                endpoint_id,
                title="Nova prestação aumenta para trabalhadores; prazo para pedir apoio",
                raw=(
                    "<item><description>A nova prestação aumenta e cria direito para "
                    "trabalhadores. Deve requerer apoio até 31 de outubro.</description></item>"
                ),
            )
        ]
    )
    monkeypatch.setattr(cli, "default_registry", lambda: CollectorRegistry([collector]))
    db = tmp_path / "tde.sqlite3"
    import tensdireito_content_engine.daily as daily_pipeline

    original_collect = daily_pipeline.run_collect

    def collect_then_unvalidate(*args, **kwargs):
        result = original_collect(*args, **kwargs)
        with sqlite3.connect(db) as connection:
            connection.execute("UPDATE source_registry SET registry_status = 'candidate'")
        return result

    monkeypatch.setattr(daily_pipeline, "run_collect", collect_then_unvalidate)
    report_dir = tmp_path / "reports"
    assert (
        cli.main(
            [
                "--config",
                str(sources),
                "--db",
                str(db),
                "daily",
                "--date",
                DAY.isoformat(),
                "--report-dir",
                str(report_dir),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "rascunhos WhatsApp gerados: 0" in output
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (0,)


def test_repeated_item_in_feed_is_saved_once_and_reported_once(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id), item(endpoint_id)])

    code, db, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr().out
    assert code == 0
    assert "itens obtidos: 2" in output
    assert "notícias selecionadas: 1" in output
    assert "1 normalizadas; 0 duplicadas" in report.read_text(encoding="utf-8")
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM raw_item").fetchone() == (1,)


def test_same_article_from_two_sources_is_deduplicated(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "feed_a", "feed_b")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id)])

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr().out
    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert "duplicados na janela: 1" in output
    assert "2 normalizadas; 1 duplicadas" in text
    assert text.count("1. Notícia diária") == 1


def test_partial_source_failure_keeps_successful_items(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "feed_a", "feed_b")

    def produce(endpoint_id):
        if endpoint_id == "feed_b":
            raise OSError("feed indisponível")
        return [item(endpoint_id)]

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, FakeRss(produce))
    output = capsys.readouterr()
    assert code == 2
    assert "fontes consultadas: 2" in output.out
    assert "notícias selecionadas: 1" in output.out
    assert "feed indisponível" in output.err
    assert "1. Notícia diária" in report.read_text(encoding="utf-8")


def test_all_source_failures_still_write_report_and_return_error(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "feed_a", "feed_b")

    def fail(_):
        raise OSError("feed indisponível")

    collector = FakeRss(fail)

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr()

    assert code == 1
    assert "fontes consultadas: 2" in output.out
    assert "notícias selecionadas: 0" in output.out
    assert output.err.count("feed indisponível") == 2
    assert "Não foram encontradas notícias na janela diária." in report.read_text(encoding="utf-8")


def test_empty_feed_writes_a_zero_news_report(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, FakeRss(lambda _: []))
    output = capsys.readouterr().out
    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert "itens obtidos: 0" in output
    assert "notícias selecionadas: 0" in output
    assert "Não foram encontradas notícias na janela diária." in text


def test_disabled_endpoint_is_not_collected(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    config_path = sources / "sources.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "endpoint_status: ACTIVE", "endpoint_status: VALIDATED"
        ),
        encoding="utf-8",
    )

    code, _, report = invoke_daily(
        monkeypatch,
        tmp_path,
        sources,
        FakeRss(lambda _: pytest.fail("non-active endpoint was collected")),
    )
    output = capsys.readouterr().out

    assert code == 0
    assert "fontes consultadas: 0" in output
    assert "itens obtidos: 0" in output
    assert "notícias selecionadas: 0" in output
    assert "Não foram encontradas notícias na janela diária." in report.read_text(encoding="utf-8")


def test_zero_items_in_requested_publication_window(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id, published="2026-10-08T12:00:00Z")])

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr().out
    assert code == 0
    assert "notícias selecionadas: 0" in output
    assert "0 normalizadas; 0 duplicadas" in report.read_text(encoding="utf-8")


def test_rfc822_publication_date_of_the_day_is_selected(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(
        lambda endpoint_id: [item(endpoint_id, published="Fri, 09 Oct 2026 09:00:00 GMT")]
    )

    code, _, report = invoke_daily(monkeypatch, tmp_path, sources, collector)
    capsys.readouterr()
    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert normalize_published_at("Fri, 09 Oct 2026 09:00:00 GMT") is not None
    assert "1. Notícia diária" in text


@pytest.mark.parametrize("published", [None, "not-a-date", "Fri, 09 Oct 2026 09:00:00 -0000"])
def test_items_without_a_reliable_publication_date_are_discarded(
    monkeypatch, tmp_path, capsys, published
):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id, published=published)])

    code, _, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    assert code == 0
    assert "notícias selecionadas: 0" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("url", "selected"),
    [
        ("https://news.example/2026/08/14/artigo-antigo", 0),
        ("https://news.example/2026-10-08-artigo-de-ontem", 0),
        ("https://news.example/2026/10/09/artigo-de-hoje", 1),
        ("https://news.example/artigo-sem-data", 1),
    ],
)
def test_items_with_an_old_date_in_the_url_are_discarded(
    monkeypatch, tmp_path, capsys, url, selected
):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id, url=url)])

    code, _, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    assert code == 0
    assert f"notícias selecionadas: {selected}" in capsys.readouterr().out


def test_draft_is_short_and_ends_with_signature():
    from types import SimpleNamespace

    from tensdireito_content_engine.daily import _render_draft

    excerpt = " ".join(f"Frase número {index} com algum texto descritivo." for index in range(50))
    article = SimpleNamespace(title="T" * 200, excerpt=excerpt, url="https://example.org/a")
    message = _render_draft(article)
    assert len(message) <= 800
    assert message.count("\n👉 ") <= 4
    assert message.endswith("👉 **Tensdireito.com — informação útil para o seu bolso.**")


def test_draft_without_excerpt_still_has_two_points():
    from types import SimpleNamespace

    from tensdireito_content_engine.daily import _render_draft

    article = SimpleNamespace(title="Apoio", excerpt=None, url="https://example.org/a")
    assert "👉 Veja todos os detalhes na notícia completa." in _render_draft(article)


def test_previous_day_is_discarded(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id, published="2026-10-08T21:30:00Z")])

    code, _, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    assert code == 0
    assert "notícias selecionadas: 0" in capsys.readouterr().out


def test_daily_appends_markdown_summary(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    collector = FakeRss(lambda endpoint_id: [item(endpoint_id)])
    monkeypatch.setattr(cli, "default_registry", lambda: CollectorRegistry([collector]))
    summary = tmp_path / "summary.md"
    summary.write_text("antes\n", encoding="utf-8")

    code = cli.main(
        [
            "--config",
            str(sources),
            "--db",
            str(tmp_path / "tde.sqlite3"),
            "daily",
            "--date",
            DAY.isoformat(),
            "--report-dir",
            str(tmp_path / "reports"),
            "--summary-md",
            str(summary),
        ]
    )
    capsys.readouterr()
    text = summary.read_text(encoding="utf-8")
    assert code == 0
    assert text.startswith("antes\n## Pipeline diário — 2026-10-09")
    assert "| Fontes consultadas | 1 (ok 1, vazias 0, suspeitas 0, com falha 0) |" in text
    assert "| `news_feed` | 1 | 0 | ok |" in text


def test_draft_links_to_tensdireito_guide_when_title_matches():
    from types import SimpleNamespace

    from tensdireito_content_engine.daily import _render_draft
    from tensdireito_content_engine.topics import Guide, TopicMap

    guide = "https://tensdireito.com/abono-de-familia.html"
    topic_map = TopicMap(guides=(Guide(guide, ("abono",)),))
    article = SimpleNamespace(
        title="Abono sobe em 2027", excerpt="Texto.", url="https://jornal.example/a"
    )
    message = _render_draft(article, topic_map)
    assert f"🔎 **Saiba quem tem direito e como pedir:** {guide}" in message
    assert "jornal.example" not in message


def test_same_topic_news_produce_a_single_draft(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "feed_a", "feed_b")
    raw = (
        "<item><description>A nova prestação aumenta e cria direito para trabalhadores. "
        "Deve requerer apoio até 31 de outubro, prazo para pedir. {}</description></item>"
    )
    titles = {
        "feed_a": "Prestação Social Única entra em vigor e agrega 13 apoios sociais",
        "feed_b": "Prestação Social Única entra em vigor hoje e chega ao terreno em dezembro",
    }
    collector = FakeRss(
        lambda endpoint_id: [
            item(
                endpoint_id,
                raw=raw.format(endpoint_id),
                title=titles[endpoint_id],
                url=f"https://news.example/{endpoint_id}",
            )
        ]
    )

    code, db, _ = invoke_daily(monkeypatch, tmp_path, sources, collector)
    output = capsys.readouterr().out
    assert "duplicados na janela: 0" in output
    assert "notícias selecionadas: 2" in output
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (1,)
    assert code == 0


def test_official_sources_get_a_tier_bonus():
    from tensdireito_content_engine.daily import TIER_BONUS

    assert TIER_BONUS == {"T1": 10, "T2": 5}


def test_undated_items_use_first_collection_when_endpoint_was_seen_before(
    monkeypatch, tmp_path, capsys
):
    sources = config_dir(tmp_path / "config", "news_feed")
    db = tmp_path / "tde.sqlite3"
    day1, day2 = DAY, date(2026, 10, 10)
    t1 = T0
    t2 = datetime(2026, 10, 10, 8, 0, tzinfo=UTC)

    def undated(url, fetched):
        return RawItem(
            url=url,
            title=f"Notícia {url[-1]}",
            raw_content="<item>Texto</item>",
            fetched_at=fetched,
            source_endpoint_id="news_feed",
            published_at_raw=None,
        )

    def run(day, items):
        collector = FakeRss(lambda endpoint_id: items)
        monkeypatch.setattr(cli, "default_registry", lambda: CollectorRegistry([collector]))
        code = cli.main(
            [
                "--config",
                str(sources),
                "--db",
                str(db),
                "daily",
                "--date",
                day.isoformat(),
                "--report-dir",
                str(tmp_path / "reports"),
            ]
        )
        assert code == 0
        return capsys.readouterr().out

    # Primeira recolha do endpoint: o item sem data é descartado (pode ser antigo).
    assert "notícias selecionadas: 0" in run(day1, [undated("https://news.example/a", t1)])
    # No dia seguinte, só o item novo (visto pela primeira vez hoje) entra.
    out = run(
        day2,
        [undated("https://news.example/a", t2), undated("https://news.example/b", t2)],
    )
    assert "notícias selecionadas: 1" in out


# DEC-063 (fase 1): prioridade alta/rever/baixa em vez do limiar 65.


def _invoke_with_summary(monkeypatch, tmp_path, sources, collector):
    monkeypatch.setattr(cli, "default_registry", lambda: CollectorRegistry([collector]))
    db = tmp_path / "tde.sqlite3"
    report_dir = tmp_path / "reports"
    summary = tmp_path / "summary.md"
    code = cli.main(
        [
            "--config",
            str(sources),
            "--db",
            str(db),
            "daily",
            "--date",
            DAY.isoformat(),
            "--report-dir",
            str(report_dir),
            "--summary-md",
            str(summary),
        ]
    )
    report = (report_dir / f"{DAY.isoformat()}.txt").read_text(encoding="utf-8")
    return code, db, report, summary.read_text(encoding="utf-8")


def test_relevant_title_with_low_lexical_score_becomes_a_draft(monkeypatch, tmp_path, capsys):
    from tensdireito_content_engine.normalize import normalize_raw_item
    from tensdireito_content_engine.scoring import score_item

    sources = config_dir(tmp_path / "config", "news_feed")
    relevant = item(
        "news_feed",
        title="Abono de família: pagamento de outubro chega esta semana",
        raw="<item><description>Os valores mantêm-se.</description></item>",
    )
    # O caso que o limiar 65 deitava fora.
    assert score_item(normalize_raw_item(relevant)).value < 65

    code, db, report, _ = _invoke_with_summary(
        monkeypatch, tmp_path, sources, FakeRss(lambda _: [relevant])
    )
    capsys.readouterr()
    assert code == 0
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (1,)
    assert "Prioridade: alta — título refere «abono»" in report
    assert "Decisão: rascunho" in report

    # A aprovação humana deixou de depender do score lexical.
    assert (
        cli.main(
            [
                "--db",
                str(db),
                "drafts",
                "approve",
                "1",
                "--verification-status",
                "verified_editorial",
            ]
        )
        == 0
    )
    assert "rascunho 1: aprovado" in capsys.readouterr().out


def test_review_and_low_items_stay_visible_without_drafts(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "news_feed")
    items = [
        item(
            "news_feed",
            title="Segurança Social paga hoje subsídio de desemprego",
            url="https://news.example/alta",
            raw="<item><description>Texto alta.</description></item>",
        ),
        item(
            "news_feed",
            title="Agricultores exigem pacote de apoios de 140 milhões",
            url="https://news.example/rever",
            raw="<item><description>Texto rever.</description></item>",
        ),
        item(
            "news_feed",
            title="Benfica vence em Braga e reforça liderança",
            url="https://news.example/baixa",
            raw="<item><description>Texto baixa.</description></item>",
        ),
    ]
    code, db, report, summary = _invoke_with_summary(
        monkeypatch, tmp_path, sources, FakeRss(lambda _: items)
    )
    output = capsys.readouterr().out

    assert code == 0
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (1,)
    # Nenhum candidato desaparece: os três estão no relatório com prioridade e decisão.
    assert "Prioridade: alta 1; rever 1; baixa 1" in report
    assert "Prioridade: rever — título ambíguo: «apoio»" in report
    assert "Decisão: aguarda classificação (fase 3)" in report
    assert "Prioridade: baixa — sem termos de apoios no título nem no resumo" in report
    assert "Decisão: arquivada" in report
    # Resumo do run: funil e listas de auditoria.
    assert "### Funil do dia" in summary
    assert "| Prioridade alta | 1 |" in summary
    assert "| ↳ rascunho | 1 |" in summary
    assert "Prioridade rever (1 de 1)" in summary
    assert "| ↳ termo ambíguo no título | 1 |" in summary
    assert "Amostra de baixa prioridade para auditoria (1 de 1)" in summary
    assert "[Benfica vence em Braga e reforça liderança](https://news.example/baixa)" in summary
    # Linhas que o workflow transforma em anotações.
    assert "FUNIL: do dia 3; alta 1; rever 1; baixa 1; rascunhos novos 1" in output
    assert "AUDITORIA baixa: Benfica vence em Braga e reforça liderança — Fonte 0" in output
    assert "AUDITORIA rever: Agricultores exigem pacote de apoios" in output


def test_official_source_items_are_never_low(monkeypatch, tmp_path, capsys):
    sources = config_dir(tmp_path / "config", "official_feed")
    path = sources / "sources.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("tier: T3", "tier: T1"))
    official = item("official_feed", title="Despacho de nomeação de dirigente regional")

    code, db, report, _ = _invoke_with_summary(
        monkeypatch, tmp_path, sources, FakeRss(lambda _: [official])
    )
    capsys.readouterr()
    assert code == 0
    assert "Prioridade: rever — fonte oficial (T1)" in report
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone() == (0,)


def test_drafts_are_capped_per_run_and_the_rest_is_reported(monkeypatch, tmp_path, capsys):
    from tensdireito_content_engine.daily import MAX_DRAFTS_PER_RUN

    places = (
        "Aveiro Beja Braga Bragança Coimbra Évora Faro Guarda Leiria Lisboa Portalegre "
        "Porto Santarém Setúbal Viseu Funchal Ponta Angra Horta Sabugal Covilhã Tomar "
        "Elvas Lagos Peniche"
    ).split()
    activities = (
        "teatro pintura natação xadrez música dança cinema leitura ciência robótica "
        "cerâmica fotografia escultura poesia jardinagem culinária astronomia ténis "
        "vela canoagem atletismo ciclismo andebol voleibol ginástica"
    ).split()
    assert len(places) > MAX_DRAFTS_PER_RUN
    items = [
        item(
            "news_feed",
            title=f"{place}: abono para {activity}",
            url=f"https://news.example/{index}",
            raw=f"<item><description>Oficina {index}.</description></item>",
        )
        for index, (place, activity) in enumerate(zip(places, activities, strict=True))
    ]
    sources = config_dir(tmp_path / "config", "news_feed")
    code, db, report, summary = _invoke_with_summary(
        monkeypatch, tmp_path, sources, FakeRss(lambda _: items)
    )
    capsys.readouterr()
    assert code == 0
    with sqlite3.connect(db) as connection:
        drafts = connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone()[0]
    assert drafts == MAX_DRAFTS_PER_RUN
    limited = report.count(f"Decisão: limite de {MAX_DRAFTS_PER_RUN} rascunhos por run")
    assert limited == len(items) - MAX_DRAFTS_PER_RUN
    assert f"Prioridade alta sem rascunho ({limited})" in summary


def test_brazilian_news_is_archived_and_never_drafted(monkeypatch, tmp_path, capsys):
    # DEC-075: as pesquisas do Bing devolvem também notícias do Brasil.
    sources = config_dir(tmp_path / "config", "news_feed")
    items = [
        item(
            "news_feed",
            title="Tarifa Social: prazo do cadastro adiado para 30 de abril de 2027",
            url="https://massa.com.br/servicos/tarifa-social-de-energia-eletrica/",
            raw="<item><description>Texto br.</description></item>",
        ),
        item(
            "news_feed",
            title="Salário mínimo pode chegar a R$ 1.744 em 2027",
            url="https://news.example/salario",
            raw="<item><description>Texto reais.</description></item>",
        ),
        item(
            "news_feed",
            title="Segurança Social paga hoje subsídio de desemprego",
            url="https://news.example/pt",
            raw="<item><description>Texto pt.</description></item>",
        ),
    ]
    code, db, report, summary = _invoke_with_summary(
        monkeypatch, tmp_path, sources, FakeRss(lambda _: items)
    )
    capsys.readouterr()

    assert code == 0
    with sqlite3.connect(db) as connection:
        drafts = connection.execute("SELECT COUNT(*) FROM whatsapp_draft").fetchone()
    assert drafts == (1,)
    assert "Prioridade: alta 1; rever 0; baixa 2" in report
    assert "Prioridade: baixa — origem fora de Portugal: «massa.com.br» (.br)" in report
    assert "Prioridade: baixa — origem fora de Portugal: valor em reais (R$) no título" in report
    assert "| ↳ origem fora de Portugal | 2 |" in summary
