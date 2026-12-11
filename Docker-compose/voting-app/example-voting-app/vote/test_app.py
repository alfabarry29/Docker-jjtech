import json
import unittest
from unittest.mock import Mock, patch

from redis.exceptions import ConnectionError

from app import app


class VoteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.redis = Mock()
        self.redis.xadd.return_value = b"1000-0"

    def test_session_and_vote_changes(self):
        first = self.client.get("/")
        voter = self.client.get_cookie("voter_id").value
        self.assertEqual(first.status_code, 200)
        self.assertIn(b"Cats", first.data)
        with patch("app.get_redis", return_value=self.redis):
            for option in ("a", "b"):
                self.assertEqual(self.client.post("/", data={"vote": option}).status_code, 200)
                stream, fields = self.redis.xadd.call_args.args
                self.assertEqual(stream, "votes-stream")
                self.assertEqual(json.loads(fields["payload"]), {"voter_id": voter, "vote": option})
        self.assertEqual(self.client.get_cookie("voter_id").value, voter)
        self.assertEqual(self.redis.xadd.call_count, 2)

    def test_missing_and_invalid_vote(self):
        with patch("app.get_redis", return_value=self.redis):
            self.assertEqual(self.client.post("/", data={}).status_code, 400)
            self.assertEqual(self.client.post("/", data={"vote": "unknown"}).status_code, 400)
        self.redis.xadd.assert_not_called()

    def test_queue_error_is_not_success(self):
        self.redis.xadd.side_effect = ConnectionError("simulated loss of connection")
        with patch("app.get_redis", return_value=self.redis):
            self.assertEqual(self.client.post("/", data={"vote": "b"}).status_code, 503)


if __name__ == "__main__":
    unittest.main()
