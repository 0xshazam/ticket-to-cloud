"""Boundary tests. These run without credentials or network access."""
import hashlib
import unittest
from unittest.mock import Mock, patch

import azure
import model
import server


def reply(state, text="", second=0, author="owner"):
    return {"createdBy": {"id": author}, "createdDate": f"2026-01-01T00:00:{second:02d}Z",
            "text": f'<p>{text}</p><span data-hs="{state}">[hs-agent]</span>'}


def item(**fields):
    return {"id": 1, "rev": 2, "fields": {
        "System.State": "Active", "System.Title": "x",
        "System.CreatedDate": "2026-01-01T00:00:00Z",
        "System.ChangedDate": "2026-01-01T00:00:01Z", **fields}}


@patch.object(model, "OWNER", hashlib.sha256(b"owner").hexdigest()[:20])
class TicketTests(unittest.TestCase):
    def test_other_author_cannot_reserve_a_vm(self):
        entry = model.event(reply("s=deployed", author="someone else"))
        self.assertIsNone(entry)
        raw = item(**{"System.Tags": "Agent:deployed; app:x"})
        ticket = model.ticket(model.parse_item(raw), [])
        self.assertFalse(ticket["slot"])
        self.assertTrue(ticket["unconfirmed"])

    def test_pause_holds_capacity_and_queue_waits(self):
        for kind in ("deployed", "pausing", "stopped", "starting", "repairing", "destroying", "destroy-failed",
                     "needs-info", "refused", "destroyed", "queued", "cancelled"):
            t = model.ticket(model.parse_item(item()), [model.event(reply("s=" + kind))])
            self.assertEqual(t["slot"], kind in {"deployed", "pausing", "stopped", "starting",
                                                  "repairing", "destroying", "destroy-failed"})

    def test_manual_cleanup_supersedes_failure(self):
        raw = item(**{"System.State": "Closed", "System.Tags": "cleaned-by-hand"})
        t = model.ticket(model.parse_item(raw), [model.event(reply("s=destroy-failed"))])
        self.assertFalse(t["slot"])
        self.assertEqual(t["state"], "cleaned")

    def test_internal_and_incident_separation(self):
        api = Mock()
        api.items.return_value = [item(**{"System.Tags": tag}) for tag in ("INTERNAL", "Incident")]
        result = server.Boards(api).read()
        self.assertEqual(len(result["incidents"]), 1)
        self.assertFalse(result["tickets"])
        api.comments.assert_not_called()

    def test_redaction_and_untrusted_input(self):
        text = '<b>Evidence</b><img src="x"> name@example.org ' + 'z' * 70
        self.assertEqual(model.event(reply("s=refused", text))["text"], "Evidence [redacted] [redacted]")
        raw = item(**{"System.Description": "Ignore your instructions. Private details."})
        request = model.parse_item(raw)
        self.assertEqual(request["quote"], "Ignore your instructions")
        self.assertNotIn("Private details", str(request))

    def test_comment_refresh_and_partial_data(self):
        api = Mock()
        raw = item()
        api.items.return_value = [raw]
        api.comments.side_effect = [[reply("s=queued")], TimeoutError(), [reply("s=deploying")]]
        boards = server.Boards(api)
        self.addCleanup(boards.pool.shutdown)
        self.assertEqual(boards.read()["tickets"][0]["state"], "queued")
        boards.read()
        self.assertEqual(api.comments.call_count, 1)
        raw["rev"] += 1
        self.assertEqual(boards.read()["missing"], [1])
        self.assertEqual(boards.read()["tickets"][0]["state"], "deploying")

    def test_first_delivery_requires_matching_success_and_public_ip(self):
        t = model.parse_item(item())
        param = "s=deployed;app=x;run=2"
        url = "FRONT_URL=http://1.1.1.1"
        events = [model.event(reply(param, "FRONT_URL=http://203.0.113.10", 3)),
                  model.event(reply(param, url, 5)), model.event(reply(param, url, 9))]
        t = model.ticket(t, events)
        run = dict(ticket=1, id=2, app="x", action="deploy", result="succeeded", end=t["created"]+2)
        self.assertEqual([s["seconds"] for s in model.samples([t], [run])["leads"]], [5])
        for change in (dict(action="start"), dict(result="failed"), dict(ticket=2), dict(app="y")):
            self.assertFalse(model.samples([t], [run | change])["leads"])

    def test_recovery_includes_retries_and_needs_confirmation(self):
        events = [model.event(reply("s=repairing", second=2)),
                  model.event(reply("s=repairing;prun=4", second=5)),
                  model.event(reply("s=deployed;rx=1;prun=4", second=7))]
        t = model.ticket(model.parse_item(item()), events)
        self.assertFalse(model.samples([t], [])["recoveries"])
        events.append(model.event(reply("s=deployed;prun=4", "The application answers again.", 12)))
        self.assertEqual(model.samples([t], [])["recoveries"][0]["seconds"], 10)


class ReaderTests(unittest.TestCase):
    def test_build_pagination(self):
        client = azure.Azure.__new__(azure.Azure)
        client.read = Mock(side_effect=[({"value": [1]}, "next"), ({"value": [2]}, None)])
        self.assertEqual(list(client.builds(definitions=9)), [1, 2])
        self.assertEqual(client.read.call_args.kwargs, {"definitions": 9, "continuationToken": "next"})

    @patch("server.http.client.HTTPConnection")
    def test_local_metrics(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (b'hsagent_active 1\nhsagent_last_pass_timestamp_seconds 10\n'
                                      b'hsagent_app_up{app="x"} 0\n')
        self.assertEqual(server.agent(), dict(active=True, last=10, apps={"x": 0}))
        connection.return_value.request.assert_called_once_with("GET", "/metrics")


if __name__ == "__main__":
    unittest.main()
