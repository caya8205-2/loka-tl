import unittest

from loka.core.masking import mask_tags, unmask_tags, validate_unmasked_tags


class TestMasking(unittest.TestCase):
    def test_rpgm_mv_roundtrip(self) -> None:
        src = r"\C[2]\N[1]\C[0]は\I[42]ポーションを手に入れた！\.\|"
        res = mask_tags(src, engine="rpgm_mv")
        self.assertEqual(res.tokens, [r"\C[2]", r"\N[1]", r"\C[0]", r"\I[42]", r"\.", r"\|"])
        self.assertNotIn(r"\C[2]", res.masked)
        self.assertIn("[[T0]]", res.masked)

        # Simulate MT adding spaces and lowercasing token markers.
        mt = "[[ t0 ]] [[T1]] [[T2]] got a [[T3]] potion![[T4]][[T5]]"
        restored, errors = unmask_tags(mt, res.tokens)
        self.assertEqual(errors, [])
        self.assertEqual(restored, r"\C[2] \N[1] \C[0] got a \I[42] potion!\.\|")

    def test_rpgm_percent_placeholder(self) -> None:
        src = "%1のダメージを受けた！"
        res = mask_tags(src, engine="rpgm_mv")
        self.assertEqual(res.tokens, ["%1"])
        restored, errors = unmask_tags("Took [[T0]] damage!", res.tokens)
        self.assertEqual(errors, [])
        self.assertEqual(restored, "Took %1 damage!")

    def test_unity_mono_placeholders_and_richtext(self) -> None:
        src = "<color=#ff0000>{0}</color> を {1:0.0} 回使った"
        for eng in ("unity_mono", "unity_il2cpp"):
            res = mask_tags(src, engine=eng)
            self.assertEqual(res.tokens, ["<color=#ff0000>", "{0}", "</color>", "{1:0.0}"])
            restored, errors = unmask_tags(
                "Used [[T0]][[T1]][[T2]] [[T3]] times",
                res.tokens,
            )
            self.assertEqual(errors, [])
            self.assertEqual(restored, "Used <color=#ff0000>{0}</color> {1:0.0} times")

    def test_unmask_validation_errors(self) -> None:
        tokens = [r"\N[1]", r"\C[0]"]
        _, missing_errs = unmask_tags("[[T0]] spoke.", tokens)
        self.assertTrue(any("missing" in e for e in missing_errs))

        _, dup_errs = unmask_tags("[[T0]] [[T0]] [[T1]]", tokens)
        self.assertTrue(any("duplicate" in e for e in dup_errs))

        _, unknown_errs = unmask_tags("[[T0]] [[T1]] [[T5]]", tokens)
        self.assertTrue(any("unknown" in e for e in unknown_errs))

    def test_validate_unmasked_tags(self) -> None:
        expected = [r"\C[2]", r"\N[1]", r"\C[0]"]
        # Reordered tags are allowed for target-language grammar.
        self.assertEqual(
            validate_unmasked_tags(r"\N[1] said \C[2]hello\C[0]!", expected, engine="rpgm_mv"),
            [],
        )
        # Missing tag rejected.
        errs_missing = validate_unmasked_tags(r"\C[2]\N[1] hello", expected, engine="rpgm_mv")
        self.assertTrue(any("missing" in e for e in errs_missing))
        # Extra/invented tag rejected.
        errs_extra = validate_unmasked_tags(r"\C[2]\N[1]\C[0]\I[9] hello", expected, engine="rpgm_mv")
        self.assertTrue(any("unexpected" in e for e in errs_extra))
        # Leftover raw sentinel rejected.
        errs_sentinel = validate_unmasked_tags(r"[[T0]]\C[2]\N[1]\C[0] hello", expected, engine="rpgm_mv")
        self.assertTrue(any("sentinel" in e for e in errs_sentinel))

    def test_renpy_tags_and_validation(self) -> None:
        src = "{color=#fff}[player]{/color}が{w}来た！%(count)d回"
        res = mask_tags(src, engine="renpy")
        self.assertEqual(res.tokens, ["{color=#fff}", "[player]", "{/color}", "{w}", "%(count)d"])
        restored, errs = unmask_tags(
            "[[T0]][[T1]][[T2]] arrived![[T3]] [[T4]] times",
            res.tokens,
        )
        self.assertEqual(errs, [])
        self.assertEqual(restored, "{color=#fff}[player]{/color} arrived!{w} %(count)d times")
        self.assertEqual(validate_unmasked_tags(restored, res.tokens, engine="renpy"), [])
        self.assertTrue(validate_unmasked_tags("[player] arrived!", res.tokens, engine="renpy"))


if __name__ == "__main__":
    unittest.main()
