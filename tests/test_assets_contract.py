"""Cross-file contracts for the asset registry and read-only tool queries."""

import unittest

from src.knowledge_retriever import KnowledgeBase


class AssetsContractTest(unittest.TestCase):
    def setUp(self):
        self.kb = KnowledgeBase()

    def _matched_payload_names(self, query: str) -> list[str]:
        evidence = self.kb.execute_typed_query("TOOL_QUERY", query)
        for item in evidence.get("results", []):
            if item.get("category") == "payload_catalog":
                return [
                    payload["name"]
                    for payload in item.get("matched_payloads", [])
                ]
        return []

    def test_every_task_payload_suggestion_has_a_catalog_entry(self):
        catalog_names = {
            item.get("name")
            for item in self.kb.assets.get("payload_catalog", {}).values()
        }

        for task_key, options in self.kb.assets.get("payload_options", {}).items():
            with self.subTest(task_key=task_key):
                common = options.get("common", [])
                self.assertEqual(len(common), len(set(common)))
                self.assertEqual(
                    [],
                    [
                        name
                        for name in common
                        if name not in catalog_names
                    ],
                )

    def test_specific_tool_queries_return_canonical_names(self):
        expected_matches = {
            "多波束声呐是什么？": ["多波束声呐系统"],
            "成像声呐是什么？": ["成像声呐"],
            "双目视觉模块是什么？": ["双目水下成像系统"],
            "双目水下成像系统是什么？": ["双目水下成像系统"],
            "比较多波束声呐系统和侧扫声呐": ["多波束声呐系统", "侧扫声呐系统"],
            "三维视觉系统是什么？": [],
            "前视声呐是什么？": ["前视声呐系统"],
            "前视声呐系统是什么？": ["前视声呐系统"],
            "侧扫声呐是什么？": ["侧扫声呐系统"],
            "侧扫声呐系统是什么？": ["侧扫声呐系统"],
            "多波束测深声呐是什么？": ["多波束声呐系统"],
            "多波束声呐系统是什么？": ["多波束声呐系统"],
            "水下成像系统是什么？": ["单目水下成像系统"],
            "电液机械臂是什么？": ["电液机械臂"],
            "厚度检测传感器是什么？": ["厚度检测传感器"],
        }

        for query, expected in expected_matches.items():
            with self.subTest(query=query):
                self.assertEqual(expected, self._matched_payload_names(query))

    def test_confirmed_payload_identities_have_one_catalog_entry(self):
        names = [item["name"] for item in self.kb.assets["payload_catalog"].values()]
        for canonical, alias in (
            ("前视声呐系统", "前视声呐"),
            ("侧扫声呐系统", "侧扫声呐"),
            ("多波束声呐系统", "多波束测深声呐"),
            ("单目水下成像系统", "水下成像系统"),
        ):
            with self.subTest(canonical=canonical):
                self.assertEqual(names.count(canonical), 1)
                self.assertNotIn(alias, names)

    def test_burial_and_tree_have_single_camera_option(self):
        for task in ("pipeline_burial", "tree_valve_operation"):
            with self.subTest(task=task):
                common = self.kb.assets["payload_options"][task]["common"]
                self.assertIn("单目水下成像系统", common)
                self.assertNotIn("水下成像系统", common)
                self.assertNotIn("三维视觉系统", common)

    def test_catalog_names_are_not_aliases_of_other_payloads(self):
        catalog = self.kb.assets.get("payload_catalog", {})
        for catalog_id, item in catalog.items():
            name = item.get("name")
            conflicting_ids = [
                other_id
                for other_id, other in catalog.items()
                if other_id != catalog_id and name in other.get("aliases", [])
            ]
            with self.subTest(catalog_id=catalog_id, name=name):
                self.assertEqual([], conflicting_ids)

    def test_vessels_ids_are_unique_and_valid(self):
        vessel_ids = [vessel["id"] for vessel in self.kb.assets.get("vessels", [])]
        self.assertTrue(len(vessel_ids) > 0)
        self.assertEqual(len(vessel_ids), len(set(vessel_ids)))


if __name__ == "__main__":
    unittest.main()
