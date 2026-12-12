import contextlib
import json
import socket
import threading
import time
import unittest
from unittest.mock import Mock, patch

from app import app
from queue_producer import ACCEPTED, NOT_SENT, UNCONFIRMED, enqueue, write_once


def request_parts(stream):
    count = int(stream.readline()[1:])
    parts = []
    for _ in range(count):
        size = int(stream.readline()[1:])
        parts.append(stream.read(size))
        stream.read(2)
    return parts


class VoteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_session_and_vote_changes(self):
        first = self.client.get("/")
        voter = self.client.get_cookie("voter_id").value
        self.assertEqual(first.status_code, 200)
        self.assertIn(b"Cats", first.data)
        with patch("app.enqueue", return_value=ACCEPTED) as send:
            for option in ("a", "b"):
                self.assertEqual(self.client.post("/", data={"vote": option}).status_code, 200)
                self.assertEqual(json.loads(send.call_args.args[0]), {"voter_id": voter, "vote": option})
        self.assertEqual(self.client.get_cookie("voter_id").value, voter)
        self.assertEqual(send.call_count, 2)

    def test_missing_and_invalid_vote(self):
        with patch("app.enqueue") as send:
            self.assertEqual(self.client.post("/", data={}).status_code, 400)
            self.assertEqual(self.client.post("/", data={"vote": "unknown"}).status_code, 400)
        send.assert_not_called()

    def test_rejection_and_uncertain_acceptance(self):
        for result, expected in ((NOT_SENT, "not-sent"), (UNCONFIRMED, "unconfirmed")):
            with self.subTest(expected=expected), patch("app.enqueue", return_value=result) as send:
                response = self.client.post("/", data={"vote": "b"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["X-Vote-Acceptance"], expected)
                send.assert_called_once()


class ProducerTransportTests(unittest.TestCase):
    @contextlib.contextmanager
    def redis_peer(self, acknowledgement):
        # Bind only to the test container's loopback. This redis-py path is real;
        # the peer can record XADD and close or stall instead of returning a reply.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            port = listener.getsockname()[1]
            commands = []

            def serve():
                try:
                    conn, _ = listener.accept()
                    with conn, conn.makefile("rb") as stream:
                        conn.settimeout(4)
                        while parts := request_parts(stream):
                            if parts[0] == b"XADD":
                                commands.append(parts)
                                if acknowledgement is None:
                                    return
                                if acknowledgement == "stall":
                                    # Wait for the client to close after its socket timeout.
                                    stream.read(1)
                                else:
                                    conn.sendall(acknowledgement)
                                return
                            conn.sendall(b"+OK\r\n")
                except (OSError, ValueError):
                    return

            from queue_producer import DeadlineConnection

            def connect_to_peer(**kwargs):
                kwargs["port"] = port
                return DeadlineConnection(**kwargs)

            thread = threading.Thread(target=serve)
            thread.start()
            try:
                with patch("queue_producer.DeadlineConnection", side_effect=connect_to_peer):
                    yield commands
            finally:
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_write_acknowledged_once(self):
        with self.redis_peer(b"$6\r\n1000-0\r\n") as writes:
            self.assertEqual(write_once("127.0.0.1", "fixture", time.monotonic() + 8), ACCEPTED)
        self.assertEqual(writes, [[b"XADD", b"votes-stream", b"*", b"payload", b"fixture"]])

    def test_lost_acknowledgment_is_unconfirmed_and_not_replayed(self):
        with self.redis_peer(None) as writes:
            self.assertEqual(write_once("127.0.0.1", "fixture", time.monotonic() + 8), UNCONFIRMED)
        self.assertEqual(len(writes), 1)

    def test_read_timeout_is_unconfirmed_and_not_replayed(self):
        start = time.monotonic()
        with self.redis_peer("stall") as writes:
            self.assertEqual(write_once("127.0.0.1", "fixture", time.monotonic() + 8), UNCONFIRMED)
        self.assertGreaterEqual(time.monotonic() - start, 1.5)
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(len(writes), 1)

    def test_connection_failure_is_not_sent(self):
        from redis.exceptions import ConnectionError, TimeoutError

        for error in (ConnectionError, TimeoutError):
            connection = Mock()
            connection.connect.side_effect = error()
            with patch("queue_producer.DeadlineConnection", return_value=connection):
                self.assertEqual(write_once("127.0.0.1", "fixture", time.monotonic() + 8), NOT_SENT)
            connection.send_command.assert_not_called()

    def test_resolver_failure_and_stall_are_not_sent(self):
        for program in ("raise SystemExit(1)", "import time; time.sleep(60)"):
            with patch("queue_producer.RESOLVE", program):
                started = time.monotonic()
                self.assertEqual(enqueue("fixture"), NOT_SENT)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 3)
                if "sleep" in program:
                    self.assertGreaterEqual(elapsed, 1.5)


if __name__ == "__main__":
    unittest.main()
