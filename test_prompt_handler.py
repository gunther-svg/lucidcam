import unittest
from prompt_handler import (
    generate_prompt,
    build_identity_prompt,
    clean_vague_words,
    is_feature_list,
    clean_feature_text,
)

class TestPromptHandlerLucy25(unittest.TestCase):

    def test_vague_words_removal(self):
        # Verify vague/process quality buzzwords prohibited in Lucy 2.5 guide are removed
        text = "a realistic photorealistic cinematic ultra high quality cartoon bear"
        cleaned = clean_vague_words(text)
        self.assertEqual(cleaned, "a cartoon bear")

    def test_with_reference_image_empty_prompt(self):
        # When reference image is present but prompt is empty
        res = generate_prompt("", has_reference_image=True)
        self.assertEqual(res, "Replace the character in the video with the subject in the reference image.")

    def test_with_reference_image_simple_subject(self):
        # When reference image is present and user provides a simple subject
        res = generate_prompt("a cartoon bear", has_reference_image=True)
        self.assertEqual(res, "Replace the character in the video with the cartoon bear from the reference image.")
        
        res = generate_prompt("an astronaut", has_reference_image=True)
        self.assertEqual(res, "Replace the character in the video with the astronaut from the reference image.")

    def test_with_reference_image_identification_features(self):
        # Character replacer with identification features matching user uploaded reference image
        res = generate_prompt("short curly black hair, gold earrings, green jacket, warm smile", has_reference_image=True)
        self.assertEqual(
            res, 
            "Replace the character in the video with the person in the reference image, keeping their short curly black hair, gold earrings, green jacket, warm smile."
        )

        # Feature list explicitly prefixed with keeping/details/features
        res = generate_prompt("features: short curly black hair, gold earrings, green jacket", has_reference_image=True)
        self.assertEqual(
            res,
            "Replace the character in the video with the person in the reference image, keeping their short curly black hair, gold earrings, green jacket."
        )

    def test_with_reference_image_already_replace_trigger(self):
        # Already starts with Replace and mentions image
        res = generate_prompt("Replace the character in the video with the robot in the reference image", has_reference_image=True)
        self.assertEqual(res, "Replace the character in the video with the robot in the reference image.")
        
        # Starts with Replace but does not mention image
        res = generate_prompt("Replace the person with a cyborg", has_reference_image=True)
        self.assertEqual(res, "Replace the character with a cyborg from the reference image.")

    def test_with_reference_image_other_trigger(self):
        res = generate_prompt("Change the shirt to blue", has_reference_image=True)
        self.assertEqual(res, "Change the shirt to blue using the reference image.")

    def test_no_reference_image_empty_prompt(self):
        res = generate_prompt("", has_reference_image=False)
        self.assertEqual(res, "")

    def test_no_reference_image_character_replacer_default(self):
        res = generate_prompt("a robotic dog", has_reference_image=False)
        self.assertEqual(res, "Replace the character in the video with a robotic dog.")

        res = generate_prompt("a cheerful cartoon chef with a tall white hat", has_reference_image=False)
        self.assertEqual(res, "Replace the character in the video with a cheerful cartoon chef with a tall white hat.")

    def test_no_reference_image_clothing_keyword(self):
        res = generate_prompt("a bright red tuxedo", has_reference_image=False)
        self.assertEqual(res, "Change the person's clothing to a bright red tuxedo.")

    def test_no_reference_image_scene_keyword(self):
        res = generate_prompt("neon cyberpunk style", has_reference_image=False)
        self.assertEqual(res, "Transform the entire scene into neon cyberpunk style, while preserving the original subjects, layout, and motion.")

    def test_no_reference_image_add_remove_background(self):
        # Add object template
        res = generate_prompt("add a glowing silver crown floating above the head", has_reference_image=False)
        self.assertEqual(res, "Add a glowing silver crown floating above the head.")

        # Remove object template
        res = generate_prompt("remove the coffee mug from the desk", has_reference_image=False)
        self.assertEqual(res, "Remove the coffee mug from the desk, leaving clean background in its place.")

        # Change background template
        res = generate_prompt("background with yellow taxis and afternoon sun", has_reference_image=False)
        self.assertEqual(res, "Change the background to background with yellow taxis and afternoon sun.")


class TestBuildIdentityPromptLucy26(unittest.TestCase):

    def test_empty_anchors_delegate_to_generate_prompt(self):
        cases = [
            ("", True),
            ("a cartoon bear", True),
            ("short curly black hair, gold earrings, green jacket", True),
            ("", False),
            ("a robotic dog", False),
            ("a bright red tuxedo", False),
        ]
        for base, has_ref in cases:
            expected = generate_prompt(base, has_reference_image=has_ref)
            actual = build_identity_prompt(
                base_prompt=base,
                has_reference_image=has_ref,
                face_features="   ",
                body_build="",
                character_outfit=".",
            )
            self.assertEqual(actual, expected)

    def test_only_vague_words_in_anchors_delegate_to_generate_prompt(self):
        base = "a detective"
        expected = generate_prompt(base, has_reference_image=True)
        actual = build_identity_prompt(
            base_prompt=base,
            has_reference_image=True,
            face_features="photorealistic, 4k",
            body_build="cinematic",
            character_outfit="seamless",
        )
        self.assertEqual(actual, expected)

    def test_face_only_anchor(self):
        res = build_identity_prompt(
            has_reference_image=True,
            face_features="sharp jawline, hazel eyes, short beard",
        )
        self.assertEqual(
            res,
            "Replace the character in the video with the person in the reference image, "
            "exact facial identity (sharp jawline, hazel eyes, short beard), "
            "preserving facial features, body proportions, and garment structure consistently during motion.",
        )

    def test_build_only_anchor(self):
        res = build_identity_prompt(
            has_reference_image=True,
            body_build="tall lean athletic build",
        )
        self.assertEqual(
            res,
            "Replace the character in the video with the person in the reference image, "
            "body proportions matching tall lean athletic build, "
            "preserving facial features, body proportions, and garment structure consistently during motion.",
        )

        # Avoid duplicating the word "proportions" when user already included it
        res_prop = build_identity_prompt(
            has_reference_image=True,
            body_build="slender proportions",
        )
        self.assertIn("consistent slender proportions and posture", res_prop)
        self.assertNotIn("proportions matching slender proportions", res_prop)

    def test_outfit_only_anchor(self):
        res = build_identity_prompt(
            has_reference_image=True,
            character_outfit="a tailored charcoal suit and red tie",
        )
        self.assertEqual(
            res,
            "Replace the character in the video with the person in the reference image, "
            "wearing a tailored charcoal suit and red tie, "
            "preserving facial features, body proportions, and garment structure consistently during motion.",
        )

    def test_all_three_anchors_with_reference_image(self):
        res = build_identity_prompt(
            has_reference_image=True,
            face_features="warm smile, oval face, freckles",
            body_build="broad-shouldered build",
            character_outfit="olive canvas utility jacket over white tee",
        )
        self.assertEqual(
            res,
            "Replace the character in the video with the person in the reference image, "
            "exact facial identity (warm smile, oval face, freckles), "
            "body proportions matching broad-shouldered build, "
            "wearing olive canvas utility jacket over white tee, "
            "preserving facial features, body proportions, and garment structure consistently during motion.",
        )

    def test_all_three_anchors_without_reference_image(self):
        res = build_identity_prompt(
            base_prompt="a cyberpunk courier",
            has_reference_image=False,
            face_features="angular face, dark bob haircut",
            body_build="slim frame",
            character_outfit="matte black moto jacket",
        )
        self.assertEqual(
            res,
            "Replace the character in the video with a cyberpunk courier, "
            "exact facial identity (angular face, dark bob haircut), "
            "body proportions matching slim frame, "
            "wearing matte black moto jacket, "
            "preserving facial features, body proportions, and garment structure consistently during motion.",
        )

        res_no_base = build_identity_prompt(
            has_reference_image=False,
            face_features="round glasses",
            body_build="average build",
            character_outfit="blue denim shirt",
        )
        self.assertTrue(
            res_no_base.startswith("Replace the character in the video, exact facial identity (round glasses)")
        )
        self.assertNotIn("reference image", res_no_base.lower())

    def test_base_prompt_with_anchors_no_duplicate_reference_image(self):
        res_role = build_identity_prompt(
            base_prompt="a stern detective",
            has_reference_image=True,
            face_features="scarred eyebrow",
        )
        self.assertEqual(res_role.lower().count("reference image"), 1)
        self.assertTrue(
            res_role.startswith(
                "Replace the character in the video with the person in the reference image as a stern detective"
            )
        )

        res_replace = build_identity_prompt(
            base_prompt="Replace the character in the video with the person in the reference image",
            has_reference_image=True,
            face_features="scarred eyebrow",
        )
        self.assertEqual(res_replace.lower().count("reference image"), 1)
        self.assertTrue(
            res_replace.startswith(
                "Replace the character in the video with the person in the reference image, exact facial identity"
            )
        )

        res_replace_no_ref = build_identity_prompt(
            base_prompt="Replace the person with a medieval knight",
            has_reference_image=True,
            character_outfit="brushed steel armor",
        )
        self.assertEqual(res_replace_no_ref.lower().count("reference image"), 1)
        self.assertTrue(
            res_replace_no_ref.startswith(
                "Replace the character with a medieval knight from the reference image, wearing brushed steel armor"
            )
        )

    def test_wearing_prefix_not_duplicated(self):
        res = build_identity_prompt(
            has_reference_image=True,
            character_outfit="wearing a red leather jacket",
        )
        self.assertIn("wearing a red leather jacket", res)
        self.assertNotIn("wearing wearing", res.lower())

        res_upper = build_identity_prompt(
            has_reference_image=True,
            character_outfit="Wearing dark denim overalls",
        )
        self.assertIn("wearing dark denim overalls", res_upper)
        self.assertNotIn("wearing wearing", res_upper.lower())

    def test_vague_words_stripped_from_anchors(self):
        res = build_identity_prompt(
            base_prompt="photorealistic detective",
            has_reference_image=True,
            face_features="cinematic sharp cheekbones, 4k freckles",
            body_build="seamless athletic build",
            character_outfit="photorealistic wool trench coat, 4k",
        )
        lowered = res.lower()
        for buzzword in ("photorealistic", "cinematic", "4k", "seamless"):
            self.assertNotIn(buzzword, lowered)
        self.assertIn("sharp cheekbones", lowered)
        self.assertIn("freckles", lowered)
        self.assertIn("athletic build", lowered)
        self.assertIn("wool trench coat", lowered)

    def test_clean_punctuation_and_spacing(self):
        res = build_identity_prompt(
            base_prompt="  a pilot..  ",
            has_reference_image=True,
            face_features="  brown eyes, , short hair.. ",
            body_build="  lean build..  ",
            character_outfit="  wearing  brown bomber jacket, , .  ",
        )
        self.assertNotIn("..", res)
        self.assertNotIn(", ,", res)
        self.assertNotIn(",,", res)
        self.assertNotIn("  ", res)
        self.assertNotIn(" ,", res)
        self.assertTrue(res.endswith("."))
        self.assertFalse(res.endswith(".."))


if __name__ == "__main__":
    unittest.main()
