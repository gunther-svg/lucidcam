import asyncio
import base64
import json
import unittest
from unittest.mock import patch

import aiohttp

from vision_describer import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_TIMEOUT_S,
    VISION_PROVIDERS,
    VisionAnchors,
    VisionError,
    describe_reference_image,
    parse_anchors_json,
)


class _FakeResponse:
    def __init__(self, status: int = 200, json_data=None, text_data: str = "", json_error: Exception | None = None):
        self.status = status
        self._json_data = json_data
        self._text_data = text_data
        self._json_error = json_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        if self._json_error is not None:
            raise self._json_error
        return self._json_data

    async def text(self):
        return self._text_data


class _FakeSession:
    def __init__(self, response: _FakeResponse | None = None, post_error: Exception | None = None):
        self.response = response
        self.post_error = post_error
        self.timeout = None
        self.calls = []

    def __call__(self, timeout=None):
        self.timeout = timeout
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "headers": headers or {}, "json": json})
        if self.post_error is not None:
            raise self.post_error
        return self.response


class TestConstants(unittest.TestCase):
    def test_constants_match_contract(self):
        self.assertEqual(
            VISION_PROVIDERS,
            (("Gemini", "gemini"), ("OpenAI-Compatible", "openai_compatible")),
        )
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-2.5-flash")
        self.assertEqual(DEFAULT_OPENAI_MODEL, "gpt-4o-mini")
        self.assertEqual(DEFAULT_OPENAI_BASE_URL, "https://api.openai.com/v1")
        self.assertEqual(DEFAULT_TIMEOUT_S, 25.0)


class TestParseAnchorsJson(unittest.TestCase):
    def test_valid_raw_json(self):
        raw = json.dumps({
            "face": "oval face, brown eyes, short wavy black hair, thin gold glasses.",
            "build": "slender build, relaxed posture;",
            "outfit": "navy linen shirt, silver wristwatch,",
        })
        anchors = parse_anchors_json(raw, provider="gemini", model="gemini-2.5-flash")
        self.assertEqual(
            anchors,
            VisionAnchors(
                face="oval face, brown eyes, short wavy black hair, thin gold glasses",
                build="slender build, relaxed posture",
                outfit="navy linen shirt, silver wristwatch",
                provider="gemini",
                model="gemini-2.5-flash",
            ),
        )

    def test_markdown_fenced_json_and_embedded_json(self):
        fenced = 'Here is the result:\n```json\n{"face": "round face", "build": "athletic", "outfit": "red hoodie"}\n```\nDone.'
        anchors = parse_anchors_json(fenced, provider="openai_compatible", model="gpt-4o-mini")
        self.assertEqual(anchors.face, "round face")
        self.assertEqual(anchors.build, "athletic")
        self.assertEqual(anchors.outfit, "red hoodie")

        embedded = 'Summary: {"face": "square jaw", "build": "broad-shouldered", "outfit": "black leather jacket"} trailing text.'
        anchors2 = parse_anchors_json(embedded)
        self.assertEqual(anchors2.face, "square jaw")
        self.assertEqual(anchors2.build, "broad-shouldered")
        self.assertEqual(anchors2.outfit, "black leather jacket")

    def test_vague_words_stripped(self):
        raw = json.dumps({
            "face": "realistic, cinematic brown eyes, 4k photorealistic freckles",
            "build": "natural seamless athletic build",
            "outfit": "beautiful high quality denim jacket, hd",
        })
        anchors = parse_anchors_json(raw)
        self.assertEqual(anchors.face, "brown eyes, freckles")
        self.assertEqual(anchors.build, "athletic build")
        self.assertEqual(anchors.outfit, "denim jacket")

    def test_missing_or_null_keys_tolerated(self):
        anchors = parse_anchors_json('{"face": "short beard", "build": null}')
        self.assertEqual(anchors.face, "short beard")
        self.assertEqual(anchors.build, "")
        self.assertEqual(anchors.outfit, "")

    def test_invalid_or_empty_raises_vision_error(self):
        bad_inputs = [
            "",
            "   ",
            "not json at all",
            "[]",
            "{}",
            '{"face": null, "build": "", "outfit": "   "}',
            '{"face": "realistic photorealistic cinematic 4k", "build": "", "outfit": "seamless"}',
            '{"face": unclosed',
        ]
        for bad in bad_inputs:
            with self.subTest(raw=bad):
                with self.assertRaises(VisionError):
                    parse_anchors_json(bad)


class TestDescribeReferenceImage(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_success(self):
        img = b"\xff\xd8\xff\xe0fakejpeg"
        expected_b64 = base64.b64encode(img).decode("ascii")
        resp_json = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps({
                                    "face": "heart-shaped face, green eyes, curly auburn hair",
                                    "build": "slim build, narrow shoulders",
                                    "outfit": "olive cotton jacket, black crew neck",
                                })
                            }
                        ]
                    }
                }
            ]
        }
        fake_session = _FakeSession(response=_FakeResponse(status=200, json_data=resp_json))

        with patch("vision_describer.aiohttp.ClientSession", fake_session):
            anchors = await describe_reference_image(
                image_bytes=img,
                provider="gemini",
                api_key="gem-secret-key",
                mime_type="image/jpeg",
                timeout_s=12.5,
            )

        self.assertEqual(fake_session.timeout.total, 12.5)
        self.assertEqual(len(fake_session.calls), 1)
        call = fake_session.calls[0]
        self.assertEqual(
            call["url"],
            f"https://generativelanguage.googleapis.com/v1beta/models/{DEFAULT_GEMINI_MODEL}:generateContent",
        )
        self.assertEqual(call["headers"]["x-goog-api-key"], "gem-secret-key")
        self.assertNotIn("gem-secret-key", call["url"])
        parts = call["json"]["contents"][0]["parts"]
        self.assertEqual(parts[1]["inline_data"], {"mime_type": "image/jpeg", "data": expected_b64})
        self.assertEqual(
            call["json"]["generationConfig"],
            {"temperature": 0.2, "responseMimeType": "application/json"},
        )
        self.assertEqual(anchors.provider, "gemini")
        self.assertEqual(anchors.model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(anchors.face, "heart-shaped face, green eyes, curly auburn hair")
        self.assertEqual(anchors.build, "slim build, narrow shoulders")
        self.assertEqual(anchors.outfit, "olive cotton jacket, black crew neck")

    async def test_openai_compatible_success_and_trailing_slash(self):
        img = b"\x89PNGfakepng"
        expected_b64 = base64.b64encode(img).decode("ascii")
        resp_json = {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{"face": "bearded man, dark eyes", "build": "broad-shouldered athletic build", "outfit": "grey wool sweater"}\n```'
                    }
                }
            ]
        }
        fake_session = _FakeSession(response=_FakeResponse(status=200, json_data=resp_json))

        with patch("vision_describer.aiohttp.ClientSession", fake_session):
            anchors = await describe_reference_image(
                image_bytes=img,
                provider="openai_compatible",
                api_key="sk-test-token",
                model="gpt-4o",
                base_url="https://example.com/v1///",
                mime_type="image/png",
            )

        self.assertEqual(len(fake_session.calls), 1)
        call = fake_session.calls[0]
        self.assertEqual(call["url"], "https://example.com/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer sk-test-token")
        self.assertEqual(call["json"]["model"], "gpt-4o")
        self.assertEqual(call["json"]["temperature"], 0.2)
        content = call["json"]["messages"][0]["content"]
        self.assertEqual(content[1]["image_url"]["url"], f"data:image/png;base64,{expected_b64}")
        self.assertEqual(anchors.provider, "openai_compatible")
        self.assertEqual(anchors.model, "gpt-4o")
        self.assertEqual(anchors.face, "bearded man, dark eyes")
        self.assertEqual(anchors.build, "broad-shouldered athletic build")
        self.assertEqual(anchors.outfit, "grey wool sweater")

    async def test_openai_compatible_localhost_allows_empty_api_key(self):
        resp_json = {
            "choices": [
                {"message": {"content": '{"face": "short black hair", "build": "medium build", "outfit": "white t-shirt"}'}}
            ]
        }
        for base_url in ("http://localhost:11434/v1", "http://127.0.0.1:8000/v1/"):
            with self.subTest(base_url=base_url):
                fake_session = _FakeSession(response=_FakeResponse(status=200, json_data=resp_json))
                with patch("vision_describer.aiohttp.ClientSession", fake_session):
                    anchors = await describe_reference_image(
                        image_bytes=b"imgdata",
                        provider="openai_compatible",
                        api_key="",
                        base_url=base_url,
                    )
                call = fake_session.calls[0]
                self.assertNotIn("Authorization", call["headers"])
                self.assertTrue(call["url"].endswith("/v1/chat/completions"))
                self.assertEqual(anchors.model, DEFAULT_OPENAI_MODEL)
                self.assertEqual(anchors.outfit, "white t-shirt")

    async def test_missing_api_key_raises_vision_error(self):
        with self.assertRaises(VisionError):
            await describe_reference_image(b"img", provider="gemini", api_key="")
        with self.assertRaises(VisionError):
            await describe_reference_image(b"img", provider="openai_compatible", api_key="   ")
        with self.assertRaises(VisionError):
            await describe_reference_image(
                b"img",
                provider="openai_compatible",
                api_key="",
                base_url="https://api.example.com/v1",
            )

    async def test_empty_image_and_invalid_provider(self):
        with self.assertRaises(VisionError):
            await describe_reference_image(b"", provider="gemini", api_key="key")
        with self.assertRaises(VisionError):
            await describe_reference_image(b"img", provider="anthropic", api_key="key")

    async def test_http_errors_do_not_leak_api_key(self):
        secret = "SUPER_SECRET_API_KEY_12345"
        for status in (401, 500):
            with self.subTest(status=status):
                fake_session = _FakeSession(
                    response=_FakeResponse(
                        status=status,
                        text_data=f"Auth failed for key {secret} on server",
                    )
                )
                with patch("vision_describer.aiohttp.ClientSession", fake_session):
                    with self.assertRaises(VisionError) as ctx:
                        await describe_reference_image(
                            image_bytes=b"img",
                            provider="gemini",
                            api_key=secret,
                        )
                msg = str(ctx.exception)
                self.assertIn(str(status), msg)
                self.assertNotIn(secret, msg)
                self.assertIn("[REDACTED]", msg)

    async def test_timeout_and_network_error_and_malformed_response(self):
        secret = "NETWORK_SECRET_999"
        timeout_session = _FakeSession(post_error=asyncio.TimeoutError())
        with patch("vision_describer.aiohttp.ClientSession", timeout_session):
            with self.assertRaises(VisionError) as ctx:
                await describe_reference_image(b"img", provider="gemini", api_key=secret, timeout_s=5.0)
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertNotIn(secret, str(ctx.exception))

        net_session = _FakeSession(post_error=aiohttp.ClientError(f"conn reset with {secret}"))
        with patch("vision_describer.aiohttp.ClientSession", net_session):
            with self.assertRaises(VisionError) as ctx:
                await describe_reference_image(b"img", provider="openai_compatible", api_key=secret)
        self.assertIn("network error", str(ctx.exception).lower())
        self.assertNotIn(secret, str(ctx.exception))

        malformed_gemini = _FakeSession(response=_FakeResponse(status=200, json_data={"candidates": []}))
        with patch("vision_describer.aiohttp.ClientSession", malformed_gemini):
            with self.assertRaises(VisionError):
                await describe_reference_image(b"img", provider="gemini", api_key=secret)

        malformed_openai = _FakeSession(response=_FakeResponse(status=200, json_data={"choices": [{}]}))
        with patch("vision_describer.aiohttp.ClientSession", malformed_openai):
            with self.assertRaises(VisionError):
                await describe_reference_image(b"img", provider="openai_compatible", api_key=secret)


if __name__ == "__main__":
    unittest.main()
