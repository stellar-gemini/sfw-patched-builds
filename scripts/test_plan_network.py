import io
import json
import os
from http.client import IncompleteRead
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

import plan


class PlanNetworkTest(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(plan.time, "sleep").start()
        patch.object(plan.random, "uniform", return_value=0).start()
        patch("sys.stderr", new_callable=io.StringIO).start()
        self.addCleanup(patch.stopall)

    def test_504_then_truncated_read_restarts_entire_request(self):
        broken = MagicMock()
        broken.__enter__.return_value.read.side_effect = IncompleteRead(b"partial")
        unavailable = HTTPError("https://api.github.com/test", 504, "Gateway Timeout", {}, None)
        with patch.object(plan, "urlopen", side_effect=[unavailable, broken, io.BytesIO(b"complete")]) as open_url:
            self.assertEqual(plan.read_url(Request("https://api.github.com/test")), b"complete")
        self.assertEqual(open_url.call_count, 3)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [2, 4])
        broken.__exit__.assert_called_once()

    def test_timeout_exhaustion_remains_a_failure(self):
        with patch.object(plan, "urlopen", side_effect=TimeoutError) as open_url:
            with self.assertRaises(TimeoutError):
                plan.read_url(Request("https://api.github.com/test"))
        self.assertEqual(open_url.call_count, 4)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [2, 4, 8])

    def test_permanent_http_errors_are_not_retried(self):
        for status in (401, 403, 404):
            with self.subTest(status=status), patch.object(plan, "urlopen", side_effect=HTTPError(
                "https://api.github.com/test", status, "Failure", {}, None
            )) as open_url:
                with self.assertRaises(HTTPError):
                    plan.read_url(Request("https://api.github.com/test"))
                self.assertEqual(open_url.call_count, 1)
        self.sleep.assert_not_called()

    def test_rate_limit_retry_delay_is_bounded(self):
        error = HTTPError("https://api.github.com/test", 429, "Too Many Requests", {"Retry-After": "120"}, None)
        with patch.object(plan, "urlopen", side_effect=[error, io.BytesIO(b"ok")]):
            self.assertEqual(plan.read_url(Request("https://api.github.com/test")), b"ok")
        self.sleep.assert_called_once_with(30)

    def test_token_is_sent_only_to_github_api(self):
        with patch.dict(os.environ, {"GH_TOKEN": "test-token"}), patch.object(plan, "read_url", return_value=b"{}") as read:
            plan.github_json("https://api.github.com/repos/SagerNet/sing-box/releases")
            self.assertEqual(read.call_args.args[0].get_header("Authorization"), "Bearer test-token")
            plan.github_json("https://raw.githubusercontent.com/SagerNet/sing-box/main/go.mod")
            self.assertIsNone(read.call_args.args[0].get_header("Authorization"))

    def test_invalid_json_is_not_treated_as_a_network_failure(self):
        with patch.object(plan, "urlopen", return_value=io.BytesIO(b"invalid")) as open_url:
            with self.assertRaises(json.JSONDecodeError):
                plan.github_json("https://api.github.com/test")
        self.assertEqual(open_url.call_count, 1)

    def test_published_tags_include_later_pages_and_exclude_drafts(self):
        first = [{"tag_name": str(index), "draft": False} for index in range(100)]
        second = [{"tag_name": "published", "draft": False}, {"tag_name": "draft", "draft": True}]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo"}), patch.object(
            plan, "github_json", side_effect=[first, second]
        ) as fetch:
            tags = plan.published_tags()
        self.assertEqual(len(tags), 101)
        self.assertIn("published", tags)
        self.assertNotIn("draft", tags)
        self.assertTrue(fetch.call_args.args[0].endswith("page=2"))


if __name__ == "__main__":
    unittest.main()
