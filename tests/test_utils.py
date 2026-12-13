from types import MappingProxyType

import pytest

from invesalius.utils import deep_merge_dict


class TestDeepMergeDict:
    """Test suite for deep_merge_dict utility function."""

    def test_empty_dicts(self):
        #Merging with empty base or empty updates should behave predictably.
        assert deep_merge_dict({}, {"a": {"b": 1}}) == {"a": {"b": 1}}
        assert deep_merge_dict({"a": 1}, {}) == {"a": 1}
        assert deep_merge_dict({}, {}) == {}

    def test_nested_empty_dict_preserves_existing_subtree(self):
        #An empty mapping update for an existing key preserves existing nested keys.
        base = {"ui": {"theme": "dark", "zoom": 1.5}}
        updates = {"ui": {}}
        result = deep_merge_dict(base, updates)
        assert result == {"ui": {"theme": "dark", "zoom": 1.5}}

    def test_flat_merge_and_overwrite(self):
        #Combines disjoint keys and overwrites all matching scalar keys.
        base = {"a": 1, "b": 2}
        updates = {"b": 20, "c": 3}
        result = deep_merge_dict(base, updates)
        assert result == {"a": 1, "b": 20, "c": 3}

    def test_non_string_keys_supported(self):
        #Supports tuple and integer keys alongside string keys.
        base = {1: {"x": 10}, (0, 1): "origin"}
        updates = {1: {"y": 20}, (0, 1): "updated"}
        result = deep_merge_dict(base, updates)
        assert result == {1: {"x": 10, "y": 20}, (0, 1): "updated"}

    def test_nested_dict_recursive_merge(self):
        #Recursively merges the nested dicts while preserving sibling keys.
        base = {"ui": {"theme": "dark", "font_size": 12}, "debug": False}
        updates = {"ui": {"font_size": 14, "sidebar": True}}
        result = deep_merge_dict(base, updates)
        assert result == {
            "ui": {"theme": "dark", "font_size": 14, "sidebar": True},
            "debug": False,
        }

    def test_deeply_nested_three_levels(self):
        #Handles three or more levels of nested dictionaries.
        base = {"l1": {"l2": {"l3": {"keep": 1, "override": "old"}}}}
        updates = {"l1": {"l2": {"l3": {"override": "new", "add": 2}}}}
        result = deep_merge_dict(base, updates)
        assert result == {
            "l1": {"l2": {"l3": {"keep": 1, "override": "new", "add": 2}}}
        }

    def test_mutates_base_in_place_and_returns_same_reference(self):
        #Verifies base dict is updated in place and returned.
        base = {"a": {"x": 1}}
        updates = {"a": {"y": 2}}
        result = deep_merge_dict(base, updates)
        assert result is base
        assert base == {"a": {"x": 1, "y": 2}}

    def test_self_merge_does_not_raise_runtime_error(self):
        #Merging a dictionary with itself should complete cleanly without iteration errors.
        data = {"a": 1, "nested": {"b": 2}}
        result = deep_merge_dict(data, data)
        assert result == {"a": 1, "nested": {"b": 2}}

    def test_scalar_or_list_overwrites_nested_dict(self):
        #Non-mapping values in updates should replace existing nested dicts.
        base = {"config": {"nested": True}, "items": {"count": 2}}
        updates = {"config": None, "items": [1, 2, 3]}
        result = deep_merge_dict(base, updates)
        assert result == {"config": None, "items": [1, 2, 3]}

    def test_updates_dict_is_not_mutated_or_aliased(self):
        #Mutating the merged result later does not alter the updates dictionary.
        base = {}
        updates = {"nested": {"count": 1}}
        result = deep_merge_dict(base, updates)
        result["nested"]["count"] = 99
        assert updates == {"nested": {"count": 1}}

    def test_mapping_abc_subclass_supported(self):
        #Supports non-dict collections.abc.Mapping instances like MappingProxyType, OrderedDict etc.
        base = {"section": {"a": 1}}
        updates = MappingProxyType({"section": MappingProxyType({"b": 2})})
        result = deep_merge_dict(base, updates)
        assert result == {"section": {"a": 1, "b": 2}}

    def test_overwriting_scalar_with_mapping_raises_type_error(self):
        #Documents current behavior when a mapping update collides with a non-mapping value.
        base = {"a": 1}
        updates = {"a": {"nested": 2}}
        with pytest.raises(TypeError):
            deep_merge_dict(base, updates)