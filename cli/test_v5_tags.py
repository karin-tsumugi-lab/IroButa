import unittest

from irobuta_cli.v5_tags import (
    SCOPED_TAGS,
    V5TagSyntaxError,
    parse_v5_tags,
    spoken_char_count,
    strip_v5_tags,
    validate_tts_parts_tags,
)


class V5TagParserTests(unittest.TestCase):
    def test_valid_inline_and_all_scoped_tags(self):
        sample = (
            "[gentle, teasing]おはようございます。[pause]"
            "<whisper>あと五分だけ、</whisper>"
            "[soft breathy giggle]なんておっしゃっても<emphasis>ダメ</emphasis>ですわ。"
        )
        res = parse_v5_tags(sample)
        self.assertEqual(
            res.stripped_text,
            "おはようございます。あと五分だけ、なんておっしゃってもダメですわ。",
        )
        self.assertEqual([t.kind for t in res.tokens], [
            "inline",
            "inline",
            "scope_open",
            "scope_close",
            "inline",
            "scope_open",
            "scope_close",
        ])

        for tag in SCOPED_TAGS:
            parsed = parse_v5_tags(f"<{tag}>テスト発話</{tag}>")
            self.assertEqual(parsed.stripped_text, "テスト発話")

    def test_valid_nested_distinct_scopes(self):
        parsed = parse_v5_tags("<slow><whisper>おやすみなさいませ。</whisper></slow>")
        self.assertEqual(parsed.stripped_text, "おやすみなさいませ。")

    def test_pixiv_ruby_non_collision(self):
        text = "[calm]ここは[[rb:紅魔館 > こうまかん]]です。<whisper>[[rb:秘密 > ひみつ]]ですよ。</whisper>"
        parsed = parse_v5_tags(text)
        self.assertEqual(
            parsed.stripped_text,
            "ここは[[rb:紅魔館 > こうまかん]]です。[[rb:秘密 > ひみつ]]ですよ。",
        )
        # Spoken count expands pixiv ruby reading: "ここは"(3) + "こうまかん"(5) + "です。"(3) + "ひみつ"(3) + "ですよ。"(4) = 18
        self.assertEqual(spoken_char_count(text), 18)

    def test_rejects_malformed_brackets_and_scopes(self):
        bad_cases = [
            ("[]こんにちは", "E_TAG_EMPTY"),
            ("[   ]こんにちは", "E_TAG_EMPTY"),
            ("[calmこんにちは", "E_TAG_UNCLOSED"),
            ("こんにちは]テスト", "E_TAG_ORPHAN_CLOSE"),
            ("[[calm]]こんにちは", "E_TAG_NESTED_BRACKET"),
            ("[[rb:漢字]]こんにちは", "E_PIXIV_RUBY_SYNTAX"),
            ("[落ち着いた声]こんにちは", "E_TAG_NON_ASCII"),
            ("<whisper>こんにちは", "E_TAG_UNCLOSED_SCOPE"),
            ("こんにちは</whisper>", "E_TAG_MISMATCHED_SCOPE"),
            ("<whisper><soft>こんにちは</whisper></soft>", "E_TAG_MISMATCHED_SCOPE"),
            ("<whisper>あ<whisper>い</whisper>う</whisper>", "E_TAG_DUPLICATE_SCOPE"),
            ("<whisper></whisper>あ", "E_TAG_EMPTY_SCOPE"),
            ("<whisper>[pause]</whisper>あ", "E_TAG_EMPTY_SCOPE"),
            ("<angry>怒り</angry>", "E_TAG_UNKNOWN_SCOPE"),
            ("<>あ", "E_TAG_EMPTY"),
            ("あ>い", "E_TAG_ORPHAN_CLOSE"),
        ]
        for raw, expected_code in bad_cases:
            with self.subTest(raw=raw):
                with self.assertRaises(V5TagSyntaxError) as ctx:
                    parse_v5_tags(raw)
                self.assertEqual(ctx.exception.code, expected_code)

    def test_spoken_char_count_excludes_tags_and_whitespace(self):
        text = "[gentle, teasing] おはようございます。\n[pause]<whisper>起きて。</whisper>"
        # "おはようございます。"(10) + "起きて。"(4) = 14
        self.assertEqual(spoken_char_count(text), 14)
        aozora = "[softly]｜私《わたし》の｜名前《なまえ》"
        # "わたし"(3) + "の"(1) + "なまえ"(3) = 7
        self.assertEqual(spoken_char_count(aozora), 7)
        # Deferred ruby counts surface: "私"(1) + "の"(1) + "名前"(2) = 4
        self.assertEqual(spoken_char_count(aozora, ruby_deferred=True), 4)

    def test_tts_parts_boundary_validation(self):
        full = "[calm]前半の文です。<whisper>後半の囁きです。</whisper>"
        validate_tts_parts_tags(full, ["[calm]前半の文です。", "<whisper>後半の囁きです。</whisper>"])

        # Splitting inside an open `<whisper>` scope must fail
        open_split = "<whisper>前半の囁きです。後半の囁きです。</whisper>"
        with self.assertRaises(V5TagSyntaxError) as ctx1:
            validate_tts_parts_tags(open_split, ["<whisper>前半の囁きです。", "後半の囁きです。</whisper>"])
        self.assertEqual(ctx1.exception.code, "E_PARTS_TAG_SPLIT")

        # Splitting inside an inline `[...]` tag must fail
        inline_split = "[soft breathy giggle]ふふっ。"
        with self.assertRaises(V5TagSyntaxError) as ctx2:
            validate_tts_parts_tags(inline_split, ["[soft ", "breathy giggle]ふふっ。"])
        self.assertEqual(ctx2.exception.code, "E_PARTS_TAG_SPLIT")

        # Splitting a Unicode combining sequence (e.g., 'か' + combining dakuten U+3099) must fail
        combining = "テストか\u3099です"
        with self.assertRaises(V5TagSyntaxError) as ctx3:
            validate_tts_parts_tags(combining, ["テストか", "\u3099です"])
        self.assertEqual(ctx3.exception.code, "E_PARTS_BOUNDARY")

    def test_strip_v5_tags_helper(self):
        self.assertEqual(strip_v5_tags("[pause]<soft>はい。</soft>"), "はい。")


if __name__ == "__main__":
    unittest.main()
