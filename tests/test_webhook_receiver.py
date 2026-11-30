import csv
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import webhook_receiver


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_payload_to_csv_row_exports_pomofocus_like_row():
    row = webhook_receiver.payload_to_csv_row({
        "round": "pomodoro",
        "type": "finish",
        "seconds": 1500,
        "session_start": 1711962000000,
        "session_end": 1711963500000,
        "project": "calipso",
        "task": "#42 auth: tests",
    })

    assert row == {
        "date": "20240401",
        "project": "calipso",
        "task": "#42 auth: tests",
        "minutes": 25,
        "startTime": "11:00",
        "endTime": "11:25",
    }


def test_current_task_survives_process_restart(tmp_path, monkeypatch):
    webhook_receiver.CURRENT_TASK_PATH = str(tmp_path / "current_task.json")
    monkeypatch.setattr(webhook_receiver, "CURRENT_TASK", None)

    webhook_receiver._update_current_task({
        "round": "pomodoro",
        "type": "start",
        "session_start": 1711962000000,
        "project": "calipso",
        "task": "#42 auth: tests",
    })

    # Simule un redémarrage du process : l'état en mémoire est perdu, seul
    # le fichier de persistance survit.
    monkeypatch.setattr(webhook_receiver, "CURRENT_TASK", None)
    restored = webhook_receiver._load_current_task()

    assert restored == {
        "date": "20240401",
        "project": "calipso",
        "task": "#42 auth: tests",
        "start_ms": 1711962000000,
    }


def test_current_task_file_removed_once_task_ends(tmp_path, monkeypatch):
    webhook_receiver.CURRENT_TASK_PATH = str(tmp_path / "current_task.json")
    monkeypatch.setattr(webhook_receiver, "CURRENT_TASK", None)

    webhook_receiver._update_current_task({
        "round": "pomodoro",
        "type": "start",
        "session_start": 1711962000000,
        "project": "calipso",
        "task": "#42 auth: tests",
    })
    webhook_receiver._update_current_task({
        "round": "pomodoro",
        "type": "finish",
        "session_start": 1711962000000,
        "session_end": 1711963500000,
        "project": "calipso",
        "task": "#42 auth: tests",
    })

    assert webhook_receiver._load_current_task() is None


def test_upsert_csv_row_keeps_latest_end_time(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"

    first = {
        "date": "20260701",
        "project": "calipso",
        "task": "June Tiny Fixes",
        "minutes": 5,
        "startTime": "12:00",
        "endTime": "12:05",
    }
    latest = {**first, "minutes": 25, "endTime": "12:25"}

    webhook_receiver.upsert_csv_row(first, csv_path)
    webhook_receiver.upsert_csv_row(latest, csv_path)

    assert read_rows(csv_path) == [{**latest, "minutes": "25"}]


def test_merge_contiguous_sessions_collapses_a_chain():
    rows = [
        {"date": "20260701", "project": "calipso", "task": "t", "minutes": "19", "startTime": "15:19", "endTime": "15:39"},
        {"date": "20260701", "project": "calipso", "task": "t", "minutes": "10", "startTime": "15:39", "endTime": "15:50"},
        {"date": "20260701", "project": "calipso", "task": "t", "minutes": "8", "startTime": "15:50", "endTime": "15:58"},
        {"date": "20260701", "project": "colibri", "task": "other", "minutes": "5", "startTime": "16:10", "endTime": "16:15"},
    ]

    merged = webhook_receiver.merge_contiguous_sessions(rows)

    assert merged == [
        {"date": "20260701", "project": "calipso", "task": "t", "minutes": 37, "startTime": "15:19", "endTime": "15:58"},
        {"date": "20260701", "project": "colibri", "task": "other", "minutes": "5", "startTime": "16:10", "endTime": "16:15"},
    ]


def test_upsert_csv_row_merges_contiguous_sessions(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"

    first = {
        "date": "20260701",
        "project": "calipso",
        "task": "June Tiny Fixes",
        "minutes": 19,
        "startTime": "15:19",
        "endTime": "15:39",
    }
    second = {
        "date": "20260701",
        "project": "calipso",
        "task": "June Tiny Fixes",
        "minutes": 10,
        "startTime": "15:39",
        "endTime": "15:50",
    }

    webhook_receiver.upsert_csv_row(first, csv_path)
    webhook_receiver.upsert_csv_row(second, csv_path)

    assert read_rows(csv_path) == [{
        "date": "20260701", "project": "calipso", "task": "June Tiny Fixes",
        "minutes": "29", "startTime": "15:19", "endTime": "15:50",
    }]


def test_upsert_csv_row_does_not_merge_non_contiguous_sessions(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"

    first = {
        "date": "20260701",
        "project": "calipso",
        "task": "June Tiny Fixes",
        "minutes": 19,
        "startTime": "15:19",
        "endTime": "15:39",
    }
    later = {**first, "minutes": 10, "startTime": "16:30", "endTime": "16:40"}

    webhook_receiver.upsert_csv_row(first, csv_path)
    webhook_receiver.upsert_csv_row(later, csv_path)

    assert read_rows(csv_path) == [
        {**first, "minutes": "19"},
        {**later, "minutes": "10"},
    ]


def test_billable_minutes_filters_by_day_and_project_without_rounding():
    rows = [
        {"date": "20260703", "project": "colibri_dev", "minutes": "50"},   # not billable
        {"date": "20260703", "project": "calipso_iesa", "minutes": "8"},   # billable: 8
        {"date": "20260703", "project": "speasy_supermag", "minutes": "20"},  # billable: 20
        {"date": "20260703", "project": "speasy_supermag", "minutes": "15"},  # billable: 15
        {"date": "20260702", "project": "speasy_supermag", "minutes": "60"},  # wrong day
    ]

    assert webhook_receiver.billable_minutes(rows, day="20260703") == 8 + 20 + 15


def test_billable_minutes_rounds_each_task_up_to_step():
    # Reproduit l'arrondi de l'export ODS : fusion par (projet, task) puis ceil
    # au pas demandé de chaque tâche, séparément.
    rows = [
        # même tâche en deux blocs non contigus : fusion 10+10=20 -> ceil -> 30
        {"date": "20260703", "project": "speasy_supermag", "task": "dev", "minutes": "10"},
        {"date": "20260703", "project": "speasy_supermag", "task": "dev", "minutes": "10"},
        # tâche distincte : 5 -> ceil -> 15
        {"date": "20260703", "project": "calipso_iesa", "task": "doc", "minutes": "5"},
        # non facturable : ignoré
        {"date": "20260703", "project": "colibri_dev", "task": "x", "minutes": "50"},
    ]

    # sans arrondi : somme brute inchangée
    assert webhook_receiver.billable_minutes(rows, "20260703") == 10 + 10 + 5
    # avec arrondi : ceil par tâche, au pas demandé
    assert webhook_receiver.billable_minutes(rows, "20260703", step=15) == 30 + 15
    assert webhook_receiver.billable_minutes(rows, "20260703", step=12) == 24 + 12
    assert webhook_receiver.billable_minutes(rows, "20260703", step=6) == 24 + 6


def test_billable_hours_reads_from_csv_path_for_given_day(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "date": "20260703", "project": "calipso_iesa", "task": "t",
            "minutes": "10", "startTime": "10:00", "endTime": "10:10",
        })
        writer.writerow({
            "date": "20260702", "project": "calipso_iesa", "task": "t",
            "minutes": "45", "startTime": "10:00", "endTime": "10:45",
        })

    webhook_receiver.CSV_PATH = str(csv_path)

    assert webhook_receiver.billable_hours(day="20260703") == 10 / 60


def test_render_billable_svg_contains_value_and_is_valid_svg():
    svg = webhook_receiver.render_billable_svg(3.5, max_hours=4)

    assert svg.startswith("<svg")
    assert "FACTURABLE AUJOURD'HUI: 3:30 / 4h" in svg


def test_format_hm_rounds_to_nearest_minute():
    assert webhook_receiver._format_hm(1.9166) == "1:55"
    assert webhook_receiver._format_hm(4) == "4:00"
    assert webhook_receiver._format_hm(0) == "0:00"


def test_billable_svg_route_returns_svg(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    client = webhook_receiver.app.test_client()
    response = client.get("/billable.svg")

    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"
    assert b"<svg" in response.data


def test_current_week_bounds():
    a_wednesday = date(2026, 7, 1)

    monday, sunday = webhook_receiver.current_week_bounds(a_wednesday)

    assert monday == date(2026, 6, 29)
    assert sunday == date(2026, 7, 5)


def test_billable_hours_for_week_returns_most_recent_first(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        writer.writerow({  # Monday of the week
            "date": "20260629", "project": "calipso", "task": "t",
            "minutes": "30", "startTime": "10:00", "endTime": "10:30",
        })
        writer.writerow({  # Wednesday ("today" for this test)
            "date": "20260701", "project": "speasy", "task": "t",
            "minutes": "60", "startTime": "10:00", "endTime": "11:00",
        })
        writer.writerow({  # previous Sunday, must be excluded
            "date": "20260628", "project": "calipso", "task": "t",
            "minutes": "999", "startTime": "10:00", "endTime": "10:01",
        })

    webhook_receiver.CSV_PATH = str(csv_path)

    result = webhook_receiver.billable_hours_for_week(today=date(2026, 7, 1))

    assert result == [
        ("Mercredi 01/07", 1.0),
        ("Mardi 30/06", 0.0),
        ("Lundi 29/06", 0.5),
    ]


def test_render_week_svg_shows_labels_hours_and_overflow():
    svg = webhook_receiver.render_week_svg([("Vendredi", 5.5), ("Jeudi", 2.0)], max_hours=4)

    assert svg.startswith("<svg")
    assert "Vendredi" in svg
    assert "Jeudi" in svg
    assert "5:30" in svg
    assert "2:00" in svg
    assert "#d9a441" in svg  # overflow color, since 5.5h > max_hours=4


def test_render_week_svg_shows_week_header():
    svg = webhook_receiver.render_week_svg(
        [("Vendredi", 5.5), ("Jeudi", 2.0)], max_hours=4, week_max_hours=20
    )

    assert "SEMAINE : 7:30 / 20h" in svg


def test_render_week_svg_colors_today():
    svg = webhook_receiver.render_week_svg(
        [("Dimanche", 0.0), ("Mercredi", 3.0), ("Lundi", 2.0)],
        highlight_label="Mercredi",
    )
    assert 'stroke="#ffffff" stroke-width="1.5"' in svg  # jour courant encadré en blanc
    assert 'fill="#c3c2b7">Lundi<' in svg                # autres jours inchangés
    plain = webhook_receiver.render_week_svg([("Mercredi", 3.0)])
    assert 'stroke="#ffffff" stroke-width="1.5"' not in plain


def test_render_week_svg_shows_percent_on_current_day_only():
    svg = webhook_receiver.render_week_svg(
        [("Jeudi", 1.0), ("Mercredi", 3.0)],
        highlight_label="Jeudi",
    )
    assert ">25 %</text>" in svg
    assert "75 %" not in svg
    plain = webhook_receiver.render_week_svg([("Jeudi", 1.0)])
    assert " %" not in plain


def test_render_week_svg_percent_exceeds_100_past_the_daily_target():
    svg = webhook_receiver.render_week_svg([("Jeudi", 5.0)], highlight_label="Jeudi")
    assert ">125 %</text>" in svg


def test_render_week_svg_hides_percent_when_it_does_not_fit_in_the_fill():
    svg = webhook_receiver.render_week_svg([("Jeudi", 0.1)], highlight_label="Jeudi")
    assert " %" not in svg


def test_render_activity_week_svg_colors_today():
    svg = webhook_receiver.render_activity_week_svg(
        [("Mercredi", {"speasy": 60})], highlight_label="Mercredi"
    )
    assert 'stroke="#ffffff" stroke-width="1.5"' in svg  # jour courant encadré en blanc


def test_future_day_labels_covers_days_after_today():
    monday = date(2026, 6, 29)  # semaine du 29/06 au 05/07
    labels = webhook_receiver.future_day_labels(monday, today=date(2026, 7, 1))

    assert labels == {"Jeudi 02/07", "Vendredi 03/07", "Samedi 04/07", "Dimanche 05/07"}
    # semaine passée : plus rien à venir
    assert webhook_receiver.future_day_labels(monday, today=date(2026, 7, 20)) == set()


def test_render_week_svg_dims_future_days():
    days = [("Jeudi 02/07", 0.0), ("Mercredi 01/07", 3.0)]

    svg = webhook_receiver.render_week_svg(days, future_labels={"Jeudi 02/07"})

    # le jour à venir a son propre fond de barre, le jour écoulé garde le sien
    assert f'height="22" rx="5" fill="{webhook_receiver.FUTURE_COLORS["track"]}"' in svg
    assert 'height="22" rx="5" fill="#2e2e2b"' in svg


def test_billable_week_route_shows_full_week_and_colors_today(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    svg = webhook_receiver.app.test_client().get("/billable-week.svg").get_data(as_text=True)

    # semaine complète : 1 barre/jour lun..dim (hauteur 22 ; la barre d'en-tête
    # est plus haute). La couleur varie : les jours à venir ont la leur.
    assert svg.count('height="22" rx="5" fill=') == 7
    assert 'stroke="#ffffff" stroke-width="1.5"' in svg   # w=0 → jour courant encadré en blanc


def test_billable_week_svg_route_returns_svg(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    client = webhook_receiver.app.test_client()
    response = client.get("/billable-week.svg")

    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"
    assert b"<svg" in response.data


def test_billable_week_svg_cookie_toggles_quarter_hour_rounding(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    today = date.today().strftime("%Y%m%d")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "date": today, "project": "calipso_iesa", "task": "t",
            "minutes": "5", "startTime": "10:00", "endTime": "10:05",
        })
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    raw = client.get("/billable-week.svg").get_data(as_text=True)
    assert "FACTURABLE : 0:05 / 20h" in raw  # libellé de /live

    client.set_cookie("round", "1")
    rounded = client.get("/billable-week.svg").get_data(as_text=True)
    assert "FACTURABLE : 0:15 / 20h" in rounded


def test_live_week_charts_carry_the_total_in_the_title_not_the_header(tmp_path):
    # sur /live le total vit dans le titre du graphe (sans deux-points) et n'est
    # plus répété à droite de la barre d'en-tête ; le nombre d'en-tête est le seul
    # texte en font-size 14 / gras, son absence signe le déplacement.
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [
        {"date": date.today().strftime("%Y%m%d"), "project": "calipso_iesa",
         "task": "t", "minutes": "5", "startTime": "10:00", "endTime": "10:05"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    billable = client.get("/billable-week.svg").get_data(as_text=True)
    activity = client.get("/activity-week.svg").get_data(as_text=True)

    assert re.search(r'text-anchor="middle"[^>]*>FACTURABLE 0:05 / 20h</text>', billable)
    assert re.search(r'text-anchor="middle"[^>]*>ACTIVITÉS 0:05 / 35h</text>', activity)
    for svg in (billable, activity):
        assert 'font-size="14" font-weight="700"' not in svg  # nombre d'en-tête retiré


def _checked_rounds(html):
    """Pas d'arrondi des cases cochées dans la page — une seule attendue, les
    cases étant exclusives."""
    return re.findall(r'<input type="checkbox" value="(\d+)" checked', html)


def test_round_choice_reflects_cookie(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    # sans cookie : brut et le pas de facturation (config), « brut » coché
    # et lui seul
    for path in ("/live", "/weeks"):
        page = webhook_receiver.app.test_client().get(path).get_data(as_text=True)
        offered = re.findall(r'<input type="checkbox" value="(\d+)"', page)
        assert offered == ["0", "15"]
        for _, label in webhook_receiver.ROUND_CHOICES:
            assert f"> {label}</label>" in page
        assert _checked_rounds(page) == ["0"]

    # un pas choisi : exactement une case cochée, la sienne
    chosen = webhook_receiver.app.test_client()
    chosen.set_cookie("round", "15")
    for path in ("/live", "/weeks"):
        assert _checked_rounds(chosen.get(path).get_data(as_text=True)) == ["15"]

    # ancien pas retiré du sélecteur : retombe sur brut
    retired = webhook_receiver.app.test_client()
    retired.set_cookie("round", "12")
    for path in ("/live", "/weeks"):
        assert _checked_rounds(retired.get(path).get_data(as_text=True)) == ["0"]

    # cookie historique 0/1 : « 1 » vaut le pas de 15 min, pas brut
    legacy = webhook_receiver.app.test_client()
    legacy.set_cookie("round", "1")
    for path in ("/live", "/weeks"):
        assert _checked_rounds(legacy.get(path).get_data(as_text=True)) == ["15"]


def test_weeks_page_has_unique_clip_ids(tmp_path):
    # Several activity SVGs are inlined in one HTML document; clipPath ids are
    # document-global there, so they must be unique or every week would clip to
    # the first week's bar (bars stop rounding at the wrong width).
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    html = webhook_receiver.app.test_client().get("/weeks").get_data(as_text=True)

    ids = re.findall(r'clipPath id="([^"]+)"', html)
    assert ids, "no clipPath ids rendered"
    assert len(ids) == len(set(ids)), "duplicate clipPath ids across weeks"


def test_api_rows_filters_to_today(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    today = date.today().strftime("%Y%m%d")
    yesterday = (date.today() - timedelta(days=1)).strftime("%Y%m%d")

    with open(webhook_receiver.CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "date": today, "project": "calipso", "task": "t",
            "minutes": "10", "startTime": "10:00", "endTime": "10:10",
        })
        writer.writerow({
            "date": yesterday, "project": "calipso", "task": "t",
            "minutes": "10", "startTime": "10:00", "endTime": "10:10",
        })

    client = webhook_receiver.app.test_client()
    data = client.get("/api/rows").get_json()

    assert len(data["rows"]) == 1
    assert data["rows"][0]["date"] == today


def test_csv_route_serves_raw_file(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    with open(webhook_receiver.CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "date": "20260707", "project": "calipso", "task": "t",
            "minutes": "10", "startTime": "10:00", "endTime": "10:10",
        })
    expected = open(webhook_receiver.CSV_PATH, encoding="utf-8").read()

    response = webhook_receiver.app.test_client().get("/api/csv")

    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert response.get_data(as_text=True) == expected


def test_csv_route_404_when_file_missing(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "does-not-exist.csv")

    response = webhook_receiver.app.test_client().get("/api/csv")

    assert response.status_code == 404


def test_csv_route_rejects_wrong_secret(tmp_path, monkeypatch):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    with open(webhook_receiver.CSV_PATH, "w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS).writeheader()
    monkeypatch.setattr(webhook_receiver, "SECRET", "s3cret")
    client = webhook_receiver.app.test_client()

    assert client.get("/api/csv").status_code == 404
    assert client.get("/wrong/api/csv").status_code == 404
    assert client.get("/s3cret/api/csv").status_code == 200


def test_hook_writes_jsonl_and_csv(tmp_path):
    webhook_receiver.LOG_PATH = str(tmp_path / "webhook_log.jsonl")
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    client = webhook_receiver.app.test_client()
    response = client.post("/", json={
        "round": "pomodoro",
        "type": "finish",
        "seconds": 1500,
        "session_start": 1711962000000,
        "session_end": 1711963500000,
        "project": "calipso",
        "task": "#42 auth: tests",
    })

    assert response.status_code == 200

    log_lines = Path(webhook_receiver.LOG_PATH).read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])["json"]["type"] == "finish"

    assert read_rows(webhook_receiver.CSV_PATH) == [{
        "date": "20240401",
        "project": "calipso",
        "task": "#42 auth: tests",
        "minutes": "25",
        "startTime": "11:00",
        "endTime": "11:25",
    }]


def test_week_anchor_past_week_ends_on_sunday():
    today = date(2026, 7, 1)  # Wednesday; week Monday = 2026-06-29
    assert webhook_receiver.week_anchor(0, today=today) == today
    assert webhook_receiver.week_anchor(1, today=today) == date(2026, 6, 28)


def test_recent_weeks_page_shifts_window_by_count_weeks(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    today = date(2026, 7, 1)  # Wednesday; week Monday = 2026-06-29

    page0 = webhook_receiver.recent_weeks(today=today, count=12, page=0)
    page1 = webhook_receiver.recent_weeks(today=today, count=12, page=1)

    assert len(page0) == len(page1) == 12
    # page 0 starts at the current week, shown whole (jours à venir compris)
    assert page0[0][0] == date(2026, 6, 29)
    assert page0[0][1] == date(2026, 7, 5)
    assert len(page0[0][2]) == 7
    # page 1 is shifted 12 weeks back and spans complete Monday..Sunday weeks
    assert page1[0][0] == date(2026, 6, 29) - timedelta(weeks=12)
    assert page1[0][1] == page1[0][0] + timedelta(days=6)
    assert len(page1[0][2]) == 7
    # the windows are contiguous: page 1's newest week precedes page 0's oldest
    assert page1[0][0] == page0[-1][0] - timedelta(weeks=1)


def test_weeks_page_nav_links(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    first = client.get("/weeks").get_data(as_text=True)
    assert "/weeks?p=-1" not in first    # page 0 : « suivantes » sans lien
    assert 'class="disabled"' in first   # …rendu comme bouton grisé
    assert "/weeks?p=1" in first         # can page older

    p1 = client.get("/weeks?p=1").get_data(as_text=True)
    assert "/weeks?p=0" in p1             # newer
    assert "/weeks?p=2" in p1             # older


def test_weeks_and_months_title_lives_in_the_nav_flanked_by_buttons(tmp_path):
    # le titre de page est fondu dans la barre de nav, encadré par les boutons
    # (cf. /live) — plus de <h1> séparé
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    for path in ("/weeks", "/months"):
        body = client.get(path).get_data(as_text=True).split("<body>", 1)[1]
        assert "<h1" not in body
        nav = re.search(r'<p class="weeknav">.*?</p>', body, re.S).group(0)
        assert 'class="nav-title"' in nav

    # /months : les 4 boutons tiennent sur une seule barre de nav
    months = client.get("/months").get_data(as_text=True)
    assert months.count('<p class="weeknav">') == 1
    nav = re.search(r'<p class="weeknav">.*?</p>', months, re.S).group(0)
    for label in ("précédentes", "−1 semaine", "+1 semaine", "suivantes"):
        assert label in nav


def test_live_hides_today_charts_for_past_weeks(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    current = client.get("/live").get_data(as_text=True)
    assert '<div id="current-box"' in current
    assert 'id="billable"' not in current       # graphes du jour retirés de /live
    assert "/billable-week.svg?w=0" in current
    assert "/live?w=-1" not in current          # w=0 : « semaine suivante » sans lien
    assert 'class="disabled"' in current        # …rendu comme bouton grisé

    past = client.get("/live?w=1").get_data(as_text=True)
    assert '<div id="current-box"' not in past  # live box hidden
    assert 'id="billable"' not in past          # daily charts hidden
    assert "/billable-week.svg?w=1" in past     # week charts follow the offset
    assert "/activity-week.svg?w=1" in past
    assert "semaine suivante" in past           # can page back to newer


def _write_rows(csv_path, rows):
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=webhook_receiver.CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def test_not_working_project_is_left_out_of_activity_but_drawn_on_swimlane():
    rows = [
        {"date": "20260629", "project": "extern_cuisine", "task": "t",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
        {"date": "20260629", "project": "perso", "task": "t",
         "minutes": "30", "startTime": "14:00", "endTime": "14:30"},
    ]
    assert "extern" in webhook_receiver._NOT_WORKING_PREFIXES

    assert webhook_receiver.activity_by_project(rows, "20260629") == {"perso": 30}
    _, _, sessions = webhook_receiver.swimlane_days(rows, date(2026, 6, 29), n=1)[0]
    assert {prefix for *_, prefix in sessions} == {"extern", "perso"}


def test_not_working_project_is_white_whatever_its_config_color(monkeypatch):
    monkeypatch.setattr(webhook_receiver, "_NOT_WORKING_PREFIXES", {"conge"})
    monkeypatch.setattr(webhook_receiver, "_PROJECT_CONFIG_COLORS", {"conge": "#123456"})

    assert webhook_receiver.project_color("conge") == "#FFFFFF"


def test_not_working_project_in_swimlane_legend_only(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    today = date.today().strftime("%Y%m%d")
    _write_rows(csv_path, [
        {"date": today, "project": "extern_cuisine", "task": "t",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
        {"date": today, "project": "perso", "task": "t",
         "minutes": "30", "startTime": "14:00", "endTime": "14:30"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    live_legend = client.get("/activity-legend.svg").get_data(as_text=True)
    assert ">perso</text>" in live_legend
    assert ">extern</text>" not in live_legend

    swimlane = client.get("/swimlane").get_data(as_text=True)
    swimlane_legend = swimlane.split('<div id="legend">', 1)[1]
    assert ">extern</text>" in swimlane_legend


def test_swimlane_day_total_leaves_out_not_working_time():
    rows = [
        {"date": "20260629", "project": "extern_cuisine", "task": "t",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
        {"date": "20260629", "project": "perso", "task": "t",
         "minutes": "30", "startTime": "14:00", "endTime": "14:30"},
    ]
    days = webhook_receiver.swimlane_days(rows, date(2026, 6, 29), n=1)

    svg = webhook_receiver.render_swimlane_svg(days)

    assert ">0:30</text>" in svg
    assert ">1:30</text>" not in svg


def test_swimlane_segment_tooltip_shows_project_subproject_task_minutes():
    rows = [
        {"date": "20260629", "project": "extern_cuisine", "task": "a & b",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
    ]
    days = webhook_receiver.swimlane_days(rows, date(2026, 6, 29), n=1)

    svg = webhook_receiver.render_swimlane_svg(days)

    tip = re.search(r"<rect [^>]*><title>(.*?)</title></rect>", svg, re.S).group(1)
    assert tip == "extern\ncuisine\na &amp; b\n60 min"


def test_recent_week_totals_sums_a_whole_week_into_one_row(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [
        # semaine du lundi 2026-06-29 : deux jours facturables + un jour perso
        {"date": "20260629", "project": "calipso_iesa", "task": "t",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
        {"date": "20260630", "project": "speasy_core", "task": "t",
         "minutes": "90", "startTime": "10:00", "endTime": "11:30"},
        {"date": "20260630", "project": "perso", "task": "t",
         "minutes": "30", "startTime": "14:00", "endTime": "14:30"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)
    today = date(2026, 7, 1)  # mercredi ; lundi = 2026-06-29

    weeks = webhook_receiver.recent_week_totals(today=today, n=3)

    assert len(weeks) == 3
    monday, sunday, label, billable, activity = weeks[0]
    assert (monday, sunday) == (date(2026, 6, 29), date(2026, 7, 5))
    assert label == "S27"
    assert billable == 2.5  # 60 + 90 min, le perso n'est pas facturable
    assert activity == {"calipso": 60, "speasy": 90, "perso": 30}
    # les semaines précédentes sont vides mais présentes, plus récente d'abord
    assert weeks[1][0] == date(2026, 6, 22)
    assert (weeks[1][3], weeks[1][4]) == (0, {})


def test_recent_week_totals_rounds_each_day_to_the_step(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [
        {"date": "20260629", "project": "calipso_iesa", "task": "t",
         "minutes": "5", "startTime": "10:00", "endTime": "10:05"},
        {"date": "20260630", "project": "calipso_iesa", "task": "t",
         "minutes": "20", "startTime": "10:00", "endTime": "10:20"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)
    today = date(2026, 7, 1)

    raw = webhook_receiver.recent_week_totals(today=today, n=1)[0][3]
    rounded = webhook_receiver.recent_week_totals(today=today, n=1, step=15)[0][3]

    assert raw == 25 / 60           # 5 + 20
    assert rounded == 45 / 60       # 15 + 30 : arrondi par jour, pas sur le total


def test_month_page_renders_one_row_per_week(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    page = client.get("/months?n=3").get_data(as_text=True)

    labels = re.findall(r">(S\d\d)</text>", page)
    assert len(labels) == 6            # 3 semaines × 2 colonnes (facturable, activité)
    assert len(set(labels)) == 3       # les mêmes 3 semaines des deux côtés
    # les maxima passent du jour à la semaine, et le total d'en-tête à N semaines
    assert "FACTURABLE — 3 SEMAINES : 0:00 / 60h" in page
    assert "ACTIVITÉ — 3 SEMAINES : 0:00 / 105h" in page


def test_month_page_defaults_and_clamps_the_week_count(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    default = client.get("/months").get_data(as_text=True)
    assert f"{webhook_receiver.MONTH_WEEKS_SHOWN} semaines" in default

    over = webhook_receiver.MONTH_MAX_WEEKS + 10
    too_many = client.get(f"/months?n={over}").get_data(as_text=True)
    assert f"{webhook_receiver.MONTH_MAX_WEEKS} semaines" in too_many
    # borne haute : plus de lien "+1"
    assert f"/months?n={webhook_receiver.MONTH_MAX_WEEKS + 1}" not in too_many

    too_few = client.get("/months?n=1").get_data(as_text=True)
    assert f"{webhook_receiver.MONTH_MIN_WEEKS} semaines" in too_few
    assert "/months?n=1" not in too_few    # borne basse : plus de lien "−1"


def test_week_svg_tick_hours_splits_each_bar_into_half_hours():
    days = [("Lundi 13/07", 1.5), ("Mardi 14/07", 0.0)]

    ticked = webhook_receiver.render_week_svg(days, tick_hours=0.5)
    plain = webhook_receiver.render_week_svg(days)

    # 4h / 0,5h = 8 crans, soit 7 traits internes par barre
    assert ticked.count('stroke="#1a1a19"') == 7 * len(days)
    assert 'stroke="#1a1a19"' not in plain


def test_week_charts_show_a_visible_title_not_only_a_tooltip(tmp_path):
    # le titre doit vivre DANS le SVG : sur /live les graphes sont des <img>, la
    # page HTML ignore donc les totaux
    svg = webhook_receiver.render_week_svg([("Lundi 13/07", 2.0)])
    activity = webhook_receiver.render_activity_week_svg([("Lundi 13/07", {"calipso": 60})])

    # centré sur la largeur du graphe ; le style (taille, graisse, couleur) est
    # libre de bouger, le test ne fige que le texte et son ancrage
    assert re.search(
        r'<text x="320" y="18" text-anchor="middle"[^>]*>SEMAINE : 2:00 / 20h</text>', svg
    )
    assert re.search(
        r'<text x="320" y="18" text-anchor="middle"[^>]*>ACTIVITÉ SEMAINE : 1:00 / 35h</text>',
        activity,
    )
    # les deux graphes se font face : même hauteur, sinon ils se désalignent
    height = lambda s: re.search(r'height="(\d+)"', s).group(1)  # noqa: E731
    assert height(svg) == height(activity)


def test_recent_week_totals_page_shifts_the_window_back(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    today = date(2026, 7, 14)

    page0 = webhook_receiver.recent_week_totals(today=today, n=4)
    page1 = webhook_receiver.recent_week_totals(today=today, n=4, page=1)

    # la page 1 reprend exactement là où la page 0 s'arrête : son lundi le plus
    # récent est la semaine qui précède le plus ancien lundi de la page 0
    assert page1[0][0] == page0[-1][0] - timedelta(weeks=1)
    assert page1[0][0] == page0[0][0] - timedelta(weeks=4)


def test_months_page_navigation_is_disabled_at_both_ends(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()
    n = webhook_receiver.MONTH_WEEKS_SHOWN
    last = webhook_receiver.MONTH_MAX_WEEKS // n  # dernière page atteignable

    first_page = client.get("/months").get_data(as_text=True)
    assert f"/months?n={n}&p=1" in first_page          # « précédentes » actif
    assert f"/months?n={n}&p=-1" not in first_page     # « suivantes » grisé

    oldest = client.get(f"/months?p={last}").get_data(as_text=True)
    assert f"/months?n={n}&p={last - 1}" in oldest     # « suivantes » actif
    assert f"/months?n={n}&p={last + 1}" not in oldest  # « précédentes » grisé

    # au-delà de la dernière page, on est ramené à la dernière
    beyond = client.get(f"/months?p={last + 5}").get_data(as_text=True)
    assert beyond == oldest


def test_months_page_title_shows_the_window_and_not_the_last_weeks(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    page = webhook_receiver.app.test_client().get("/months?n=4&p=2").get_data(as_text=True)

    # la fenêtre p=2 est ancienne : le titre doit la nommer, pas dire « dernières »
    weeks = webhook_receiver.recent_week_totals(n=4, page=2)
    assert webhook_receiver._fr_window(weeks) in page
    assert "dernières semaines" not in page


def test_month_page_respects_the_round_cookie(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [
        {"date": date.today().strftime("%Y%m%d"), "project": "calipso_iesa",
         "task": "t", "minutes": "5", "startTime": "10:00", "endTime": "10:05"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    raw = client.get("/months?n=2").get_data(as_text=True)
    assert "FACTURABLE — 2 SEMAINES : 0:05 / 40h" in raw

    client.set_cookie("round", "1")
    rounded = client.get("/months?n=2").get_data(as_text=True)
    assert "FACTURABLE — 2 SEMAINES : 0:15 / 40h" in rounded


def test_api_rows_past_week_reports_no_current_task(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    webhook_receiver.CURRENT_TASK = {
        "date": "20260701", "project": "calipso", "task": "t", "start_ms": 1,
    }
    client = webhook_receiver.app.test_client()
    try:
        assert client.get("/api/rows?w=0").get_json()["current"] is not None
        assert client.get("/api/rows?w=1").get_json()["current"] is None
    finally:
        webhook_receiver.CURRENT_TASK = None


def test_api_rows_current_task_carries_its_project_color(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    webhook_receiver.CURRENT_TASK = {
        "date": "20260701", "project": "proj26_sub", "task": "t", "start_ms": 1,
    }
    client = webhook_receiver.app.test_client()
    try:
        assert client.get("/api/rows").get_json()["current"]["color"] == "#bcbd22"
    finally:
        webhook_receiver.CURRENT_TASK = None


def test_day_label_carries_weekday_and_date():
    assert webhook_receiver.day_label(date(2026, 7, 25)) == "Samedi 25/07"


def test_project_color_skips_the_palette_greys():
    # proj26 / proj10 hash onto the tab20 grey slots 14 / 15
    assert webhook_receiver.project_color("proj26") == "#bcbd22"
    assert webhook_receiver.project_color("proj10") == "#dbdb8d"


def test_legend_sits_right_below_round_choice_on_every_page(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()
    pages = [
        ("/weeks", 'class="week-charts"'),
        ("/months", 'class="week-charts"'),
        ("/live", 'class="charts-row"'),
    ]
    for path, charts in pages:
        html = client.get(path).get_data(as_text=True)
        assert (
            html.index('class="roundtoggle"')
            < html.index('id="legend"')
            < html.index(charts)
        ), path


def test_week_chart_puts_the_name_left_and_the_date_right_against_the_bar():
    svg = webhook_receiver.render_week_svg(
        [("Vendredi 25/07", 1.0)], bar_start=webhook_receiver.DAY_BAR_START_X,
    )
    bar_x = webhook_receiver.DAY_BAR_START_X

    assert re.search(r'<text x="20" [^>]*>Vendredi</text>', svg)
    assert re.search(
        rf'<text x="{bar_x - 12}" [^>]*text-anchor="end"[^>]*>25/07</text>', svg
    )


def test_weeks_page_starts_every_bar_at_the_same_x(tmp_path):
    # la semaine courante n'a que les jours écoulés : ses étiquettes sont plus
    # courtes, mais ses barres doivent rester alignées avec celles des semaines
    # complètes affichées en dessous
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    svg = webhook_receiver.app.test_client().get("/weeks").get_data(as_text=True)
    starts = {int(x) for x in re.findall(r'<rect x="(\d+)" y="\d+" width="\d+" height="22"', svg)}

    assert starts == {webhook_receiver.DAY_BAR_START_X}


def test_month_row_groups_collapses_consecutive_weeks_of_a_month():
    mondays = [date(2026, 7, 13), date(2026, 7, 6), date(2026, 6, 29),
               date(2026, 6, 22), date(2026, 6, 15)]

    # la semaine du 29/06 déborde sur juillet : elle suit le mois de son lundi
    assert webhook_receiver.month_row_groups(mondays) == [
        (0, 1, "Juillet", "26"), (2, 4, "Juin", "26"),
    ]


def test_months_page_writes_month_names_vertically_in_the_gutter(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")

    svg = webhook_receiver.app.test_client().get("/months?n=8").get_data(as_text=True)
    # la position suit MONTH_LABEL_GAP, le style (taille, graisse, couleur) est
    # libre de bouger : le test ne fige que le texte pivoté et son abscisse
    gutter_x = 110 - webhook_receiver.MONTH_LABEL_GAP  # bar_x − écart
    labels = re.findall(
        rf'<text transform="translate\({gutter_x},([\d.]+)\) rotate\(-90\)"'
        r'[^>]*>([^<]+)</text>',
        svg,
    )

    months = {name for _, name in labels}
    assert months  # au moins un mois couvert par les 8 semaines
    # « Juillet 26 », ou « Sep. 25 » si le mois ne tient qu'à une ou deux lignes
    year = date.today().strftime("%y")
    full = {m.capitalize() for m in webhook_receiver._FR_MONTHS}
    expected = {f"{m} {y}" for m in full | {f"{m[:3]}." for m in full}
                for y in (year, str(int(year) - 1))}
    assert months <= expected
    # deux graphes (facturable + activité), mêmes étiquettes aux mêmes ordonnées
    assert len(labels) == 2 * len(months)


def test_month_label_keeps_the_year_when_it_abbreviates_a_long_name(tmp_path):
    # « Mai » tient sur une seule semaine : l'abréger en « Mai. » le rallongerait.
    # « Septembre » ne tient pas : on le coupe, mais l'année doit survivre.
    labels = webhook_receiver._month_labels_svg(
        [(0, 0, "Mai", "25"), (1, 1, "Septembre", "25")],
        top=12, row_h=22, row_gap=12, x=84,
    )

    assert ">Mai 25<" in labels
    assert ">Sep. 25<" in labels


def test_billable_hours_by_month_spans_calendar_months():
    rows = [
        {"date": "20260801", "project": "speasy_x", "minutes": "60"},
        {"date": "20260831", "project": "speasy_x", "minutes": "30"},
        # same week as 31/08, whose Monday is in August: still counts for September
        {"date": "20260901", "project": "speasy_x", "minutes": "120"},
        {"date": "20260930", "project": "speasy_x", "minutes": "60"},
        {"date": "20260915", "project": "colibri_dev", "minutes": "600"},  # not billable
        {"date": "20261001", "project": "speasy_x", "minutes": "45"},
    ]
    mondays = [date(2026, 9, 7), date(2026, 8, 31), date(2026, 8, 24)]

    assert webhook_receiver.billable_hours_by_month(mondays, rows) == [3.0, 1.5]


def test_billable_hours_by_month_applies_rounding_step():
    rows = [{"date": "20260901", "project": "speasy_x", "task": "t", "minutes": "10"}]

    hours = webhook_receiver.billable_hours_by_month([date(2026, 9, 7)], rows, step=30)

    assert hours == [0.5]


def test_month_labels_write_totals_under_the_names_only_when_given():
    groups = [(0, 3, "Septembre", "26"), (4, 8, "Août", "26")]

    with_hours = webhook_receiver._month_labels_svg(
        groups, top=12, row_h=22, row_gap=12, x=84, hours=[64.2, 64.7],
    )
    plain = webhook_receiver._month_labels_svg(
        groups, top=12, row_h=22, row_gap=12, x=84,
    )

    offset_x = 84 + webhook_receiver.MONTH_HOURS_OFFSET
    assert re.search(rf'translate\({offset_x},[\d.]+\) rotate\(-90\)"[^>]*>64 h<', with_hours)
    assert ">65 h<" in with_hours
    assert " h<" not in plain


def test_months_page_shows_month_totals_on_the_billable_chart_only(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    monday, _ = webhook_receiver.current_week_bounds()
    _write_rows(webhook_receiver.CSV_PATH, [
        {"date": monday.strftime("%Y%m%d"), "project": "speasy_x", "task": "t",
         "minutes": "130", "startTime": "09:00", "endTime": "11:10"},
    ])

    page = webhook_receiver.app.test_client().get("/months?n=8").get_data(as_text=True)

    assert page.count(">2 h</text>") == 1


def _calendar_row(day, project, minutes, task="t"):
    return {"date": day, "project": project, "task": task, "minutes": str(minutes),
            "startTime": "09:00", "endTime": "10:00"}


def _calendar_client(tmp_path, rows=()):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    _write_rows(webhook_receiver.CSV_PATH, rows)
    return webhook_receiver.app.test_client()


def test_recent_month_totals_spans_whole_calendar_months(tmp_path):
    _calendar_client(tmp_path, [
        _calendar_row("20260801", "speasy_x", 60),
        _calendar_row("20260831", "speasy_x", 30),
        _calendar_row("20260901", "speasy_x", 120),
        _calendar_row("20260915", "colibri_dev", 600),
    ])

    months = webhook_receiver.recent_month_totals(today=date(2026, 9, 10), n=2)

    assert months == [
        (date(2026, 9, 1), date(2026, 9, 30), "Septembre 2026", 2.0,
         {"speasy": 120, "colibri": 600}),
        (date(2026, 8, 1), date(2026, 8, 31), "Août 2026", 1.5, {"speasy": 90}),
    ]


def test_recent_month_totals_keeps_empty_months_across_years(tmp_path):
    _calendar_client(tmp_path)

    months = webhook_receiver.recent_month_totals(today=date(2026, 2, 28), n=4)

    assert [m[2] for m in months] == [
        "Février 2026", "Janvier 2026", "Décembre 2025", "Novembre 2025",
    ]
    assert months[0][1] == date(2026, 2, 28)
    assert all(m[3] == 0 and m[4] == {} for m in months)


def test_recent_month_totals_page_moves_the_window_back(tmp_path):
    _calendar_client(tmp_path)

    months = webhook_receiver.recent_month_totals(today=date(2026, 11, 9), n=3, page=1)

    assert [m[2] for m in months] == ["Août 2026", "Juillet 2026", "Juin 2026"]


def test_recent_month_totals_applies_rounding_step(tmp_path):
    _calendar_client(tmp_path, [_calendar_row("20260901", "speasy_x", 10)])

    months = webhook_receiver.recent_month_totals(today=date(2026, 9, 10), n=1, step=30)

    assert months[0][3] == 0.5


def test_week_renderers_accept_hours_format_and_ref_label():
    row = [("Mai 2026", 94.3)]
    custom = webhook_receiver.render_week_svg(
        row, hours_format=webhook_receiver._format_round_hours, ref_label="80 h",
    )
    default = webhook_receiver.render_week_svg(row)

    assert ">94 h</text>" in custom and ">80 h</text>" in custom
    assert ">94:18</text>" in default and ">80 h</text>" not in default

    activity = webhook_receiver.render_activity_week_svg(
        [("Mai 2026", {"speasy": 120})],
        hours_format=webhook_receiver._format_round_hours, ref_label="140 h",
    )
    assert ">2 h</text>" in activity and ">140 h</text>" in activity


def test_calendar_page_shows_one_row_per_month_with_average_in_titles(tmp_path):
    today = date.today()
    client = _calendar_client(tmp_path, [
        _calendar_row(today.strftime("%Y%m%d"), "speasy_x", 130),
    ])

    page = client.get("/calendar?n=4").get_data(as_text=True)

    current = webhook_receiver._FR_MONTHS[today.month - 1].capitalize()
    assert f"{current} {today.year}" in page
    assert "FACTURABLE — 4 MOIS : 2 h ( 1 h / mois)" in page
    assert "ACTIVITÉ — 4 MOIS : 2 h ( 1 h / mois)" in page
    assert page.count(">2 h</text>") == 2      # billable and activity rows
    assert page.count(">0 h</text>") == 6      # three empty months, two charts
    assert ">80 h</text>" in page and ">140 h</text>" in page


def test_calendar_tab_is_active_and_sits_right_after_months(tmp_path):
    client = _calendar_client(tmp_path)

    page = client.get("/calendar").get_data(as_text=True)

    assert 'class="active">Années</a>' in page
    assert page.index(">Semaines</a>") < page.index(">Mois</a>") < page.index(">Années</a>")


def test_calendrier_groups_weeks_months_and_years_as_sub_tabs(tmp_path):
    client = _calendar_client(tmp_path)

    for url, label in (("/weeks", "Semaines"), ("/months", "Mois"), ("/calendar", "Années")):
        page = client.get(url).get_data(as_text=True)
        top, sub = page.split('<nav class="menubar submenu"', 1)
        assert 'href="/weeks" class="active">Calendrier</a>' in top
        assert ">Semaines</a>" not in top
        assert f'class="active">{label}</a>' in sub
        assert sub.index(">Semaines</a>") < sub.index(">Mois</a>") < sub.index(">Années</a>")


def test_leaf_page_has_no_sub_tabs(tmp_path):
    client = _calendar_client(tmp_path)

    page = client.get("/years").get_data(as_text=True)

    assert "submenu" not in page
    assert ">Calendrier</a>" in page


def test_years_tab_is_labelled_bilan_annuel(tmp_path):
    client = _calendar_client(tmp_path)

    page = client.get("/years").get_data(as_text=True)

    assert 'class="active">Bilan Annuel</a>' in page


def test_calendar_page_clamps_n_and_p_and_disables_buttons_at_both_ends(tmp_path):
    client = _calendar_client(tmp_path)
    get = lambda query: client.get(f"/calendar{query}").get_data(as_text=True)  # noqa: E731

    default = get("")
    assert "FACTURABLE — 12 MOIS" in default
    assert "/calendar?n=12&p=1" in default       # older months available
    assert "/calendar?n=12&p=-1" not in default  # newest page

    assert "FACTURABLE — 3 MOIS" in get("?n=1")
    assert "/calendar?n=2" not in get("?n=1")
    assert "FACTURABLE — 60 MOIS" in get("?n=999")
    assert "/calendar?n=61" not in get("?n=999")

    last = webhook_receiver.CALENDAR_MAX_MONTHS // 12
    oldest = get(f"?p={last + 5}")               # clamped to the last page
    assert f"/calendar?n=12&p={last - 1}" in oldest
    assert f"/calendar?n=12&p={last + 1}" not in oldest


def test_elapsed_months_weights_the_current_month_by_its_elapsed_days(tmp_path):
    _calendar_client(tmp_path)
    today = date(2026, 11, 9)

    months = webhook_receiver.recent_month_totals(today=today, n=3)

    assert webhook_receiver._elapsed_months(months, today) == pytest.approx(2 + 9 / 30)


def test_elapsed_months_counts_past_windows_in_full(tmp_path):
    _calendar_client(tmp_path)
    today = date(2026, 11, 9)

    months = webhook_receiver.recent_month_totals(today=today, n=3, page=1)

    assert webhook_receiver._elapsed_months(months, today) == 3


def test_calendar_title_averages_over_elapsed_months():
    title = webhook_receiver._calendar_title("FACTURABLE", 12, 601, 11.3)

    assert title == "FACTURABLE — 12 MOIS : 601 h ( 53 h / mois)"


def test_calendar_page_requires_the_secret(tmp_path, monkeypatch):
    client = _calendar_client(tmp_path)
    monkeypatch.setattr(webhook_receiver, "SECRET", "s3cret")

    assert client.get("/calendar").status_code == 404
    assert client.get("/s3cret/calendar").status_code == 200


def test_months_page_keeps_its_html_title(tmp_path):
    client = _calendar_client(tmp_path)

    assert "<title>4 semaines — " in client.get("/months?n=4").get_data(as_text=True)


ROW = {"date": "20260701", "project": "calipso", "task": "vieux nom",
       "minutes": "25", "startTime": "09:00", "endTime": "09:25"}


def test_update_csv_row_rewrites_fields_and_recomputes_minutes(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    webhook_receiver.update_csv_row(
        ("20260701", "09:00", "calipso", "vieux nom"),
        "speasy", "#12 revue", "09:15", "10:00", csv_path,
    )

    assert read_rows(csv_path) == [{
        "date": "20260701", "project": "speasy", "task": "#12 revue",
        "minutes": "45", "startTime": "09:15", "endTime": "10:00",
    }]


def test_update_csv_row_rejects_unknown_key_without_writing(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    with pytest.raises(webhook_receiver.RowEditError):
        webhook_receiver.update_csv_row(
            ("20260701", "09:00", "calipso", "autre tâche"),
            "speasy", "t", "09:00", "09:30", csv_path,
        )

    assert read_rows(csv_path) == [ROW]


def test_update_csv_row_rejects_end_before_start_without_writing(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    with pytest.raises(webhook_receiver.RowEditError):
        webhook_receiver.update_csv_row(
            ("20260701", "09:00", "calipso", "vieux nom"),
            "calipso", "vieux nom", "09:00", "08:30", csv_path,
        )

    assert read_rows(csv_path) == [ROW]


def test_normalize_hhmm_pads_and_rejects_out_of_range():
    assert webhook_receiver._normalize_hhmm("7:00") == "07:00"
    assert webhook_receiver._normalize_hhmm("7:5") == "07:05"
    assert webhook_receiver._normalize_hhmm("15:30") == "15:30"
    assert webhook_receiver._normalize_hhmm("25:00") is None
    assert webhook_receiver._normalize_hhmm("7:75") is None
    assert webhook_receiver._normalize_hhmm("7h00") is None
    assert webhook_receiver._normalize_hhmm("") is None


def test_add_csv_row_pads_hand_typed_hours_so_text_sort_stays_chronological(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    afternoon = {**ROW, "startTime": "15:30", "endTime": "16:00", "minutes": "30"}
    _write_rows(csv_path, [afternoon])

    row = webhook_receiver.add_csv_row("2026-07-01", "extern", "t", "7:00", "8:30", csv_path)

    assert (row["startTime"], row["endTime"], row["minutes"]) == ("07:00", "08:30", 90)
    starts = sorted((r["startTime"] for r in read_rows(csv_path)), reverse=True)
    assert starts == ["15:30", "07:00"]


def test_update_csv_row_pads_hand_typed_hours(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    webhook_receiver.update_csv_row(
        ("20260701", "09:00", "calipso", "vieux nom"),
        "calipso", "vieux nom", "9:00", "9:40", csv_path,
    )

    assert read_rows(csv_path)[0]["startTime"] == "09:00"
    assert read_rows(csv_path)[0]["endTime"] == "09:40"


def test_update_csv_row_moves_row_to_new_date(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    webhook_receiver.update_csv_row(
        ("20260701", "09:00", "calipso", "vieux nom"),
        "calipso", "vieux nom", "09:00", "09:40", csv_path, date="2026-07-02",
    )

    row = read_rows(csv_path)[0]
    assert (row["date"], row["minutes"]) == ("20260702", "40")


def test_update_csv_row_rejects_bad_date_without_writing(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    with pytest.raises(webhook_receiver.RowEditError):
        webhook_receiver.update_csv_row(
            ("20260701", "09:00", "calipso", "vieux nom"),
            "calipso", "vieux nom", "09:00", "09:40", csv_path, date="02/07/2026",
        )

    assert read_rows(csv_path) == [ROW]


def test_delete_csv_row_removes_only_the_matching_row(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    other = {**ROW, "startTime": "14:00", "endTime": "15:00", "minutes": "60"}
    _write_rows(csv_path, [ROW, other])

    webhook_receiver.delete_csv_row(
        ("20260701", "09:00", "calipso", "vieux nom"), csv_path
    )

    assert read_rows(csv_path) == [other]


def test_delete_csv_row_unknown_key_raises_and_writes_nothing(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])

    with pytest.raises(webhook_receiver.RowEditError):
        webhook_receiver.delete_csv_row(
            ("20260701", "09:00", "calipso", "autre"), csv_path
        )

    assert read_rows(csv_path) == [ROW]


def test_rows_page_lists_rows_and_post_applies_the_edit(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    page = client.get("/rows").get_data(as_text=True)
    assert 'value="calipso"' in page and 'value="vieux nom"' in page

    response = client.post("/rows", data={
        "key_date": "20260701", "key_startTime": "09:00",
        "key_project": "calipso", "key_task": "vieux nom",
        "project": "speasy", "task": "#12 revue",
        "startTime": "09:15", "endTime": "10:00",
    })

    assert response.status_code == 302
    assert response.headers["Location"] == "/rows?ok=1"
    assert read_rows(csv_path) == [{
        "date": "20260701", "project": "speasy", "task": "#12 revue",
        "minutes": "45", "startTime": "09:15", "endTime": "10:00",
    }]


def test_rows_post_delete_removes_the_row(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    assert "Supprimer" in client.get("/rows").get_data(as_text=True)

    response = client.post("/rows", data={
        "key_date": "20260701", "key_startTime": "09:00",
        "key_project": "calipso", "key_task": "vieux nom",
        "project": "calipso", "task": "vieux nom",
        "startTime": "09:00", "endTime": "09:25",
        "action": "delete",
    })

    assert response.status_code == 302
    assert response.headers["Location"] == "/rows?ok=deleted"
    assert read_rows(csv_path) == []
    page = client.get("/rows?ok=deleted").get_data(as_text=True)
    assert "Ligne supprimée." in page


def test_rows_post_add_appends_a_row_with_computed_minutes(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])
    webhook_receiver.CSV_PATH = str(csv_path)
    client = webhook_receiver.app.test_client()

    assert 'name="action" value="add"' in client.get("/rows").get_data(as_text=True)

    response = client.post("/rows", data={
        "action": "add", "date": "2026-07-02",
        "project": "extern_cuisine", "task": "",
        "startTime": "10:00", "endTime": "11:15",
    })

    assert response.status_code == 302
    assert response.headers["Location"] == "/rows?ok=added"
    assert read_rows(csv_path) == [ROW, {
        "date": "20260702", "project": "extern_cuisine", "task": "",
        "minutes": "75", "startTime": "10:00", "endTime": "11:15",
    }]
    assert "Ligne ajoutée." in client.get("/rows?ok=added").get_data(as_text=True)


@pytest.mark.parametrize("fields", [
    # même clé que ROW : refusé plutôt qu'écrasé
    {"date": "2026-07-01", "project": "calipso", "task": "vieux nom",
     "startTime": "09:00", "endTime": "09:40"},
    {"date": "2026-07-02", "project": "perso", "task": "t",
     "startTime": "11:00", "endTime": "10:00"},
    {"date": "2026-07-02", "project": "", "task": "t",
     "startTime": "10:00", "endTime": "11:00"},
    {"date": "02/07/2026", "project": "perso", "task": "t",
     "startTime": "10:00", "endTime": "11:00"},
])
def test_rows_post_add_rejects_invalid_input_without_writing(tmp_path, fields):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [ROW])
    webhook_receiver.CSV_PATH = str(csv_path)

    response = webhook_receiver.app.test_client().post(
        "/rows", data={"action": "add", **fields}
    )

    assert response.headers["Location"].startswith("/rows?err=")
    assert read_rows(csv_path) == [ROW]


# --- reste à facturer (/live, /suivi/synthese) ------------------------------

def test_projects_redirects_to_facturation_activite():
    resp = webhook_receiver.app.test_client().get("/projects")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/facturation/activite")


SUIVI_YML = (
    "commandes:\n"
    "  - {nom: calipso_b, projet: calipso, tjm: 540, debut: '2025-12-05'}\n"
    "  - {nom: speasy, projet: speasy, tjm: 490, debut: '2025-10-01'}\n"
    "factures:\n"
    "  - {id: F1, date: '2026-06-25', commande: speasy, jours: 0.5}\n"
)


def _suivi_client(tmp_path, monkeypatch, rows):
    csv_path = tmp_path / "webhook.csv"
    _write_rows(csv_path, [
        {"startTime": "09:00", "endTime": "10:00", **row} for row in rows
    ])
    yml = tmp_path / "facturation.yml"
    yml.write_text(SUIVI_YML, encoding="utf-8")
    monkeypatch.setattr(webhook_receiver, "CSV_PATH", str(csv_path))
    monkeypatch.setattr(webhook_receiver, "FACTURATION_PATH", str(yml))
    return webhook_receiver.app.test_client()


def test_live_shows_the_synthese_billable_total(tmp_path, monkeypatch):
    client = _suivi_client(tmp_path, monkeypatch, [
        {"date": "20260620", "project": "calipso_iesa", "task": "a",
         "minutes": "480"},
        {"date": "20260620", "project": "speasy_hapi", "task": "c",
         "minutes": "480"},
        {"date": "20260620", "project": "perso", "task": "d", "minutes": "300"},
    ])
    # calipso_b : 1 j × 540 ; speasy : (1 − 0,5 facturé) j × 490 → 785 €
    total = webhook_receiver._format_eur(785)

    live = client.get("/live").get_data(as_text=True)
    synthese = client.get("/suivi/synthese").get_data(as_text=True)
    api = client.get("/api/rows").get_json()

    # le même chiffre aux trois endroits
    assert f'<strong id="billable-total">{total}</strong>' in live
    assert f'<td class="num eur">{total}</td><td></td></tr>' in synthese
    assert api["billable_total"] == total


def test_billable_total_on_live_ignores_the_rounding_cookie(tmp_path,
                                                            monkeypatch):
    # une seule tâche de 8 min, que la règle de facturation porte à 15 min
    client = _suivi_client(tmp_path, monkeypatch, [
        {"date": "20260620", "project": "calipso_iesa", "task": "a",
         "minutes": "8"},
    ])
    # 15 min = 0,03125 j × 540 € = 16,875 €, moins le 0,5 j speasy facturé
    # d'avance (245 €) → −228 €, quel que soit l'arrondi choisi
    expected = webhook_receiver._format_eur(0.03125 * 540 - 0.5 * 490)
    for cookie in ("", "0", "15"):
        client.set_cookie("round", cookie)
        assert client.get("/api/rows").get_json()["billable_total"] == expected


def test_fiscal_year_bounds_starts_on_the_monday_of_september_1st():
    # 2026-09-16 est dans l'année fiscale qui a démarré le 2026-09-01 (mardi) ;
    # le lundi de départ est donc le 2026-08-31.
    start_year, start_monday = webhook_receiver.fiscal_year_bounds(date(2026, 9, 16))
    assert (start_year, start_monday) == (2026, date(2026, 8, 31))

    # avant le 1er septembre : on est encore dans l'année fiscale précédente
    start_year, start_monday = webhook_receiver.fiscal_year_bounds(date(2026, 3, 1))
    assert (start_year, start_monday) == (2025, date(2025, 9, 1))


def test_fiscal_year_bounds_offset_shifts_by_whole_years():
    start_year, _ = webhook_receiver.fiscal_year_bounds(date(2026, 9, 16), offset=-1)
    assert start_year == 2025


def test_fiscal_year_week_hours_sums_a_whole_week_chronologically(tmp_path):
    csv_path = tmp_path / "pomofocus_webhook.csv"
    _write_rows(csv_path, [
        {"date": "20260901", "project": "calipso_iesa", "task": "t",
         "minutes": "60", "startTime": "10:00", "endTime": "11:00"},
        {"date": "20260902", "project": "speasy_core", "task": "t",
         "minutes": "90", "startTime": "10:00", "endTime": "11:30"},
    ])
    webhook_receiver.CSV_PATH = str(csv_path)

    weeks = webhook_receiver.fiscal_year_week_hours(
        date(2026, 8, 31), weeks=2, today=date(2026, 9, 30)
    )

    assert len(weeks) == 2
    assert weeks[0] == (date(2026, 8, 31), date(2026, 9, 6), 2.5)  # 60 + 90 min
    assert weeks[1][0] == date(2026, 9, 7)  # chronologique, pas le plus récent d'abord


def test_year_week_fractions_clamp_to_the_weekly_threshold():
    fractions = webhook_receiver.year_week_fractions([0, 10, 20, 30])
    assert fractions == [0.0, 0.5, 1.0, 1.0]


def test_year_objective_fractions_fill_squares_in_order_regardless_of_distribution():
    # 170h, seuil 20h : 8 carrés pleins puis un carré à 50 %, le reste vide —
    # peu importe comment ces 170h se répartissent réellement dans l'année.
    fractions = webhook_receiver.year_objective_fractions(170, count=10)
    assert fractions == [1.0] * 8 + [0.5] + [0.0]


def test_year_objective_fractions_cap_at_the_objective():
    fractions = webhook_receiver.year_objective_fractions(9999, count=5)
    assert fractions == [1.0] * 5


def test_years_page_shows_both_40_and_52_grids(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    page = client.get("/years").get_data(as_text=True)

    assert "40 + 12 semaines" in page and "52 semaines" in page
    assert "objectif 800h" in page
    assert f"/ {webhook_receiver.YEAR_OBJECTIVE_HOURS}h" in page
    assert "semaine en cours" in page
    assert page.count("<rect") >= 2 * webhook_receiver.YEAR_WEEKS_FULL


def test_years_page_shows_vacation_squares_and_target_cursor(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    page = client.get("/years").get_data(as_text=True)

    assert ">V1</text>" in page and ">V12</text>" in page
    assert webhook_receiver.YEAR_VACATION_FILL in page
    assert "Congés restants" in page
    assert "progress-cursor" in page
    assert "objectif à date" in page


def test_year_grid_uses_given_numbers_above_squares():
    svg = webhook_receiver.render_year_grid_svg([0.0, 0.0, 0.0], 3, numbers=[52, 1, 2])

    assert ">52</text>" in svg
    assert ">1</text>" in svg and ">2</text>" in svg
    assert ">3</text>" not in svg


def test_year_grid_uses_given_colors_per_square():
    svg = webhook_receiver.render_year_grid_svg(
        [1.0, 0.5], 2, fill_colors=["#111111", "#222222"], bg_colors=["#333333", "#444444"]
    )

    assert 'fill="#111111"' in svg and 'fill="#222222"' in svg
    assert 'fill="#333333"' in svg and 'fill="#444444"' in svg
    assert "#3987e5" not in svg and "#2e2e2b" not in svg


def test_year_elapsed_weeks_prorates_the_current_week_on_working_days():
    start = date(2026, 8, 31)  # lundi

    assert webhook_receiver.year_elapsed_weeks(start, date(2026, 8, 31)) == pytest.approx(0.2)
    assert webhook_receiver.year_elapsed_weeks(start, date(2026, 10, 27)) == pytest.approx(8.4)  # mardi, 9e semaine
    assert webhook_receiver.year_elapsed_weeks(start, date(2026, 10, 31)) == pytest.approx(9.0)  # samedi
    assert webhook_receiver.year_elapsed_weeks(start, date(2028, 1, 1)) == 52.0
    assert webhook_receiver.year_elapsed_weeks(start, date(2026, 8, 1)) == 0.0


def test_year_vacation_hours_is_the_stock_minus_the_lag_on_20h_per_week():
    assert webhook_receiver.year_vacation_hours(200, 9) == 240        # en avance : stock intact
    assert webhook_receiver.year_vacation_hours(150, 9) == pytest.approx(210)   # 30h de retard
    assert webhook_receiver.year_vacation_hours(0, 30) == 0.0         # stock épuisé


def test_year_target_hours_follows_800h_over_52_weeks():
    assert webhook_receiver.year_target_hours(0) == 0
    assert webhook_receiver.year_target_hours(26) == pytest.approx(400)
    assert webhook_receiver.year_target_hours(52) == pytest.approx(800)


def test_format_signed_hm():
    assert webhook_receiver._format_signed_hm(4 + 10 / 60) == "+4:10"
    assert webhook_receiver._format_signed_hm(-(17 + 22 / 60)) == "−17:22"
    assert webhook_receiver._format_signed_hm(0) == "+0:00"


def test_years_page_next_year_link_is_disabled_on_the_current_fiscal_year(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()

    page = client.get("/years").get_data(as_text=True)

    assert '<span class="disabled">' in page
    assert 'href="/years?y=-1">' in page       # navigation : seul le lien "précédent"
    assert 'href="/years?y=1">' not in page     # pas de lien "suivant" sur l'année en cours


def test_api_facturation_serves_the_yaml_as_is(tmp_path, monkeypatch):
    yml = tmp_path / "facturation.yml"
    yml.write_text("commandes:\n  - {nom: speasy}\n", encoding="utf-8")
    monkeypatch.setattr(webhook_receiver, "FACTURATION_PATH", str(yml))
    resp = webhook_receiver.app.test_client().get("/api/facturation")
    assert resp.status_code == 200
    assert resp.get_data(as_text=True) == "commandes:\n  - {nom: speasy}\n"
    assert resp.mimetype == "text/yaml"
    assert resp.headers["Cache-Control"] == "no-store"


def test_api_facturation_is_404_without_file(tmp_path, monkeypatch):
    monkeypatch.setattr(webhook_receiver, "FACTURATION_PATH",
                        str(tmp_path / "absent.yml"))
    resp = webhook_receiver.app.test_client().get("/api/facturation")
    assert resp.status_code == 404


@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 11, 23, 7, 30), 0.0),    # lundi avant 8h : rien d'attendu
    (datetime(2026, 11, 23, 13, 0), 2.0),    # lundi 13h : moitié de 8h–18h
    (datetime(2026, 11, 24, 13, 0), 6.0),    # mardi 13h : 4h + 2h
    (datetime(2026, 11, 24, 20, 0), 8.0),    # mardi soir : journée pleine
    (datetime(2026, 11, 28, 10, 0), 20.0),   # samedi : semaine complète
])
def test_expected_week_hours(now, expected):
    assert webhook_receiver.expected_week_hours(now) == pytest.approx(expected)


def test_render_week_svg_draws_expected_marker_on_header():
    marker = webhook_receiver.EXPECTED_MARKER_COLOR
    without = webhook_receiver.render_week_svg([("Mardi 24/11", 2.25)])
    assert marker not in without

    svg = webhook_receiver.render_week_svg([("Mardi 24/11", 2.25)], expected_hours=6)
    assert marker in svg
    assert "attendu : 6:00" in svg


def test_billable_week_svg_marker_only_on_current_week(tmp_path):
    webhook_receiver.CSV_PATH = str(tmp_path / "pomofocus_webhook.csv")
    client = webhook_receiver.app.test_client()
    marker = webhook_receiver.EXPECTED_MARKER_COLOR

    assert marker in client.get("/billable-week.svg").get_data(as_text=True)
    assert marker not in client.get("/billable-week.svg?w=1").get_data(as_text=True)


def test_expected_gap_is_on_the_title_line_left_when_behind_right_when_ahead():
    behind = webhook_receiver.render_week_svg([("Mardi 24/11", 0.0)], expected_hours=6)
    assert re.search(
        rf'<text x="23" y="18" text-anchor="start" [^>]*'
        rf'fill="{webhook_receiver.EXPECTED_MARKER_COLOR}">retard: 6:00</text>', behind)

    ahead = webhook_receiver.render_week_svg([("Mardi 24/11", 7.5)], expected_hours=6)
    assert re.search(
        rf'<text x="{webhook_receiver.WEEK_HOURS_RIGHT_X}" y="18" text-anchor="end" [^>]*'
        rf'fill="{webhook_receiver.EXPECTED_AHEAD_COLOR}">avance: 1:30</text>', ahead)

    on_time = webhook_receiver.render_week_svg([("Mardi 24/11", 6.0)], expected_hours=6)
    assert "retard:" not in on_time and "avance:" not in on_time


def test_expected_gap_has_no_colored_zone_in_the_header_bar():
    svg = webhook_receiver.render_week_svg([("Mardi 24/11", 2.25)], expected_hours=6)
    assert 'opacity=".45"' not in svg


def test_header_bar_centres_done_and_remaining_on_their_own_zones():
    # 12:04 faites, 17:00 attendues : le reste (7:56) se centre entre la fin du
    # remplissage et le bout de la barre, pas après le repère.
    done = 12 + 4 / 60
    svg = webhook_receiver.render_week_svg([("Mardi 24/11", done)], expected_hours=17)
    labels = re.findall(
        r'<text x="([0-9.]+)" [^>]*text-anchor="middle" [^>]*font-weight="700" '
        r'fill="[^"]+">([^<]+)</text>', svg)
    bar_x, bar_w = 20, webhook_receiver.WEEK_BAR_END_X - 20
    inner_x, inner_end = bar_x + 3, bar_x + bar_w - 3
    x_done = webhook_receiver._header_bar_x(done, 20, bar_x, bar_w)
    assert [text for _, text in labels] == ["12:04", "7:56"]
    assert float(labels[0][0]) == pytest.approx((inner_x + x_done) / 2, abs=0.1)
    assert float(labels[1][0]) == pytest.approx((x_done + inner_end) / 2, abs=0.1)


def test_expected_marker_turns_green_once_caught_up():
    behind = webhook_receiver.render_week_svg([("Mardi 24/11", 2.25)], expected_hours=6)
    ahead = webhook_receiver.render_week_svg([("Mardi 24/11", 7.5)], expected_hours=6)
    assert f'stroke="{webhook_receiver.EXPECTED_MARKER_COLOR}" stroke-width="3"' in behind
    assert f'stroke="{webhook_receiver.EXPECTED_AHEAD_COLOR}" stroke-width="3"' in ahead
