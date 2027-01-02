"""selector_match.py の単体テスト（純粋関数なので Qt 不要）。"""

from __future__ import annotations

from qgis_puppeteer.selector_match import (
    label_forms,
    record_matches_selector,
)

# ============================================================
# record_matches_selector
# ============================================================


class TestRecordMatchesSelector:
    def test_empty_selector_matches_anything(self) -> None:
        rec = {"class": "QPushButton", "object_name": "ok"}
        assert record_matches_selector(rec, {}) is True

    def test_single_key_match(self) -> None:
        rec = {"class": "QPushButton", "object_name": "ok"}
        assert record_matches_selector(rec, {"class": "QPushButton"}) is True
        assert record_matches_selector(rec, {"class": "QLineEdit"}) is False

    def test_and_semantics(self) -> None:
        rec = {"class": "QPushButton", "object_name": "ok"}
        # 両方一致 → True
        assert record_matches_selector(rec, {"class": "QPushButton", "object_name": "ok"}) is True
        # 片方ミスマッチ → False
        assert (
            record_matches_selector(rec, {"class": "QPushButton", "object_name": "cancel"}) is False
        )

    def test_label_and_placeholder_match(self) -> None:
        # 拡張 selector key の前方互換
        rec = {
            "class": "QLineEdit",
            "object_name": "",
            "label": "Username",
            "placeholder": "Enter your name",
        }
        assert record_matches_selector(rec, {"label": "Username"}) is True
        assert record_matches_selector(rec, {"placeholder": "Enter your name"}) is True
        assert record_matches_selector(rec, {"label": "Password"}) is False

    def test_missing_field_treated_as_mismatch(self) -> None:
        # selector が要求するキーが record に無ければミスマッチ扱い
        rec = {"class": "QLineEdit"}  # label 欠落
        assert record_matches_selector(rec, {"label": "Username"}) is False

    def test_ignores_non_match_keys(self) -> None:
        # `index` / `scope` / `root_object_name` 等は match 判定では無視
        rec = {"class": "QPushButton"}
        assert (
            record_matches_selector(rec, {"class": "QPushButton", "index": 5, "scope": "modal"})
            is True
        )


class TestTextContains:
    def test_partial_match(self) -> None:
        rec = {"class": "QPushButton", "text": "保存(&S)"}
        assert record_matches_selector(rec, {"text_contains": "保存"}) is True
        assert record_matches_selector(rec, {"text_contains": "(&S)"}) is True
        assert record_matches_selector(rec, {"text_contains": "削除"}) is False

    def test_with_other_keys_anded(self) -> None:
        rec = {"class": "QPushButton", "text": "保存(&S)"}
        # AND セマンティクスで他キーと併用可能
        assert (
            record_matches_selector(rec, {"class": "QPushButton", "text_contains": "保存"}) is True
        )
        assert record_matches_selector(rec, {"class": "QLabel", "text_contains": "保存"}) is False

    def test_no_text_field_is_false(self) -> None:
        rec = {"class": "QFrame"}
        # text フィールドが無い record は text_contains で False
        assert record_matches_selector(rec, {"text_contains": "anything"}) is False

    def test_non_string_text_is_false(self) -> None:
        rec = {"class": "X", "text": None}
        assert record_matches_selector(rec, {"text_contains": "x"}) is False


class TestTextRe:
    def test_basic_regex_match(self) -> None:
        rec = {"class": "QLabel", "text": "項目 12 件"}
        assert record_matches_selector(rec, {"text_re": r"\d+ 件"}) is True
        assert record_matches_selector(rec, {"text_re": r"^項目"}) is True
        assert record_matches_selector(rec, {"text_re": r"^件"}) is False

    def test_search_semantics_not_fullmatch(self) -> None:
        """``re.search`` 動作なので部分マッチで True。"""
        rec = {"class": "X", "text": "abc 123 def"}
        assert record_matches_selector(rec, {"text_re": r"\d+"}) is True

    def test_invalid_regex_does_not_raise(self) -> None:
        """不正な regex は silently skip して False を返す。"""
        rec = {"class": "X", "text": "any"}
        # ``[`` は壊れた pattern
        assert record_matches_selector(rec, {"text_re": "["}) is False

    def test_no_text_field_is_false(self) -> None:
        rec = {"class": "QFrame"}
        assert record_matches_selector(rec, {"text_re": "."}) is False


class TestAttr:
    def test_matches_record_attribute(self) -> None:
        rec = {"class": "X", "object_name": "btn", "is_visible": True, "value": 42}
        assert record_matches_selector(rec, {"attr": {"is_visible": True}}) is True
        assert record_matches_selector(rec, {"attr": {"value": 42}}) is True
        assert record_matches_selector(rec, {"attr": {"value": 99}}) is False

    def test_multiple_attrs_anded(self) -> None:
        rec = {"class": "X", "is_visible": True, "value": 42}
        assert record_matches_selector(rec, {"attr": {"is_visible": True, "value": 42}}) is True
        assert record_matches_selector(rec, {"attr": {"is_visible": True, "value": 99}}) is False

    def test_missing_field_is_false(self) -> None:
        """attr で要求された key が record に無ければ False。"""
        rec = {"class": "X"}
        assert record_matches_selector(rec, {"attr": {"is_visible": True}}) is False

    def test_non_dict_attr_is_false(self) -> None:
        rec = {"class": "X"}
        # 不正な値（dict 以外）は False
        assert record_matches_selector(rec, {"attr": "not a dict"}) is False


# ============================================================
# ADR-0002 §8.4: getByRole (Qt accessible role)
# ============================================================


class TestRole:
    def test_role_match(self) -> None:
        rec = {"class": "QPushButton", "role": "Button"}
        assert record_matches_selector(rec, {"role": "Button"}) is True
        assert record_matches_selector(rec, {"role": "ComboBox"}) is False

    def test_no_role_field_is_false(self) -> None:
        """record に role が無い → role 指定の selector は不一致。"""
        rec = {"class": "QPushButton"}
        assert record_matches_selector(rec, {"role": "Button"}) is False

    def test_role_anded_with_other_keys(self) -> None:
        rec = {"class": "QPushButton", "role": "Button", "text": "OK"}
        # AND 評価（class + role + text すべて一致）
        assert record_matches_selector(rec, {"role": "Button", "text": "OK"}) is True
        assert record_matches_selector(rec, {"role": "Button", "text": "Cancel"}) is False

    def test_role_none_does_not_filter(self) -> None:
        """selector に role を指定しなければ素通し。"""
        rec = {"class": "QPushButton"}  # role 無し
        # role キーを selector に含めない場合は他キーだけで判定
        assert record_matches_selector(rec, {"class": "QPushButton"}) is True


class TestMenuItemText:
    """#22: メニューの項目の文言は、`&` と末尾の `(&N)` を除いても当てる。"""

    def test_label_forms(self) -> None:
        assert "No" in label_forms("&No")
        assert "いいえ" in label_forms("いいえ(&N)")
        assert "Save as new" in label_forms("Save as &new")
        assert "Copy" not in label_forms("Copy all")

    def test_a_double_ampersand_is_a_literal_ampersand(self) -> None:
        assert "Cut & Paste" in label_forms("Cut && Paste")
        assert "Save & Close" in label_forms("&Save && Close")

    def test_menu_item_text_without_mnemonics(self) -> None:
        item = {"class": "QAction", "text": "レイヤをコピー(&C)", "menu_item": True}
        assert record_matches_selector(item, {"text": "レイヤをコピー"}) is True
        assert record_matches_selector(item, {"text": "レイヤをコピー(&C)"}) is True
        assert record_matches_selector(item, {"text": "コピー"}) is False

    def test_other_text_stays_exact(self) -> None:
        """メニューの項目でなければ、今までどおり完全一致。"""
        button = {"class": "QPushButton", "text": "&No"}
        assert record_matches_selector(button, {"text": "No"}) is False
        assert record_matches_selector(button, {"text": "&No"}) is True


def test_title_contains_is_a_partial_match_on_the_title() -> None:
    """#35"""
    rec = {"class": "QDialog", "title": "レイヤのプロパティ — 建物"}
    assert record_matches_selector(rec, {"title_contains": "プロパティ"}) is True
    assert record_matches_selector(rec, {"title_contains": "属性"}) is False
    assert record_matches_selector({"class": "QDialog"}, {"title_contains": "x"}) is False


class TestWindowAndClassInherits:
    """#38"""

    def test_window_matches_is_window(self) -> None:
        dialog = {"class": "QDialog", "is_window": True}
        button = {"class": "QPushButton", "is_window": False}
        assert record_matches_selector(dialog, {"window": True}) is True
        assert record_matches_selector(button, {"window": True}) is False
        assert record_matches_selector(button, {"window": False}) is True
        assert record_matches_selector(dialog, {"window": False}) is False

    def test_class_inherits_looks_at_the_lineage(self) -> None:
        # sip が QDialog として包んだ C++ の QgsAttributeDialog
        form = {"class": "QDialog", "class_lineage": ["QgsAttributeDialog", "QDialog", "QWidget"]}
        assert record_matches_selector(form, {"class_inherits": "QgsAttributeDialog"}) is True
        assert record_matches_selector(form, {"class_inherits": "QDialog"}) is True
        assert record_matches_selector(form, {"class": "QgsAttributeDialog"}) is False
        assert record_matches_selector(form, {"class_inherits": "QMessageBox"}) is False

    def test_a_record_without_the_fields_does_not_match(self) -> None:
        node = {"class": "QDialog"}
        assert record_matches_selector(node, {"window": True}) is False
        assert record_matches_selector(node, {"window": False}) is False
        assert record_matches_selector(node, {"class_inherits": "QDialog"}) is False


def test_object_name_re_searches_the_object_name() -> None:
    """#39"""
    form = {"class": "QDialog", "object_name": "featureactiondlg:建物_a1b2:12"}
    assert record_matches_selector(form, {"object_name_re": r"^featureactiondlg:"}) is True
    assert record_matches_selector(form, {"object_name_re": r":12$"}) is True
    assert record_matches_selector(form, {"object_name_re": r"^layerprops"}) is False
    assert record_matches_selector({"class": "QDialog"}, {"object_name_re": "x"}) is False
    # 不正な正規表現は当たらない（text_re と同じ）
    assert record_matches_selector(form, {"object_name_re": "("}) is False
