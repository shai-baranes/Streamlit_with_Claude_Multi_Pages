from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from framework import column_associations, criteria_store, stacked_presets
from framework.column_associations import AssociationError, AssociationStore, resolve_columns, search_columns
from framework.data import Dataset


PAGE = Path(__file__).resolve().parents[1] / "pages" / "2_📚_Stacked_Values.py"
POSITION = ("M_POS_LONG", "M_POS_LAT", "M_POS_ALT", "smc_pos_lon", "smc_pos_lat", "smc_pos_alt")
GPS = ("GPS_X", "GPS_Y", "GPS_Z")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(column_associations, "STORE_PATH", tmp_path / "associations.sqlite3")
    monkeypatch.setattr(stacked_presets, "STORE_PATH", tmp_path / "presets.sqlite3")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", tmp_path / "criteria_password.txt")
    return AssociationStore()


def test_many_to_many_and_header_resolution(store):
    assert store.list() == []
    assert not store.path.exists()
    store.save(["position", "location"], POSITION)
    store.save(["height", "altitude"], ["M_POS_ALT", "smc_pos_alt"])
    store.save(["POSITION", "GPS"], [*GPS, "M_POS_ALT"])
    rows = AssociationStore(store.path).list()
    assert search_columns(rows, " POS ") == (*POSITION, *GPS)
    assert search_columns(rows, "LOCATION") == POSITION
    assert search_columns(rows, "gps") == (*GPS, "M_POS_ALT")
    assert search_columns(rows, "hei") == ("M_POS_ALT", "smc_pos_alt")
    assert search_columns(rows, "") == ()
    with pytest.raises(AssociationError, match="already exists"):
        store.save(["LOCATION", "Position"], list(reversed(POSITION)))
    # The exact unloaded header takes priority over the loaded case variant.
    matches = resolve_columns(
        ["M_POS_ALT", "smc_pos_alt", "gps_x", "missing", "Mixed"],
        ["M_POS_ALT", "smc_pos_alt", "smc_pos_alt", "GPS_X", "MIXED", "mixed"],
        ["M_POS_ALT", "smc_pos_alt", "GPS_X", "mixed"],
    )
    assert matches.loaded == ("M_POS_ALT", "GPS_X")
    assert matches.unloaded == ("smc_pos_alt",)
    assert matches.missing == ("missing",)
    assert matches.ambiguous == (("Mixed", ("MIXED", "mixed")),)
    assert resolve_columns(["Mixed"], ["MIXED", "mixed"], ["mixed"], {"Mixed": "mixed"}).loaded == ("mixed",)
    assert resolve_columns(["smc_pos_alt"], ["smc_pos_alt"], ["smc_pos_alt"]).loaded == ("smc_pos_alt",)


def test_protected_edits_current_password_and_overlapping_rows(store):
    original = store.save(["position", "location"], POSITION)
    other = store.save(["position", "GPS"], GPS)
    criteria_store.PASSWORD_PATH.write_text("alpha\n", encoding="ascii")
    added = store.save([*original.keys, "coordinates"], [*original.columns, "extra"], previous=original)
    with pytest.raises(AssociationError, match="Confirm"):
        store.save(["position"], POSITION, previous=added)
    with pytest.raises(AssociationError, match="Incorrect"):
        store.save(["position"], POSITION, previous=added, password="wrong", expected_protection=True)
    criteria_store.PASSWORD_PATH.write_text("beta\n", encoding="ascii")
    with pytest.raises(AssociationError, match="Incorrect"):
        store.delete(other, password="alpha", expected_protection=True)
    updated = store.save(["GPS"], GPS, previous=other, password="beta", expected_protection=True)
    assert search_columns(store.list(), "position") == (*POSITION, "extra")
    assert search_columns(store.list(), "gps") == GPS
    with pytest.raises(AssociationError, match="changed or was deleted"):
        store.delete(other, password="beta", expected_protection=True)
    criteria_store.PASSWORD_PATH.write_text("", encoding="ascii")
    with pytest.raises(AssociationError, match="protection changed"):
        store.delete(updated, password="beta", expected_protection=True)
    store.delete(updated, expected_protection=False)
    assert store.list() == [added]


def test_concurrent_creation_and_stale_edits(store):
    original = store.save(["x"], ["A"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: AssociationStore(store.path).save(["x"], [f"C{i}"]), range(8)))
    assert len(store.list()) == 9
    updated = store.save(["x", "y"], ["A"], previous=original)
    with pytest.raises(AssociationError, match="changed or was deleted"):
        store.save(["x"], ["A", "B"], previous=original)
    assert updated in store.list()


def widget(app, kind, label):
    return next(w for w in getattr(app, kind) if w.label == label)


def available_checks(app):
    return {w.key.split(":checked:", 1)[1]: w for w in app.checkbox
            if w.key and ":association:" in w.key and ":checked:" in w.key}


def page(tmp_path, loaded, headers):
    frame = pd.DataFrame({name: [0, 1, 2] for name in ["% Time", *loaded]})
    dataset = Dataset(tmp_path / "test.csv", "test", ["% Time", *headers],
                      list(frame.columns), frame, "test-version")
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset
    app.session_state["df_full"] = frame
    return app.run()


def test_page_search_and_session_isolation(store, tmp_path):
    store.save(["height", "altitude"], ["M_POS_ALT", "smc_pos_alt", "RADAR_ALT", "absent"])
    store.save(["HEIGHT", "position"], ["M_POS_ALT"])
    author = page(tmp_path, ["anchor", "M_POS_ALT", "smc_pos_alt"], ["anchor", "M_POS_ALT", "smc_pos_alt", "RADAR_ALT"])
    reader = page(tmp_path, ["anchor", "smc_pos_alt"], ["anchor", "smc_pos_alt"])
    widget(author, "multiselect", "Select columns to display").set_value(["anchor"]).run()
    widget(author, "button", "Semantic search").click().run()
    search = widget(author, "selectbox", "Search association keys")
    assert search.options == ["altitude", "height", "position"]
    assert search.proto.accept_new_options
    # AppTest cannot submit custom selectbox options. The pure search tests and
    # browser checks exercise arbitrary partial queries.
    search.set_value("height").run()
    assert list(available_checks(author)) == ["M_POS_ALT", "smc_pos_alt"]
    assert any("In CSV but not loaded" in caption.value for caption in author.caption)
    assert any("RADAR_ALT" in text.value for text in author.text)
    assert any("absent" in text.value for text in author.text)
    widget(author, "button", "Select all (2)").click().run()
    widget(author, "button", "Add selected (2)").click().run()
    assert widget(author, "multiselect", "Select columns to display").value == ["anchor", "M_POS_ALT", "smc_pos_alt"]
    assert widget(reader, "multiselect", "Select columns to display").value == []
    widget(reader, "button", "Semantic search").click().run()
    widget(reader, "selectbox", "Search association keys").set_value("height").run()
    assert list(available_checks(reader)) == ["smc_pos_alt"]
    available_checks(reader)["smc_pos_alt"].check().run()
    widget(reader, "button", "Add selected (1)").click().run()
    assert widget(reader, "multiselect", "Select columns to display").value == ["smc_pos_alt"]
    assert not author.exception and not reader.exception


def test_page_only_reads_dictionary_on_demand(store, tmp_path, monkeypatch):
    def unexpected_read(self):
        pytest.fail("The closed search must not read the dictionary.")

    monkeypatch.setattr(AssociationStore, "list", unexpected_read)
    app = page(tmp_path, ["A", "B"], ["A", "B", "C"])
    widget(app, "multiselect", "Select columns to display").set_value(["A", "B"]).run()
    widget(app, "selectbox", "View mode").set_value("Stacked by All").run()
    widget(app, "multiselect", "Exclusion rule").set_value(["B"]).run()
    assert not app.exception and not store.path.exists()


def test_page_ambiguous_header_preserves_exclusions(store, tmp_path):
    store.save(["altitude"], ["Mixed"])
    app = page(tmp_path, ["A", "B", "MIXED", "mixed"], ["A", "B", "MIXED", "mixed"])
    widget(app, "multiselect", "Select columns to display").set_value(["A", "B"]).run()
    widget(app, "selectbox", "View mode").set_value("Stacked by All").run()
    widget(app, "multiselect", "Exclusion rule").set_value(["B"]).run()
    widget(app, "button", "Semantic search").click().run()
    widget(app, "selectbox", "Search association keys").set_value("altitude").run()
    assert not available_checks(app)
    widget(app, "selectbox", "Resolve Mixed").select("mixed").run()
    widget(app, "button", "Select all (1)").click().run()
    widget(app, "button", "Add selected (1)").click().run()
    assert widget(app, "multiselect", "Select columns to display").value == ["A", "B", "mixed"]
    assert widget(app, "multiselect", "Exclusion rule").value == ["B"]
    assert widget(app, "selectbox", "View mode").value == "Stacked by All"
    assert not app.exception


def test_checkbox_filter_preserves_hidden_selections_and_order(store, tmp_path):
    columns = ["M_POS_LONG", "M_POS_ALT", "smc_pos_alt", *[f"POS_{i}" for i in range(27)]]
    store.save(["position"], columns)
    store.save(["height"], columns[1:3])
    app = page(tmp_path, columns, columns)
    widget(app, "button", "Semantic search").click().run()
    widget(app, "selectbox", "Search association keys").set_value("position").run()
    assert list(available_checks(app)) == columns
    available_checks(app)["M_POS_LONG"].check().run()
    widget(app, "text_input", "Filter columns").set_value("alt").run()
    assert list(available_checks(app)) == columns[1:3]
    widget(app, "button", "Select all filtered (2)").click().run()
    assert all(w.value for w in available_checks(app).values())
    assert widget(app, "button", "Select all filtered (2)").disabled
    assert any("3 selected · 1 hidden by filter" in caption.value for caption in app.caption)
    assert widget(app, "multiselect", "Select columns to display").value == []
    widget(app, "text_input", "Filter columns").set_value("unmatched").run()
    assert not available_checks(app)
    assert not widget(app, "button", "Add selected (3)").disabled
    widget(app, "text_input", "Filter columns").set_value("").run()
    assert [name for name, w in available_checks(app).items() if w.value] == columns[:3]
    widget(app, "text_input", "Filter columns").set_value("ALT").run()
    widget(app, "button", "Add selected (3)").click().run()
    assert widget(app, "multiselect", "Select columns to display").value == columns[:3]
    widget(app, "button", "Semantic search").click().run()
    widget(app, "selectbox", "Search association keys").set_value("position").run()
    assert not any(w.value for w in available_checks(app).values())
    available_checks(app)["POS_0"].check().run()
    widget(app, "selectbox", "Search association keys").set_value("height").run()
    assert not available_checks(app)
    widget(app, "selectbox", "Search association keys").set_value("position").run()
    assert not any(w.value for w in available_checks(app).values())
    available_checks(app)["POS_1"].check().run()
    widget(app, "button", "Close").click().run()
    widget(app, "button", "Semantic search").click().run()
    widget(app, "selectbox", "Search association keys").set_value("position").run()
    assert not any(w.value for w in available_checks(app).values())
    assert not app.exception


def test_page_manage_and_protected_confirmation(store, tmp_path):
    app = page(tmp_path, ["M_POS_ALT"], ["M_POS_ALT", "RADAR_ALT"])
    widget(app, "button", "Manage associations").click().run()
    widget(app, "text_input", "Association keys").set_value("height, altitude")
    available_checks(app)["M_POS_ALT"].check().run()
    available_checks(app)["RADAR_ALT"].check().run()
    widget(app, "text_area", "Additional column names (one per line)").set_value("smc_pos_alt")
    widget(app, "button", "Review changes").click().run()
    assert not store.list()
    widget(app, "button", "Back to edit").click().run()
    assert widget(app, "text_input", "Association keys").value == "height, altitude"
    assert widget(app, "text_area", "Additional column names (one per line)").value == "smc_pos_alt"
    assert available_checks(app)["RADAR_ALT"].value
    widget(app, "button", "Review changes").click().run()
    widget(app, "button", "Confirm save").click().run()
    row, = store.list()
    assert row.keys == ("height", "altitude")
    assert row.columns == ("M_POS_ALT", "RADAR_ALT", "smc_pos_alt")
    criteria_store.PASSWORD_PATH.write_text("secret\n", encoding="ascii")
    widget(app, "button", "Manage associations").click().run()
    widget(app, "segmented_control", "Choose an action").set_value("Edit existing").run()
    widget(app, "selectbox", "Saved row").select(row.id).run()
    widget(app, "text_input", "Association keys").set_value("height")
    widget(app, "button", "Review changes").click().run()
    widget(app, "text_input", "Deletion password").set_value("wrong")
    widget(app, "button", "Confirm save").click().run()
    assert store.list() == [row]
    assert any("Incorrect deletion password" in error.value for error in app.error)
    widget(app, "text_input", "Deletion password").set_value("secret")
    widget(app, "button", "Confirm save").click().run()
    assert store.list()[0].keys == ("height",)
    assert not app.exception


def test_page_stale_preview_and_unprotected_delete(store, tmp_path):
    row = store.save(["height"], ["M_POS_ALT"])
    app = page(tmp_path, ["M_POS_ALT"], ["M_POS_ALT"])
    widget(app, "button", "Manage associations").click().run()
    widget(app, "segmented_control", "Choose an action").set_value("Edit existing").run()
    widget(app, "selectbox", "Saved row").select(row.id).run()
    widget(app, "button", "Delete row").click().run()
    assert any("password protection is off" in warning.value for warning in app.warning)
    latest = store.save(["height", "altitude"], ["M_POS_ALT"], previous=row)
    widget(app, "button", "Confirm delete").click().run()
    assert store.list() == [latest]
    widget(app, "button", "Reload row").click().run()
    assert widget(app, "text_input", "Association keys").value == "height, altitude"
    widget(app, "button", "Delete row").click().run()
    widget(app, "button", "Confirm delete").click().run()
    assert store.list() == []
    assert not app.exception


def test_manage_independent_drafts_and_save_with_other_drafts(store, tmp_path):
    first = store.save(["position"], ["A", "previous CSV name"])
    second = store.save(["position"], ["B"])
    app = page(tmp_path, ["A"], ["A", "B", "C"])
    other = page(tmp_path, ["A"], ["A", "B", "C"])
    widget(app, "button", "Manage associations").click().run()
    widget(app, "text_input", "Association keys").set_value("height, altitude").run()
    available_checks(app)["A"].check().run()
    widget(app, "text_area", "Additional column names (one per line)").set_value(" C \nA").run()
    widget(app, "segmented_control", "Choose an action").set_value("Edit existing").run()
    widget(app, "selectbox", "Saved row").select(first.id).run()
    assert available_checks(app)["previous CSV name"].value
    widget(app, "text_input", "Association keys").set_value("position, location").run()
    widget(app, "selectbox", "Saved row").select(second.id).run()
    widget(app, "text_input", "Association keys").set_value("position, GPS").run()
    widget(app, "selectbox", "Saved row").select(first.id).run()
    assert widget(app, "text_input", "Association keys").value == "position, location"
    widget(app, "button", "Delete row").click().run()
    widget(app, "button", "Back to edit").click().run()
    assert widget(app, "text_input", "Association keys").value == "position, location"
    widget(app, "button", "Review changes").click().run()
    widget(app, "button", "Confirm save").click().run()
    assert widget(app, "segmented_control", "Choose an action").value == "Add new"
    assert widget(app, "text_input", "Association keys").value == "height, altitude"
    assert widget(app, "text_area", "Additional column names (one per line)").value == " C \nA"
    assert available_checks(app)["A"].value
    assert len(store.list()) == 2

    widget(other, "button", "Manage associations").click().run()
    assert widget(other, "text_input", "Association keys").value == ""
    widget(app, "button", "Review changes").click().run()
    widget(app, "button", "Confirm save").click().run()
    assert widget(app, "selectbox", "Saved row").value == second.id
    assert widget(app, "text_input", "Association keys").value == "position, GPS"
    assert store.list()[-1].columns == ("A", " C ")
    widget(app, "button", "Close").click().run()
    widget(app, "button", "Manage associations").click().run()
    assert widget(app, "text_input", "Association keys").value == ""
    widget(app, "segmented_control", "Choose an action").set_value("Edit existing").run()
    widget(app, "selectbox", "Saved row").select(second.id).run()
    assert widget(app, "text_input", "Association keys").value == "position"
    assert not app.exception


def test_manage_wide_checklist_keeps_checks_across_filters_and_pages(store, tmp_path):
    columns = [f"signal_{i:03}" for i in range(120)]
    app = page(tmp_path, [columns[0]], columns)
    widget(app, "button", "Manage associations").click().run()
    assert len(available_checks(app)) <= 48
    widget(app, "text_input", "Association keys").set_value("signal").run()
    available_checks(app)[columns[0]].check().run()
    widget(app, "button", "Next").click().run()
    available_checks(app)[columns[50]].check().run()
    # AppTest cannot type into Components v2. Simulate the component's
    # value update here and exercise actual typing in the browser.
    filter_key = next(iter(available_checks(app).values())).key.split(":checked:", 1)[0] + ":filter"
    app.session_state[filter_key] = {"value": "signal_11"}
    app.run()
    widget(app, "button", "Select all filtered").click().run()
    app.session_state[filter_key] = {"value": ""}
    app.run()
    assert available_checks(app)[columns[0]].value
    widget(app, "button", "Review changes").click().run()
    widget(app, "button", "Back to edit").click().run()
    widget(app, "button", "Review changes").click().run()
    widget(app, "button", "Confirm save").click().run()
    assert store.list()[0].columns == (columns[0], columns[50], *columns[110:])
    assert not app.exception
