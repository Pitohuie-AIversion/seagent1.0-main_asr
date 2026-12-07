"""Regression tests for explicit cable-type writes with model extraction stubbed."""

import unittest
from unittest.mock import Mock

from src.extractor import ParameterExtractor


class CableTypeExtractionTest(unittest.TestCase):
    def test_missing_mention_is_recovered_only_from_explicit_catalog_value(self):
        fields = [{
            "key": "cable_type", "type": "string", "label": "管缆类型",
            "allowed_values": ["海底油气管道", "电力电缆"],
            "alias_mappings": {"海底油气输送管道": "海底油气管道"},
        }]
        llm = Mock()
        llm.extract_json.return_value = {"slot_candidates": []}
        extractor = ParameterExtractor(llm)
        for message, state, expected in (
            ("请准备一条海底油气管道巡检。机器人编号 R01。", {}, ["海底油气管道"]),
            ("管缆类型为海底油气输送管道，水深300米。", {}, ["海底油气管道"]),
            ("请准备一条海底光缆巡检。", {}, []),
            ("是否能做海底油气管道巡检？", {}, []),
            ("如果开展海底油气管道巡检，水深为300米。", {}, []),
            ("不要准备海底油气管道巡检。", {}, []),
            ("请准备海底油气管道和电力电缆巡检。", {}, []),
            ("请准备海底油气管道巡检，管缆类型为电力电缆。", {}, []),
            ("请准备海底油气管道巡检。", {"cable_type": "电力电缆"}, []),
        ):
            with self.subTest(message=message, state=state):
                result = extractor.extract_updates(message, state, "pipeline_inspection", required=fields)
                self.assertEqual(
                    [row["normalized_value"] for row in result["slot_candidates"] if row["canonical_key"] == "cable_type"],
                    expected,
                )
