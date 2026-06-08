import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mfp import (
    HTTPClient,
    MyFitnessPalClient,
    RecentParser,
    SearchParser,
    extract_csrf,
    extract_input_value,
    main,
    meal_id,
)


def test_extract_csrf_from_input():
    html = '<input name="authenticity_token" value="abc123" type="hidden">'
    assert extract_csrf(html) == "abc123"


def test_extract_input_value_by_name():
    html = '<input type="submit" name="add" value="Add Checked">'
    assert extract_input_value(html, "add") == "Add Checked"


def test_meal_names_and_numbers():
    assert meal_id("breakfast") == 0
    assert meal_id("dinner") == 4
    assert meal_id("5") == 5


def test_search_parser_extracts_result_contract():
    html = """
    <ul id="matching">
      <li class="matched-food">
        <div class="search-title-container">
          <a class="search" data-external-id="238335819526077"
             data-version="54708762766949" data-verified="true"
             data-weight-ids="3169330448,3169330452"
             href="/food/update_servings/238335819526077">Banana</a>
        </div>
        <div>1 medium, 114 calories</div>
      </li>
    </ul>
    """
    parser = SearchParser()
    parser.feed(html)
    result = parser.results[0]
    assert result.food_id == "238335819526077"
    assert result.version == "54708762766949"
    assert result.weight_ids == ["3169330448", "3169330452"]
    assert result.verified is True
    assert result.description == "1 medium, 114 calories"


def test_recent_parser_extracts_favorite_inputs():
    html = """
    <input id="favorites_50_food_id" name="favorites[50][food_id]" value="123" type="hidden">
    <input id="favorites_50_checked" name="favorites[50][checked]" type="checkbox">
    Egg
    <input id="favorites_50_quantity" name="favorites[50][quantity]" type="text">
    <select id="favorites_50_weight_id" name="favorites[50][weight_id]">
      <option value="1">1 egg</option>
      <option value="2">1 cup</option>
    </select>
    """
    parser = RecentParser()
    parser.feed(html)
    items = parser.finalize()
    assert items[0].item_id == "50"
    assert items[0].food_id == "123"
    assert items[0].checked_name == "favorites[50][checked]"
    assert items[0].quantity_name == "favorites[50][quantity]"
    assert items[0].weight_name == "favorites[50][weight_id]"
    assert items[0].weight_options == [("1", "1 egg"), ("2", "1 cup")]


def test_build_log_recent_payload_redacts_nothing_in_builder():
    parser = RecentParser()
    parser.feed(
        """
        <input name="authenticity_token" value="token123" type="hidden">
        <input name="add" value="Add Checked" type="submit">
        <input name="favorites[50][food_id]" value="123" type="hidden">
        <input name="favorites[50][checked]" type="checkbox">
        Egg
        <input name="favorites[50][quantity]" type="text">
        <select name="favorites[50][weight_id]"><option value="1">1 egg</option></select>
        """
    )
    item = parser.finalize()[0]
    client = MyFitnessPalClient(HTTPClient())
    payload = client.build_log_recent_payload(
        page='<input name="authenticity_token" value="token123"><input name="add" value="Add Checked">',
        item=item,
        date="2024-01-15",
        meal=0,
        quantity="2",
        weight_id="1",
    )
    assert payload == {
        "authenticity_token": "token123",
        "meal": "0",
        "date": "2024-01-15",
        "add": "Add Checked",
        "favorites[50][checked]": "1",
        "favorites[50][quantity]": "2",
        "favorites[50][weight_id]": "1",
        "favorites[50][food_id]": "123",
    }


def test_log_recent_page_file_dry_run_without_auth(tmp_path, capsys):
    page = tmp_path / "add-food.html"
    page.write_text(
        """
        <input name="authenticity_token" value="token123" type="hidden">
        <input name="add" value="Add Checked" type="submit">
        <input name="favorites[50][food_id]" value="123" type="hidden">
        <input name="favorites[50][checked]" type="checkbox">
        Egg
        <input name="favorites[50][quantity]" type="text">
        <select name="favorites[50][weight_id]"><option value="1">1 egg</option></select>
        """,
        encoding="utf-8",
    )
    code = main(
        [
            "log-recent",
            "--page-file",
            str(page),
            "--meal",
            "breakfast",
            "--date",
            "2024-01-15",
            "--quantity",
            "2",
        ]
    )
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["dry_run"] is True
    assert output["payload"]["authenticity_token"] == "<redacted>"
    assert output["payload"]["favorites[50][food_id]"] == "123"
    assert output["payload"]["favorites[50][quantity]"] == "2"


def test_doctor_reports_auth_and_offline_smoke(capsys):
    fixture = ROOT / "fixtures" / "add-food-recent.html"
    code = main(["doctor", "--page-file", str(fixture), "--date", "2024-01-15"])
    output = json.loads(capsys.readouterr().out)
    assert code == 0
    assert output["auth"]["cookie_header_configured"] is False
    assert output["auth"]["cookie_jar_configured"] is False
    assert output["offline_recent"]["ok"] is True
    assert output["offline_recent"]["recent_items"] == 1
    assert output["offline_recent"]["dry_run"]["payload"]["authenticity_token"] == "<redacted>"


def test_jsonable_search_result():
    parser = SearchParser()
    parser.feed('<li class="matched-food"><a class="search" href="/food/update_servings/1">A</a></li>')
    assert json.dumps(parser.results[0].__dict__)
