from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from framework import stacked_presets
from framework.stacked_presets import PresetError, PresetStore


ROOT = Path(__file__).resolve().parents[1]
PAGE = "2_📈_Stacked_Values_Enhanced Seconds.py"


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "presets.sqlite3"
    monkeypatch.setattr(stacked_presets, "STORE_PATH", path)
    return PresetStore(path)


def test_shared_store_round_trip_and_revisions(store):
    assert store.list() == []
    original = store.save("  Straße ✈️  ", ["C", "B", "A"], ["B", "C"])
    reopened = PresetStore(store.path)
    assert reopened.list() == [original]
    assert (original.name, original.columns, original.exclusions) == (
        "Straße ✈️", ("C", "B", "A"), ("B", "C")
    )
    with pytest.raises(PresetError, match="already exists"):
        reopened.save("STRASSE ✈️", ["A"], [])
    updated = reopened.save("A new name", ["A"], [], previous=original)
    assert updated.id == original.id
    with pytest.raises(PresetError, match="changed or was deleted"):
        store.save("Third name", ["A"], [], previous=original)
    with pytest.raises(PresetError, match="changed or was deleted"):
        store.delete(original)
    store.delete(updated)
    assert reopened.list() == []


def test_concurrent_saves(store):
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda n: PresetStore(store.path).save(f"Preset {n}", ["A"], []), range(12)))
    assert [item.name for item in store.list()] == sorted(f"Preset {n}" for n in range(12))


def test_storage_failures(store, tmp_path):
    invalid = b"corrupt file contents"
    store.path.write_bytes(invalid)
    with pytest.raises(PresetError, match="server operator"):
        store.list()
    with pytest.raises(PresetError, match="server operator"):
        store.save("Example", ["A"], [])
    assert store.path.read_bytes() == invalid

    unsupported = tmp_path / "unsupported.sqlite"
    with sqlite3.connect(unsupported) as db:
        db.execute("PRAGMA user_version = 3")
    db.close()
    with pytest.raises(PresetError, match="Unsupported preset store"):
        PresetStore(unsupported).list()
    with pytest.raises(PresetError, match="permissions"):
        PresetStore(store.path / "preset.sqlite").save("Example", ["A"], [])


def widget(app, kind, label):
    return next(w for w in getattr(app, kind) if w.label == label)


def page(columns):
    app = AppTest.from_file(str(ROOT / "pages" / PAGE))
    app.session_state["df_full"] = pd.DataFrame({c: [0, 1] for c in ["% Time", *columns]})
    return app.run()


def choose(app, preset_id):
    return widget(app, "selectbox", "Preset").select(preset_id).run()


def save_new(app, name):
    widget(app, "button", "Save as new preset").click().run()
    widget(app, "text_input", "Preset name").set_value(name)
    widget(app, "button", "Save new preset").click().run()


def columns(app):
    return widget(app, "multiselect", "Select columns to display")


def mode(app):
    return widget(app, "selectbox", "View mode")


def dirty(app):
    return any("Unsaved changes" in item.value for item in app.markdown)


def test_legacy_presets_keep_current_view_mode_until_updated(store):
    with sqlite3.connect(store.path) as db:
        db.executescript("""
            CREATE TABLE presets (
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE, columns_json TEXT NOT NULL,
                exclusions_json TEXT NOT NULL
            );
            INSERT INTO presets VALUES ('old', 1, 'Older preset', 'older preset', '["A"]', '[]');
            PRAGMA user_version = 1;
        """)
    db.close()
    assert store.list()[0].view_mode is None
    app = page(["A"])
    mode(app).select("Full").run()
    choose(app, "old")
    widget(app, "button", "Discard and switch").click().run()
    assert mode(app).value == "Full"
    assert not dirty(app)
    mode(app).select("Stacked by All").run()
    widget(app, "button", "Save preset").click().run()
    widget(app, "button", "Save changes").click().run()
    assert store.list()[0].view_mode == "Stacked by All"
    mode(app).select("Full").run()
    widget(app, "button", "Reload saved preset").click().run()
    widget(app, "button", "Discard and switch").click().run()
    assert mode(app).value == "Stacked by All"
    assert not app.exception


def test_presets_save_hidden_exclusions_and_apply_in_another_session(store):
    author = page(["A", "B", "C"])
    reader = page(["A", "B"])
    assert widget(author, "button", "Save as new preset").disabled
    columns(author).set_value(["C", "B", "A"]).run()
    mode(author).select("Stacked by All").run()
    widget(author, "multiselect", "Exclusion rule").set_value(["B", "C"]).run()
    mode(author).select("Full").run()
    save_new(author, "Flight ✈️")
    saved, = store.list()
    assert saved.exclusions == ("B", "C")
    assert widget(author, "selectbox", "Preset").value == saved.id
    assert not dirty(author)

    reader.run()
    assert widget(reader, "selectbox", "Preset").options == ["Custom view", "Flight ✈️"]
    assert columns(reader).value == []
    choose(reader, saved.id)
    assert columns(reader).value == ["B", "A"]
    assert any(item.value.startswith("Unavailable display columns") and item.value.endswith("C")
               for item in reader.text)
    assert any("Exclusions omitted" in item.value and item.value.endswith("C") for item in reader.text)
    assert not dirty(reader)
    assert mode(reader).value == "Full"
    mode(reader).select("Stacked by All").run()
    assert widget(reader, "multiselect", "Exclusion rule").value == ["B"]
    assert columns(author).value == ["C", "B", "A"]
    assert not author.exception and not reader.exception


def test_partial_apply_and_reduced_overwrite_confirmation(store):
    partial = store.save("Partial", ["C", "B"], ["B"], view_mode="Stacked by All")
    unrelated = store.save("Unrelated", ["Z"], [])
    app = page(["A", "B"])
    choose(app, partial.id)
    assert columns(app).value == ["B"]
    assert widget(app, "multiselect", "Exclusion rule").value == []
    assert any(item.value.endswith("B") and "Exclusions omitted" in item.value for item in app.text)

    choose(app, unrelated.id)
    assert columns(app).value == ["B"]
    assert widget(app, "selectbox", "Preset").value == partial.id
    assert any("None of this preset" in item.value for item in app.warning)

    widget(app, "button", "Save preset").click().run()
    assert widget(app, "button", "Save changes").disabled
    widget(app, "button", "Cancel").click().run()
    assert store.list() == [partial, unrelated]
    widget(app, "button", "Save preset").click().run()
    widget(app, "checkbox", "Replace the saved configuration").check().run()
    widget(app, "button", "Save changes").click().run()
    assert store.list()[0].columns == ("B",)
    assert store.list()[0].exclusions == ()
    assert store.list()[0].revision == 2
    assert not app.exception


def test_save_rename_copy_and_confirm_delete_from_page(store):
    preset = store.save("Original", ["A"], [])
    app = page(["A", "B"])
    choose(app, preset.id)
    columns(app).set_value(["B"]).run()
    widget(app, "button", "Save preset").click().run()
    name = widget(app, "text_input", "Preset name")
    assert name.value == "Original"
    name.set_value(" ")
    widget(app, "button", "Save changes").click().run()
    assert any("printable characters" in item.value for item in app.error)
    assert widget(app, "text_input", "Preset name").value == " "
    widget(app, "text_input", "Preset name").set_value("Renamed")
    widget(app, "button", "Save changes").click().run()
    renamed, = store.list()
    assert (renamed.id, renamed.name, renamed.columns, renamed.revision) == (preset.id, "Renamed", ("B",), 2)
    assert not dirty(app)

    save_new(app, "Copy")
    copy = store.list()[0]
    assert copy.name == "Copy" and copy.id != renamed.id and copy.columns == renamed.columns
    assert widget(app, "selectbox", "Preset").value == copy.id
    widget(app, "button", "Delete preset").click().run()
    widget(app, "button", "Cancel").click().run()
    assert store.list() == [copy, renamed]
    widget(app, "button", "Delete preset").click().run()
    assert any("Delete “Copy”" in item.value for item in app.text)
    app.button(key="confirm_preset_delete").click().run()
    assert store.list() == [renamed]
    assert widget(app, "selectbox", "Preset").value == ""
    assert columns(app).value == ["B"]
    assert not app.exception


def test_concurrent_update_and_delete_preserve_table_edits(store):
    preset = store.save("Original", ["A"], [])
    app = page(["A", "B"])
    choose(app, preset.id)
    columns(app).set_value(["B"]).run()
    widget(app, "button", "Save preset").click().run()
    updated = store.save("Elsewhere", ["A"], [], previous=preset)
    widget(app, "button", "Save changes").click().run()
    assert any("changed or was deleted" in item.value for item in app.error)
    widget(app, "button", "Cancel").click().run()
    assert widget(app, "button", "Save preset").disabled
    assert any("Revision 2 is available" in item.value for item in app.warning)
    assert columns(app).value == ["B"]
    widget(app, "button", "Reload saved preset").click().run()
    widget(app, "button", "Discard and switch").click().run()
    assert columns(app).value == ["A"] and not dirty(app)

    columns(app).set_value(["B"]).run()
    store.delete(updated)
    app.run()
    assert columns(app).value == ["B"] and dirty(app)
    assert widget(app, "selectbox", "Preset").value == ""
    assert any("active preset was deleted" in item.value for item in app.warning)
    assert not app.exception


def test_presets_survive_navigation_and_clear(store):
    preset = store.save("Flight", ["B", "A"], ["B"])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    app.session_state["df_full"] = pd.DataFrame({"% Time": [0], "A": [1], "B": [2]})
    app.switch_page(f"pages/{PAGE}").run()
    choose(app, preset.id)
    app.switch_page("Load CSV.py").run()
    app.switch_page(f"pages/{PAGE}").run()
    assert columns(app).value == ["B", "A"]
    assert widget(app, "selectbox", "Preset").value == preset.id

    app.switch_page("Load CSV.py").run()
    widget(app, "button", "Clear dataset").click().run()
    assert "df_full" not in app.session_state
    assert store.list() == [preset]
    app.session_state["df_full"] = pd.DataFrame({"% Time": [0], "A": [1], "B": [2]})
    app.switch_page(f"pages/{PAGE}").run()
    assert widget(app, "selectbox", "Preset").options == ["Custom view", "Flight"]
    assert columns(app).value == []
    assert not app.exception


def test_switch_prompts_for_custom_and_saved_edits_and_clears_dirty_on_revert(store):
    first = store.save("First", ["B", "A"], ["B"], view_mode="Stacked by All")
    second = store.save("Second", ["A", "B"], [], view_mode="Full")
    app = page(["A", "B"])

    columns(app).set_value(["A"]).run()
    choose(app, first.id)
    assert widget(app, "selectbox", "Preset").value == ""
    widget(app, "button", "Cancel").click().run()
    assert columns(app).value == ["A"] and dirty(app)
    choose(app, first.id)
    widget(app, "button", "Discard and switch").click().run()
    assert widget(app, "selectbox", "Preset").value == first.id
    assert columns(app).value == ["B", "A"] and not dirty(app)

    widget(app, "multiselect", "Exclusion rule").set_value([]).run()
    assert dirty(app)
    choose(app, second.id)
    assert widget(app, "selectbox", "Preset").value == first.id
    widget(app, "button", "Cancel").click().run()
    assert mode(app).value == "Stacked by All"
    assert widget(app, "multiselect", "Exclusion rule").value == []
    widget(app, "multiselect", "Exclusion rule").set_value(["B"]).run()
    assert not dirty(app)

    choose(app, second.id)
    assert columns(app).value == ["A", "B"] and mode(app).value == "Full"
    assert not dirty(app)
    choose(app, "")
    assert columns(app).value == ["A", "B"] and dirty(app)
    assert not app.exception


def test_existing_preset_named_custom_view_is_distinguishable(store):
    saved = store.save("Custom view", ["A"], [])
    app = page(["A"])
    assert widget(app, "selectbox", "Preset").options == ["Custom view (no preset)", "Custom view"]
    choose(app, saved.id)
    assert columns(app).value == ["A"]
