"""Unit tests for engine_dialog_norm (UTF-8/char offsets, mixed scripts, anaphora expansion)."""

from __future__ import annotations

import unittest

from maritime_rag_guard.engine_dialog_norm import EngineDialogNormService


class TestEngineDialogNorm(unittest.TestCase):
    """Verify character/UTF-8 byte offset alignment and multi-turn machinery anaphora expansion."""

    def setUp(self) -> None:
        self.svc = EngineDialogNormService()

    def test_emoji_fullwidth_combining_char_and_utf8_offset_alignment(self) -> None:
        """mixed emoji, fullwidth, combining accents preserve exact char & UTF-8 slices."""
        raw = "🚢 Café\u0301 Ｎｏ．２辅机 0.22 MPa!"
        spans, _ = self.svc.tokenize_clause(raw)
        self.assertGreaterEqual(len(spans), 3)
        raw_bytes = raw.encode("utf-8")
        for tok in spans:
            self.assertEqual(raw[tok.char_start : tok.char_end], tok.raw_surface)
            self.assertEqual(
                raw_bytes[tok.utf8_byte_start : tok.utf8_byte_end].decode("utf-8"),
                tok.raw_surface,
            )

    def test_fullwidth_number_normalizes_to_ascii_lowercase(self) -> None:
        raw = "Ｎｏ．２辅机"
        spans, terms = self.svc.tokenize_clause(raw)
        self.assertEqual(spans[0].normalized_term, "no.2")
        self.assertIn("辅机", terms)

    def test_multi_turn_anaphora_resolves_to_prior_turn_machinery(self) -> None:
        """pronoun '它的' in turn 2 expands to prior turn antecedent."""
        bundle = self.svc.normalize_turns(
            "sess-1",
            [
                "主滑油泵运行中压力跌至 0.19 MPa。",
                "如果它的备用泵未起动怎么办？",
            ],
        )
        self.assertGreaterEqual(len(bundle.anaphora_links), 1)
        self.assertIn(bundle.anaphora_links[0].antecedent_normalized, ("滑油泵", "辅机"))
        self.assertIn(bundle.anaphora_links[0].antecedent_normalized, bundle.query_terms)

    def test_english_anaphora_resolves_to_compressor(self) -> None:
        bundle = self.svc.normalize_turns(
            "sess-en",
            [
                "LNG compressor seal purge pressure dropped.",
                "How should it be isolated?",
            ],
        )
        self.assertEqual(bundle.anaphora_links[0].antecedent_normalized, "compressor")
        self.assertIn("compressor", bundle.query_terms)

    def test_cjk_bigrams_extracted_without_duplicates(self) -> None:
        _, terms = self.svc.tokenize_clause("双联滑油滤器压差")
        self.assertIn("双联", terms)
        self.assertIn("滑油", terms)
        self.assertIn("滤器", terms)
        self.assertEqual(len(terms), len(set(terms)))

    def test_empty_dialog_turns_handled_gracefully(self) -> None:
        bundle = self.svc.normalize_turns("sess-empty", [])
        self.assertEqual(bundle.turns, ())
        self.assertEqual(bundle.query_terms, ())
